"""In-app chat: thread CRUD, tool-loop turns, typed event streaming, SME draft confirm."""

from __future__ import annotations

from aiorg import mcp_tools
from aiorg.chat.prompt import _build_system_prompt, append_history_to_llm_messages
from aiorg.chat.store import (
    create_thread,
    delete_thread,
    get_thread,
    list_threads,
)
from aiorg.chat.turn import (
    MAX_TOOL_ITERATIONS,
    PreparedChatTurn,
    confirm_draft,
    iter_chat_turn_events,
    prepare_chat_turn,
    run_chat_turn,
    run_prepared_chat_turn,
    stream_chat_turn,
)
from aiorg.metering import usage_meter

__all__ = [
    "MAX_TOOL_ITERATIONS",
    "PreparedChatTurn",
    "_build_system_prompt",
    "append_history_to_llm_messages",
    "confirm_draft",
    "create_thread",
    "delete_thread",
    "get_thread",
    "iter_chat_turn_events",
    "list_threads",
    "mcp_tools",
    "prepare_chat_turn",
    "run_chat_turn",
    "run_prepared_chat_turn",
    "stream_chat_turn",
    "usage_meter",
]
