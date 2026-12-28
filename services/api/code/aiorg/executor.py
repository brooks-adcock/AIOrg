"""LLM agent run executor: upstream read, invoke, downstream commit."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import psycopg

from aiorg import blobs, commit, crm, db, supervisor
from aiorg.llm import LlmProvider, LlmRequest, LlmResponse, _model_spec, get_llm_provider
from aiorg.metering import AllowanceExceededError, UsageEvent, usage_meter
from aiorg.uuid7 import uuid7

SPECIALIST_RUNNERS: dict[str, Callable[..., dict[str, Any]]] = {
    supervisor.SUPERVISOR_HANDLER_REF: supervisor.execute_supervisor_run,
}


def record_run_llm_usage(
    conn,
    *,
    tenant_id: UUID,
    run_id: UUID,
    agent_id: UUID,
    agent_version_id: UUID,
    resp: LlmResponse,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Record LLM token usage in usage_events and accumulate totals on agent_runs."""
    spec = _model_spec(resp.model)
    in_unit_cost = Decimal(str(spec.input_cost_per_million)) / Decimal("1000000")
    out_unit_cost = Decimal(str(spec.output_cost_per_million)) / Decimal("1000000")
    event_meta = dict(metadata or {})
    event_meta.setdefault("model", resp.model)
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
                metadata=event_meta,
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
                metadata=event_meta,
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


def record_compute_usage(
    conn,
    *,
    tenant_id: UUID,
    source_id: UUID | None,
    duration_seconds: float,
    memory_gb: Decimal = Decimal("1.0"),
    agent_id: UUID | None = None,
    agent_version_id: UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> UUID:
    gb_seconds = max(
        Decimal("0.01"),
        (Decimal(str(max(duration_seconds, 0.0))) * memory_gb).quantize(Decimal("0.001")),
    )
    return usage_meter.record(
        conn,
        UsageEvent(
            tenant_id=tenant_id,
            provider="aws",
            meter_kind="lambda_gb_seconds",
            meter_key="aws:lambda_gb_seconds",
            quantity=gb_seconds,
            unit="gb_second",
            source_type="compute",
            source_id=source_id,
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            metadata=dict(metadata or {}),
        ),
    )


def _finalize_run_supervision(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    health_status: str | None = None,
    error_message: str | None = None,
    blocked_ids: list[UUID] | None = None,
) -> None:
    if health_status is not None:
        supervisor.record_run_health_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            status=health_status,
            error_message=error_message,
        )
    for blocked_id in blocked_ids or ():
        supervisor.record_run_health_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=blocked_id,
            status="blocked_upstream",
        )
    supervisor.enqueue_supervisor_if_wave_settled(
        conn,
        tenant_id=tenant_id,
        finished_agent_id=agent_id,
    )

log = logging.getLogger("aiorg.executor")

MAX_USER_CHARS = 60_000
MAX_RUN_ATTEMPTS = 3

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "change_summary": {"type": "string"},
        "outputs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "target_path": {"type": "string"},
                    "mode": {"type": "string"},
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "properties": {"type": "object"},
                    "markdown": {"type": "string"},
                },
                "required": ["markdown"],
                "additionalProperties": True,
            },
        },
    },
    "required": ["change_summary", "outputs"],
    "additionalProperties": False,
}

EXECUTION_HARNESS = """You are the AIOrg Platform Execution Harness.

Return exactly one raw JSON object. Do not wrap it in markdown code fences or add commentary.

Required JSON shape:
{
  "change_summary": "<concise summary of what you changed>",
  "outputs": [
    {
      "target_path": "<path of an allowed output target>",
      "mode": "document|append|upsert",
      "key": "<slug for collection items when applicable>",
      "title": "<human title for collection items when applicable>",
      "properties": { },
      "markdown": "<markdown body>"
    }
  ]
}

Rules:
- Only write to output targets listed in the user message. Match target_path exactly when specified.
- For a single document target you may omit target_path.
- Never output to guidance contexts.
- document targets: put structured fields in properties when useful; markdown is the document body.
- append_only collections: mode must be append; provide key or title; each output creates a new child item.
- keyed collections: mode upsert; key or title becomes the stable item slug under the collection path.
- CRM account collection (schema specialist.crm_account): operational properties only —
  relationship_status, health_score, next_step, summary (plus narrative in markdown).
  When updating an existing account, set key or title to the existing account name so operational
  fields update cleanly. Do not invent or mutate Salesforce-locked commercial fields
  (name, domain, lifecycle_stage, owner, arr_cents, renewal_date) on existing synced accounts.
- CRM opportunity collection (schema specialist.crm_opportunity): operational properties —
  qualification_framework, qualification_summary, next_step, blockers (plus narrative in markdown).
  When updating an existing opportunity, set key or title to the existing opportunity name.
  Do not mutate commercial fields on Salesforce-locked opportunities.
"""


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "item"


