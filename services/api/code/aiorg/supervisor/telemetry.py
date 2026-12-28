"""API-layer Agent Supervisor status and supervision spend telemetry."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from aiorg.auth import AuthContext
from aiorg.nodes import resolve_agent_display_status, resolve_node_permission
from aiorg.supervisor.flags import _as_uuid, _iso
from aiorg.supervisor.policy import SUPERVISOR_SLUG

_DEFAULT_DESCRIPTION = (
    "Continuously monitors prompts, configurations, runs, calls, meetings, "
    "and CRM state across the organization"
)


def get_supervisor_status_summary(
    conn,
    *,
    auth: AuthContext,
) -> dict[str, Any] | None:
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

    return {
        "id": str(agent_id),
        "slug": SUPERVISOR_SLUG,
        "name": str(agent.get("name") or "Agent Supervisor"),
        "description": agent.get("description") or _DEFAULT_DESCRIPTION,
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
