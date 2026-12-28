"""Agent Supervisor package (worker-safe public exports).

API-only telemetry lives in `aiorg.supervisor.telemetry` so the worker container
never imports `aiorg.nodes` or `fastapi`.
"""

from __future__ import annotations

from aiorg.llm import register_deterministic_structured_handler
from aiorg.supervisor.flags import (
    auto_address_supervisor_flags,
    record_run_health_flag,
    record_sme_assessment_flag,
    serialize_flag,
    upsert_supervisor_flag,
)
from aiorg.supervisor.policy import (
    SUPERVISOR_HANDLER_REF,
    SUPERVISOR_NO_DELETE_MSG,
    SUPERVISOR_NO_WIRING_MSG,
    SUPERVISOR_READ_ONLY_MSG,
    SUPERVISOR_SLUG,
    can_manual_run_agent,
    is_supervisor_agent,
    is_supervisor_agent_id,
    singleton_violation_message,
)
from aiorg.supervisor.runner import (
    SUPERVISOR_OUTPUT_SCHEMA,
    SUPERVISOR_SYSTEM_PROMPT,
    deterministic_supervisor_payload,
    execute_supervisor_run,
    is_supervisor_structured_request,
)
from aiorg.supervisor.scheduler import (
    WATCHED_CONTEXT_PATHS,
    context_is_watched,
    enqueue_supervisor_for_commit_if_idle,
    enqueue_supervisor_if_wave_settled,
    tenant_has_active_non_supervisor_runs,
)

register_deterministic_structured_handler(
    is_supervisor_structured_request,
    deterministic_supervisor_payload,
)

__all__ = [
    "SUPERVISOR_HANDLER_REF",
    "SUPERVISOR_NO_DELETE_MSG",
    "SUPERVISOR_NO_WIRING_MSG",
    "SUPERVISOR_OUTPUT_SCHEMA",
    "SUPERVISOR_READ_ONLY_MSG",
    "SUPERVISOR_SLUG",
    "SUPERVISOR_SYSTEM_PROMPT",
    "WATCHED_CONTEXT_PATHS",
    "auto_address_supervisor_flags",
    "can_manual_run_agent",
    "context_is_watched",
    "deterministic_supervisor_payload",
    "enqueue_supervisor_for_commit_if_idle",
    "enqueue_supervisor_if_wave_settled",
    "execute_supervisor_run",
    "is_supervisor_agent",
    "is_supervisor_agent_id",
    "is_supervisor_structured_request",
    "record_run_health_flag",
    "record_sme_assessment_flag",
    "serialize_flag",
    "singleton_violation_message",
    "tenant_has_active_non_supervisor_runs",
    "upsert_supervisor_flag",
]
