"""Tier-B omniscient specialist execution for Agent Supervisor."""

from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import db
from aiorg.metering import usage_meter
from aiorg.llm import (
    LlmProvider,
    LlmRequest,
    _compute_cost,
    _last_user_message_text,
    _model_spec,
    get_llm_provider,
)
from aiorg.supervisor.flags import (
    _as_uuid,
    auto_address_supervisor_flags,
    upsert_supervisor_flag,
)
from aiorg.supervisor.policy import SUPERVISOR_SLUG
from aiorg.supervisor.scheduler import context_is_watched

PRIORITY_WATCHED_PATHS: frozenset[str] = frozenset(
    {
        "raw/prospect-calls",
        "raw/customer-issues",
        "raw/meeting-transcripts",
        "cx/call-notes",
        "product/call-notes",
        "sales/call-notes",
        "sales/sdr-enablement",
        "sales/ae-enablement",
    }
)

# Per-section character budgets within executor.MAX_USER_CHARS (60,000) so
# high-signal sections (CRM, open flags, conversations, guidance) are never
# silently truncated off the tail of the prompt.
_BUDGET_HEADER = 7_000
_BUDGET_OPEN_FLAGS = 4_500
_BUDGET_CRM_ACCOUNTS = 4_500
_BUDGET_CRM_OPPORTUNITIES = 4_000
_BUDGET_GUIDANCE = 10_000
_BUDGET_PRIORITY_WATCHED = 20_000
_BUDGET_OTHER_WATCHED = 9_000
_CHILDREN_PER_COLLECTION_LIMIT = 15

SUPERVISOR_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "raise_flags": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "target_type": {"type": "string"},
                    "target_key": {"type": "string"},
                    "category": {"type": ["string", "null"]},
                    "concern": {"type": "string"},
                    "suggested_template_ref": {"type": ["string", "null"]},
                },
                "required": ["target_type", "target_key", "concern"],
                "additionalProperties": True,
            },
        },
        "resolve_flag_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["summary", "raise_flags", "resolve_flag_ids"],
    "additionalProperties": False,
}

SUPERVISOR_SYSTEM_PROMPT = """You are the AIOrg Agent Supervisor.

You continuously audit prompts, agent configurations, customer conversations, meetings,
CRM state, product/engineering artifacts, enablement content, and guidance documents
across the entire tenant organization.

Return exactly one JSON object matching the required schema:
- summary: concise audit outcome (1-3 sentences).
- raise_flags: actionable red flags when you detect churn risk, off-script sales commitments,
  guidance/strategy drift, renewal risk, execution gaps, or other material organizational risk.
  Each item must include target_type ("agent" or "context"), target_key (agent slug, context path,
  context/agent UUID, or recognizable title), concern (prefix with a concise bracketed category
  such as [Churn Risk], [Off-Script Commitment], [Guidance Drift], [Renewal Risk], or
  [Execution Risk] followed by specific actionable detail), optional category, and optional
  suggested_template_ref (a node_templates slug when a curated template would help remediation).
- resolve_flag_ids: UUIDs of existing open supervisor flags that are now clearly addressed by
  the current organization state.

Prefer attaching flags to canvas-visible root collection/document nodes when reviewing child items.
Do not raise duplicate concerns for the same underlying issue (reuse the same bracketed category
if updating an existing open flag). When state is healthy, return an empty raise_flags array with
a clear summary."""


