"""Chat turn preparation, streaming tool loop, atomic persistence, and SME draft confirm."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import db, llm, mcp_tools
from aiorg.auth import AuthContext, app_env
from aiorg.chat.effects import UiEffectsAccumulator, tool_call_summary
from aiorg.chat.prompt import _build_system_prompt, append_history_to_llm_messages
from aiorg.chat.store import (
    DEFAULT_TITLE,
    HISTORY_MESSAGE_LIMIT,
    SATURATION_RECOMMEND_PCT,
    fetch_thread_row,
    load_recent_messages,
    message_dict,
    resolve_chat_model,
    saturation_pct,
    summarize_referenced_threads,
    thread_dict,
)
from aiorg.metering import UsageEvent, usage_meter
from aiorg.uuid7 import uuid7

MAX_TOOL_ITERATIONS = 8
_PROD_DEFAULT_TURN_BUDGET_SECONDS = 24.0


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