def _as_uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _strip_json_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```\s*$", "", stripped)
    return stripped.strip()


def _extract_stop_reason(resp: LlmResponse | None) -> str | None:
    if resp is None or not isinstance(resp.raw, dict):
        return None
    raw = resp.raw
    if raw.get("stop_reason"):
        return str(raw["stop_reason"])
    if raw.get("stopReason"):
        return str(raw["stopReason"])
    candidates = raw.get("candidates")
    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
        finish_reason = candidates[0].get("finishReason")
        if finish_reason:
            return str(finish_reason)
    return None


def _parse_llm_payload(
    resp: LlmResponse,
    document_targets: list[dict[str, Any]],
) -> dict[str, Any]:
    stop_reason = (_extract_stop_reason(resp) or "").lower()
    if stop_reason == "max_tokens":
        raise ValueError("LLM call failure (token limit exceeded)")
    if stop_reason in ("refusal", "safety", "content_filtered", "recitation"):
        raise ValueError("LLM call failure (blocked by model safety filter)")
    if isinstance(resp.structured_output, dict):
        return resp.structured_output
    text = _strip_json_fences(resp.text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    if len(document_targets) == 1 and resp.text.strip():
        return {
            "change_summary": "Updated document",
            "outputs": [
                {
                    "target_path": document_targets[0]["path"],
                    "markdown": resp.text,
                    "properties": {},
                }
            ],
        }
    raise ValueError("LLM call failure (invalid structured output)")


def _format_running_status(
    source_titles: list[str],
    child_titles: list[str],
) -> str:
    clean_children = [t.strip() for t in child_titles if t and t.strip()]
    if clean_children:
        first = clean_children[0]
        extra = len(clean_children) - 1
        return f'Scanning "{first}" (+{extra} more)' if extra > 0 else f'Scanning "{first}"'
    clean_sources = [t.strip() for t in source_titles if t and t.strip()]
    if clean_sources:
        shown = ", ".join(clean_sources[:2])
        extra = len(clean_sources) - 2
        return f"Reading {shown} (+{extra} more)" if extra > 0 else f"Reading {shown}"
    return "Running agent"


def _classify_run_failure(
    exc: Exception,
    resp: LlmResponse | None,
) -> tuple[str, bool]:
    if isinstance(exc, AllowanceExceededError):
        return ("Usage allowance exceeded (insufficient AIOrg Token balance)", False)

    stop_reason = (_extract_stop_reason(resp) or "").lower()
    if stop_reason == "max_tokens":
        return ("LLM call failure (token limit exceeded)", True)
    if stop_reason in ("refusal", "safety", "content_filtered", "recitation"):
        return ("LLM call failure (blocked by model safety filter)", False)

    msg = str(exc)
    if msg.startswith("LLM call failure ("):
        return (msg, "safety filter" not in msg)

    if isinstance(exc, httpx.TimeoutException):
        return ("LLM call failure (provider request timed out)", True)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return ("LLM provider error (rate limit exceeded, HTTP 429)", True)
        if code in (401, 403):
            return (f"LLM provider error (authentication failed, HTTP {code})", False)
        if code == 400:
            return ("LLM provider error (invalid request, HTTP 400)", False)
        if code == 529:
            return ("LLM provider error (provider overloaded, HTTP 529)", True)
        if code >= 500:
            return (f"LLM provider error (service unavailable, HTTP {code})", True)
        return (f"LLM provider error (HTTP {code})", False)
    if isinstance(exc, httpx.RequestError):
        return ("LLM call failure (network connection error)", True)
    if isinstance(exc, psycopg.errors.ForeignKeyViolation):
        return ("Output save failure (upstream source changed during run)", True)
    if isinstance(exc, psycopg.errors.UniqueViolation):
        return ("Output save failure (conflicting version write)", True)
    if isinstance(exc, psycopg.Error):
        return ("Output save failure (database error)", False)
    if isinstance(exc, RuntimeError) and (
        "API_KEY" in msg or "not configured" in msg or "provider" in msg.lower()
    ):
        return ("Configuration error (missing LLM provider credentials)", False)
    if isinstance(exc, ValueError) and "not found" in msg:
        return (f"Configuration error ({msg})", False)
    return (f"Agent execution failed ({type(exc).__name__})", True)


def _truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 64] + "\n\n[... truncated for prompt size ...]"


def _mark_skipped_noop(conn, run_id: UUID, reason: str | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            update agent_runs
            set status = 'skipped_noop', finished_at = now(), error_message = %s
            where id = %s
            """,
            (reason, run_id),
        )


def _check_run_still_active(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    run_id: UUID,
) -> tuple[bool, str | None]:
    """Verify the agent is still enabled and the run has not been stopped."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select is_enabled
            from agents
            where tenant_id = %s and id = %s
            """,
            (tenant_id, agent_id),
        )
        agent_row = cur.fetchone()
        if not agent_row or not bool(agent_row.get("is_enabled")):
            reason = "Stopped (node disabled)"
            cur.execute(
                """
                update agent_runs
                set status = 'skipped_noop',
                    error_message = %s,
                    finished_at = coalesce(finished_at, now())
                where tenant_id = %s
                  and id = %s
                  and status in ('pending', 'running')
                """,
                (reason, tenant_id, run_id),
            )
            return (False, reason)

        cur.execute(
            """
            select status, error_message
            from agent_runs
            where tenant_id = %s and id = %s
            """,
            (tenant_id, run_id),
        )
        run_row = cur.fetchone()
        if not run_row or run_row.get("status") != "running":
            err = run_row.get("error_message") if run_row else None
            reason = (
                str(err)
                if err and str(err).startswith("Stopped")
                else "Stopped by user"
            )
            return (False, reason)

    return (True, None)


def _block_downstream_pending(
    conn, *, tenant_id: UUID, agent_id: UUID, run_id: UUID
) -> list[UUID]:
    with conn.cursor() as cur:
        cur.execute(
            """
            with recursive descendants as (
              select downstream_agent_id as agent_id
              from agent_dependencies
              where tenant_id = %s and upstream_agent_id = %s
              union
              select d.downstream_agent_id
              from descendants ds
              join agent_dependencies d
                on d.tenant_id = %s and d.upstream_agent_id = ds.agent_id
            )
            update agent_runs r
            set status = 'blocked_upstream',
                blocked_by_run_id = %s,
                finished_at = now()
            where r.tenant_id = %s
              and r.status = 'pending'
              and r.agent_id in (select agent_id from descendants)
            returning r.agent_id
            """,
            (tenant_id, agent_id, tenant_id, run_id, tenant_id),
        )
        return [row["agent_id"] for row in cur.fetchall()]


def _load_version_blob(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    current_version_id: UUID,
    blob_sha256: str | None,
    fallback_metadata: dict[str, Any] | None,
) -> tuple[dict[str, Any], str, UUID]:
    sha = blob_sha256
    if not sha:
        with conn.cursor() as cur:
            cur.execute(
                "select blob_sha256 from context_versions where tenant_id = %s and id = %s",
                (tenant_id, current_version_id),
            )
            row = cur.fetchone()
            if not row:
                return (dict(fallback_metadata or {}), "", current_version_id)
            sha = row["blob_sha256"]
    raw = blobs.get_blob_bytes(tenant_id=tenant_id, sha256=sha).decode("utf-8")
    props, body = commit.parse_properties_markdown(raw, fallback_metadata=fallback_metadata)
    return props, body, current_version_id


def _find_crm_account_context(
    conn,
    *,
    tenant_id: UUID,
    name_hint: str | None,
    slug_hint: str | None,
) -> UUID | None:
    with conn.cursor() as cur:
        if name_hint:
            cur.execute(
                """
                select context_id from crm_accounts
                where tenant_id = %s and lower(name) = lower(%s)
                """,
                (tenant_id, name_hint),
            )
            row = cur.fetchone()
            if row:
                return row["context_id"]
        if slug_hint:
            cur.execute(
                """
                select ca.context_id
                from crm_accounts ca
                join contexts c on c.id = ca.context_id and c.tenant_id = ca.tenant_id
                where ca.tenant_id = %s
                  and (c.path like %s or lower(c.path) like %s)
                limit 1
                """,
                (tenant_id, f"%/{slug_hint}", f"%/{slug_hint.lower()}"),
            )
            row = cur.fetchone()
            if row:
                return row["context_id"]
    return None


def _find_crm_opportunity_context(
    conn,
    *,
    tenant_id: UUID,
    name_hint: str | None,
    slug_hint: str | None,
) -> UUID | None:
    with conn.cursor() as cur:
        if name_hint:
            cur.execute(
                """
                select context_id from crm_opportunities
                where tenant_id = %s and lower(name) = lower(%s)
                """,
                (tenant_id, name_hint),
            )
            row = cur.fetchone()
            if row:
                return row["context_id"]
        if slug_hint:
            cur.execute(
                """
                select co.context_id
                from crm_opportunities co
                join contexts c on c.id = co.context_id and c.tenant_id = co.tenant_id
                where co.tenant_id = %s
                  and (c.path like %s or lower(c.path) like %s)
                limit 1
                """,
                (tenant_id, f"%/{slug_hint}", f"%/{slug_hint.lower()}"),
            )
            row = cur.fetchone()
            if row:
                return row["context_id"]
    return None


def _resolve_target(
    out: dict[str, Any],
    targets_by_path: dict[str, dict[str, Any]],
    writable_targets: list[dict[str, Any]],
) -> dict[str, Any] | None:
    path = out.get("target_path")
    if path:
        return targets_by_path.get(path)
    if len(writable_targets) == 1:
        return writable_targets[0]
    return None


def _name_hints(out: dict[str, Any]) -> tuple[str | None, str | None]:
    props = out.get("properties") or {}
    title = out.get("title") or props.get("name") or props.get("title")
    key = out.get("key")
    name = props.get("name") or title or key
    slug = _slugify(str(key or title or name or "")) if (key or title or name) else None
    return (str(name) if name else None, slug)


def execute_agent_run(
    run: dict[str, Any],
    *,
    provider: LlmProvider | None = None,
) -> dict[str, Any]:
    tenant_id = _as_uuid(run["tenant_id"])
    run_id = _as_uuid(run["id"])
    agent_id = _as_uuid(run["agent_id"])
    agent_version_id = _as_uuid(run["agent_version_id"])
    nodelet_count = int(run.get("nodelet_count") or 1)

    if not run.get("has_direct_change"):
        with db.connect(tenant_id=tenant_id) as conn:
            _mark_skipped_noop(conn, run_id)
            _finalize_run_supervision(conn, tenant_id=tenant_id, agent_id=agent_id)
        return {
            "status": "skipped_noop",
            "run_id": str(run_id),
            "committed_version_ids": [],
        }

    resp: LlmResponse | None = None
    run_started = time.monotonic()
    try:
        source_version_ids: list[UUID] = []
        upstream_blocks: list[str] = []
        source_titles: list[str] = []
        child_titles: list[str] = []
        targets: list[dict[str, Any]] = []
        target_specs_for_metadata: list[dict[str, Any]] = []
        agent: dict[str, Any] = {}
        agent_version: dict[str, Any] = {}
        existing_children_by_parent: dict[str, list[dict[str, Any]]] = {}

        specialist_runner: Callable[..., dict[str, Any]] | None = None
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, slug, name, description, department, is_enabled
                    from agents
                    where tenant_id = %s and id = %s
                    """,
                    (tenant_id, agent_id),
                )
                agent = cur.fetchone() or {}
                if not agent:
                    raise ValueError(f"agent not found: {agent_id}")

                cur.execute(
                    """
                    select id, executor_kind, prompt, model, allow_internet_access,
                           handler_ref, config
                    from agent_versions
                    where tenant_id = %s and id = %s
                    """,
                    (tenant_id, agent_version_id),
                )
                agent_version = cur.fetchone() or {}
                if not agent_version:
                    raise ValueError(f"agent_version not found: {agent_version_id}")

            if agent_version.get("executor_kind") != "llm":
                handler_ref = str(agent_version.get("handler_ref") or "")
                specialist_runner = SPECIALIST_RUNNERS.get(handler_ref)
                if specialist_runner is None and supervisor.is_supervisor_agent(agent):
                    specialist_runner = supervisor.execute_supervisor_run
                if specialist_runner is None:
                    _mark_skipped_noop(conn, run_id)
                    _finalize_run_supervision(
                        conn, tenant_id=tenant_id, agent_id=agent_id
                    )
                    return {
                        "status": "skipped_noop",
                        "run_id": str(run_id),
                        "committed_version_ids": [],
                    }

        if specialist_runner is not None:
            with db.connect(tenant_id=tenant_id) as conn:
                usage_meter.require_allowance(
                    conn, tenant_id=tenant_id, agent_id=agent_id
                )
            return specialist_runner(run, provider=provider)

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
                    "committed_version_ids": [],
                    "reason": stop_reason,
                }

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select avs.source_context_id, avs.slot_name,
                           c.node_kind, c.path, c.title, c.current_version_id,
                           c.metadata, cv.blob_sha256
                    from agent_version_sources avs
                    join contexts c
                      on c.tenant_id = avs.tenant_id and c.id = avs.source_context_id
                    left join context_versions cv
                      on cv.id = c.current_version_id and cv.tenant_id = c.tenant_id
                    where avs.tenant_id = %s
                      and avs.agent_version_id = %s
                      and not c.is_archived
                    order by c.path
                    """,
                    (tenant_id, agent_version_id),
                )
                sources = cur.fetchall()

            seen_versions: set[UUID] = set()
            for src in sources:
                node_kind = src["node_kind"]
                slot = src.get("slot_name") or node_kind
                if node_kind in ("document", "guidance"):
                    if not src.get("current_version_id"):
                        continue
                    source_titles.append(str(src.get("title") or src["path"]))
                    props, body, vid = _load_version_blob(
                        conn,
                        tenant_id=tenant_id,
                        context_id=src["source_context_id"],
                        current_version_id=src["current_version_id"],
                        blob_sha256=src.get("blob_sha256"),
                        fallback_metadata=dict(src.get("metadata") or {}),
                    )
                    upstream_blocks.append(
                        f"### Source [{slot}] {src['path']} ({node_kind})\n"
                        f"Properties: {json.dumps(props, default=str)}\n\n{body}"
                    )
                    if vid not in seen_versions:
                        seen_versions.add(vid)
                        source_version_ids.append(vid)
                elif node_kind == "collection":
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            select c.id, c.path, c.title, c.current_version_id,
                                   c.metadata, cv.blob_sha256
                            from contexts c
                            left join context_versions cv
                              on cv.id = c.current_version_id and cv.tenant_id = c.tenant_id
                            where c.tenant_id = %s
                              and c.parent_context_id = %s
                              and not c.is_archived
                              and c.current_version_id is not null
                            order by c.updated_at desc
                            limit 25
                            """,
                            (tenant_id, src["source_context_id"]),
                        )
                        children = cur.fetchall()
                    if not children:
                        upstream_blocks.append(
                            f"### Source collection [{slot}] {src['path']} (empty)\n"
                        )
                        continue
                    source_titles.append(str(src.get("title") or src["path"]))
                    upstream_blocks.append(
                        f"### Source collection [{slot}] {src['path']}\n"
                    )
                    for child in children:
                        child_titles.append(str(child.get("title") or child["path"]))
                        props, body, vid = _load_version_blob(
                            conn,
                            tenant_id=tenant_id,
                            context_id=child["id"],
                            current_version_id=child["current_version_id"],
                            blob_sha256=child.get("blob_sha256"),
                            fallback_metadata=dict(child.get("metadata") or {}),
                        )
                        upstream_blocks.append(
                            f"#### Item {child['path']} — {child.get('title') or ''}\n"
                            f"Properties: {json.dumps(props, default=str)}\n\n{body}\n"
                        )
                        if vid not in seen_versions:
                            seen_versions.add(vid)
                            source_version_ids.append(vid)

            running_status = _format_running_status(source_titles, child_titles)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update agent_runs
                    set error_message = %s
                    where id = %s and status = 'running'
                    """,
                    (running_status, run_id),
                )

            with conn.cursor() as cur:
                cur.execute(
                    """
                    select avo.target_context_id, avo.target_agent_id, avo.slot_name,
                           c.id, c.path, c.title, c.node_kind, c.collection_mode,
                           c.schema_ref, c.metadata
                    from agent_version_outputs avo
                    left join contexts c
                      on c.tenant_id = avo.tenant_id and c.id = avo.target_context_id
                    where avo.tenant_id = %s
                      and avo.agent_version_id = %s
                      and (avo.target_context_id is null or not c.is_archived)
                    order by coalesce(c.path, '')
                    """,
                    (tenant_id, agent_version_id),
                )
                output_rows = cur.fetchall()

            for row in output_rows:
                if row.get("target_context_id"):
                    ctx = {
                        "id": row["id"],
                        "path": row["path"],
                        "title": row["title"],
                        "node_kind": row["node_kind"],
                        "collection_mode": row.get("collection_mode"),
                        "schema_ref": row.get("schema_ref"),
                        "metadata": dict(row.get("metadata") or {}),
                        "slot_name": row.get("slot_name"),
                    }
                    targets.append(ctx)
                    target_specs_for_metadata.append(
                        {
                            "context_id": str(ctx["id"]),
                            "path": ctx["path"],
                            "title": ctx["title"],
                            "node_kind": ctx["node_kind"],
                            "collection_mode": ctx.get("collection_mode"),
                            "schema_ref": ctx.get("schema_ref"),
                        }
                    )
                    if ctx["node_kind"] == "collection" and (
                        ctx.get("collection_mode") in ("keyed", None)
                        or ctx.get("schema_ref")
                        in (crm.ACCOUNT_SCHEMA_REF, crm.OPPORTUNITY_SCHEMA_REF)
                    ):
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                select id, path, title, metadata
                                from contexts
                                where tenant_id = %s
                                  and parent_context_id = %s
                                  and not is_archived
                                order by updated_at desc
                                limit 50
                                """,
                                (tenant_id, ctx["id"]),
                            )
                            existing_children_by_parent[str(ctx["id"])] = cur.fetchall()

        writable_targets = [t for t in targets if t.get("node_kind") != "guidance"]
        targets_by_path = {t["path"]: t for t in writable_targets}
        document_targets = [
            t for t in writable_targets if t.get("node_kind") == "document"
        ]

        target_lines = []
        for t in writable_targets:
            line = (
                f"- path={t['path']} kind={t['node_kind']} "
                f"collection_mode={t.get('collection_mode')} schema_ref={t.get('schema_ref')}"
            )
            children = existing_children_by_parent.get(str(t["id"]), [])
            if children:
                summaries = [
                    {
                        "path": c["path"],
                        "title": c.get("title"),
                        "metadata": c.get("metadata"),
                    }
                    for c in children[:25]
                ]
                line += f" existing_items={json.dumps(summaries, default=str)}"
            target_lines.append(line)

        user_parts = [
            "## Tenant agent prompt\n",
            agent_version.get("prompt") or "",
            "\n\n## Upstream context\n",
        ]
        upstream_text = "\n".join(upstream_blocks)
        user_parts.append(_truncate_text(upstream_text, MAX_USER_CHARS - 4000))
        user_parts.append("\n\n## Allowed output targets\n")
        user_parts.append("\n".join(target_lines) if target_lines else "(none — sink-only run)")
        user_message = _truncate_text("".join(user_parts), MAX_USER_CHARS)

        with db.connect(tenant_id=tenant_id) as conn:
            usage_meter.require_allowance(
                conn, tenant_id=tenant_id, agent_id=agent_id
            )

        llm = provider or get_llm_provider()
        resp = llm.invoke(
            LlmRequest(
                model=agent_version.get("model") or "claude-sonnet-4-6",
                system=EXECUTION_HARNESS,
                messages=[{"role": "user", "content": user_message}],
                allow_internet_access=bool(agent_version.get("allow_internet_access")),
                output_schema=OUTPUT_SCHEMA,
                metadata={
                    "agent_slug": agent.get("slug"),
                    "agent_name": agent.get("name"),
                    "run_id": str(run_id),
                    "targets": target_specs_for_metadata,
                },
            )
        )

        with db.connect(tenant_id=tenant_id) as conn:
            record_run_llm_usage(
                conn,
                tenant_id=tenant_id,
                run_id=run_id,
                agent_id=agent_id,
                agent_version_id=agent_version_id,
                resp=resp,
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
                    "committed_version_ids": [],
                    "reason": stop_reason,
                }

        parsed = _parse_llm_payload(resp, document_targets)
        change_summary = str(parsed.get("change_summary") or "Agent run output")
        raw_outputs = parsed.get("outputs") or []
        if not isinstance(raw_outputs, list):
            raw_outputs = []

        committed_version_ids: list[UUID] = []

        with db.connect(tenant_id=tenant_id) as conn:
            for out in raw_outputs:
                if not isinstance(out, dict):
                    continue
                target = _resolve_target(out, targets_by_path, writable_targets)
                if not target:
                    continue
                if target.get("node_kind") == "guidance":
                    continue

                markdown = str(out.get("markdown") or "")
                properties = dict(out.get("properties") or {})
                node_kind = target["node_kind"]
                schema_ref = target.get("schema_ref")

                if node_kind == "document":
                    vid = commit.commit_document(
                        conn,
                        tenant_id=tenant_id,
                        context_id=target["id"],
                        markdown=markdown,
                        properties=properties or None,
                        actor_type="agent",
                        actor_id=str(agent["id"]),
                        agent_version_id=agent_version_id,
                        run_id=run_id,
                        source_version_ids=source_version_ids,
                        change_summary=change_summary,
                    )
                    committed_version_ids.append(vid)
                    continue

                if node_kind != "collection":
                    continue

                if schema_ref == crm.ACCOUNT_SCHEMA_REF:
                    name_hint, slug_hint = _name_hints(out)
                    account_ctx = _find_crm_account_context(
                        conn,
                        tenant_id=tenant_id,
                        name_hint=name_hint,
                        slug_hint=slug_hint,
                    )
                    operational = {
                        k: v
                        for k, v in properties.items()
                        if k in crm.ACCOUNT_OPERATIONAL_FIELDS
                    }
                    if account_ctx:
                        vid = crm.patch_account(
                            conn,
                            tenant_id=tenant_id,
                            context_id=account_ctx,
                            operational=operational or None,
                            narrative=markdown,
                            actor_type="agent",
                            actor_id=str(agent["id"]),
                            change_summary=change_summary,
                            source_version_ids=source_version_ids,
                        )
                        committed_version_ids.append(vid)
                    else:
                        data = dict(properties)
                        data.setdefault("name", name_hint or slug_hint or "New account")
                        data.setdefault("narrative", markdown)
                        data.update(operational)
                        created_ctx = crm.create_account(
                            conn,
                            tenant_id=tenant_id,
                            data=data,
                            actor_type="agent",
                            actor_id=str(agent["id"]),
                            commercial_source="aiorg",
                            change_summary=change_summary,
                            source_version_ids=source_version_ids,
                        )
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                select current_version_id from contexts
                                where tenant_id = %s and id = %s
                                """,
                                (tenant_id, created_ctx),
                            )
                            head = cur.fetchone()
                            if head and head.get("current_version_id"):
                                committed_version_ids.append(head["current_version_id"])
                    continue

                if schema_ref == crm.OPPORTUNITY_SCHEMA_REF:
                    name_hint, slug_hint = _name_hints(out)
                    opp_ctx = _find_crm_opportunity_context(
                        conn,
                        tenant_id=tenant_id,
                        name_hint=name_hint,
                        slug_hint=slug_hint,
                    )
                    operational = {
                        k: v
                        for k, v in properties.items()
                        if k in crm.OPPORTUNITY_OPERATIONAL_FIELDS
                    }
                    if opp_ctx:
                        vid = crm.patch_opportunity(
                            conn,
                            tenant_id=tenant_id,
                            context_id=opp_ctx,
                            operational=operational or None,
                            narrative=markdown,
                            actor_type="agent",
                            actor_id=str(agent["id"]),
                            change_summary=change_summary,
                            source_version_ids=source_version_ids,
                        )
                        committed_version_ids.append(vid)
                    else:
                        account_name = (
                            properties.get("account_name")
                            or properties.get("account")
                            or out.get("account_name")
                        )
                        account_ctx = None
                        if account_name:
                            account_ctx = _find_crm_account_context(
                                conn,
                                tenant_id=tenant_id,
                                name_hint=str(account_name),
                                slug_hint=_slugify(str(account_name)),
                            )
                        if not account_ctx:
                            log.warning(
                                "skip opportunity create for run %s: no matching account",
                                run_id,
                            )
                            continue
                        data = dict(properties)
                        data.setdefault("name", name_hint or slug_hint or "New opportunity")
                        data["account_context_id"] = str(account_ctx)
                        data.setdefault("narrative", markdown)
                        data.update(operational)
                        created_ctx = crm.create_opportunity(
                            conn,
                            tenant_id=tenant_id,
                            data=data,
                            actor_type="agent",
                            actor_id=str(agent["id"]),
                            commercial_source="aiorg",
                            change_summary=change_summary,
                            source_version_ids=source_version_ids,
                        )
                        with conn.cursor() as cur:
                            cur.execute(
                                """
                                select current_version_id from contexts
                                where tenant_id = %s and id = %s
                                """,
                                (tenant_id, created_ctx),
                            )
                            head = cur.fetchone()
                            if head and head.get("current_version_id"):
                                committed_version_ids.append(head["current_version_id"])
                    continue

                collection_mode = target.get("collection_mode")
                title = str(out.get("title") or properties.get("title") or out.get("key") or "Item")
                slug_base = _slugify(str(out.get("key") or out.get("title") or title))

                if collection_mode == "append_only":
                    suffix = str(uuid7()).replace("-", "")[:8]
                    child_path = f"{target['path'].rstrip('/')}/{slug_base}-{suffix}"
                    _, vid = commit.create_collection_child_document(
                        conn,
                        tenant_id=tenant_id,
                        parent_collection_id=target["id"],
                        path=child_path,
                        title=title,
                        markdown=markdown,
                        properties=properties or None,
                        actor_type="agent",
                        actor_id=str(agent["id"]),
                        agent_version_id=agent_version_id,
                        source_version_ids=source_version_ids,
                        change_summary=change_summary,
                    )
                    committed_version_ids.append(vid)
                    continue

                if collection_mode == "keyed":
                    child_path = f"{target['path'].rstrip('/')}/{slug_base}"
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            select id from contexts
                            where tenant_id = %s and parent_context_id = %s
                              and path = %s and not is_archived
                            """,
                            (tenant_id, target["id"], child_path),
                        )
                        existing = cur.fetchone()
                    if existing:
                        vid = commit.commit_document(
                            conn,
                            tenant_id=tenant_id,
                            context_id=existing["id"],
                            markdown=markdown,
                            properties=properties or None,
                            actor_type="agent",
                            actor_id=str(agent["id"]),
                            agent_version_id=agent_version_id,
                            run_id=run_id,
                            source_version_ids=source_version_ids,
                            change_summary=change_summary,
                            replace_metadata=False,
                        )
                        committed_version_ids.append(vid)
                    else:
                        _, vid = commit.create_collection_child_document(
                            conn,
                            tenant_id=tenant_id,
                            parent_collection_id=target["id"],
                            path=child_path,
                            title=title,
                            markdown=markdown,
                            properties=properties or None,
                            actor_type="agent",
                            actor_id=str(agent["id"]),
                            agent_version_id=agent_version_id,
                            source_version_ids=source_version_ids,
                            change_summary=change_summary,
                        )
                        committed_version_ids.append(vid)

            with conn.cursor() as cur:
                if committed_version_ids:
                    cur.execute(
                        """
                        update context_versions
                        set run_id = %s
                        where tenant_id = %s and id = any(%s) and run_id is null
                        """,
                        (run_id, tenant_id, committed_version_ids),
                    )
                record_compute_usage(
                    conn,
                    tenant_id=tenant_id,
                    source_id=run_id,
                    duration_seconds=time.monotonic() - run_started,
                    agent_id=agent_id,
                    agent_version_id=agent_version_id,
                    metadata={
                        "executor_kind": str(agent_version.get("executor_kind") or "llm"),
                        "agent_slug": str(agent.get("slug") or ""),
                    },
                )
                cur.execute(
                    """
                    update agent_runs
                    set status = 'succeeded',
                        completed_nodelet_count = %s,
                        finished_at = now(),
                        error_message = null
                    where id = %s
                    """,
                    (
                        nodelet_count,
                        run_id,
                    ),
                )
            _finalize_run_supervision(
                conn,
                tenant_id=tenant_id,
                agent_id=agent_id,
                health_status="succeeded",
            )

        return {
            "status": "succeeded",
            "run_id": str(run_id),
            "committed_version_ids": [str(v) for v in committed_version_ids],
            "model": resp.model,
            "provider": resp.provider,
        }

    except Exception as exc:
        log.exception("agent run %s failed", run_id)
        human_error, is_retryable = _classify_run_failure(exc, resp)
        attempt_count = max(int(run.get("attempt_count") or 1), 1)
        retrying = False
        try:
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
                        "committed_version_ids": [],
                        "reason": stop_reason,
                    }
                with conn.cursor() as cur:
                    cur.execute(
                        "select attempt_count from agent_runs where tenant_id = %s and id = %s",
                        (tenant_id, run_id),
                    )
                    row = cur.fetchone()
                    if row and row.get("attempt_count"):
                        attempt_count = max(int(row["attempt_count"]), attempt_count)

                    has_other_pending = False
                    if is_retryable and attempt_count < MAX_RUN_ATTEMPTS:
                        cur.execute(
                            """
                            select 1 from agent_runs
                            where tenant_id = %s
                              and agent_id = %s
                              and status = 'pending'
                              and id <> %s
                            limit 1
                            """,
                            (tenant_id, agent_id, run_id),
                        )
                        has_other_pending = cur.fetchone() is not None

                    if is_retryable and attempt_count < MAX_RUN_ATTEMPTS and not has_other_pending:
                        retrying = True
                        backoff_secs = 0 if provider is not None else 5 * attempt_count
                        retry_note = (
                            f"Retrying (attempt {attempt_count}/{MAX_RUN_ATTEMPTS}): {human_error}"
                        )
                        cur.execute(
                            """
                            update agent_runs
                            set status = 'pending',
                                run_after = now() + make_interval(secs => %s),
                                error_message = %s,
                                finished_at = null
                            where id = %s
                            """,
                            (backoff_secs, retry_note[:2000], run_id),
                        )
                    else:
                        cur.execute(
                            """
                            update agent_runs
                            set status = 'failed',
                                error_message = %s,
                                finished_at = now()
                            where id = %s
                            """,
                            (human_error[:2000], run_id),
                        )
                        blocked_ids: list[UUID] = []
                        if not has_other_pending:
                            blocked_ids = _block_downstream_pending(
                                conn,
                                tenant_id=tenant_id,
                                agent_id=agent_id,
                                run_id=run_id,
                            )
                        _finalize_run_supervision(
                            conn,
                            tenant_id=tenant_id,
                            agent_id=agent_id,
                            health_status="failed",
                            error_message=human_error,
                            blocked_ids=blocked_ids,
                        )
        except Exception:
            log.exception("failed to mark run %s failure state", run_id)
        if retrying:
            return {
                "status": "retrying",
                "run_id": str(run_id),
                "attempt_count": attempt_count,
                "error": human_error,
            }
        return {
            "status": "failed",
            "run_id": str(run_id),
            "attempt_count": attempt_count,
            "error": human_error,
        }