"""Agent Supervisor: Tier-A flag hooks and Tier-B omniscient audit runs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from aiorg import db
from aiorg.llm import LlmProvider, LlmRequest, _model_spec, get_llm_provider
from aiorg.metering import UsageEvent, usage_meter
from aiorg.uuid7 import uuid7

if TYPE_CHECKING:
    from aiorg.auth import AuthContext


def _as_uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _serialize_flag(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "agent_id": str(row["agent_id"]) if row.get("agent_id") else None,
        "context_id": str(row["context_id"]) if row.get("context_id") else None,
        "concern": row["concern"],
        "suggested_template_ref": row.get("suggested_template_ref"),
        "author_type": row["author_type"],
        "author_id": row["author_id"],
        "addressed": bool(row["addressed"]),
        "addressed_by": row.get("addressed_by"),
        "addressed_at": _iso(row.get("addressed_at")),
        "created_at": _iso(row["created_at"]),
    }

SUPERVISOR_SLUG = "agent-supervisor"
SUPERVISOR_HANDLER_REF = "specialist.agent_supervisor"

WATCHED_CONTEXT_PATHS: frozenset[str] = frozenset(
    {
        "raw/prospect-calls",
        "raw/customer-issues",
        "raw/meeting-transcripts",
        "cx/call-notes",
        "product/call-notes",
        "sales/call-notes",
        "crm/accounts",
        "crm/opportunities",
        "crm/contacts",
        "product/prds",
        "engineering/stories",
        "engineering/bugs",
        "sales/sdr-enablement",
        "sales/ae-enablement",
        "sales/closed-won-handoffs",
        "sales/account-actions",
    }
)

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
  guidance/strategy drift, operational wiring issues, or other material organizational risk.
  Each item must include target_type ("agent" or "context"), target_key (agent slug, context path,
  context/agent UUID, or recognizable title), concern (specific and actionable), and optional
  suggested_template_ref (a node_templates slug when a curated template would help remediation).
- resolve_flag_ids: UUIDs of existing open supervisor flags that are now clearly addressed by
  the current organization state.

Prefer attaching flags to canvas-visible root collection/document nodes when reviewing child items.
Do not raise duplicate concerns for the same underlying issue. When state is healthy, return an
empty raise_flags array with a clear summary."""


def is_supervisor_agent(row_or_slug: dict[str, Any] | str | None) -> bool:
    if row_or_slug is None:
        return False
    if isinstance(row_or_slug, str):
        return row_or_slug in {SUPERVISOR_SLUG, SUPERVISOR_HANDLER_REF}
    slug = row_or_slug.get("slug")
    handler_ref = row_or_slug.get("handler_ref")
    return slug == SUPERVISOR_SLUG or handler_ref == SUPERVISOR_HANDLER_REF


def _normalize_template_ref(conn, suggested_template_ref: str | None) -> str | None:
    if not suggested_template_ref:
        return None
    slug = str(suggested_template_ref).strip()
    if not slug:
        return None
    with conn.cursor() as cur:
        cur.execute("select 1 from node_templates where slug = %s", (slug,))
        if cur.fetchone():
            return slug
    return None


