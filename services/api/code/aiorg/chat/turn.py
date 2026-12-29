"""Chat turn preparation, streaming tool loop, atomic persistence, and SME draft confirm."""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import db, llm, mcp_tools
from aiorg.auth import AuthContext, app_env
from aiorg.chat import events_bus
from aiorg.chat.effects import UiEffectsAccumulator, tool_call_summary
from aiorg.chat.prompt import _build_system_prompt, append_history_to_llm_messages
from aiorg.chat.store import (
    DEFAULT_TITLE,
    HISTORY_MESSAGE_LIMIT,
    SATURATION_RECOMMEND_PCT,
    append_turn_events,
    claim_chat_turn_by_id,
    complete_chat_turn,
    fail_chat_turn,
    fetch_thread_row,
    get_chat_turn_row_for_worker,
    is_turn_cancel_requested,
    load_recent_messages,
    message_dict,
    resolve_chat_model,
    saturation_pct,
    summarize_referenced_threads,
    thread_dict,
)
from aiorg.metering import UsageEvent, usage_meter
from aiorg.uuid7 import uuid7

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 8
MAX_WORKER_TOOL_ITERATIONS = 25
_PROD_DEFAULT_TURN_BUDGET_SECONDS = 24.0
_WORKER_DEFAULT_TURN_BUDGET_SECONDS = 780.0
_DELTA_CHECKPOINT_INTERVAL_SECONDS = 0.12


def _turn_budget_seconds() -> float | None:
    raw = os.environ.get("CHAT_TURN_BUDGET_SECONDS", "").strip()
    if raw:
        val = float(raw)
        return val if val > 0 else None
    if app_env() in {"prod", "production"}:
        return _PROD_DEFAULT_TURN_BUDGET_SECONDS
    return None


def _api_lambda_memory_gb() -> Decimal:
    raw_mb = os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "").strip()
    if raw_mb:
        try:
            mb = Decimal(raw_mb)
            if mb > 0:
                return (mb / Decimal("1024")).quantize(Decimal("0.01"))
        except Exception:
            pass
    if app_env() in {"prod", "production"}:
        return Decimal("0.5")
    return Decimal("1.0")


def _worker_turn_budget_seconds() -> float:
    raw = os.environ.get("CHAT_WORKER_TURN_BUDGET_SECONDS", "").strip()
    if raw:
        val = float(raw)
        return val if val > 0 else _WORKER_DEFAULT_TURN_BUDGET_SECONDS
    return _WORKER_DEFAULT_TURN_BUDGET_SECONDS


def _worker_memory_gb() -> Decimal:
    raw_mb = os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "").strip()
    if raw_mb:
        try:
            mb = Decimal(raw_mb)
            if mb > 0:
                return (mb / Decimal("1024")).quantize(Decimal("0.01"))
        except Exception:
            pass
    return Decimal("1.0")


def _iter_provider_stream(
    provider: Any,
    request: llm.LlmRequest,
) -> Iterator[llm.LlmStreamEvent]:
    stream_fn = getattr(provider, "invoke_stream", None)
    if callable(stream_fn):
        yield from stream_fn(request)
    else:
        yield from llm._default_invoke_stream(provider, request)


@dataclass(frozen=True)
class PreparedChatTurn:
    auth: AuthContext
    thread_id: UUID
    thread: dict[str, Any]
    text: str
    active_model: str
    active_provider: llm.LlmProvider
    system_prompt: str
    initial_messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    ref_ids: list[UUID]
    simulate_saturation: bool
    started_at: float


def prepare_chat_turn(
    *,
    auth: AuthContext,
    thread_id: UUID,
    message: str,
    model: str | None = None,
    ui_context: dict[str, Any] | None = None,
    referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None,
    simulate_saturation: bool = False,
) -> PreparedChatTurn:
    """Validate inputs, thread ownership, model, and allowance in one DB transaction."""
    text = (message or "").strip()
    if not text:
        raise ValueError("message must not be empty")

    turn_started = time.monotonic()
    ref_ids = list(referenced_thread_ids or [])
    active_provider = provider or llm.get_llm_provider()

    with db.connect(tenant_id=auth.tenant_id) as conn:
        thread = dict(fetch_thread_row(conn, auth=auth, thread_id=thread_id))
        active_model = resolve_chat_model(
            model,
            fallback_model=str(thread.get("model") or "claude-sonnet-4-6"),
            provider=active_provider,
        )
        usage_meter.require_allowance(conn, tenant_id=auth.tenant_id)
        history = load_recent_messages(
            conn,
            tenant_id=auth.tenant_id,
            thread_id=thread_id,
            limit=HISTORY_MESSAGE_LIMIT,
        )
        referenced_excerpt = summarize_referenced_threads(
            conn,
            auth=auth,
            referenced_thread_ids=ref_ids,
        )

    system_prompt = _build_system_prompt(
        auth=auth,
        ui_context=ui_context,
        referenced_excerpt=referenced_excerpt,
    )
    llm_messages: list[dict[str, Any]] = []
    append_history_to_llm_messages(llm_messages, history)
    llm_messages.append({"role": "user", "content": text})

    return PreparedChatTurn(
        auth=auth,
        thread_id=thread_id,
        thread=thread,
        text=text,
        active_model=active_model,
        active_provider=active_provider,
        system_prompt=system_prompt,
        initial_messages=llm_messages,
        tools=mcp_tools.list_mcp_tools(auth),
        ref_ids=ref_ids,
        simulate_saturation=simulate_saturation,
        started_at=turn_started,
    )