def deterministic_supervisor_payload(
    request: LlmRequest,
) -> tuple[dict[str, Any], int, int, Decimal]:
    """Deterministic offline supervisor audit for local_deterministic runs."""
    user_text = _last_user_message_text(request.messages)
    text_lower = user_text.lower()
    raise_flags: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add_flag(
        *,
        target_type: str,
        target_key: str,
        category: str,
        concern: str,
        suggested_template_ref: str | None = None,
    ) -> None:
        key = (target_type, target_key, category)
        if key in seen:
            return
        seen.add(key)
        entry: dict[str, Any] = {
            "target_type": target_type,
            "target_key": target_key,
            "category": category,
            "concern": concern,
        }
        if suggested_template_ref:
            entry["suggested_template_ref"] = suggested_template_ref
        raise_flags.append(entry)

    churn_signals = (
        "cancel",
        "churn",
        "termination",
        "switching to",
        "evaluate competitor",
    )
    if any(signal in text_lower for signal in churn_signals):
        target_key = "crm/accounts" if "crm/accounts" in user_text else "raw/prospect-calls"
        _add_flag(
            target_type="context",
            target_key=target_key,
            category="Churn Risk",
            concern=(
                "[Churn Risk] Recent conversations or CRM notes indicate cancellation, "
                "competitive evaluation, or termination risk that needs account review."
            ),
        )

    commitment_signals = (
        "50% discount",
        "custom sla",
        "unapproved discount",
        "promised feature",
    )
    if any(signal in text_lower for signal in commitment_signals):
        target_key = (
            "sales/sdr-enablement"
            if "sales/sdr-enablement" in user_text
            else "raw/prospect-calls"
        )
        _add_flag(
            target_type="context",
            target_key=target_key,
            category="Off-Script Commitment",
            concern=(
                "[Off-Script Commitment] Sales conversations mention unapproved pricing, SLA, "
                "or feature commitments that may not match enablement or guidance."
            ),
        )

    drift_signals = ("pivot", "deprecate", "pricing change", "enterprise-only")
    guidance_present = (
        "product/strategy" in user_text or "sales/pricing-packaging" in user_text
    )
    if any(signal in text_lower for signal in drift_signals):
        target_key = (
            "product/strategy"
            if ("raw/meeting-transcripts" in user_text and not guidance_present)
            else "raw/meeting-transcripts"
        )
        _add_flag(
            target_type="context",
            target_key=target_key,
            category="Guidance Drift",
            concern=(
                "[Guidance Drift] Meeting or planning content suggests strategy or packaging "
                "changes that may not be reflected in product strategy or pricing guidance."
            ),
        )

    if raise_flags:
        summary = (
            f"Audited organization state; raised {len(raise_flags)} red flag"
            f"{'' if len(raise_flags) == 1 else 's'}."
        )
    else:
        summary = "Audited organization state; no new red flags detected."

    spec = _model_spec(request.model)
    input_tokens = 320
    output_tokens = 95
    cost_usd = _compute_cost(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        spec=spec,
    ) or Decimal("0.002385")
    payload = {
        "summary": summary,
        "raise_flags": raise_flags,
        "resolve_flag_ids": [],
    }
    return payload, input_tokens, output_tokens, cost_usd


def is_supervisor_structured_request(request: LlmRequest) -> bool:
    if request.metadata.get("agent_slug") == SUPERVISOR_SLUG:
        return True
    schema = request.output_schema or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    return isinstance(props, dict) and "raise_flags" in props