def upsert_supervisor_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    concern: str,
    suggested_template_ref: str | None = None,
    prefix_tag: str | None = None,
) -> dict[str, Any]:
    if agent_id is None and context_id is None:
        raise ValueError("upsert_supervisor_flag requires agent_id or context_id")

    validated_template = _normalize_template_ref(conn, suggested_template_ref)
    concern_text = concern.strip()
    prefix_pattern = f"{prefix_tag}%" if prefix_tag else None

    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from node_flags
            where tenant_id = %s
              and addressed = false
              and author_type = 'agent'
              and author_id = %s
              and agent_id is not distinct from %s::uuid
              and context_id is not distinct from %s::uuid
              and (
                lower(concern) = lower(%s)
                or (%s::text is not null and concern like %s)
              )
            order by created_at desc
            limit 1
            """,
            (
                tenant_id,
                SUPERVISOR_SLUG,
                agent_id,
                context_id,
                concern_text,
                prefix_tag,
                prefix_pattern,
            ),
        )
        existing = cur.fetchone()
        if existing:
            cur.execute(
                """
                update node_flags
                set concern = %s,
                    suggested_template_ref = %s
                where tenant_id = %s and id = %s
                returning *
                """,
                (concern_text, validated_template, tenant_id, existing["id"]),
            )
            row = cur.fetchone()
            return _serialize_flag(row)

        flag_id = uuid7()
        cur.execute(
            """
            insert into node_flags (
              id, tenant_id, agent_id, context_id, concern, suggested_template_ref,
              author_type, author_id
            ) values (%s, %s, %s, %s, %s, %s, 'agent', %s)
            returning *
            """,
            (
                flag_id,
                tenant_id,
                agent_id,
                context_id,
                concern_text,
                validated_template,
                SUPERVISOR_SLUG,
            ),
        )
        row = cur.fetchone()
    return _serialize_flag(row)


def auto_address_supervisor_flags(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    prefix_tag: str | None = None,
    flag_ids: list[UUID] | None = None,
) -> int:
    clauses = [
        "tenant_id = %s",
        "addressed = false",
        "author_type = 'agent'",
        "author_id = %s",
    ]
    params: list[Any] = [tenant_id, SUPERVISOR_SLUG]

    if agent_id is not None:
        clauses.append("agent_id = %s")
        params.append(agent_id)
    if context_id is not None:
        clauses.append("context_id = %s")
        params.append(context_id)
    if prefix_tag:
        clauses.append("concern like %s")
        params.append(f"{prefix_tag}%")
    if flag_ids:
        clauses.append("id = any(%s)")
        params.append([_as_uuid(fid) for fid in flag_ids])

    with conn.cursor() as cur:
        cur.execute(
            f"""
            update node_flags
            set addressed = true,
                addressed_by = %s,
                addressed_at = now()
            where {' and '.join(clauses)}
            """,
            (SUPERVISOR_SLUG, *params),
        )
        return int(cur.rowcount)


def record_sme_assessment_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    assessment: str,
    advice: str,
    matched_templates: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    level = assessment.strip().lower()
    if level in ("worried", "terrified") and advice.strip():
        template_slug: str | None = None
        if matched_templates:
            first = matched_templates[0] or {}
            template_slug = first.get("template_ref") or first.get("slug")
        return upsert_supervisor_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            context_id=context_id,
            concern=f"[SME {level.upper()}] {advice.strip()}",
            suggested_template_ref=str(template_slug) if template_slug else None,
            prefix_tag="[SME ",
        )
    if level in ("solid", "good", "neutral"):
        auto_address_supervisor_flags(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            context_id=context_id,
            prefix_tag="[SME ",
        )
    return None


def evaluate_and_record_sme_flag(
    conn,
    *,
    auth: AuthContext,
    tool_name: str,
    arguments: dict[str, Any],
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
) -> dict[str, Any]:
    from aiorg.mcp_tools import _evaluate_sme_assessment

    result = _evaluate_sme_assessment(
        conn,
        auth=auth,
        tool_name=tool_name,
        arguments=arguments,
    )
    record_sme_assessment_flag(
        conn,
        tenant_id=auth.tenant_id,
        agent_id=agent_id,
        context_id=context_id,
        assessment=str(result.get("assessment") or "neutral"),
        advice=str(result.get("advice") or ""),
        matched_templates=result.get("matched_templates"),
    )
    return result


def record_run_health_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    status: str,
    error_message: str | None = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select slug from agents where tenant_id = %s and id = %s",
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
    if not row or is_supervisor_agent(str(row.get("slug") or "")):
        return

    normalized = status.strip().lower()
    if normalized == "failed":
        upsert_supervisor_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            concern=(
                f"[Runtime] Agent run failed after maximum attempts: "
                f"{error_message or 'unknown error'}"
            ),
            prefix_tag="[Runtime]",
        )
    elif normalized == "blocked_upstream":
        upsert_supervisor_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            concern="[Runtime] Agent run is blocked by a failed upstream dependency.",
            prefix_tag="[Runtime]",
        )
    elif normalized == "succeeded":
        auto_address_supervisor_flags(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            prefix_tag="[Runtime]",
        )


def _context_is_watched(*, path: str | None, node_kind: str | None) -> bool:
    if node_kind == "guidance":
        return True
    return bool(path and path in WATCHED_CONTEXT_PATHS)


def _fetch_context_watch_info(
    cur,
    *,
    tenant_id: UUID,
    context_id: UUID,
    parent_context_id: UUID | None,
) -> bool:
    cur.execute(
        """
        select path, node_kind
        from contexts
        where tenant_id = %s and id = %s
        """,
        (tenant_id, context_id),
    )
    row = cur.fetchone()
    if not row:
        return False
    if _context_is_watched(path=row.get("path"), node_kind=row.get("node_kind")):
        return True
    if parent_context_id:
        cur.execute(
            """
            select path, node_kind
            from contexts
            where tenant_id = %s and id = %s
            """,
            (tenant_id, parent_context_id),
        )
        parent = cur.fetchone()
        if parent and _context_is_watched(path=parent.get("path"), node_kind=parent.get("node_kind")):
            return True
    return False


def _tenant_has_active_non_supervisor_runs(cur, *, tenant_id: UUID) -> bool:
    cur.execute(
        """
        select 1
        from agent_runs r
        join agents a on a.tenant_id = r.tenant_id and a.id = r.agent_id
        where r.tenant_id = %s
          and r.status in ('pending', 'running')
          and a.slug <> %s
        limit 1
        """,
        (tenant_id, SUPERVISOR_SLUG),
    )
    return cur.fetchone() is not None


def _fetch_reactive_supervisor(cur, *, tenant_id: UUID) -> dict[str, Any] | None:
    cur.execute(
        """
        select a.id as agent_id, a.active_version_id, av.debounce_seconds, av.max_wait_seconds
        from agents a
        join agent_versions av on av.tenant_id = a.tenant_id and av.id = a.active_version_id
        where a.tenant_id = %s
          and a.slug = %s
          and a.is_enabled = true
          and av.trigger_mode = 'reactive'
        """,
        (tenant_id, SUPERVISOR_SLUG),
    )
    return cur.fetchone()


def _enqueue_supervisor_pending(
    cur,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    agent_version_id: UUID,
    debounce_seconds: int,
    max_wait_seconds: int,
) -> None:
    cur.execute(
        """
        insert into agent_runs (
          id, tenant_id, agent_id, agent_version_id, status, trigger_reason,
          has_direct_change, run_after, first_marked_at
        ) values (
          %s, %s, %s, %s, 'pending', 'commit', true,
          now() + make_interval(secs => %s),
          now()
        )
        on conflict (tenant_id, agent_id) where (status = 'pending')
        do update set
          agent_version_id = excluded.agent_version_id,
          trigger_reason = 'commit',
          has_direct_change = true,
          error_message = null,
          run_after = least(
            greatest(agent_runs.run_after, excluded.run_after),
            agent_runs.first_marked_at + make_interval(secs => %s)
          )
        """,
        (
            uuid7(),
            tenant_id,
            agent_id,
            agent_version_id,
            int(debounce_seconds),
            int(max_wait_seconds),
        ),
    )


def enqueue_supervisor_for_commit_if_idle(
    cur,
    *,
    tenant_id: UUID,
    context_id: UUID,
    parent_context_id: UUID | None,
    has_downstream_wave: bool,
) -> None:
    if not _fetch_context_watch_info(
        cur,
        tenant_id=tenant_id,
        context_id=context_id,
        parent_context_id=parent_context_id,
    ):
        return
    if has_downstream_wave:
        return
    if _tenant_has_active_non_supervisor_runs(cur, tenant_id=tenant_id):
        return

    supervisor = _fetch_reactive_supervisor(cur, tenant_id=tenant_id)
    if not supervisor:
        return
    _enqueue_supervisor_pending(
        cur,
        tenant_id=tenant_id,
        agent_id=supervisor["agent_id"],
        agent_version_id=supervisor["active_version_id"],
        debounce_seconds=int(supervisor["debounce_seconds"]),
        max_wait_seconds=int(supervisor["max_wait_seconds"]),
    )


def enqueue_supervisor_if_wave_settled(
    conn,
    *,
    tenant_id: UUID,
    finished_agent_id: UUID,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select slug from agents where tenant_id = %s and id = %s",
            (tenant_id, finished_agent_id),
        )
        finished = cur.fetchone()
        if finished and is_supervisor_agent(str(finished.get("slug") or "")):
            return

        cur.execute(
            """
            select 1
            from agent_runs
            where tenant_id = %s
              and status in ('pending', 'running')
            limit 1
            """,
            (tenant_id,),
        )
        if cur.fetchone():
            return

        supervisor = _fetch_reactive_supervisor(cur, tenant_id=tenant_id)
        if not supervisor:
            return

        cur.execute(
            """
            select max(r.started_at) as watermark
            from agent_runs r
            join agents a on a.tenant_id = r.tenant_id and a.id = r.agent_id
            where r.tenant_id = %s
              and a.slug = %s
              and r.status <> 'skipped_noop'
            """,
            (tenant_id, SUPERVISOR_SLUG),
        )
        watermark = (cur.fetchone() or {}).get("watermark")
        if watermark is None:
            watermark = datetime(1970, 1, 1, tzinfo=timezone.utc)

        watched_paths = list(WATCHED_CONTEXT_PATHS)
        cur.execute(
            """
            select 1
            from context_versions cv
            join contexts c on c.tenant_id = cv.tenant_id and c.id = cv.context_id
            left join contexts p on p.tenant_id = c.tenant_id and p.id = c.parent_context_id
            where cv.tenant_id = %s
              and cv.created_at > %s
              and (
                c.path = any(%s)
                or c.node_kind = 'guidance'
                or p.path = any(%s)
                or p.node_kind = 'guidance'
              )
            limit 1
            """,
            (tenant_id, watermark, watched_paths, watched_paths),
        )
        if not cur.fetchone():
            return

        _enqueue_supervisor_pending(
            cur,
            tenant_id=tenant_id,
            agent_id=supervisor["agent_id"],
            agent_version_id=supervisor["active_version_id"],
            debounce_seconds=int(supervisor["debounce_seconds"]),
            max_wait_seconds=int(supervisor["max_wait_seconds"]),
        )


def _load_supervisor_indexes(
    conn,
    *,
    tenant_id: UUID,
) -> tuple[dict[UUID, dict[str, Any]], dict[UUID, dict[str, Any]], dict[str, UUID], dict[str, UUID]]:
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
            select id, path, title, node_kind, department, parent_context_id
            from contexts
            where tenant_id = %s and not is_archived
            order by path
            """,
            (tenant_id,),
        )
        for row in cur.fetchall():
            cid = _as_uuid(row["id"])
            contexts_by_id[cid] = row
            if row.get("path"):
                contexts_by_path[str(row["path"])] = cid

    return agents_by_id, contexts_by_id, agents_by_slug, contexts_by_path


