"""Chat thread and message persistence (SQL CRUD + batched reference loading)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from aiorg import db, llm
from aiorg.auth import AuthContext
from aiorg.chat import events_bus
from aiorg.jsonutil import jsonable
from aiorg.uuid7 import uuid7

DEFAULT_MODEL = "claude-sonnet-4-6"
DEFAULT_TITLE = "New chat"
TITLE_MAX_LEN = 80
SATURATION_RECOMMEND_PCT = 80.0
HISTORY_MESSAGE_LIMIT = 30
REFERENCED_THREAD_MESSAGE_LIMIT = 10


def saturation_pct(context_tokens: int, context_window_tokens: int) -> float:
    return round(
        min(100.0, (context_tokens / max(context_window_tokens, 1)) * 100.0),
        1,
    )


def thread_dict(row: dict[str, Any]) -> dict[str, Any]:
    out = jsonable(row)
    ctx = int(row.get("context_tokens") or 0)
    win = int(row.get("context_window_tokens") or 0)
    sat = saturation_pct(ctx, win)
    out["saturation_pct"] = sat
    out["recommend_new_chat"] = sat >= SATURATION_RECOMMEND_PCT
    return out


def message_dict(row: dict[str, Any]) -> dict[str, Any]:
    return jsonable(row)


def resolve_chat_model(
    requested_model: str | None,
    *,
    fallback_model: str,
    provider: llm.LlmProvider,
) -> str:
    allowed = [entry["id"] for entry in provider.list_models()]
    if requested_model:
        if allowed and requested_model not in allowed:
            raise ValueError(
                f"Model '{requested_model}' is not available (supported: {', '.join(allowed)})",
            )
        return requested_model
    if allowed and fallback_model not in allowed:
        return allowed[0]
    return fallback_model


def fetch_thread_row(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_threads
            where id = %s and tenant_id = %s and user_id = %s
            """,
            (thread_id, auth.tenant_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat thread not found: {thread_id}")
    return row


def list_threads(
    conn: Any,
    *,
    auth: AuthContext,
    limit: int = 50,
) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), 200))
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_threads
            where tenant_id = %s and user_id = %s
            order by updated_at desc
            limit %s
            """,
            (auth.tenant_id, auth.actor_id, capped),
        )
        rows = cur.fetchall()
    return [thread_dict(row) for row in rows]


def create_thread(
    conn: Any,
    *,
    auth: AuthContext,
    title: str | None = None,
    model: str | None = None,
    parent_thread_id: UUID | None = None,
    provider: llm.LlmProvider | None = None,
) -> dict[str, Any]:
    active_provider = provider or llm.get_llm_provider()
    active_model = resolve_chat_model(
        model,
        fallback_model=DEFAULT_MODEL,
        provider=active_provider,
    )
    active_title = title if title is not None else DEFAULT_TITLE
    context_window = llm.model_context_window_tokens(active_model)

    if parent_thread_id is not None:
        fetch_thread_row(conn, auth=auth, thread_id=parent_thread_id)

    thread_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into chat_threads (
              id, tenant_id, user_id, title, model,
              context_window_tokens, parent_thread_id
            ) values (%s, %s, %s, %s, %s, %s, %s)
            returning *
            """,
            (
                thread_id,
                auth.tenant_id,
                auth.actor_id,
                active_title,
                active_model,
                context_window,
                parent_thread_id,
            ),
        )
        row = cur.fetchone()
    return thread_dict(row)


def get_thread(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
) -> dict[str, Any]:
    from aiorg.chat.turns_store import turn_dict

    thread = fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_messages
            where tenant_id = %s and thread_id = %s
            order by created_at asc
            """,
            (auth.tenant_id, thread_id),
        )
        messages = [message_dict(m) for m in cur.fetchall()]
    result = thread_dict(thread)
    result["messages"] = messages
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_turns
            where tenant_id = %s and thread_id = %s and status in ('queued', 'running')
            order by created_at desc
            limit 1
            """,
            (auth.tenant_id, thread_id),
        )
        active_row = cur.fetchone()
    result["active_turn"] = turn_dict(active_row) if active_row else None
    result["realtime"] = events_bus.build_realtime_subscription(
        auth.tenant_id,
        auth.actor_id,
        thread_id,
    )
    return result