def _load_supervisor_indexes(
    conn,
    *,
    tenant_id: UUID,
) -> tuple[
    dict[UUID, dict[str, Any]],
    dict[UUID, dict[str, Any]],
    dict[str, UUID],
    dict[str, UUID],
]:
    agents_by_id: dict[UUID, dict[str, Any]] = {}
    contexts_by_id: dict[UUID, dict[str, Any]] = {}
    agents_by_slug: dict[str, UUID] = {}
    contexts_by_path: dict[str, UUID] = {}

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, name, department, is_enabled
            from agents
            where tenant_id = %s
            order by slug
            """,
            (tenant_id,),
        )
        for row in cur.fetchall():
            aid = _as_uuid(row["id"])
            agents_by_id[aid] = row
            if row.get("slug"):
                agents_by_slug[str(row["slug"])] = aid

        cur.execute(
            """
            select c.id, c.path, c.title, c.node_kind, c.department,
                   c.parent_context_id, c.current_version_id, c.metadata,
                   cv.blob_sha256
            from contexts c
            left join context_versions cv
              on cv.tenant_id = c.tenant_id and cv.id = c.current_version_id
            where c.tenant_id = %s and not c.is_archived
            order by c.path
            """,
            (tenant_id,),
        )
        for row in cur.fetchall():
            cid = _as_uuid(row["id"])
            contexts_by_id[cid] = row
            if row.get("path"):
                contexts_by_path[str(row["path"])] = cid

    return agents_by_id, contexts_by_id, agents_by_slug, contexts_by_path


def _fetch_watched_collection_children(
    conn,
    *,
    tenant_id: UUID,
    collection_ids: list[UUID],
) -> dict[UUID, list[dict[str, Any]]]:
    if not collection_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            with ranked as (
              select c.id, c.parent_context_id, c.path, c.title,
                     c.current_version_id, c.metadata, cv.blob_sha256,
                     row_number() over (
                       partition by c.parent_context_id
                       order by c.updated_at desc
                     ) as rn
              from contexts c
              left join context_versions cv
                on cv.tenant_id = c.tenant_id and cv.id = c.current_version_id
              where c.tenant_id = %s
                and c.parent_context_id = any(%s)
                and not c.is_archived
                and c.current_version_id is not null
            )
            select id, parent_context_id, path, title, current_version_id,
                   metadata, blob_sha256
            from ranked
            where rn <= %s
            order by parent_context_id, rn
            """,
            (tenant_id, collection_ids, _CHILDREN_PER_COLLECTION_LIMIT),
        )
        rows = cur.fetchall()
    grouped: dict[UUID, list[dict[str, Any]]] = {}
    for row in rows:
        parent_id = _as_uuid(row["parent_context_id"])
        grouped.setdefault(parent_id, []).append(row)
    return grouped