def _build_supervisor_snapshot(conn, *, tenant_id: UUID) -> str:
    from aiorg.executor import MAX_USER_CHARS, _load_version_blob, _truncate_text

    blocks: list[str] = []
    agents_by_id, contexts_by_id, agents_by_slug, contexts_by_path = _load_supervisor_indexes(
        conn,
        tenant_id=tenant_id,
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
    blocks.append("## Active agents\n" + ("\n".join(agent_lines) if agent_lines else "(none)"))
    blocks.append(
        "## Root contexts\n" + ("\n".join(root_context_lines) if root_context_lines else "(none)"),
    )

    watched_root_ids = [
        cid
        for cid, row in contexts_by_id.items()
        if _context_is_watched(path=row.get("path"), node_kind=row.get("node_kind"))
    ]
    for root_id in watched_root_ids:
        root = contexts_by_id[root_id]
        path = str(root.get("path") or "")
        node_kind = root.get("node_kind")
        blocks.append(f"### Watched context {path} ({node_kind})")
        if node_kind in ("document", "guidance"):
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select current_version_id, metadata
                    from contexts
                    where tenant_id = %s and id = %s
                    """,
                    (tenant_id, root_id),
                )
                ctx_row = cur.fetchone()
            if ctx_row and ctx_row.get("current_version_id"):
                props, body, _vid = _load_version_blob(
                    conn,
                    tenant_id=tenant_id,
                    context_id=root_id,
                    current_version_id=ctx_row["current_version_id"],
                    blob_sha256=None,
                    fallback_metadata=dict(ctx_row.get("metadata") or {}),
                )
                blocks.append(
                    f"Properties: {json.dumps(props, default=str)}\n\n{_truncate_text(body, 4000)}",
                )
        elif node_kind == "collection":
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select c.id, c.path, c.title, c.current_version_id, c.metadata, cv.blob_sha256
                    from contexts c
                    left join context_versions cv
                      on cv.tenant_id = c.tenant_id and cv.id = c.current_version_id
                    where c.tenant_id = %s
                      and c.parent_context_id = %s
                      and not c.is_archived
                      and c.current_version_id is not null
                    order by c.updated_at desc
                    limit 25
                    """,
                    (tenant_id, root_id),
                )
                children = cur.fetchall()
            if not children:
                blocks.append("(empty collection)")
            for child in children:
                props, body, _vid = _load_version_blob(
                    conn,
                    tenant_id=tenant_id,
                    context_id=child["id"],
                    current_version_id=child["current_version_id"],
                    blob_sha256=child.get("blob_sha256"),
                    fallback_metadata=dict(child.get("metadata") or {}),
                )
                blocks.append(
                    f"#### Item {child['path']} — {child.get('title') or ''}\n"
                    f"Properties: {json.dumps(props, default=str)}\n\n"
                    f"{_truncate_text(body, 2500)}\n",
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

    blocks.append("## CRM accounts\n" + json.dumps(account_rows, default=str, indent=2))
    blocks.append("## CRM opportunities\n" + json.dumps(opportunity_rows, default=str, indent=2))
    blocks.append("## Open node_flags\n" + json.dumps(open_flags, default=str, indent=2))

    blocks.append(
        "## Index\n"
        f"agent_slugs={json.dumps(sorted(agents_by_slug.keys()))}\n"
        f"context_paths={json.dumps(sorted(contexts_by_path.keys()))}",
    )
    return _truncate_text("\n\n".join(blocks), MAX_USER_CHARS)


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

    try:
        key_uuid = _as_uuid(target_key)
        if key_uuid in agents_by_id:
            return (key_uuid, None)
        if key_uuid in contexts_by_id:
            ctx = contexts_by_id[key_uuid]
            if ctx.get("parent_context_id"):
                return (None, _as_uuid(ctx["parent_context_id"]))
            return (None, key_uuid)
    except (ValueError, TypeError):
        pass

    if target_type == "agent" or (target_type != "context" and target_key in agents_by_slug):
        agent_id = agents_by_slug.get(target_key)
        return (agent_id, None) if agent_id else (None, None)

    context_id = contexts_by_path.get(target_key)
    if context_id:
        ctx = contexts_by_id[context_id]
        if ctx.get("parent_context_id"):
            return (None, _as_uuid(ctx["parent_context_id"]))
        return (None, context_id)

    target_lower = target_key.lower()
    if target_type in {"", "context"}:
        for cid, row in contexts_by_id.items():
            title = str(row.get("title") or "").lower()
            if title and title == target_lower:
                if row.get("parent_context_id"):
                    return (None, _as_uuid(row["parent_context_id"]))
                return (None, cid)
    if target_type in {"", "agent"}:
        for aid, row in agents_by_id.items():
            name = str(row.get("name") or "").lower()
            slug = str(row.get("slug") or "").lower()
            if target_lower in {name, slug}:
                return (aid, None)
    return (None, None)


def execute_supervisor_run(
    run: dict[str, Any],
    *,
    provider: LlmProvider | None = None,
) -> dict[str, Any]:
    from aiorg.executor import _check_run_still_active, _parse_llm_payload

    tenant_id = _as_uuid(run["tenant_id"])
    run_id = _as_uuid(run["id"])
    agent_id = _as_uuid(run["agent_id"])
    agent_version_id = _as_uuid(run["agent_version_id"])
    nodelet_count = int(run.get("nodelet_count") or 1)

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

        spec = _model_spec(resp.model)
        in_unit_cost = Decimal(str(spec.input_cost_per_million)) / Decimal("1000000")
        out_unit_cost = Decimal(str(spec.output_cost_per_million)) / Decimal("1000000")
        if resp.input_tokens > 0:
            usage_meter.record(
                conn,
                UsageEvent(
                    tenant_id=tenant_id,
                    provider=resp.provider,
                    meter_kind="llm_input_tokens",
                    quantity=resp.input_tokens,
                    unit="token",
                    source_type="agent_run",
                    source_id=run_id,
                    agent_id=agent_id,
                    agent_version_id=agent_version_id,
                    unit_cost_usd=in_unit_cost,
                    metadata={
                        "category": "supervision",
                        "agent_slug": SUPERVISOR_SLUG,
                    },
                ),
            )
        if resp.output_tokens > 0:
            usage_meter.record(
                conn,
                UsageEvent(
                    tenant_id=tenant_id,
                    provider=resp.provider,
                    meter_kind="llm_output_tokens",
                    quantity=resp.output_tokens,
                    unit="token",
                    source_type="agent_run",
                    source_id=run_id,
                    agent_id=agent_id,
                    agent_version_id=agent_version_id,
                    unit_cost_usd=out_unit_cost,
                    metadata={
                        "category": "supervision",
                        "agent_slug": SUPERVISOR_SLUG,
                    },
                ),
            )

        with conn.cursor() as cur:
            cur.execute(
                """
                update agent_runs
                set model = %s,
                    input_tokens = input_tokens + %s,
                    output_tokens = output_tokens + %s,
                    cost_usd = cost_usd + %s,
                    langfuse_trace_id = coalesce(%s, langfuse_trace_id)
                where tenant_id = %s and id = %s
                """,
                (
                    resp.model,
                    resp.input_tokens,
                    resp.output_tokens,
                    resp.cost_usd,
                    resp.langfuse_trace_id,
                    tenant_id,
                    run_id,
                ),
            )

    with db.connect(tenant_id=tenant_id) as conn:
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

        agents_by_id, contexts_by_id, agents_by_slug, contexts_by_path = _load_supervisor_indexes(
            conn,
            tenant_id=tenant_id,
        )
        raised_flag_ids: list[str] = []
        for entry in raw_flags:
            if not isinstance(entry, dict):
                continue
            concern = str(entry.get("concern") or "").strip()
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

        summary_trimmed = summary[:2000]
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
                (nodelet_count, summary_trimmed, tenant_id, run_id),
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


def get_supervisor_status_summary(
    conn,
    *,
    auth: AuthContext,
) -> dict[str, Any] | None:
    from aiorg.nodes import (
        _iso,
        resolve_agent_display_status,
        resolve_node_permission,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id, a.slug, a.name, a.description, a.department, a.is_enabled,
                   av.handler_ref, av.config
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.slug = %s
            """,
            (auth.tenant_id, SUPERVISOR_SLUG),
        )
        agent = cur.fetchone()
    if not agent:
        return None

    agent_id = _as_uuid(agent["id"])
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, status, trigger_reason, input_tokens, output_tokens, cost_usd,
                   error_message, started_at, finished_at, created_at
            from agent_runs
            where tenant_id = %s and agent_id = %s
            order by created_at desc
            limit 10
            """,
            (auth.tenant_id, agent_id),
        )
        runs = cur.fetchall()
        cur.execute(
            """
            select
              count(*) filter (where not addressed) as open_count,
              count(*) filter (where addressed) as addressed_count
            from node_flags
            where tenant_id = %s
            """,
            (auth.tenant_id,),
        )
        flag_counts = cur.fetchone() or {}
        cur.execute(
            """
            select
              count(distinct source_id) filter (where source_type = 'agent_run') as run_count,
              coalesce(sum(quantity) filter (where meter_kind = 'llm_input_tokens'), 0) as input_tokens,
              coalesce(sum(quantity) filter (where meter_kind = 'llm_output_tokens'), 0) as output_tokens,
              coalesce(sum(cost_usd), 0) as total_cost_usd
            from usage_events
            where tenant_id = %s
              and (agent_id = %s or metadata->>'category' = 'supervision')
            """,
            (auth.tenant_id, agent_id),
        )
        usage_row = cur.fetchone() or {}

    input_tokens = int(usage_row.get("input_tokens") or 0)
    output_tokens = int(usage_row.get("output_tokens") or 0)
    total_cost = usage_row.get("total_cost_usd") or Decimal("0")
    if not isinstance(total_cost, Decimal):
        total_cost = Decimal(str(total_cost))

    latest_run: dict[str, Any] | None = None
    if runs:
        row = runs[0]
        cost = row.get("cost_usd") or Decimal("0")
        if not isinstance(cost, Decimal):
            cost = Decimal(str(cost))
        latest_run = {
            "id": str(row["id"]),
            "status": row["status"],
            "trigger_reason": row["trigger_reason"],
            "summary": row.get("error_message"),
            "input_tokens": int(row.get("input_tokens") or 0),
            "output_tokens": int(row.get("output_tokens") or 0),
            "cost_usd": f"{cost:.6f}",
            "started_at": _iso(row.get("started_at")),
            "finished_at": _iso(row.get("finished_at")),
            "created_at": _iso(row.get("created_at")),
        }

    config = agent.get("config") or {}
    status = resolve_agent_display_status(
        is_enabled=bool(agent["is_enabled"]),
        has_running_run=any(r["status"] == "running" for r in runs),
        latest_run_db_status=runs[0]["status"] if runs else None,
        canvas_status=config.get("canvas_status"),
    )

    description = agent.get("description") or (
        "Continuously monitors prompts, configurations, runs, calls, meetings, "
        "and CRM state across the organization"
    )

    return {
        "id": str(agent_id),
        "slug": SUPERVISOR_SLUG,
        "name": str(agent.get("name") or "Agent Supervisor"),
        "description": description,
        "department": agent["department"],
        "is_enabled": bool(agent["is_enabled"]),
        "status": status or "pending",
        "effective_permission": effective,
        "open_flag_count": int(flag_counts.get("open_count") or 0),
        "addressed_flag_count": int(flag_counts.get("addressed_count") or 0),
        "latest_run": latest_run,
        "usage": {
            "run_count": int(usage_row.get("run_count") or 0),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "total_cost_usd": f"{total_cost:.6f}",
        },
    }