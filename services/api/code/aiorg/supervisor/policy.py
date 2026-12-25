"""Platform singleton identity and mutation guardrails for Agent Supervisor."""

from __future__ import annotations

from typing import Any
from uuid import UUID

SUPERVISOR_SLUG = "agent-supervisor"
SUPERVISOR_HANDLER_REF = "specialist.agent_supervisor"

SUPERVISOR_NO_DELETE_MSG = (
    "Agent Supervisor is a platform-managed singleton and cannot be deleted."
)
SUPERVISOR_READ_ONLY_MSG = (
    "Agent Supervisor configuration is platform-managed and read-only."
)
SUPERVISOR_NO_WIRING_MSG = (
    "Agent Supervisor watches the entire organization implicitly "
    "and cannot be wired to specific nodes."
)

_ACTION_VIOLATION_MESSAGES: dict[str, str] = {
    "delete": SUPERVISOR_NO_DELETE_MSG,
    "update_version": SUPERVISOR_READ_ONLY_MSG,
    "revert": SUPERVISOR_READ_ONLY_MSG,
    "set_connections": SUPERVISOR_NO_WIRING_MSG,
    "wire_target": SUPERVISOR_NO_WIRING_MSG,
}


def is_supervisor_agent(row_or_slug: dict[str, Any] | str | None) -> bool:
    if row_or_slug is None:
        return False
    if isinstance(row_or_slug, str):
        return row_or_slug in {SUPERVISOR_SLUG, SUPERVISOR_HANDLER_REF}
    return (
        row_or_slug.get("slug") == SUPERVISOR_SLUG
        or row_or_slug.get("handler_ref") == SUPERVISOR_HANDLER_REF
    )


def can_manual_run_agent(row: dict[str, Any]) -> bool:
    return bool(
        row.get("active_version_id")
        and (row.get("executor_kind") == "llm" or is_supervisor_agent(row))
    )


def singleton_violation_message(
    row_or_slug: dict[str, Any] | str | None,
    *,
    action: str,
) -> str | None:
    if not is_supervisor_agent(row_or_slug):
        return None
    return _ACTION_VIOLATION_MESSAGES.get(action)


def is_supervisor_agent_id(conn, *, tenant_id: UUID, agent_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.slug, av.handler_ref
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            """,
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
    return is_supervisor_agent(row)