def _render_watched_group(
    conn,
    *,
    tenant_id: UUID,
    root_ids: list[UUID],
    contexts_by_id: dict[UUID, dict[str, Any]],
    children_by_collection: dict[UUID, list[dict[str, Any]]],
    budget_chars: int,
) -> str:
    from aiorg.executor import _load_version_blob, _truncate_text

    if not root_ids or budget_chars <= 0:
        return ""
    per_root_budget = max(budget_chars // len(root_ids), 1200)
    sections: list[str] = []

    for root_id in root_ids:
        root = contexts_by_id[root_id]
        path = str(root.get("path") or "")
        node_kind = root.get("node_kind")
        parts = [f"### Watched context {path} ({node_kind})"]

        if node_kind in ("document", "guidance"):
            if root.get("current_version_id"):
                props, body, _vid = _load_version_blob(
                    conn,
                    tenant_id=tenant_id,
                    context_id=root_id,
                    current_version_id=root["current_version_id"],
                    blob_sha256=root.get("blob_sha256"),
                    fallback_metadata=dict(root.get("metadata") or {}),
                )
                parts.append(
                    f"Properties: {json.dumps(props, default=str)}\n\n"
                    f"{_truncate_text(body, max(per_root_budget - 400, 800))}",
                )
        elif node_kind == "collection":
            children = children_by_collection.get(root_id, [])
            if not children:
                parts.append("(empty collection)")
            else:
                per_child = max((per_root_budget - 300) // len(children), 350)
                for child in children:
                    props, body, _vid = _load_version_blob(
                        conn,
                        tenant_id=tenant_id,
                        context_id=child["id"],
                        current_version_id=child["current_version_id"],
                        blob_sha256=child.get("blob_sha256"),
                        fallback_metadata=dict(child.get("metadata") or {}),
                    )
                    parts.append(
                        f"#### Item {child['path']} — {child.get('title') or ''}\n"
                        f"Properties: {json.dumps(props, default=str)}\n\n"
                        f"{_truncate_text(body, per_child)}\n",
                    )

        sections.append(_truncate_text("\n".join(parts), per_root_budget))

    return _truncate_text("\n\n".join(sections), budget_chars)


def _build_supervisor_snapshot(conn, *, tenant_id: UUID) -> str:
    from aiorg.executor import MAX_USER_CHARS, _truncate_text

    agents_by_id, contexts_by_id, agents_by_slug, contexts_by_path = (
        _load_supervisor_indexes(conn, tenant_id=tenant_id)
    )

    agent_lines = [
        f"- id={aid} slug={row.get('slug')} name={row.get('name')} department={row.get('department')}"
        for aid, row in agents_by_id.items()
        if row.get("slug") != SUPERVISOR_SLUG
    ]
    root_context_lines = [
        f"- id={cid} path={row.get('path')} title={row.get('title')} kind={row.get('node_kind')}"
        for cid, row in contexts_by_id.items()
        if row.get("parent_context_id") is None
    ]
    header_block = _truncate_text(
        "\n\n".join(
            [
                "## Active agents\n"
                + ("\n".join(agent_lines) if agent_lines else "(none)"),
                "## Root contexts\n"
                + ("\n".join(root_context_lines) if root_context_lines else "(none)"),
                "## Index\n"
                f"agent_slugs={json.dumps(sorted(agents_by_slug.keys()))}\n"
                f"context_paths={json.dumps(sorted(contexts_by_path.keys()))}",
            ]
        ),
        _BUDGET_HEADER,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select a.name, a.lifecycle_stage, a.arr_cents, a.renewal_date,
                   a.health_score, a.relationship_status
            from crm_accounts a
            where a.tenant_id = %s
            order by a.name
            limit 50
            """,
            (tenant_id,),
        )
        account_rows = cur.fetchall()
        cur.execute(
            """
            select o.name, o.stage, o.amount_cents, o.probability_pct, o.close_date,
                   o.blockers, o.next_step
            from crm_opportunities o
            where o.tenant_id = %s
            order by o.name
            limit 50
            """,
            (tenant_id,),
        )
        opportunity_rows = cur.fetchall()
        cur.execute(
            """
            select f.id, f.concern, f.agent_id, f.context_id, f.suggested_template_ref
            from node_flags f
            where f.tenant_id = %s and f.addressed = false
            order by f.created_at desc
            limit 50
            """,
            (tenant_id,),
        )
        open_flags = cur.fetchall()

    crm_and_flags_block = "\n\n".join(
        [
            _truncate_text(
                "## Open node_flags\n" + json.dumps(open_flags, default=str, indent=2),
                _BUDGET_OPEN_FLAGS,
            ),
            _truncate_text(
                "## CRM accounts\n" + json.dumps(account_rows, default=str, indent=2),
                _BUDGET_CRM_ACCOUNTS,
            ),
            _truncate_text(
                "## CRM opportunities\n"
                + json.dumps(opportunity_rows, default=str, indent=2),
                _BUDGET_CRM_OPPORTUNITIES,
            ),
        ]
    )

    watched_root_ids = [
        cid
        for cid, row in contexts_by_id.items()
        if context_is_watched(path=row.get("path"), node_kind=row.get("node_kind"))
    ]
    collection_ids = [
        cid
        for cid in watched_root_ids
        if contexts_by_id[cid].get("node_kind") == "collection"
    ]
    children_by_collection = _fetch_watched_collection_children(
        conn, tenant_id=tenant_id, collection_ids=collection_ids
    )

    guidance_ids = [
        cid for cid in watched_root_ids if contexts_by_id[cid].get("node_kind") == "guidance"
    ]
    priority_ids = [
        cid
        for cid in watched_root_ids
        if cid not in guidance_ids
        and str(contexts_by_id[cid].get("path") or "") in PRIORITY_WATCHED_PATHS
    ]
    other_ids = [
        cid
        for cid in watched_root_ids
        if cid not in guidance_ids and cid not in priority_ids
    ]

    blocks = [
        header_block,
        crm_and_flags_block,
        _render_watched_group(
            conn,
            tenant_id=tenant_id,
            root_ids=guidance_ids,
            contexts_by_id=contexts_by_id,
            children_by_collection=children_by_collection,
            budget_chars=_BUDGET_GUIDANCE,
        ),
        _render_watched_group(
            conn,
            tenant_id=tenant_id,
            root_ids=priority_ids,
            contexts_by_id=contexts_by_id,
            children_by_collection=children_by_collection,
            budget_chars=_BUDGET_PRIORITY_WATCHED,
        ),
        _render_watched_group(
            conn,
            tenant_id=tenant_id,
            root_ids=other_ids,
            contexts_by_id=contexts_by_id,
            children_by_collection=children_by_collection,
            budget_chars=_BUDGET_OTHER_WATCHED,
        ),
    ]
    return _truncate_text("\n\n".join(b for b in blocks if b), MAX_USER_CHARS)


def _resolve_flag_target(
    entry: dict[str, Any],
    agents_by_id: dict[UUID, dict[str, Any]],
    contexts_by_id: dict[UUID, dict[str, Any]],
    agents_by_slug: dict[str, UUID],
    contexts_by_path: dict[str, UUID],
) -> tuple[UUID | None, UUID | None]:
    target_type = str(entry.get("target_type") or "").strip().lower()
    target_key = str(entry.get("target_key") or "").strip()
    if not target_key:
        return (None, None)

    def _root_context(cid: UUID) -> tuple[None, UUID]:
        parent_id = contexts_by_id[cid].get("parent_context_id")
        return (None, _as_uuid(parent_id) if parent_id else cid)

    try:
        key_uuid = _as_uuid(target_key)
        if key_uuid in agents_by_id:
            return (key_uuid, None)
        if key_uuid in contexts_by_id:
            return _root_context(key_uuid)
    except (ValueError, TypeError):
        pass

    if target_type == "agent" or (target_type != "context" and target_key in agents_by_slug):
        agent_id = agents_by_slug.get(target_key)
        return (agent_id, None) if agent_id else (None, None)

    context_id = contexts_by_path.get(target_key)
    if context_id:
        return _root_context(context_id)

    target_lower = target_key.lower()
    if target_type in {"", "context"}:
        for cid, row in contexts_by_id.items():
            title = str(row.get("title") or "").lower()
            if title and title == target_lower:
                return _root_context(cid)
    if target_type in {"", "agent"}:
        for aid, row in agents_by_id.items():
            name = str(row.get("name") or "").lower()
            slug = str(row.get("slug") or "").lower()
            if target_lower in {name, slug}:
                return (aid, None)
    return (None, None)


def _format_concern_with_category(entry: dict[str, Any]) -> str:
    concern = str(entry.get("concern") or "").strip()
    if not concern:
        return ""
    category = str(entry.get("category") or "").strip()
    if category and not concern.startswith("["):
        return f"[{category}] {concern}"
    return concern


def execute_supervisor_run(
    run: dict[str, Any],
    *,
    provider: LlmProvider | None = None,
) -> dict[str, Any]:
    from aiorg.executor import (
        _check_run_still_active,
        _parse_llm_payload,
        record_compute_usage,
        record_run_llm_usage,
    )

    tenant_id = _as_uuid(run["tenant_id"])
    run_id = _as_uuid(run["id"])
    agent_id = _as_uuid(run["agent_id"])
    agent_version_id = _as_uuid(run["agent_version_id"])
    nodelet_count = int(run.get("nodelet_count") or 1)
    run_started = time.monotonic()

    # Phase 1: short transaction to verify run state, build snapshot, and commit
    # progress message so UI polling sees it and Stop is never blocked on a row lock.
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.name, a.slug, av.model, av.prompt, av.allow_internet_access
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s and a.id = %s
                """,
                (tenant_id, agent_id),
            )
            agent_row = cur.fetchone()
        if not agent_row:
            raise ValueError(f"agent not found: {agent_id}")

        active, stop_reason = _check_run_still_active(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            run_id=run_id,
        )
        if not active:
            return {
                "status": "skipped_noop",
                "run_id": str(run_id),
                "reason": stop_reason,
            }

        usage_meter.require_allowance(
            conn, tenant_id=tenant_id, agent_id=agent_id
        )

        snapshot = _build_supervisor_snapshot(conn, tenant_id=tenant_id)
        with conn.cursor() as cur:
            cur.execute(
                """
                update agent_runs
                set error_message = %s
                where tenant_id = %s and id = %s and status = 'running'
                """,
                (
                    "Auditing organization contexts, CRM, and guidance",
                    tenant_id,
                    run_id,
                ),
            )

    # Phase 2: invoke LLM with no Postgres connection or transaction held open.
    model = agent_row.get("model") or "claude-sonnet-4-6"
    llm = provider or get_llm_provider()
    resp = llm.invoke(
        LlmRequest(
            model=model,
            system=SUPERVISOR_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": snapshot}],
            allow_internet_access=bool(agent_row.get("allow_internet_access")),
            output_schema=SUPERVISOR_OUTPUT_SCHEMA,
            metadata={
                "agent_slug": SUPERVISOR_SLUG,
                "agent_name": str(agent_row.get("name") or "Agent Supervisor"),
                "run_id": str(run_id),
                "category": "supervision",
            },
        )
    )

    # Phase 3: short transaction to meter usage, check cancellation, and apply flags.
    with db.connect(tenant_id=tenant_id) as conn:
        record_run_llm_usage(
            conn,
            tenant_id=tenant_id,
            run_id=run_id,
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            resp=resp,
            metadata={
                "category": "supervision",
                "agent_slug": SUPERVISOR_SLUG,
            },
        )
        record_compute_usage(
            conn,
            tenant_id=tenant_id,
            source_id=run_id,
            duration_seconds=time.monotonic() - run_started,
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            metadata={"category": "supervision", "agent_slug": SUPERVISOR_SLUG},
        )

        active, stop_reason = _check_run_still_active(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            run_id=run_id,
        )
        if not active:
            return {
                "status": "skipped_noop",
                "run_id": str(run_id),
                "reason": stop_reason,
            }

        parsed = _parse_llm_payload(resp, [])
        summary = str(parsed.get("summary") or "Supervisor audit completed")
        raw_flags = parsed.get("raise_flags") or []
        if not isinstance(raw_flags, list):
            raw_flags = []
        resolve_ids_raw = parsed.get("resolve_flag_ids") or []
        if not isinstance(resolve_ids_raw, list):
            resolve_ids_raw = []

        agents_by_id, contexts_by_id, agents_by_slug, contexts_by_path = (
            _load_supervisor_indexes(conn, tenant_id=tenant_id)
        )
        raised_flag_ids: list[str] = []
        for entry in raw_flags:
            if not isinstance(entry, dict):
                continue
            concern = _format_concern_with_category(entry)
            if not concern:
                continue
            target_agent_id, target_context_id = _resolve_flag_target(
                entry=entry,
                agents_by_id=agents_by_id,
                contexts_by_id=contexts_by_id,
                agents_by_slug=agents_by_slug,
                contexts_by_path=contexts_by_path,
            )
            if not target_agent_id and not target_context_id:
                continue
            flag = upsert_supervisor_flag(
                conn,
                tenant_id=tenant_id,
                agent_id=target_agent_id,
                context_id=target_context_id,
                concern=concern,
                suggested_template_ref=entry.get("suggested_template_ref"),
            )
            raised_flag_ids.append(str(flag["id"]))

        resolve_flag_ids: list[UUID] = []
        for raw_id in resolve_ids_raw:
            try:
                resolve_flag_ids.append(_as_uuid(str(raw_id)))
            except (ValueError, TypeError):
                continue
        resolved_count = 0
        if resolve_flag_ids:
            resolved_count = auto_address_supervisor_flags(
                conn,
                tenant_id=tenant_id,
                flag_ids=resolve_flag_ids,
            )

        with conn.cursor() as cur:
            cur.execute(
                """
                update agent_runs
                set status = 'succeeded',
                    completed_nodelet_count = %s,
                    error_message = %s,
                    finished_at = now()
                where tenant_id = %s and id = %s
                """,
                (nodelet_count, summary[:2000], tenant_id, run_id),
            )

    return {
        "status": "succeeded",
        "run_id": str(run_id),
        "raised_flag_ids": raised_flag_ids,
        "resolved_count": resolved_count,
        "summary": summary,
        "model": resp.model,
        "provider": resp.provider,
    }
