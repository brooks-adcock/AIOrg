"""In-app chat: thread CRUD, tool-loop turns, typed event streaming, SME draft confirm."""

from __future__ import annotations

from aiorg import mcp_tools
from aiorg.chat import events_bus
from aiorg.chat.prompt import _build_system_prompt, append_history_to_llm_messages
from aiorg.chat.store import (
    ChatTurnConflictError,
    create_queued_turn,
    create_thread,
    delete_thread,
    get_chat_turn,
    get_thread,
    list_threads,
    list_turn_events_after,
    request_cancel_turn,
)
from aiorg.chat.turn import (
    MAX_TOOL_ITERATIONS,
    MAX_WORKER_TOOL_ITERATIONS,
    PreparedChatTurn,
    confirm_draft,
    execute_queued_chat_turn,
    iter_chat_turn_events,
    prepare_chat_turn,
    run_chat_turn,
    run_prepared_chat_turn,
    stream_chat_turn,
)
from aiorg.metering import usage_meter

__all__ = [
    "ChatTurnConflictError",
    "MAX_TOOL_ITERATIONS",
    "MAX_WORKER_TOOL_ITERATIONS",
    "PreparedChatTurn",
    "create_queued_turn",
    "events_bus",
    "execute_queued_chat_turn",
    "get_chat_turn",
    "_build_system_prompt",
    "append_history_to_llm_messages",
    "confirm_draft",
    "create_thread",
    "delete_thread",
    "get_thread",
    "iter_chat_turn_events",
    "list_threads",
    "list_turn_events_after",
    "mcp_tools",
    "prepare_chat_turn",
    "request_cancel_turn",
    "run_chat_turn",
    "run_prepared_chat_turn",
    "stream_chat_turn",
    "usage_meter",
]
