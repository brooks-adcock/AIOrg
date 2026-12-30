from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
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
    TITLE_MAX_LEN,
    append_turn_events,
    bootstrap_worker_turn,
    claim_chat_turn_by_id,
    fail_chat_turn_atomic,
    fetch_thread_row,
    finalize_chat_turn_atomic,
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
_FALLBACK_TEXT = (
    "Completed tool steps ({s}), but reached the step limit before summarizing. "
    "Ask a follow-up to continue."
)

def _turn_budget_seconds() -> float | None:
    raw = os.environ.get("CHAT_TURN_BUDGET_SECONDS", "").strip()
    if raw:
        val = float(raw)
        return val if val > 0 else None
    return _PROD_DEFAULT_TURN_BUDGET_SECONDS if app_env() in {"prod", "production"} else None

def _lambda_memory_gb(*, prod_default: Decimal, local_default: Decimal) -> Decimal:
    raw_mb = os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "").strip()
    if raw_mb:
        try:
            mb = Decimal(raw_mb)
            if mb > 0:
                return (mb / Decimal("1024")).quantize(Decimal("0.01"))
        except Exception:
            pass
    return prod_default if app_env() in {"prod", "production"} else local_default

def _worker_turn_budget_seconds() -> float:
    raw = os.environ.get("CHAT_WORKER_TURN_BUDGET_SECONDS", "").strip()
    if raw:
        val = float(raw)
        return val if val > 0 else _WORKER_DEFAULT_TURN_BUDGET_SECONDS
    return _WORKER_DEFAULT_TURN_BUDGET_SECONDS

def _iter_provider_stream(provider: Any, request: llm.LlmRequest) -> Iterator[llm.LlmStreamEvent]:
    inst = getattr(provider, "__dict__", {})
    if "invoke" in inst and "invoke_stream" not in inst:
        yield from llm._default_invoke_stream(provider, request)
        return
    stream_fn = getattr(provider, "invoke_stream", None)
    yield from (stream_fn(request) if callable(stream_fn) else llm._default_invoke_stream(provider, request))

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

@dataclass
class _TurnLoopState:
    llm_messages: list[dict[str, Any]]
    thinking_steps: list[dict[str, Any]] = field(default_factory=list)
    recorded_tool_calls: list[dict[str, Any]] = field(default_factory=list)
    ui_cards: list[dict[str, Any]] = field(default_factory=list)
    effects_acc: UiEffectsAccumulator = field(default_factory=UiEffectsAccumulator)
    saw_force_required: bool = False
    final_text: str = ""
    cancelled: bool = False
    turn_input_tokens: int = 0
    turn_output_tokens: int = 0
    turn_cost_usd: Decimal = field(default_factory=lambda: Decimal("0"))
    last_context_tokens: int = 0
    last_provider: str = "unknown"

