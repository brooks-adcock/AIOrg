"""Custom agent handler registry keyed by agent_versions.handler_ref."""

from __future__ import annotations

from typing import Any, Protocol


class CustomAgentHandler(Protocol):
    handler_ref: str

    async def start_session(self, **kwargs: Any) -> dict[str, Any]: ...

    async def complete_session(self, **kwargs: Any) -> dict[str, Any]: ...


_HANDLERS: dict[str, CustomAgentHandler] = {}


def register_handler(handler: CustomAgentHandler) -> CustomAgentHandler:
    _HANDLERS[handler.handler_ref] = handler
    return handler


def get_handler(handler_ref: str) -> CustomAgentHandler:
    try:
        return _HANDLERS[handler_ref]
    except KeyError as exc:
        raise KeyError(f"unknown custom agent handler: {handler_ref}") from exc


def load_builtin_handlers() -> None:
    # Import side effects register handlers.
    from custom_agents import tavus_sdr as _tavus_sdr  # noqa: F401
