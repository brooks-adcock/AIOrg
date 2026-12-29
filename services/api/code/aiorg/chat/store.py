"""Chat thread and message persistence (SQL CRUD + batched reference loading)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg.errors

from aiorg import db, llm
from aiorg.auth import AuthContext
from aiorg.chat import events_bus
from aiorg.jsonutil import jsonable
from aiorg.uuid7 import uuid7

DEFAULT_MODEL = "claude-sonnet-4-6"
DEFAULT_TITLE = "New chat"
SATURATION_RECOMMEND_PCT = 80.0
HISTORY_MESSAGE_LIMIT = 30
REFERENCED_THREAD_MESSAGE_LIMIT = 10

ACTIVE_TURN_STATUSES = ("queued", "running")
TERMINAL_TURN_STATUSES = ("succeeded", "failed", "cancelled")


class ChatTurnConflictError(RuntimeError):
    pass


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


def turn_dict(row: dict[str, Any]) -> dict[str, Any]:
    out = jsonable(row)
    out.pop("auth_snapshot", None)
    return out


def turn_event_dict(row: dict[str, Any]) -> dict[str, Any]:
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


def create_queued_turn(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
    content: str,
    model: str,
    ui_context: dict[str, Any] | None = None,
    referenced_thread_ids: list[UUID] | None = None,
    deterministic: bool = False,
    simulate_saturation: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    ref_ids = referenced_thread_ids or []
    user_msg_id = uuid7()
    turn_id = uuid7()
    title_update: str | None = None
    with conn.cursor() as cur:
        cur.execute(
            """
            select title from chat_threads
            where id = %s and tenant_id = %s and user_id = %s
            """,
            (thread_id, auth.tenant_id, auth.actor_id),
        )
        thread_meta = cur.fetchone()
        if thread_meta and (thread_meta.get("title") or "") == DEFAULT_TITLE:
            stripped = content.strip()
            if stripped:
                title_update = stripped[:80]

    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into chat_messages (
                  id, tenant_id, thread_id, role, content, referenced_thread_ids, created_at
                ) values (%s, %s, %s, 'user', %s, %s::uuid[], now())
                returning *
                """,
                (
                    user_msg_id,
                    auth.tenant_id,
                    thread_id,
                    content,
                    ref_ids,
                ),
            )
            user_msg_row = cur.fetchone()
            if title_update is not None:
                cur.execute(
                    """
                    update chat_threads
                    set title = %s, model = %s, updated_at = now()
                    where id = %s and tenant_id = %s and user_id = %s
                    """,
                    (title_update, model, thread_id, auth.tenant_id, auth.actor_id),
                )
            else:
                cur.execute(
                    """
                    update chat_threads
                    set model = %s, updated_at = now()
                    where id = %s and tenant_id = %s and user_id = %s
                    """,
                    (model, thread_id, auth.tenant_id, auth.actor_id),
                )
            cur.execute(
                """
                insert into chat_turns (
                  id, tenant_id, thread_id, user_id, user_message_id, model, status,
                  auth_snapshot, ui_context, referenced_thread_ids,
                  deterministic, simulate_saturation
                ) values (
                  %s, %s, %s, %s, %s, %s, 'queued',
                  %s, %s, %s::uuid[],
                  %s, %s
                )
                returning *
                """,
                (
                    turn_id,
                    auth.tenant_id,
                    thread_id,
                    auth.actor_id,
                    user_msg_id,
                    model,
                    db.jsonb(auth.to_snapshot()),
                    db.jsonb(ui_context or {}),
                    ref_ids,
                    deterministic,
                    simulate_saturation,
                ),
            )
            turn_row = cur.fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ChatTurnConflictError(
            "An active turn is already running on this thread",
        ) from exc
    return turn_dict(turn_row), message_dict(user_msg_row)


