"""Wave-settled reactive scheduling for Agent Supervisor."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from aiorg.supervisor.policy import SUPERVISOR_SLUG, is_supervisor_agent
from aiorg.uuid7 import uuid7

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


def context_is_watched(*, path: str | None, node_kind: str | None) -> bool:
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
    ids = [context_id] + ([parent_context_id] if parent_context_id else [])
    cur.execute(
        """
        select path, node_kind
        from contexts
        where tenant_id = %s and id = any(%s)
        """,
        (tenant_id, ids),
    )
    return any(
        context_is_watched(path=row.get("path"), node_kind=row.get("node_kind"))
        for row in cur.fetchall()
    )


def tenant_has_active_non_supervisor_runs(cur, *, tenant_id: UUID) -> bool:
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
    supervisor_row: dict[str, Any],
) -> None:
    cur.execute(
        """
        insert into agent_runs (
          id, tenant_id, agent_id, agent_version_id, status, trigger_reason,
          has_direct_change, run_after, first_marked_at
        ) values (
          %s, %s, %s, %s, 'pending', 'commit', true,
          now() + make_interval(secs => %s::double precision),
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
            agent_runs.first_marked_at + make_interval(secs => %s::double precision)
          )
        """,
        (
            uuid7(),
            tenant_id,
            supervisor_row["agent_id"],
            supervisor_row["active_version_id"],
            int(supervisor_row["debounce_seconds"]),
            int(supervisor_row["max_wait_seconds"]),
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
    if has_downstream_wave:
        return
    if not _fetch_context_watch_info(
        cur,
        tenant_id=tenant_id,
        context_id=context_id,
        parent_context_id=parent_context_id,
    ):
        return
    if tenant_has_active_non_supervisor_runs(cur, tenant_id=tenant_id):
        return

    supervisor_row = _fetch_reactive_supervisor(cur, tenant_id=tenant_id)
    if supervisor_row:
        _enqueue_supervisor_pending(cur, tenant_id=tenant_id, supervisor_row=supervisor_row)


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

        # Exclude agent-supervisor so a wave settling while an earlier supervisor run
        # is still executing still queues a follow-up pending audit for the new commits.
        if tenant_has_active_non_supervisor_runs(cur, tenant_id=tenant_id):
            return

        supervisor_row = _fetch_reactive_supervisor(cur, tenant_id=tenant_id)
        if not supervisor_row:
            return

        # Only succeeded runs advance the audit watermark; failed runs must not hide commits.
        cur.execute(
            """
            select max(r.started_at) as watermark
            from agent_runs r
            join agents a on a.tenant_id = r.tenant_id and a.id = r.agent_id
            where r.tenant_id = %s
              and a.slug = %s
              and r.status = 'succeeded'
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

        _enqueue_supervisor_pending(cur, tenant_id=tenant_id, supervisor_row=supervisor_row)