def _extract_provider_reasoning_blocks(raw: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_payload = raw if isinstance(raw, dict) else {}
    thinking_blocks = [
        b for b in (raw_payload.get("content") or [])
        if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking")
    ]
    bedrock_reasoning_blocks = [
        b for b in (((raw_payload.get("output") or {}).get("message") or {}).get("content") or [])
        if isinstance(b, dict) and "reasoningContent" in b
    ]
    return thinking_blocks, bedrock_reasoning_blocks

def _emit_preamble_as_thinking(state: _TurnLoopState, preamble_text: str) -> Iterator[dict[str, Any]]:
    if not preamble_text:
        return
    state.thinking_steps.append({"text": preamble_text})
    yield {"type": "thinking_delta", "text": preamble_text}

def _run_tool_iteration(
    state: _TurnLoopState,
    *,
    auth: AuthContext,
    resp: llm.LlmResponse,
    check_cancelled: Callable[[], bool] | None,
) -> Iterator[dict[str, Any]]:
    thinking_blocks, bedrock_blocks = _extract_provider_reasoning_blocks(resp.raw)
    state.llm_messages.append({
        "role": "assistant",
        "content": resp.text or "",
        "thinking_blocks": thinking_blocks,
        "bedrock_reasoning_blocks": bedrock_blocks,
        "tool_calls": [
            {"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in resp.tool_calls
        ],
    })
    for tc in resp.tool_calls:
        if check_cancelled and check_cancelled():
            state.cancelled = True
            return
        yield {
            "type": "tool_call_start",
            "tool_call_id": tc.id, "name": tc.name, "arguments": tc.arguments,
        }
        tool_ok, tool_result = True, None
        try:
            with db.connect(tenant_id=auth.tenant_id) as tool_conn:
                tool_result = mcp_tools.call_mcp_tool(
                    tool_conn, auth=auth, name=tc.name, arguments=tc.arguments, record_usage=True,
                )
        except Exception as exc:  # noqa: BLE001
            tool_ok, tool_result = False, {"error": str(exc)}
        summary = tool_call_summary(tc.name, ok=tool_ok, arguments=tc.arguments, result=tool_result)
        state.recorded_tool_calls.append({
            "tool_call_id": tc.id, "name": tc.name, "arguments": tc.arguments,
            "ok": tool_ok, "summary": summary,
        })
        yield {
            "type": "tool_call_result",
            "tool_call_id": tc.id, "name": tc.name, "ok": tool_ok, "summary": summary,
        }
        if tool_ok:
            if isinstance(tool_result, dict) and tool_result.get("force_required"):
                state.saw_force_required = True
            for card in state.effects_acc.record_tool_result(
                tool_name=tc.name, tool_arguments=tc.arguments, tool_result=tool_result, emit_cards=True,
            ):
                state.ui_cards.append(card)
                yield {"type": "ui_card", "card": card}
        state.llm_messages.append({
            "role": "tool", "tool_call_id": tc.id, "name": tc.name,
            "content": json.dumps(tool_result, default=str),
        })

def _run_turn_loop(
    state: _TurnLoopState,
    *,
    auth: AuthContext,
    active_model: str,
    system_prompt: str,
    active_provider: llm.LlmProvider,
    tools: list[dict[str, Any]],
    ref_ids: list[UUID],
    simulate_saturation: bool,
    started_at: float,
    max_iterations: int,
    budget_s: float | None,
    check_cancelled: Callable[[], bool] | None = None,
) -> Iterator[dict[str, Any]]:
    for iteration in range(max_iterations):
        if check_cancelled and check_cancelled():
            state.cancelled = True
            break
        over_budget = budget_s is not None and iteration > 0 and (time.monotonic() - started_at) >= budget_s
        req = llm.LlmRequest(
            model=active_model,
            system=system_prompt,
            messages=state.llm_messages,
            tools=None if over_budget else tools,
            metadata={
                "include_thinking": True,
                "simulate_saturation": simulate_saturation,
                "force_required": state.saw_force_required,
                **({"references": [str(rid) for rid in ref_ids]} if ref_ids else {}),
            },
        )
        can_stream_text = not req.tools
        iter_thinking_parts: list[str] = []
        iter_text_parts: list[str] = []
        resp: llm.LlmResponse | None = None
        for ev in _iter_provider_stream(active_provider, req):
            if ev.kind == "thinking_delta" and ev.text:
                iter_thinking_parts.append(ev.text)
                yield {"type": "thinking_delta", "text": ev.text}
            elif ev.kind == "text_delta" and ev.text:
                iter_text_parts.append(ev.text)
                if can_stream_text:
                    yield {"type": "text_delta", "text": ev.text}
            elif ev.kind == "response":
                resp = ev.response
        if resp is None:
            raise RuntimeError("LLM stream ended without a response event")
        state.turn_input_tokens += resp.input_tokens
        state.turn_output_tokens += resp.output_tokens
        state.turn_cost_usd += resp.cost_usd
        state.last_context_tokens = resp.input_tokens + resp.output_tokens
        state.last_provider = resp.provider
        if iter_thinking_parts:
            state.thinking_steps.append({"text": "".join(iter_thinking_parts)})
        elif resp.thinking:
            state.thinking_steps.append({"text": resp.thinking})
            yield {"type": "thinking_delta", "text": resp.thinking}
        if resp.tool_calls and not over_budget:
            preamble = ("".join(iter_text_parts) or resp.text or "").strip()
            if preamble and preamble != (resp.thinking or "").strip():
                yield from _emit_preamble_as_thinking(state, preamble)
            yield from _run_tool_iteration(state, auth=auth, resp=resp, check_cancelled=check_cancelled)
            if state.cancelled:
                break
            continue
        if iter_text_parts:
            chunk = "".join(iter_text_parts)
            state.final_text = chunk.strip()
            if chunk and not can_stream_text:
                yield {"type": "text_delta", "text": chunk}
        else:
            state.final_text = (resp.text or "").strip()
            if state.final_text:
                yield {"type": "text_delta", "text": state.final_text}
        break
    if not state.cancelled and not state.final_text:
        summaries = [tc["summary"] for tc in state.recorded_tool_calls if tc.get("summary")]
        state.final_text = (
            _FALLBACK_TEXT.format(s="; ".join(summaries)) if summaries
            else "No response generated. Please try again."
        )
        yield {"type": "text_delta", "text": state.final_text}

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

def _record_turn_usage(
    conn: Any,
    *,
    tenant_id: UUID,
    thread_id: UUID,
    assistant_msg_id: UUID,
    active_model: str,
    provider_name: str,
    turn_input_tokens: int,
    turn_output_tokens: int,
    turn_cost_usd: Decimal,
    new_context_tokens: int,
    sat_pct: float,
    duration_seconds: float,
    memory_gb: Decimal,
    turn_id: UUID | None = None,
) -> None:
    total_tokens = turn_input_tokens + turn_output_tokens
    unit_cost = (turn_cost_usd / Decimal(total_tokens)) if total_tokens > 0 else Decimal("0")
    meta: dict[str, Any] = {
        "thread_id": str(thread_id),
        "model": active_model,
        "input_tokens": turn_input_tokens,
        "output_tokens": turn_output_tokens,
        "context_tokens": new_context_tokens,
        "saturation_pct": sat_pct,
    }
    if turn_id is not None:
        meta["turn_id"] = str(turn_id)
    usage_meter.record(conn, UsageEvent(
        tenant_id=tenant_id, provider=provider_name, meter_kind="chat_tokens", quantity=total_tokens,
        unit="token", source_type="chat_turn", source_id=assistant_msg_id,
        unit_cost_usd=unit_cost, raw_unit_cost_usd=unit_cost, metadata=meta,
    ))
    compute_meta: dict[str, Any] = {
        "thread_id": str(thread_id), "model": active_model, "origin": "chat_turn",
        **({"turn_id": str(turn_id)} if turn_id is not None else {}),
    }
    usage_meter.record_compute(
        conn, tenant_id=tenant_id, source_id=assistant_msg_id,
        duration_seconds=duration_seconds, memory_gb=memory_gb, metadata=compute_meta,
    )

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
            conn, tenant_id=auth.tenant_id, thread_id=thread_id, limit=HISTORY_MESSAGE_LIMIT,
        )
        referenced_excerpt = summarize_referenced_threads(
            conn, auth=auth, referenced_thread_ids=ref_ids,
        )
    llm_messages: list[dict[str, Any]] = []
    append_history_to_llm_messages(llm_messages, history)
    llm_messages.append({"role": "user", "content": text})
    return PreparedChatTurn(
        auth=auth, thread_id=thread_id, thread=thread, text=text, active_model=active_model,
        active_provider=active_provider,
        system_prompt=_build_system_prompt(
            auth=auth, ui_context=ui_context, referenced_excerpt=referenced_excerpt,
        ),
        initial_messages=llm_messages,
        tools=mcp_tools.list_mcp_tools(auth),
        ref_ids=ref_ids, simulate_saturation=simulate_saturation, started_at=turn_started,
    )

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
    user_msg_id, assistant_msg_id = uuid7(), uuid7()
    next_title = (
        prepared.text[:TITLE_MAX_LEN]
        if (prepared.thread.get("title") or "") == DEFAULT_TITLE
        else prepared.thread.get("title")
    )
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into chat_messages (id, tenant_id, thread_id, role, content, "
                "referenced_thread_ids, created_at) values (%s, %s, %s, 'user', %s, %s::uuid[], now())",
                (user_msg_id, auth.tenant_id, prepared.thread_id, prepared.text, prepared.ref_ids),
            )
            cur.execute(
                "insert into chat_messages (id, tenant_id, thread_id, role, content, thinking_steps, "
                "tool_calls, ui_cards, ui_effects, input_tokens, output_tokens, cost_usd, created_at) "
                "values (%s, %s, %s, 'assistant', %s, %s, %s, %s, %s, %s, %s, %s, "
                "now() + interval '1 microsecond')",
                (
                    assistant_msg_id, auth.tenant_id, prepared.thread_id, final_text,
                    db.jsonb(thinking_steps), db.jsonb(recorded_tool_calls), db.jsonb(ui_cards),
                    db.jsonb(ui_effects), turn_input_tokens, turn_output_tokens, turn_cost_usd,
                ),
            )
            cur.execute(
                "update chat_threads set title = %s, model = %s, context_tokens = %s, "
                "context_window_tokens = %s, total_input_tokens = total_input_tokens + %s, "
                "total_output_tokens = total_output_tokens + %s, total_cost_usd = total_cost_usd + %s, "
                "updated_at = now() where id = %s and tenant_id = %s returning *",
                (
                    next_title, prepared.active_model, new_context_tokens, context_window,
                    turn_input_tokens, turn_output_tokens, turn_cost_usd,
                    prepared.thread_id, auth.tenant_id,
                ),
            )
            updated_thread = cur.fetchone()
        _record_turn_usage(
            conn,
            tenant_id=auth.tenant_id,
            thread_id=prepared.thread_id,
            assistant_msg_id=assistant_msg_id,
            active_model=prepared.active_model,
            provider_name=last_provider,
            turn_input_tokens=turn_input_tokens,
            turn_output_tokens=turn_output_tokens,
            turn_cost_usd=turn_cost_usd,
            new_context_tokens=new_context_tokens,
            sat_pct=sat_pct,
            duration_seconds=time.monotonic() - prepared.started_at,
            memory_gb=_lambda_memory_gb(prod_default=Decimal("0.5"), local_default=Decimal("1.0")),
        )
    return message_dict({
        "id": assistant_msg_id, "tenant_id": auth.tenant_id, "thread_id": prepared.thread_id,
        "role": "assistant", "content": final_text, "thinking_steps": thinking_steps,
        "tool_calls": recorded_tool_calls, "ui_cards": ui_cards, "ui_effects": ui_effects,
        "referenced_thread_ids": [], "input_tokens": turn_input_tokens,
        "output_tokens": turn_output_tokens, "cost_usd": turn_cost_usd,
    }), thread_dict(updated_thread)

def stream_chat_turn(prepared: PreparedChatTurn) -> Iterator[dict[str, Any]]:
    state = _TurnLoopState(llm_messages=list(prepared.initial_messages))
    yield from _run_turn_loop(
        state, auth=prepared.auth, active_model=prepared.active_model,
        system_prompt=prepared.system_prompt, active_provider=prepared.active_provider,
        tools=prepared.tools, ref_ids=prepared.ref_ids,
        simulate_saturation=prepared.simulate_saturation, started_at=prepared.started_at,
        max_iterations=MAX_TOOL_ITERATIONS, budget_s=_turn_budget_seconds(),
    )
    usage_snapshot = _worker_usage_snapshot(
        active_model=prepared.active_model,
        thread=prepared.thread,
        last_context_tokens=state.last_context_tokens,
        turn_input_tokens=state.turn_input_tokens,
        turn_output_tokens=state.turn_output_tokens,
        turn_cost_usd=state.turn_cost_usd,
    )
    ui_effects = state.effects_acc.to_dict()
    serialized_assistant, serialized_thread = _persist_completed_turn(
        prepared=prepared, final_text=state.final_text, thinking_steps=state.thinking_steps,
        recorded_tool_calls=state.recorded_tool_calls, ui_cards=state.ui_cards, ui_effects=ui_effects,
        turn_input_tokens=state.turn_input_tokens, turn_output_tokens=state.turn_output_tokens,
        turn_cost_usd=state.turn_cost_usd,
        new_context_tokens=usage_snapshot["context_tokens"],
        context_window=usage_snapshot["context_window_tokens"],
        sat_pct=usage_snapshot["saturation_pct"], last_provider=state.last_provider,
    )
    yield {"type": "ui_effects", "effects": ui_effects}
    yield {"type": "usage_snapshot", "usage": usage_snapshot}
    yield {"type": "done", "message": serialized_assistant, "thread": serialized_thread}

def iter_chat_turn_events(
    *, auth: AuthContext, thread_id: UUID, message: str, model: str | None = None,
    ui_context: dict[str, Any] | None = None, referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None, simulate_saturation: bool = False,
) -> Iterator[dict[str, Any]]:
    yield from stream_chat_turn(prepare_chat_turn(
        auth=auth, thread_id=thread_id, message=message, model=model, ui_context=ui_context,
        referenced_thread_ids=referenced_thread_ids, provider=provider,
        simulate_saturation=simulate_saturation,
    ))

def run_prepared_chat_turn(prepared: PreparedChatTurn) -> dict[str, Any]:
    events = list(stream_chat_turn(prepared))
    done_evt = next(e for e in reversed(events) if e.get("type") == "done")
    return {
        "message": done_evt["message"],
        "thread": done_evt["thread"],
        "events": events,
        "ui_effects": next((e["effects"] for e in events if e.get("type") == "ui_effects"), {}),
        "usage": next((e["usage"] for e in events if e.get("type") == "usage_snapshot"), {}),
    }

def run_chat_turn(
    *, auth: AuthContext, thread_id: UUID, message: str, model: str | None = None,
    ui_context: dict[str, Any] | None = None, referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None, simulate_saturation: bool = False,
) -> dict[str, Any]:
    return run_prepared_chat_turn(prepare_chat_turn(
        auth=auth, thread_id=thread_id, message=message, model=model, ui_context=ui_context,
        referenced_thread_ids=referenced_thread_ids, provider=provider,
        simulate_saturation=simulate_saturation,
    ))

def confirm_draft(
    conn: Any, *, auth: AuthContext, thread_id: UUID, message_id: UUID, card_id: str, decision: str,
) -> dict[str, Any]:
    if decision not in {"force", "cancel"}:
        raise ValueError("decision must be 'force' or 'cancel'")
    fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            "select * from chat_messages where id = %s and thread_id = %s and tenant_id = %s "
            "and role = 'assistant'",
            (message_id, thread_id, auth.tenant_id),
        )
        msg_row = cur.fetchone()
    if not msg_row:
        raise LookupError(f"assistant message not found: {message_id}")
    ui_cards = list(msg_row.get("ui_cards") or [])
    card = next(
        (c for c in ui_cards if isinstance(c, dict) and c.get("id") == card_id
         and c.get("kind") == "sme_draft_review"), None,
    )
    if card is None:
        raise LookupError(f"draft review card not found: {card_id}")
    if card.get("status") != "pending":
        raise ValueError(f"draft card already {card.get('status')}")
    if decision == "cancel":
        card["status"] = "cancelled"
        with conn.cursor() as cur:
            cur.execute(
                "update chat_messages set ui_cards = %s where id = %s and tenant_id = %s",
                (db.jsonb(ui_cards), message_id, auth.tenant_id),
            )
        return {
            "status": "cancelled", "card": card,
            "ui_effects": {"invalidate_keys": [], "affected_node_ids": []},
        }
    tool_name = str(card.get("tool") or "")
    forced_args = {**dict(card.get("arguments") or {}), "force": True}
    res = mcp_tools.call_mcp_tool(
        conn, auth=auth, name=tool_name, arguments=forced_args, record_usage=True,
    )
    card["status"] = "committed"
    card["commit_result"] = res
    effects_acc = UiEffectsAccumulator()
    effects_acc.record_tool_result(
        tool_name=tool_name, tool_arguments=forced_args, tool_result=res, emit_cards=False,
    )
    ui_effects = effects_acc.to_dict()
    with conn.cursor() as cur:
        cur.execute(
            "update chat_messages set ui_cards = %s where id = %s and tenant_id = %s",
            (db.jsonb(ui_cards), message_id, auth.tenant_id),
        )
        cur.execute(
            "update chat_threads set updated_at = now() where id = %s and tenant_id = %s",
            (thread_id, auth.tenant_id),
        )
    return {"status": "committed", "card": card, "result": res, "ui_effects": ui_effects}