def get_chat_turn(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
    turn_id: UUID,
) -> dict[str, Any]:
    fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_turns
            where id = %s and tenant_id = %s and thread_id = %s and user_id = %s
            """,
            (turn_id, auth.tenant_id, thread_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat turn not found: {turn_id}")
    return turn_dict(row)


def get_chat_turn_row_for_worker(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_turns
            where id = %s and tenant_id = %s
            """,
            (turn_id, tenant_id),
        )
        return cur.fetchone()


def claim_chat_turn_by_id(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
    worker_id: str,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            update chat_turns
            set status = 'running',
                worker_id = %s,
                started_at = coalesce(started_at, now()),
                updated_at = now()
            where id = %s and tenant_id = %s and status = 'queued'
            returning *
            """,
            (worker_id, turn_id, tenant_id),
        )
        return cur.fetchone()


def claim_ready_chat_turns_batch(
    limit: int,
    worker_id: str,
) -> list[dict[str, Any]]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select turn_id, tenant_id, thread_id
                from claim_ready_chat_turns(%s::int, %s::text)
                """,
                (limit, worker_id),
            )
            rows = cur.fetchall() or []
    return [jsonable(row) for row in rows]


def list_orphaned_queued_turns_batch(
    limit: int = 50,
    min_age_seconds: int = 30,
) -> list[dict[str, Any]]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select turn_id, tenant_id, thread_id
                from list_orphaned_queued_chat_turns(%s::int, %s::int)
                """,
                (limit, min_age_seconds),
            )
            rows = cur.fetchall() or []
    return [jsonable(row) for row in rows]


def fail_stale_turns_batch(stale_minutes: int = 16) -> list[dict[str, Any]]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select turn_id, tenant_id, thread_id
                from fail_stale_chat_turns(%s::int)
                """,
                (stale_minutes,),
            )
            rows = cur.fetchall() or []
    return [jsonable(row) for row in rows]


_CHECKPOINT_FIELDS = (
    "thinking_steps",
    "tool_calls",
    "ui_cards",
    "ui_effects",
    "streamed_text",
    "usage",
)


def append_turn_events(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
    events: list[dict[str, Any]],
    checkpoint: dict[str, Any] | None = None,
) -> int:
    if not events:
        return 0
    max_seq = 0
    with conn.cursor() as cur:
        for ev in events:
            seq = int(ev.get("seq") or 0)
            if seq <= 0:
                continue
            event_type = str(ev.get("type") or ev.get("event_type") or "event")
            cur.execute(
                """
                insert into chat_turn_events (turn_id, tenant_id, seq, event_type, payload)
                values (%s, %s, %s, %s, %s)
                on conflict (turn_id, seq) do nothing
                """,
                (turn_id, tenant_id, seq, event_type, db.jsonb(ev)),
            )
            max_seq = max(max_seq, seq)

        set_parts = ["last_seq = greatest(last_seq, %s)", "updated_at = now()"]
        params: list[Any] = [max_seq]
        if checkpoint:
            for field in _CHECKPOINT_FIELDS:
                if field in checkpoint:
                    if field in ("thinking_steps", "tool_calls", "ui_cards", "ui_effects", "usage"):
                        set_parts.append(f"{field} = %s")
                        params.append(db.jsonb(checkpoint[field]))
                    else:
                        set_parts.append(f"{field} = %s")
                        params.append(checkpoint[field])
        params.extend([turn_id, tenant_id])
        cur.execute(
            f"""
            update chat_turns
            set {", ".join(set_parts)}
            where id = %s and tenant_id = %s
            """,
            tuple(params),
        )
    return max_seq


def list_turn_events_after(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
    after_seq: int = 0,
    limit: int = 500,
) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), 2000))
    with conn.cursor() as cur:
        cur.execute(
            """
            select payload, seq, turn_id
            from chat_turn_events
            where tenant_id = %s and turn_id = %s and seq > %s
            order by seq asc
            limit %s
            """,
            (tenant_id, turn_id, after_seq, capped),
        )
        rows = cur.fetchall() or []
    out: list[dict[str, Any]] = []
    for row in rows:
        payload = dict(row.get("payload") or {})
        payload.setdefault("seq", row.get("seq"))
        payload.setdefault("turn_id", str(row.get("turn_id") or turn_id))
        out.append(payload)
    return out


