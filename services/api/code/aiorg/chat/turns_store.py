from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID
import psycopg.errors
from aiorg import db, llm
from aiorg.auth import AuthContext
from aiorg.chat import events_bus
from aiorg.chat.prompt import _build_system_prompt, append_history_to_llm_messages
from aiorg.jsonutil import jsonable
from aiorg.uuid7 import uuid7
from aiorg.chat.store import (
    DEFAULT_TITLE,
    HISTORY_MESSAGE_LIMIT,
    TITLE_MAX_LEN,
    fetch_thread_row,
    message_dict,
    resolve_chat_model,
    summarize_referenced_threads,
    thread_dict,
)

ACTIVE_TURN_STATUSES = ("queued", "running")
TERMINAL_TURN_STATUSES = ("succeeded", "failed", "cancelled")


class ChatTurnConflictError(RuntimeError):
    pass


def turn_dict(row: dict[str, Any]) -> dict[str, Any]:
    out = jsonable(row)
    out.pop("auth_snapshot", None)
    return out
def turn_event_dict(row: dict[str, Any]) -> dict[str, Any]:
    return jsonable(row)
def _worker_fn_rows(sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return [jsonable(r) for r in (cur.fetchall() or [])]


def create_queued_turn(
    conn: Any, *, auth: AuthContext, thread_id: UUID, content: str, model: str,
    ui_context: dict[str, Any] | None = None, referenced_thread_ids: list[UUID] | None = None,
    deterministic: bool = False, simulate_saturation: bool = False, thread: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if thread is None:
        thread = fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    ref_ids = referenced_thread_ids or []
    user_msg_id = uuid7()
    turn_id = uuid7()
    title_update: str | None = None
    if (thread.get("title") or "") == DEFAULT_TITLE:
        stripped = content.strip()
        if stripped:
            title_update = stripped[:TITLE_MAX_LEN]
    try:
        with conn.cursor() as cur:
            cur.execute(
                "insert into chat_messages (id, tenant_id, thread_id, role, content, "
                "referenced_thread_ids, created_at) values (%s, %s, %s, 'user', %s, %s::uuid[], now()) "
                "returning *",
                (user_msg_id, auth.tenant_id, thread_id, content, ref_ids),
            )
            user_msg_row = cur.fetchone()
            if title_update is not None:
                cur.execute(
                    "update chat_threads set title = %s, model = %s, updated_at = now() "
                    "where id = %s and tenant_id = %s and user_id = %s",
                    (title_update, model, thread_id, auth.tenant_id, auth.actor_id),
                )
            else:
                cur.execute(
                    "update chat_threads set model = %s, updated_at = now() "
                    "where id = %s and tenant_id = %s and user_id = %s",
                    (model, thread_id, auth.tenant_id, auth.actor_id),
                )
            cur.execute(
                "insert into chat_turns (id, tenant_id, thread_id, user_id, user_message_id, model, "
                "status, auth_snapshot, ui_context, referenced_thread_ids, deterministic, "
                "simulate_saturation) values (%s, %s, %s, %s, %s, %s, 'queued', %s, %s, %s::uuid[], "
                "%s, %s) returning *",
                (
                    turn_id, auth.tenant_id, thread_id, auth.actor_id, user_msg_id, model,
                    db.jsonb(auth.to_snapshot()), db.jsonb(ui_context or {}), ref_ids,
                    deterministic, simulate_saturation,
                ),
            )
            turn_row = cur.fetchone()
    except psycopg.errors.UniqueViolation as exc:
        raise ChatTurnConflictError(
            "An active turn is already running on this thread",
        ) from exc
    return turn_dict(turn_row), message_dict(user_msg_row)
def get_chat_turn(
    conn: Any, *, auth: AuthContext, thread_id: UUID, turn_id: UUID,
) -> dict[str, Any]:
    fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            "select * from chat_turns where id = %s and tenant_id = %s and thread_id = %s and user_id = %s",
            (turn_id, auth.tenant_id, thread_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat turn not found: {turn_id}")
    return turn_dict(row)
def get_chat_turn_row_for_worker(
    conn: Any, *, tenant_id: UUID, turn_id: UUID,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute("select * from chat_turns where id = %s and tenant_id = %s", (turn_id, tenant_id))
        return cur.fetchone()
def claim_chat_turn_by_id(
    conn: Any, *, tenant_id: UUID, turn_id: UUID, worker_id: str,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            "update chat_turns set status = 'running', worker_id = %s, "
            "started_at = coalesce(started_at, now()), updated_at = now() "
            "where id = %s and tenant_id = %s and status = 'queued' returning *",
            (worker_id, turn_id, tenant_id),
        )
        return cur.fetchone()


def claim_ready_chat_turns_batch(limit: int, worker_id: str) -> list[dict[str, Any]]:
    return _worker_fn_rows(
        "select turn_id, tenant_id, thread_id from claim_ready_chat_turns(%s::int, %s::text)",
        (limit, worker_id),
    )
def list_orphaned_queued_turns_batch(
    limit: int = 50, min_age_seconds: int = 30,
) -> list[dict[str, Any]]:
    return _worker_fn_rows(
        "select turn_id, tenant_id, thread_id from list_orphaned_queued_chat_turns(%s::int, %s::int)",
        (limit, min_age_seconds),
    )
def fail_stale_turns_batch(stale_minutes: int = 16) -> list[dict[str, Any]]:
    result = _worker_fn_rows(
        "select turn_id, tenant_id, thread_id from fail_stale_chat_turns(%s::int)",
        (stale_minutes,),
    )
    stale_err = {"type": "error", "detail": "Chat turn timed out before completing"}
    for row in result:
        tid, thread_id, t_turn = row.get("tenant_id"), row.get("thread_id"), row.get("turn_id")
        if tid and thread_id and t_turn:
            events_bus.publish_turn_events(
                tid, thread_id, [{**stale_err, "turn_id": str(t_turn)}],
            )
    return result
def append_turn_events(
    conn: Any, *, tenant_id: UUID, turn_id: UUID, events: list[dict[str, Any]],
) -> int:
    if not events:
        return 0
    rows: list[tuple[Any, ...]] = []
    max_seq = 0
    for ev in events:
        prepared = events_bus.prepare_event_for_storage(ev)
        seq = int(prepared.get("seq") or ev.get("seq") or 0)
        if seq <= 0:
            continue
        event_type = str(prepared.get("type") or prepared.get("event_type") or "event")
        rows.append((turn_id, tenant_id, seq, event_type, db.jsonb(prepared)))
        max_seq = max(max_seq, seq)
    if not rows:
        return 0
    placeholders = ", ".join(["(%s, %s, %s, %s, %s)"] * len(rows))
    flat = [item for row in rows for item in row]
    with conn.cursor() as cur:
        cur.execute(
            f"insert into chat_turn_events (turn_id, tenant_id, seq, event_type, payload) "
            f"values {placeholders} on conflict (turn_id, seq) do nothing",
            tuple(flat),
        )
        cur.execute(
            "update chat_turns set last_seq = greatest(last_seq, %s), updated_at = now() "
            "where id = %s and tenant_id = %s",
            (max_seq, turn_id, tenant_id),
        )
    return max_seq
def list_turn_events_after(
    conn: Any, *, tenant_id: UUID, turn_id: UUID, after_seq: int = 0, limit: int = 500,
) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), 2000))
    with conn.cursor() as cur:
        cur.execute(
            "select payload, seq, turn_id from chat_turn_events where tenant_id = %s and turn_id = %s "
            "and seq > %s order by seq asc limit %s",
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
    conn: Any, *, auth: AuthContext, thread_id: UUID, turn_id: UUID,
) -> dict[str, Any]:
    fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            "select * from chat_turns where id = %s and tenant_id = %s and thread_id = %s "
            "and user_id = %s for update",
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
        done_payload = events_bus.prepare_event_for_storage({
            "type": "done", "status": "cancelled", "seq": new_seq,
            "turn_id": str(turn_id), "cancelled": True,
        })
        with conn.cursor() as cur:
            cur.execute(
                "update chat_turns set status = 'cancelled', cancel_requested = true, "
                "completed_at = now(), updated_at = now(), last_seq = %s "
                "where id = %s and tenant_id = %s returning *",
                (new_seq, turn_id, auth.tenant_id),
            )
            updated = cur.fetchone()
            cur.execute(
                "insert into chat_turn_events (turn_id, tenant_id, seq, event_type, payload) "
                "values (%s, %s, %s, 'done', %s) on conflict (turn_id, seq) do nothing",
                (turn_id, auth.tenant_id, new_seq, db.jsonb(done_payload)),
            )
        db.after_commit(
            conn,
            lambda: events_bus.publish_turn_events(auth.tenant_id, thread_id, [done_payload]),
        )
        return turn_dict(updated)
    with conn.cursor() as cur:
        cur.execute(
            "update chat_turns set cancel_requested = true, updated_at = now() "
            "where id = %s and tenant_id = %s returning *",
            (turn_id, auth.tenant_id),
        )
        updated = cur.fetchone()
    return turn_dict(updated)
def is_turn_cancel_requested(conn: Any, *, tenant_id: UUID, turn_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select cancel_requested from chat_turns where id = %s and tenant_id = %s",
            (turn_id, tenant_id),
        )
        row = cur.fetchone()
    return bool(row and row.get("cancel_requested"))
def complete_chat_turn(
    conn: Any, *, tenant_id: UUID, turn_id: UUID, status: str, assistant_message_id: UUID | None,
    last_seq: int, error_detail: str | None = None,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "update chat_turns set status = %s, assistant_message_id = %s, "
            "last_seq = greatest(last_seq, %s), error_detail = %s, completed_at = now(), "
            "updated_at = now() where id = %s and tenant_id = %s returning *",
            (status, assistant_message_id, last_seq, error_detail, turn_id, tenant_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat turn not found: {turn_id}")
    return turn_dict(row)
def fail_chat_turn(
    conn: Any, *, tenant_id: UUID, turn_id: UUID, error_detail: str, last_seq: int,
) -> dict[str, Any]:
    return complete_chat_turn(
        conn, tenant_id=tenant_id, turn_id=turn_id, status="failed",
        assistant_message_id=None, last_seq=last_seq, error_detail=error_detail,
    )
@dataclass
class WorkerTurnBootstrap:
    thread: dict[str, Any]
    active_model: str
    system_prompt: str
    llm_messages: list[dict[str, Any]]
    user_text: str
    ref_ids: list[UUID]
    tools: list[dict[str, Any]]
    simulate_saturation: bool
def bootstrap_worker_turn(
    conn: Any, *, tenant_id: UUID, auth: AuthContext, turn_row: dict[str, Any],
    thread_id: UUID, active_provider: llm.LlmProvider,
) -> WorkerTurnBootstrap:
    from aiorg import mcp_tools
    thread = dict(fetch_thread_row(conn, auth=auth, thread_id=thread_id))
    active_model = resolve_chat_model(
        str(turn_row.get("model") or ""),
        fallback_model=str(thread.get("model") or "claude-sonnet-4-6"),
        provider=active_provider,
    )
    ref_ids = [UUID(str(rid)) for rid in (turn_row.get("referenced_thread_ids") or []) if rid]
    ui_context = turn_row.get("ui_context") if isinstance(turn_row.get("ui_context"), dict) else {}
    simulate_saturation = bool(turn_row.get("simulate_saturation"))
    with conn.cursor() as cur:
        cur.execute(
            "select * from chat_messages where id = %s and tenant_id = %s",
            (turn_row["user_message_id"], tenant_id),
        )
        user_msg = cur.fetchone()
        if not user_msg:
            raise LookupError(f"user message not found: {turn_row['user_message_id']}")
        user_text = str(user_msg.get("content") or "").strip()
        cur.execute(
            "select * from chat_messages where tenant_id = %s and thread_id = %s and id <> %s "
            "and created_at <= %s::timestamptz order by created_at desc limit %s",
            (tenant_id, thread_id, user_msg["id"], user_msg["created_at"], HISTORY_MESSAGE_LIMIT),
        )
        history_rows = list(cur.fetchall() or [])
    history_rows.reverse()
    system_prompt = _build_system_prompt(
        auth=auth, ui_context=ui_context,
        referenced_excerpt=summarize_referenced_threads(conn, auth=auth, referenced_thread_ids=ref_ids),
    )
    llm_messages: list[dict[str, Any]] = []
    append_history_to_llm_messages(llm_messages, history_rows)
    llm_messages.append({"role": "user", "content": user_text})
    return WorkerTurnBootstrap(
        thread=thread, active_model=active_model, system_prompt=system_prompt,
        llm_messages=llm_messages, user_text=user_text, ref_ids=ref_ids,
        tools=mcp_tools.list_mcp_tools(auth), simulate_saturation=simulate_saturation,
    )
def _stamp_turn_events(
    turn_id: UUID,
    pending_events: list[dict[str, Any]],
    terminal_events: list[dict[str, Any]],
    *,
    last_seq: int,
) -> tuple[list[dict[str, Any]], int]:
    seq = int(last_seq)
    stamped: list[dict[str, Any]] = []
    for ev in pending_events:
        if int(ev.get("seq") or 0) > 0:
            stamped.append({**ev, "turn_id": str(turn_id)})
            seq = max(seq, int(ev["seq"]))
        else:
            seq += 1
            stamped.append({**ev, "seq": seq, "turn_id": str(turn_id)})
    for ev in terminal_events:
        seq += 1
        stamped.append({**ev, "seq": seq, "turn_id": str(turn_id)})
    return stamped, seq


def finalize_chat_turn_atomic(
    conn: Any, *, tenant_id: UUID, thread_id: UUID, turn_id: UUID, assistant_msg_id: UUID,
    final_status: str, next_title: Any, active_model: str, final_text: str,
    thinking_steps: list[dict[str, Any]], recorded_tool_calls: list[dict[str, Any]],
    ui_cards: list[dict[str, Any]], ui_effects: dict[str, Any], turn_input_tokens: int,
    turn_output_tokens: int, turn_cost_usd: Decimal, new_context_tokens: int, context_window: int,
    pending_events: list[dict[str, Any]], last_seq: int, usage_snapshot: dict[str, Any], cancelled: bool,
) -> tuple[dict[str, Any], dict[str, Any], int]:
    with conn.cursor() as cur:
        cur.execute(
            "insert into chat_messages (id, tenant_id, thread_id, role, content, thinking_steps, "
            "tool_calls, ui_cards, ui_effects, input_tokens, output_tokens, cost_usd, created_at) "
            "values (%s, %s, %s, 'assistant', %s, %s, %s, %s, %s, %s, %s, %s, "
            "now() + interval '1 microsecond')",
            (
                assistant_msg_id, tenant_id, thread_id, final_text, db.jsonb(thinking_steps),
                db.jsonb(recorded_tool_calls), db.jsonb(ui_cards), db.jsonb(ui_effects),
                turn_input_tokens, turn_output_tokens, turn_cost_usd,
            ),
        )
        cur.execute(
            "update chat_threads set title = %s, model = %s, context_tokens = %s, "
            "context_window_tokens = %s, total_input_tokens = total_input_tokens + %s, "
            "total_output_tokens = total_output_tokens + %s, total_cost_usd = total_cost_usd + %s, "
            "updated_at = now() where id = %s and tenant_id = %s returning *",
            (
                next_title, active_model, new_context_tokens, context_window,
                turn_input_tokens, turn_output_tokens, turn_cost_usd, thread_id, tenant_id,
            ),
        )
        updated_thread = cur.fetchone()
    serialized_assistant = message_dict({
        "id": assistant_msg_id, "tenant_id": tenant_id, "thread_id": thread_id, "role": "assistant",
        "content": final_text, "thinking_steps": thinking_steps, "tool_calls": recorded_tool_calls,
        "ui_cards": ui_cards, "ui_effects": ui_effects, "referenced_thread_ids": [],
        "input_tokens": turn_input_tokens, "output_tokens": turn_output_tokens,
        "cost_usd": turn_cost_usd,
    })
    updated_thread_dict = thread_dict(updated_thread)
    terminal: list[dict[str, Any]] = []
    if ui_effects:
        terminal.append({"type": "ui_effects", "effects": ui_effects})
    terminal.append({"type": "usage_snapshot", "usage": usage_snapshot})
    terminal.append({
        "type": "done", "status": final_status, "cancelled": cancelled,
        "message": serialized_assistant, "thread": updated_thread_dict,
    })
    stamped, _ = _stamp_turn_events(turn_id, pending_events, terminal, last_seq=last_seq)
    final_seq = append_turn_events(conn, tenant_id=tenant_id, turn_id=turn_id, events=stamped)
    complete_chat_turn(
        conn, tenant_id=tenant_id, turn_id=turn_id, status=final_status,
        assistant_message_id=assistant_msg_id, last_seq=final_seq,
    )
    db.after_commit(
        conn, lambda: events_bus.publish_turn_events(tenant_id, thread_id, stamped),
    )
    return serialized_assistant, updated_thread_dict, final_seq


def fail_chat_turn_atomic(
    conn: Any,
    *,
    tenant_id: UUID,
    thread_id: UUID,
    turn_id: UUID,
    error_detail: str,
    pending_events: list[dict[str, Any]] = (),
    last_seq: int = 0,
) -> int:
    stamped, _ = _stamp_turn_events(
        turn_id,
        list(pending_events),
        [{"type": "error", "detail": error_detail}],
        last_seq=last_seq,
    )
    final_seq = append_turn_events(conn, tenant_id=tenant_id, turn_id=turn_id, events=stamped)
    fail_chat_turn(
        conn, tenant_id=tenant_id, turn_id=turn_id, error_detail=error_detail, last_seq=final_seq,
    )
    db.after_commit(conn, lambda: events_bus.publish_turn_events(tenant_id, thread_id, stamped))
    return final_seq