def _request_metadata(
    prepared: PreparedChatTurn,
    *,
    force_required: bool,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "include_thinking": True,
        "simulate_saturation": prepared.simulate_saturation,
        "force_required": force_required,
    }
    if prepared.ref_ids:
        meta["references"] = [str(rid) for rid in prepared.ref_ids]
    return meta


def _extract_provider_reasoning_blocks(
    raw: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_payload = raw if isinstance(raw, dict) else {}
    thinking_blocks = [
        b
        for b in (raw_payload.get("content") or [])
        if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking")
    ]
    bedrock_reasoning_blocks = [
        b
        for b in (
            ((raw_payload.get("output") or {}).get("message") or {}).get("content") or []
        )
        if isinstance(b, dict) and "reasoningContent" in b
    ]
    return thinking_blocks, bedrock_reasoning_blocks


def _persist_completed_turn(
    *,
    prepared: PreparedChatTurn,
    final_text: str,
    thinking_steps: list[dict[str, Any]],
    recorded_tool_calls: list[dict[str, Any]],
    ui_cards: list[dict[str, Any]],
    ui_effects: dict[str, Any],
    turn_input_tokens: int,
    turn_output_tokens: int,
    turn_cost_usd: Decimal,
    new_context_tokens: int,
    context_window: int,
    sat_pct: float,
    last_provider: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    auth = prepared.auth
    user_msg_id = uuid7()
    assistant_msg_id = uuid7()
    total_tokens = turn_input_tokens + turn_output_tokens
    unit_cost = (
        (turn_cost_usd / Decimal(total_tokens))
        if total_tokens > 0
        else Decimal("0")
    )
    next_title = (
        prepared.text[:60]
        if (prepared.thread.get("title") or "") == DEFAULT_TITLE
        else prepared.thread.get("title")
    )

    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into chat_messages (
                  id, tenant_id, thread_id, role, content, referenced_thread_ids, created_at
                ) values (%s, %s, %s, 'user', %s, %s::uuid[], now())
                """,
                (
                    user_msg_id,
                    auth.tenant_id,
                    prepared.thread_id,
                    prepared.text,
                    prepared.ref_ids,
                ),
            )
            cur.execute(
                """
                insert into chat_messages (
                  id, tenant_id, thread_id, role, content,
                  thinking_steps, tool_calls, ui_cards, ui_effects,
                  input_tokens, output_tokens, cost_usd, created_at
                ) values (
                  %s, %s, %s, 'assistant', %s,
                  %s, %s, %s, %s,
                  %s, %s, %s, now() + interval '1 microsecond'
                )
                """,
                (
                    assistant_msg_id,
                    auth.tenant_id,
                    prepared.thread_id,
                    final_text,
                    db.jsonb(thinking_steps),
                    db.jsonb(recorded_tool_calls),
                    db.jsonb(ui_cards),
                    db.jsonb(ui_effects),
                    turn_input_tokens,
                    turn_output_tokens,
                    turn_cost_usd,
                ),
            )
            cur.execute(
                """
                update chat_threads
                set
                  title = %s,
                  model = %s,
                  context_tokens = %s,
                  context_window_tokens = %s,
                  total_input_tokens = total_input_tokens + %s,
                  total_output_tokens = total_output_tokens + %s,
                  total_cost_usd = total_cost_usd + %s,
                  updated_at = now()
                where id = %s and tenant_id = %s
                returning *
                """,
                (
                    next_title,
                    prepared.active_model,
                    new_context_tokens,
                    context_window,
                    turn_input_tokens,
                    turn_output_tokens,
                    turn_cost_usd,
                    prepared.thread_id,
                    auth.tenant_id,
                ),
            )
            updated_thread = cur.fetchone()

        usage_meter.record(
            conn,
            UsageEvent(
                tenant_id=auth.tenant_id,
                provider=last_provider,
                meter_kind="chat_tokens",
                quantity=total_tokens,
                unit="token",
                source_type="chat_turn",
                source_id=assistant_msg_id,
                unit_cost_usd=unit_cost,
                raw_unit_cost_usd=unit_cost,
                metadata={
                    "thread_id": str(prepared.thread_id),
                    "model": prepared.active_model,
                    "input_tokens": turn_input_tokens,
                    "output_tokens": turn_output_tokens,
                    "context_tokens": new_context_tokens,
                    "saturation_pct": sat_pct,
                },
            ),
        )
        usage_meter.record_compute(
            conn,
            tenant_id=auth.tenant_id,
            source_id=assistant_msg_id,
            duration_seconds=time.monotonic() - prepared.started_at,
            memory_gb=_api_lambda_memory_gb(),
            metadata={
                "thread_id": str(prepared.thread_id),
                "model": prepared.active_model,
                "origin": "chat_turn",
            },
        )

    serialized_assistant = message_dict(
        {
            "id": assistant_msg_id,
            "tenant_id": auth.tenant_id,
            "thread_id": prepared.thread_id,
            "role": "assistant",
            "content": final_text,
            "thinking_steps": thinking_steps,
            "tool_calls": recorded_tool_calls,
            "ui_cards": ui_cards,
            "ui_effects": ui_effects,
            "referenced_thread_ids": [],
            "input_tokens": turn_input_tokens,
            "output_tokens": turn_output_tokens,
            "cost_usd": turn_cost_usd,
        },
    )
    return serialized_assistant, thread_dict(updated_thread)


def stream_chat_turn(prepared: PreparedChatTurn) -> Iterator[dict[str, Any]]:
    """Run the LLM/tool loop and persist user + assistant rows atomically on completion."""
    llm_messages = list(prepared.initial_messages)
    budget_s = _turn_budget_seconds()

    turn_input_tokens = 0
    turn_output_tokens = 0
    turn_cost_usd = Decimal("0")
    last_context_tokens = 0
    last_provider = "unknown"

    thinking_steps: list[dict[str, Any]] = []
    recorded_tool_calls: list[dict[str, Any]] = []
    ui_cards: list[dict[str, Any]] = []
    effects_acc = UiEffectsAccumulator()
    saw_force_required = False
    final_text = ""

    for iteration in range(MAX_TOOL_ITERATIONS):
        over_budget = (
            budget_s is not None
            and iteration > 0
            and (time.monotonic() - prepared.started_at) >= budget_s
        )
        active_tools = None if over_budget else prepared.tools

        resp = prepared.active_provider.invoke(
            llm.LlmRequest(
                model=prepared.active_model,
                system=prepared.system_prompt,
                messages=llm_messages,
                tools=active_tools,
                metadata=_request_metadata(prepared, force_required=saw_force_required),
            ),
        )

        turn_input_tokens += resp.input_tokens
        turn_output_tokens += resp.output_tokens
        turn_cost_usd += resp.cost_usd
        last_context_tokens = resp.input_tokens + resp.output_tokens
        last_provider = resp.provider

        if resp.thinking:
            thinking_steps.append({"text": resp.thinking})
            yield {"type": "thinking_delta", "text": resp.thinking}

        if resp.tool_calls and not over_budget:
            preamble_text = (resp.text or "").strip()
            if preamble_text and preamble_text != (resp.thinking or "").strip():
                thinking_steps.append({"text": preamble_text})
                yield {"type": "thinking_delta", "text": preamble_text}

            thinking_blocks, bedrock_reasoning_blocks = _extract_provider_reasoning_blocks(
                resp.raw,
            )
            llm_messages.append(
                {
                    "role": "assistant",
                    "content": resp.text or "",
                    "thinking_blocks": thinking_blocks,
                    "bedrock_reasoning_blocks": bedrock_reasoning_blocks,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in resp.tool_calls
                    ],
                },
            )

            for tc in resp.tool_calls:
                yield {
                    "type": "tool_call_start",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "arguments": tc.arguments,
                }

                tool_ok = True
                tool_result: Any = None
                try:
                    with db.connect(tenant_id=prepared.auth.tenant_id) as tool_conn:
                        tool_result = mcp_tools.call_mcp_tool(
                            tool_conn,
                            auth=prepared.auth,
                            name=tc.name,
                            arguments=tc.arguments,
                            record_usage=True,
                        )
                except Exception as exc:  # noqa: BLE001
                    tool_ok = False
                    tool_result = {"error": str(exc)}

                summary = tool_call_summary(
                    tc.name,
                    ok=tool_ok,
                    arguments=tc.arguments,
                    result=tool_result,
                )
                recorded_tool_calls.append(
                    {
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "arguments": tc.arguments,
                        "ok": tool_ok,
                        "summary": summary,
                    },
                )

                yield {
                    "type": "tool_call_result",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "ok": tool_ok,
                    "summary": summary,
                }

                if tool_ok:
                    if isinstance(tool_result, dict) and tool_result.get("force_required"):
                        saw_force_required = True
                    emitted_cards = effects_acc.record_tool_result(
                        tool_name=tc.name,
                        tool_arguments=tc.arguments,
                        tool_result=tool_result,
                        emit_cards=True,
                    )
                    for card in emitted_cards:
                        ui_cards.append(card)
                        yield {"type": "ui_card", "card": card}

                llm_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(tool_result, default=str),
                    },
                )
            continue

        final_text = (resp.text or "").strip()
        if final_text:
            yield {"type": "text_delta", "text": final_text}
        break

    if not final_text:
        summaries = [tc["summary"] for tc in recorded_tool_calls if tc.get("summary")]
        final_text = (
            f"Completed tool steps ({'; '.join(summaries)}), but reached the step limit before "
            "summarizing. Ask a follow-up to continue."
            if summaries
            else "No response generated. Please try again."
        )
        yield {"type": "text_delta", "text": final_text}

    context_window = llm.model_context_window_tokens(prepared.active_model)
    new_context_tokens = max(int(prepared.thread.get("context_tokens") or 0), last_context_tokens)
    sat_pct = saturation_pct(new_context_tokens, context_window)
    recommend_new_chat = sat_pct >= SATURATION_RECOMMEND_PCT

    ui_effects = effects_acc.to_dict()
    usage_snapshot = {
        "context_tokens": new_context_tokens,
        "context_window_tokens": context_window,
        "saturation_pct": sat_pct,
        "recommend_new_chat": recommend_new_chat,
        "input_tokens": turn_input_tokens,
        "output_tokens": turn_output_tokens,
        "cost_usd": float(turn_cost_usd),
    }

    serialized_assistant, serialized_thread = _persist_completed_turn(
        prepared=prepared,
        final_text=final_text,
        thinking_steps=thinking_steps,
        recorded_tool_calls=recorded_tool_calls,
        ui_cards=ui_cards,
        ui_effects=ui_effects,
        turn_input_tokens=turn_input_tokens,
        turn_output_tokens=turn_output_tokens,
        turn_cost_usd=turn_cost_usd,
        new_context_tokens=new_context_tokens,
        context_window=context_window,
        sat_pct=sat_pct,
        last_provider=last_provider,
    )

    yield {"type": "ui_effects", "effects": ui_effects}
    yield {"type": "usage_snapshot", "usage": usage_snapshot}
    yield {
        "type": "done",
        "message": serialized_assistant,
        "thread": serialized_thread,
    }


def iter_chat_turn_events(
    *,
    auth: AuthContext,
    thread_id: UUID,
    message: str,
    model: str | None = None,
    ui_context: dict[str, Any] | None = None,
    referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None,
    simulate_saturation: bool = False,
) -> Iterator[dict[str, Any]]:
    prepared = prepare_chat_turn(
        auth=auth,
        thread_id=thread_id,
        message=message,
        model=model,
        ui_context=ui_context,
        referenced_thread_ids=referenced_thread_ids,
        provider=provider,
        simulate_saturation=simulate_saturation,
    )
    yield from stream_chat_turn(prepared)


def run_prepared_chat_turn(prepared: PreparedChatTurn) -> dict[str, Any]:
    events = list(stream_chat_turn(prepared))
    done_evt = next(e for e in reversed(events) if e.get("type") == "done")
    ui_effects = next(
        (e["effects"] for e in events if e.get("type") == "ui_effects"),
        {},
    )
    usage_snapshot = next(
        (e["usage"] for e in events if e.get("type") == "usage_snapshot"),
        {},
    )
    return {
        "message": done_evt["message"],
        "thread": done_evt["thread"],
        "events": events,
        "ui_effects": ui_effects,
        "usage": usage_snapshot,
    }


def run_chat_turn(
    *,
    auth: AuthContext,
    thread_id: UUID,
    message: str,
    model: str | None = None,
    ui_context: dict[str, Any] | None = None,
    referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None,
    simulate_saturation: bool = False,
) -> dict[str, Any]:
    prepared = prepare_chat_turn(
        auth=auth,
        thread_id=thread_id,
        message=message,
        model=model,
        ui_context=ui_context,
        referenced_thread_ids=referenced_thread_ids,
        provider=provider,
        simulate_saturation=simulate_saturation,
    )
    return run_prepared_chat_turn(prepared)


def confirm_draft(
    conn: Any,
    *,
    auth: AuthContext,
    thread_id: UUID,
    message_id: UUID,
    card_id: str,
    decision: str,
) -> dict[str, Any]:
    if decision not in {"force", "cancel"}:
        raise ValueError("decision must be 'force' or 'cancel'")

    fetch_thread_row(conn, auth=auth, thread_id=thread_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_messages
            where id = %s and thread_id = %s and tenant_id = %s and role = 'assistant'
            """,
            (message_id, thread_id, auth.tenant_id),
        )
        msg_row = cur.fetchone()
    if not msg_row:
        raise LookupError(f"assistant message not found: {message_id}")

    ui_cards = list(msg_row.get("ui_cards") or [])
    card: dict[str, Any] | None = None
    for item in ui_cards:
        if (
            isinstance(item, dict)
            and item.get("id") == card_id
            and item.get("kind") == "sme_draft_review"
        ):
            card = item
            break
    if card is None:
        raise LookupError(f"draft review card not found: {card_id}")

    if card.get("status") != "pending":
        raise ValueError(f"draft card already {card.get('status')}")

    if decision == "cancel":
        card["status"] = "cancelled"
        with conn.cursor() as cur:
            cur.execute(
                """
                update chat_messages
                set ui_cards = %s
                where id = %s and tenant_id = %s
                """,
                (db.jsonb(ui_cards), message_id, auth.tenant_id),
            )
        return {
            "status": "cancelled",
            "card": card,
            "ui_effects": {"invalidate_keys": [], "affected_node_ids": []},
        }

    tool_name = str(card.get("tool") or "")
    forced_args = {**dict(card.get("arguments") or {}), "force": True}
    res = mcp_tools.call_mcp_tool(
        conn,
        auth=auth,
        name=tool_name,
        arguments=forced_args,
        record_usage=True,
    )

    card["status"] = "committed"
    card["commit_result"] = res

    effects_acc = UiEffectsAccumulator()
    effects_acc.record_tool_result(
        tool_name=tool_name,
        tool_arguments=forced_args,
        tool_result=res,
        emit_cards=False,
    )
    ui_effects = effects_acc.to_dict()

    with conn.cursor() as cur:
        cur.execute(
            """
            update chat_messages
            set ui_cards = %s
            where id = %s and tenant_id = %s
            """,
            (db.jsonb(ui_cards), message_id, auth.tenant_id),
        )
        cur.execute(
            """
            update chat_threads
            set updated_at = now()
            where id = %s and tenant_id = %s
            """,
            (thread_id, auth.tenant_id),
        )

    return {
        "status": "committed",
        "card": card,
        "result": res,
        "ui_effects": ui_effects,
    }


def _worker_request_metadata(
    *,
    ref_ids: list[UUID],
    simulate_saturation: bool,
    force_required: bool,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "include_thinking": True,
        "simulate_saturation": simulate_saturation,
        "force_required": force_required,
    }
    if ref_ids:
        meta["references"] = [str(rid) for rid in ref_ids]
    return meta


def _worker_usage_snapshot(
    *,
    active_model: str,
    thread: dict[str, Any],
    last_context_tokens: int,
    turn_input_tokens: int,
    turn_output_tokens: int,
    turn_cost_usd: Decimal,
) -> dict[str, Any]:
    context_window = llm.model_context_window_tokens(active_model)
    new_context_tokens = max(int(thread.get("context_tokens") or 0), last_context_tokens)
    sat_pct = saturation_pct(new_context_tokens, context_window)
    return {
        "context_tokens": new_context_tokens,
        "context_window_tokens": context_window,
        "saturation_pct": sat_pct,
        "recommend_new_chat": sat_pct >= SATURATION_RECOMMEND_PCT,
        "input_tokens": turn_input_tokens,
        "output_tokens": turn_output_tokens,
        "cost_usd": float(turn_cost_usd),
    }


def execute_queued_chat_turn(
    tenant_id: UUID,
    turn_id: UUID,
    worker_id: str = "worker",
    *,
    already_claimed: bool = False,
    provider: llm.LlmProvider | None = None,
) -> dict[str, Any]:
    with db.connect(tenant_id=tenant_id) as conn:
        if already_claimed:
            turn_row = get_chat_turn_row_for_worker(
                conn,
                tenant_id=tenant_id,
                turn_id=turn_id,
            )
            if not turn_row or turn_row.get("status") != "running":
                return {"status": "noop", "turn_id": str(turn_id)}
        else:
            turn_row = claim_chat_turn_by_id(
                conn,
                tenant_id=tenant_id,
                turn_id=turn_id,
                worker_id=worker_id,
            )
            if not turn_row:
                return {"status": "noop", "turn_id": str(turn_id)}

    thread_id = UUID(str(turn_row["thread_id"]))
    auth = AuthContext.from_snapshot(turn_row.get("auth_snapshot") or {})
    seq = int(turn_row.get("last_seq") or 0)
    started_at = time.monotonic()
    budget_s = _worker_turn_budget_seconds()

    thinking_steps: list[dict[str, Any]] = list(turn_row.get("thinking_steps") or [])
    recorded_tool_calls: list[dict[str, Any]] = list(turn_row.get("tool_calls") or [])
    ui_cards: list[dict[str, Any]] = list(turn_row.get("ui_cards") or [])
    effects_acc = UiEffectsAccumulator()

    pending_db_events: list[dict[str, Any]] = []
    last_flush_at = time.monotonic()
    streamed_text = str(turn_row.get("streamed_text") or "")

    turn_input_tokens = 0
    turn_output_tokens = 0
    turn_cost_usd = Decimal("0")
    last_context_tokens = 0
    last_provider = "unknown"
    saw_force_required = False
    cancelled = False
    final_text = ""
    active_model = str(turn_row.get("model") or "claude-sonnet-4-6")
    thread: dict[str, Any] = {}
    ref_ids: list[UUID] = []
    user_text = ""

    def flush_events(*, force: bool = False) -> None:
        nonlocal last_flush_at
        if not pending_db_events:
            return
        if not force and (
            time.monotonic() - last_flush_at
        ) < _DELTA_CHECKPOINT_INTERVAL_SECONDS:
            return
        checkpoint_usage = _worker_usage_snapshot(
            active_model=active_model,
            thread=thread,
            last_context_tokens=last_context_tokens,
            turn_input_tokens=turn_input_tokens,
            turn_output_tokens=turn_output_tokens,
            turn_cost_usd=turn_cost_usd,
        )
        with db.connect(tenant_id=tenant_id) as flush_conn:
            append_turn_events(
                flush_conn,
                tenant_id=tenant_id,
                turn_id=turn_id,
                events=pending_db_events,
                checkpoint={
                    "thinking_steps": thinking_steps,
                    "tool_calls": recorded_tool_calls,
                    "ui_cards": ui_cards,
                    "ui_effects": effects_acc.to_dict(),
                    "streamed_text": streamed_text,
                    "usage": checkpoint_usage,
                },
            )
        pending_db_events.clear()
        last_flush_at = time.monotonic()

    def emit(event: dict[str, Any], *, flush_db: bool = True) -> None:
        nonlocal seq
        seq += 1
        ev = {**event, "seq": seq, "turn_id": str(turn_id)}
        events_bus.publish_turn_events(tenant_id, thread_id, [ev])
        pending_db_events.append(ev)
        if flush_db:
            flush_events(force=True)
        else:
            flush_events(force=False)

    def check_cancelled() -> bool:
        with db.connect(tenant_id=tenant_id) as cancel_conn:
            return is_turn_cancel_requested(
                cancel_conn,
                tenant_id=tenant_id,
                turn_id=turn_id,
            )

    try:
        if turn_row.get("deterministic") and app_env() not in {"prod", "production"}:
            active_provider: llm.LlmProvider = provider or llm.LocalDeterministicProvider()
        else:
            active_provider = provider or llm.get_llm_provider()

        simulate_saturation = bool(turn_row.get("simulate_saturation"))
        ui_context = turn_row.get("ui_context") if isinstance(turn_row.get("ui_context"), dict) else {}
        ref_ids = [
            UUID(str(rid))
            for rid in (turn_row.get("referenced_thread_ids") or [])
            if rid
        ]

        with db.connect(tenant_id=tenant_id) as conn:
            thread = dict(fetch_thread_row(conn, auth=auth, thread_id=thread_id))
            active_model = resolve_chat_model(
                str(turn_row.get("model") or ""),
                fallback_model=str(thread.get("model") or "claude-sonnet-4-6"),
                provider=active_provider,
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select *
                    from chat_messages
                    where id = %s and tenant_id = %s
                    """,
                    (turn_row["user_message_id"], tenant_id),
                )
                user_msg = cur.fetchone()
            if not user_msg:
                raise LookupError(f"user message not found: {turn_row['user_message_id']}")
            user_text = str(user_msg.get("content") or "").strip()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select *
                    from chat_messages
                    where tenant_id = %s and thread_id = %s
                      and id <> %s
                      and created_at <= %s
                    order by created_at desc
                    limit %s
                    """,
                    (
                        tenant_id,
                        thread_id,
                        user_msg["id"],
                        user_msg["created_at"],
                        HISTORY_MESSAGE_LIMIT,
                    ),
                )
                history_rows = list(cur.fetchall() or [])
            history_rows.reverse()
            referenced_excerpt = summarize_referenced_threads(
                conn,
                auth=auth,
                referenced_thread_ids=ref_ids,
            )

        system_prompt = _build_system_prompt(
            auth=auth,
            ui_context=ui_context,
            referenced_excerpt=referenced_excerpt,
        )
        llm_messages: list[dict[str, Any]] = []
        append_history_to_llm_messages(llm_messages, history_rows)
        llm_messages.append({"role": "user", "content": user_text})
        tools = mcp_tools.list_mcp_tools(auth)

        for iteration in range(MAX_WORKER_TOOL_ITERATIONS):
            if check_cancelled():
                cancelled = True
                break

            over_budget = iteration > 0 and (time.monotonic() - started_at) >= budget_s
            active_tools = None if over_budget else tools

            iter_thinking_parts: list[str] = []
            iter_text_parts: list[str] = []
            resp: llm.LlmResponse | None = None

            req = llm.LlmRequest(
                model=active_model,
                system=system_prompt,
                messages=llm_messages,
                tools=active_tools,
                metadata=_worker_request_metadata(
                    ref_ids=ref_ids,
                    simulate_saturation=simulate_saturation,
                    force_required=saw_force_required,
                ),
            )

            for ev in _iter_provider_stream(active_provider, req):
                if ev.kind == "thinking_delta" and ev.text:
                    iter_thinking_parts.append(ev.text)
                    emit({"type": "thinking_delta", "text": ev.text}, flush_db=False)
                elif ev.kind == "text_delta" and ev.text:
                    iter_text_parts.append(ev.text)
                    emit({"type": "text_delta", "text": ev.text}, flush_db=False)
                elif ev.kind == "response":
                    resp = ev.response

            if resp is None:
                raise RuntimeError("LLM stream ended without a response event")

            turn_input_tokens += resp.input_tokens
            turn_output_tokens += resp.output_tokens
            turn_cost_usd += resp.cost_usd
            last_context_tokens = resp.input_tokens + resp.output_tokens
            last_provider = resp.provider

            if iter_thinking_parts:
                thinking_steps.append({"text": "".join(iter_thinking_parts)})
            elif resp.thinking:
                thinking_steps.append({"text": resp.thinking})
                emit({"type": "thinking_delta", "text": resp.thinking}, flush_db=False)

            if resp.tool_calls and not over_budget:
                preamble_text = (resp.text or "").strip()
                if preamble_text and preamble_text != (resp.thinking or "").strip():
                    if not iter_text_parts:
                        thinking_steps.append({"text": preamble_text})
                        emit(
                            {"type": "thinking_delta", "text": preamble_text},
                            flush_db=False,
                        )
                    else:
                        thinking_steps.append({"text": "".join(iter_text_parts)})

                thinking_blocks, bedrock_reasoning_blocks = _extract_provider_reasoning_blocks(
                    resp.raw,
                )
                llm_messages.append(
                    {
                        "role": "assistant",
                        "content": resp.text or "",
                        "thinking_blocks": thinking_blocks,
                        "bedrock_reasoning_blocks": bedrock_reasoning_blocks,
                        "tool_calls": [
                            {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                            for tc in resp.tool_calls
                        ],
                    },
                )

                for tc in resp.tool_calls:
                    if check_cancelled():
                        cancelled = True
                        break

                    emit(
                        {
                            "type": "tool_call_start",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                        },
                        flush_db=True,
                    )

                    tool_ok = True
                    tool_result: Any = None
                    try:
                        with db.connect(tenant_id=tenant_id) as tool_conn:
                            tool_result = mcp_tools.call_mcp_tool(
                                tool_conn,
                                auth=auth,
                                name=tc.name,
                                arguments=tc.arguments,
                                record_usage=True,
                            )
                    except Exception as exc:  # noqa: BLE001
                        tool_ok = False
                        tool_result = {"error": str(exc)}

                    summary = tool_call_summary(
                        tc.name,
                        ok=tool_ok,
                        arguments=tc.arguments,
                        result=tool_result,
                    )
                    recorded_tool_calls.append(
                        {
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                            "ok": tool_ok,
                            "summary": summary,
                        },
                    )
                    emit(
                        {
                            "type": "tool_call_result",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "ok": tool_ok,
                            "summary": summary,
                        },
                        flush_db=True,
                    )

                    if tool_ok:
                        if isinstance(tool_result, dict) and tool_result.get("force_required"):
                            saw_force_required = True
                        emitted_cards = effects_acc.record_tool_result(
                            tool_name=tc.name,
                            tool_arguments=tc.arguments,
                            tool_result=tool_result,
                            emit_cards=True,
                        )
                        for card in emitted_cards:
                            ui_cards.append(card)
                            emit({"type": "ui_card", "card": card}, flush_db=True)

                    llm_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(tool_result, default=str),
                        },
                    )

                if cancelled:
                    break
                continue

            if iter_text_parts:
                final_text = "".join(iter_text_parts).strip()
            else:
                final_text = (resp.text or "").strip()
                if final_text:
                    emit({"type": "text_delta", "text": final_text}, flush_db=False)
            streamed_text = final_text
            break

        if not cancelled and not final_text:
            summaries = [tc["summary"] for tc in recorded_tool_calls if tc.get("summary")]
            final_text = (
                f"Completed tool steps ({'; '.join(summaries)}), but reached the step limit before "
                "summarizing. Ask a follow-up to continue."
                if summaries
                else "No response generated. Please try again."
            )
            streamed_text = final_text
            emit({"type": "text_delta", "text": final_text}, flush_db=False)

        ui_effects = effects_acc.to_dict()
        usage_snapshot = _worker_usage_snapshot(
            active_model=active_model,
            thread=thread,
            last_context_tokens=last_context_tokens,
            turn_input_tokens=turn_input_tokens,
            turn_output_tokens=turn_output_tokens,
            turn_cost_usd=turn_cost_usd,
        )
        final_status = "cancelled" if cancelled else "succeeded"

        assistant_msg_id = uuid7()
        total_tokens = turn_input_tokens + turn_output_tokens
        unit_cost = (
            (turn_cost_usd / Decimal(total_tokens))
            if total_tokens > 0
            else Decimal("0")
        )
        next_title = (
            user_text[:60]
            if (thread.get("title") or "") == DEFAULT_TITLE
            else thread.get("title")
        )
        context_window = usage_snapshot["context_window_tokens"]
        new_context_tokens = usage_snapshot["context_tokens"]
        sat_pct = usage_snapshot["saturation_pct"]

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into chat_messages (
                      id, tenant_id, thread_id, role, content,
                      thinking_steps, tool_calls, ui_cards, ui_effects,
                      input_tokens, output_tokens, cost_usd, created_at
                    ) values (
                      %s, %s, %s, 'assistant', %s,
                      %s, %s, %s, %s,
                      %s, %s, %s, now() + interval '1 microsecond'
                    )
                    """,
                    (
                        assistant_msg_id,
                        tenant_id,
                        thread_id,
                        final_text,
                        db.jsonb(thinking_steps),
                        db.jsonb(recorded_tool_calls),
                        db.jsonb(ui_cards),
                        db.jsonb(ui_effects),
                        turn_input_tokens,
                        turn_output_tokens,
                        turn_cost_usd,
                    ),
                )
                cur.execute(
                    """
                    update chat_threads
                    set
                      title = %s,
                      model = %s,
                      context_tokens = %s,
                      context_window_tokens = %s,
                      total_input_tokens = total_input_tokens + %s,
                      total_output_tokens = total_output_tokens + %s,
                      total_cost_usd = total_cost_usd + %s,
                      updated_at = now()
                    where id = %s and tenant_id = %s
                    returning *
                    """,
                    (
                        next_title,
                        active_model,
                        new_context_tokens,
                        context_window,
                        turn_input_tokens,
                        turn_output_tokens,
                        turn_cost_usd,
                        thread_id,
                        tenant_id,
                    ),
                )
                updated_thread = cur.fetchone()

        with db.connect(tenant_id=tenant_id) as meter_conn:
            usage_meter.record(
                meter_conn,
                UsageEvent(
                    tenant_id=tenant_id,
                    provider=last_provider,
                    meter_kind="chat_tokens",
                    quantity=total_tokens,
                    unit="token",
                    source_type="chat_turn",
                    source_id=assistant_msg_id,
                    unit_cost_usd=unit_cost,
                    raw_unit_cost_usd=unit_cost,
                    metadata={
                        "thread_id": str(thread_id),
                        "model": active_model,
                        "input_tokens": turn_input_tokens,
                        "output_tokens": turn_output_tokens,
                        "context_tokens": new_context_tokens,
                        "saturation_pct": sat_pct,
                        "turn_id": str(turn_id),
                    },
                ),
            )
            usage_meter.record_compute(
                meter_conn,
                tenant_id=tenant_id,
                source_id=assistant_msg_id,
                duration_seconds=time.monotonic() - started_at,
                memory_gb=_worker_memory_gb(),
                metadata={
                    "thread_id": str(thread_id),
                    "model": active_model,
                    "origin": "chat_turn",
                    "turn_id": str(turn_id),
                },
            )

        flush_events(force=True)

        serialized_assistant = message_dict(
            {
                "id": assistant_msg_id,
                "tenant_id": tenant_id,
                "thread_id": thread_id,
                "role": "assistant",
                "content": final_text,
                "thinking_steps": thinking_steps,
                "tool_calls": recorded_tool_calls,
                "ui_cards": ui_cards,
                "ui_effects": ui_effects,
                "referenced_thread_ids": [],
                "input_tokens": turn_input_tokens,
                "output_tokens": turn_output_tokens,
                "cost_usd": turn_cost_usd,
            },
        )
        updated_thread_dict = thread_dict(updated_thread)

        if ui_effects:
            emit({"type": "ui_effects", "effects": ui_effects}, flush_db=True)
        emit({"type": "usage_snapshot", "usage": usage_snapshot}, flush_db=True)
        emit(
            {
                "type": "done",
                "status": final_status,
                "cancelled": cancelled,
                "message": serialized_assistant,
                "thread": updated_thread_dict,
            },
            flush_db=True,
        )

        with db.connect(tenant_id=tenant_id) as complete_conn:
            complete_chat_turn(
                complete_conn,
                tenant_id=tenant_id,
                turn_id=turn_id,
                status=final_status,
                assistant_message_id=assistant_msg_id,
                thinking_steps=thinking_steps,
                tool_calls=recorded_tool_calls,
                ui_cards=ui_cards,
                ui_effects=ui_effects,
                streamed_text=streamed_text,
                usage=usage_snapshot,
                last_seq=seq,
            )

        return {
            "status": final_status,
            "turn_id": str(turn_id),
            "message_id": str(assistant_msg_id),
            "last_seq": seq,
        }

    except Exception as exc:  # noqa: BLE001
        error_ref = uuid7()
        logger.exception(
            "execute_queued_chat_turn failed turn_id=%s ref=%s",
            turn_id,
            error_ref,
        )
        if app_env() in {"prod", "production"}:
            detail = f"Chat turn failed (ref {error_ref})"
        else:
            detail = str(exc)
        flush_events(force=True)
        emit({"type": "error", "detail": detail}, flush_db=True)
        with db.connect(tenant_id=tenant_id) as conn:
            fail_chat_turn(
                conn,
                tenant_id=tenant_id,
                turn_id=turn_id,
                error_detail=detail,
                last_seq=seq,
                thinking_steps=thinking_steps,
                tool_calls=recorded_tool_calls,
                ui_cards=ui_cards,
                ui_effects=effects_acc.to_dict(),
                streamed_text=streamed_text,
                usage=_worker_usage_snapshot(
                    active_model=active_model,
                    thread=thread,
                    last_context_tokens=last_context_tokens,
                    turn_input_tokens=turn_input_tokens,
                    turn_output_tokens=turn_output_tokens,
                    turn_cost_usd=turn_cost_usd,
                )
                if thread
                else {},
            )
        return {"status": "failed", "turn_id": str(turn_id), "error": detail}