def request_cancel_turn(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
    turn_id: UUID,
) -> dict[str, Any]:
    fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_turns
            where id = %s and tenant_id = %s and thread_id = %s and user_id = %s
            for update
            """,
            (turn_id, auth.tenant_id, thread_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat turn not found: {turn_id}")

    status = row.get("status")
    if status in TERMINAL_TURN_STATUSES:
        return turn_dict(row)

    if status == "queued":
        new_seq = int(row.get("last_seq") or 0) + 1
        done_payload = {
            "type": "done",
            "status": "cancelled",
            "seq": new_seq,
            "turn_id": str(turn_id),
            "cancelled": True,
        }
        with conn.cursor() as cur:
            cur.execute(
                """
                update chat_turns
                set status = 'cancelled',
                    cancel_requested = true,
                    completed_at = now(),
                    updated_at = now(),
                    last_seq = %s
                where id = %s and tenant_id = %s
                returning *
                """,
                (new_seq, turn_id, auth.tenant_id),
            )
            updated = cur.fetchone()
            cur.execute(
                """
                insert into chat_turn_events (turn_id, tenant_id, seq, event_type, payload)
                values (%s, %s, %s, 'done', %s)
                on conflict (turn_id, seq) do nothing
                """,
                (turn_id, auth.tenant_id, new_seq, db.jsonb(done_payload)),
            )
        return turn_dict(updated)

    with conn.cursor() as cur:
        cur.execute(
            """
            update chat_turns
            set cancel_requested = true, updated_at = now()
            where id = %s and tenant_id = %s
            returning *
            """,
            (turn_id, auth.tenant_id),
        )
        updated = cur.fetchone()
    return turn_dict(updated)


def is_turn_cancel_requested(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select cancel_requested
            from chat_turns
            where id = %s and tenant_id = %s
            """,
            (turn_id, tenant_id),
        )
        row = cur.fetchone()
    if not row:
        return False
    return bool(row.get("cancel_requested"))


def complete_chat_turn(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
    status: str,
    assistant_message_id: UUID | None,
    thinking_steps: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    ui_cards: list[dict[str, Any]],
    ui_effects: dict[str, Any],
    streamed_text: str,
    usage: dict[str, Any],
    last_seq: int,
    error_detail: str | None = None,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            update chat_turns
            set status = %s,
                assistant_message_id = %s,
                thinking_steps = %s,
                tool_calls = %s,
                ui_cards = %s,
                ui_effects = %s,
                streamed_text = %s,
                usage = %s,
                last_seq = greatest(last_seq, %s),
                error_detail = %s,
                completed_at = now(),
                updated_at = now()
            where id = %s and tenant_id = %s
            returning *
            """,
            (
                status,
                assistant_message_id,
                db.jsonb(thinking_steps),
                db.jsonb(tool_calls),
                db.jsonb(ui_cards),
                db.jsonb(ui_effects),
                streamed_text,
                db.jsonb(usage),
                last_seq,
                error_detail,
                turn_id,
                tenant_id,
            ),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat turn not found: {turn_id}")
    return turn_dict(row)


def fail_chat_turn(
    conn: Any,
    *,
    tenant_id: UUID,
    turn_id: UUID,
    error_detail: str,
    last_seq: int,
    thinking_steps: list[dict[str, Any]] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    ui_cards: list[dict[str, Any]] | None = None,
    ui_effects: dict[str, Any] | None = None,
    streamed_text: str | None = None,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return complete_chat_turn(
        conn,
        tenant_id=tenant_id,
        turn_id=turn_id,
        status="failed",
        assistant_message_id=None,
        thinking_steps=thinking_steps or [],
        tool_calls=tool_calls or [],
        ui_cards=ui_cards or [],
        ui_effects=ui_effects or {},
        streamed_text=streamed_text or "",
        usage=usage or {},
        last_seq=last_seq,
        error_detail=error_detail,
    )