def delete_thread(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            delete from chat_threads
            where id = %s and tenant_id = %s and user_id = %s
            returning id
            """,
            (thread_id, auth.tenant_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat thread not found: {thread_id}")
    return {"deleted": True, "id": str(thread_id)}


def load_recent_messages(
    conn: Any,
    *,
    tenant_id: UUID,
    thread_id: UUID,
    limit: int,
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_messages
            where tenant_id = %s and thread_id = %s
            order by created_at desc
            limit %s
            """,
            (tenant_id, thread_id, limit),
        )
        rows = list(cur.fetchall())
    rows.reverse()
    return rows


def summarize_referenced_threads(
    conn: Any,
    *,
    auth: AuthContext,
    referenced_thread_ids: list[UUID],
) -> str:
    if not referenced_thread_ids:
        return ""
    unique_ids = list(dict.fromkeys(referenced_thread_ids))

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, title
            from chat_threads
            where tenant_id = %s and user_id = %s and id = any(%s::uuid[])
            """,
            (auth.tenant_id, auth.actor_id, unique_ids),
        )
        thread_rows = cur.fetchall() or []

    titles_by_id = {
        str(row["id"]): (row.get("title") or "Untitled chat")
        for row in thread_rows
    }
    valid_ids = [rid for rid in unique_ids if str(rid) in titles_by_id]
    if not valid_ids:
        return ""

    with conn.cursor() as cur:
        cur.execute(
            """
            select thread_id, role, content
            from (
              select
                thread_id,
                role,
                content,
                created_at,
                row_number() over (
                  partition by thread_id
                  order by created_at desc
                ) as rn
              from chat_messages
              where tenant_id = %s and thread_id = any(%s::uuid[])
            ) ranked
            where rn <= %s
            order by thread_id, created_at asc
            """,
            (auth.tenant_id, valid_ids, REFERENCED_THREAD_MESSAGE_LIMIT),
        )
        msg_rows = cur.fetchall() or []

    msgs_by_thread: dict[str, list[dict[str, Any]]] = {}
    for row in msg_rows:
        msgs_by_thread.setdefault(str(row["thread_id"]), []).append(row)

    blocks: list[str] = []
    for ref_id in valid_ids:
        ref_key = str(ref_id)
        title = titles_by_id[ref_key]
        lines: list[str] = [f"### Referenced thread: {title} ({ref_id})"]
        for msg in msgs_by_thread.get(ref_key, ()):
            role = msg.get("role", "user")
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            snippet = content[:400] + ("…" if len(content) > 400 else "")
            lines.append(f"- **{role}**: {snippet}")
        if len(lines) > 1:
            blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "## Referenced prior chats\n" + "\n\n".join(blocks)


from aiorg.chat.turns_store import (  # noqa: E402
    ACTIVE_TURN_STATUSES,
    TERMINAL_TURN_STATUSES,
    ChatTurnConflictError,
    append_turn_events,
    bootstrap_worker_turn,
    claim_chat_turn_by_id,
    claim_ready_chat_turns_batch,
    complete_chat_turn,
    create_queued_turn,
    fail_chat_turn,
    fail_chat_turn_atomic,
    fail_stale_turns_batch,
    finalize_chat_turn_atomic,
    get_chat_turn,
    get_chat_turn_row_for_worker,
    is_turn_cancel_requested,
    list_orphaned_queued_turns_batch,
    list_turn_events_after,
    request_cancel_turn,
    turn_dict,
    turn_event_dict,
)