class _TurnEventBuffer:
    def __init__(
        self, *, tenant_id: UUID, thread_id: UUID, turn_id: UUID, initial_seq: int = 0,
        flush_interval_seconds: float = _DELTA_CHECKPOINT_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        persist_fn: Callable[[list[dict[str, Any]]], None] | None = None,
        publish_fn: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self._tenant_id, self._thread_id, self._turn_id = tenant_id, thread_id, turn_id
        self._seq, self._pending = int(initial_seq), []
        self._flush_interval_seconds, self._clock = flush_interval_seconds, clock
        self._last_flush_at = self._clock()
        self._persist_fn = persist_fn or self._default_persist
        self._publish_fn = publish_fn or self._default_publish

    @property
    def last_seq(self) -> int:
        return self._seq

    @property
    def pending(self) -> list[dict[str, Any]]:
        return self._pending

    def _default_persist(self, batch: list[dict[str, Any]]) -> None:
        with db.connect(tenant_id=self._tenant_id) as flush_conn:
            append_turn_events(flush_conn, tenant_id=self._tenant_id, turn_id=self._turn_id, events=batch)

    def _default_publish(self, batch: list[dict[str, Any]]) -> None:
        events_bus.publish_turn_events(self._tenant_id, self._thread_id, batch)

    def emit(self, event: dict[str, Any], *, force_flush: bool = False) -> None:
        ev_type = event.get("type")
        if (not force_flush and ev_type in {"thinking_delta", "text_delta"} and self._pending
                and self._pending[-1].get("type") == ev_type):
            self._pending[-1]["text"] = f"{self._pending[-1].get('text') or ''}{event.get('text') or ''}"
        else:
            self._seq += 1
            self._pending.append({**event, "seq": self._seq, "turn_id": str(self._turn_id)})
        self.flush(force=force_flush)

    def flush(self, *, force: bool = False) -> list[dict[str, Any]]:
        if not self._pending:
            return []
        if not force and (self._clock() - self._last_flush_at) < self._flush_interval_seconds:
            return []
        batch = list(self._pending)
        self._pending.clear()
        self._persist_fn(batch)
        self._publish_fn(batch)
        self._last_flush_at = self._clock()
        return batch

    def drain(self) -> list[dict[str, Any]]:
        batch = list(self._pending)
        self._pending.clear()
        return batch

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
            turn_row = get_chat_turn_row_for_worker(conn, tenant_id=tenant_id, turn_id=turn_id)
            if not turn_row or turn_row.get("status") != "running":
                return {"status": "noop", "turn_id": str(turn_id)}
        else:
            turn_row = claim_chat_turn_by_id(
                conn, tenant_id=tenant_id, turn_id=turn_id, worker_id=worker_id,
            )
            if not turn_row:
                return {"status": "noop", "turn_id": str(turn_id)}
    thread_id = UUID(str(turn_row["thread_id"]))
    auth = AuthContext.from_snapshot(turn_row.get("auth_snapshot") or {})
    started_at = time.monotonic()
    buf = _TurnEventBuffer(
        tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
        initial_seq=int(turn_row.get("last_seq") or 0),
    )
    state = _TurnLoopState(llm_messages=[])
    thread: dict[str, Any] = {}
    active_model = ""
    user_text = ""

    def check_cancelled() -> bool:
        with db.connect(tenant_id=tenant_id) as cancel_conn:
            return is_turn_cancel_requested(cancel_conn, tenant_id=tenant_id, turn_id=turn_id)

    try:
        if turn_row.get("deterministic") and app_env() not in {"prod", "production"}:
            active_provider: llm.LlmProvider = provider or llm.LocalDeterministicProvider()
        else:
            active_provider = provider or llm.get_llm_provider()
        with db.connect(tenant_id=tenant_id) as conn:
            boot = bootstrap_worker_turn(
                conn, tenant_id=tenant_id, auth=auth, turn_row=turn_row,
                thread_id=thread_id, active_provider=active_provider,
            )
        thread, active_model, user_text = boot.thread, boot.active_model, boot.user_text
        state.llm_messages = boot.llm_messages
        for event in _run_turn_loop(
            state, auth=auth, active_model=active_model, system_prompt=boot.system_prompt,
            active_provider=active_provider, tools=boot.tools, ref_ids=boot.ref_ids,
            simulate_saturation=boot.simulate_saturation, started_at=started_at,
            max_iterations=MAX_WORKER_TOOL_ITERATIONS, budget_s=_worker_turn_budget_seconds(),
            check_cancelled=check_cancelled,
        ):
            buf.emit(event, force_flush=event.get("type") in {"tool_call_start", "tool_call_result", "ui_card"})
        ui_effects = state.effects_acc.to_dict()
        usage_snapshot = _worker_usage_snapshot(
            active_model=active_model, thread=thread, last_context_tokens=state.last_context_tokens,
            turn_input_tokens=state.turn_input_tokens, turn_output_tokens=state.turn_output_tokens,
            turn_cost_usd=state.turn_cost_usd,
        )
        final_status = "cancelled" if state.cancelled else "succeeded"
        assistant_msg_id = uuid7()
        next_title = (
            user_text[:TITLE_MAX_LEN]
            if (thread.get("title") or "") == DEFAULT_TITLE else thread.get("title")
        )
        with db.connect(tenant_id=tenant_id) as conn:
            _, _, final_seq = finalize_chat_turn_atomic(
                conn, tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
                assistant_msg_id=assistant_msg_id, final_status=final_status, next_title=next_title,
                active_model=active_model, final_text=state.final_text,
                thinking_steps=state.thinking_steps, recorded_tool_calls=state.recorded_tool_calls,
                ui_cards=state.ui_cards, ui_effects=ui_effects,
                turn_input_tokens=state.turn_input_tokens, turn_output_tokens=state.turn_output_tokens,
                turn_cost_usd=state.turn_cost_usd, new_context_tokens=usage_snapshot["context_tokens"],
                context_window=usage_snapshot["context_window_tokens"],
                pending_events=buf.drain(), last_seq=buf.last_seq,
                usage_snapshot=usage_snapshot, cancelled=state.cancelled,
            )
        try:
            with db.connect(tenant_id=tenant_id) as meter_conn:
                _record_turn_usage(
                    meter_conn, tenant_id=tenant_id, thread_id=thread_id, assistant_msg_id=assistant_msg_id,
                    active_model=active_model, provider_name=state.last_provider,
                    turn_input_tokens=state.turn_input_tokens, turn_output_tokens=state.turn_output_tokens,
                    turn_cost_usd=state.turn_cost_usd, new_context_tokens=usage_snapshot["context_tokens"],
                    sat_pct=usage_snapshot["saturation_pct"], duration_seconds=time.monotonic() - started_at,
                    memory_gb=_lambda_memory_gb(prod_default=Decimal("1.0"), local_default=Decimal("1.0")),
                    turn_id=turn_id,
                )
        except Exception:
            logger.exception("post-commit metering failed for turn_id=%s", turn_id)
        return {
            "status": final_status, "turn_id": str(turn_id),
            "message_id": str(assistant_msg_id), "last_seq": final_seq,
        }
    except Exception as exc:  # noqa: BLE001
        error_ref = uuid7()
        logger.exception("execute_queued_chat_turn failed turn_id=%s ref=%s", turn_id, error_ref)
        detail = (
            f"Chat turn failed (ref {error_ref})"
            if app_env() in {"prod", "production"} else str(exc)
        )
        with db.connect(tenant_id=tenant_id) as conn:
            fail_chat_turn_atomic(
                conn, tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id, error_detail=detail,
                pending_events=buf.drain(), last_seq=buf.last_seq,
            )
        return {"status": "failed", "turn_id": str(turn_id), "error": detail}
