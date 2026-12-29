"""Local deterministic provider and shared LiteLLM stream helpers."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

from aiorg.llm.models import (
    MODEL_CATALOG,
    DeterministicStructuredHandler,
    LlmRequest,
    LlmResponse,
    LlmStreamEvent,
    LlmToolCall,
    _compute_cost,
    _default_invoke_stream,
    _model_spec,
    _try_parse_structured,
)


def _unwrap_converse_stream_event(
    event: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not isinstance(event, dict):
        return None, None
    if len(event) != 1:
        return event, None
    key, val = next(iter(event.items()))
    if key == "metadata" and isinstance(val, dict):
        usage = val.get("usage")
        return None, usage if isinstance(usage, dict) else None
    if key == "messageStop" and isinstance(val, dict):
        return {"stopReason": val.get("stopReason")}, None
    if key == "messageStart" and isinstance(val, dict):
        return {"messageStart": val}, None
    if key.startswith("contentBlock") and isinstance(val, dict):
        return dict(val), None
    return event, None


def _split_converse_reasoning_delta(chunk_data: dict[str, Any]) -> list[dict[str, Any]]:
    delta = chunk_data.get("delta") or {}
    reasoning = delta.get("reasoningContent")
    if not isinstance(reasoning, dict):
        return [chunk_data]
    keys = set(reasoning.keys())
    if keys <= {"text"} or keys <= {"signature"} or keys <= {"redactedContent"}:
        return [chunk_data]
    index = chunk_data.get("contentBlockIndex")
    pieces: list[dict[str, Any]] = []
    if "text" in reasoning:
        pieces.append(
            {
                "contentBlockIndex": index,
                "delta": {"reasoningContent": {"text": reasoning["text"]}},
            },
        )
    if "signature" in reasoning:
        pieces.append(
            {
                "contentBlockIndex": index,
                "delta": {"reasoningContent": {"signature": reasoning["signature"]}},
            },
        )
    if "redactedContent" in reasoning:
        pieces.append(
            {
                "contentBlockIndex": index,
                "delta": {"reasoningContent": {"redactedContent": reasoning["redactedContent"]}},
            },
        )
    return pieces or [chunk_data]


def _bedrock_content_from_litellm_message(message: Any) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    reasoning_text_parts: list[str] = []
    reasoning_signatures: list[str] = []

    def flush_reasoning_text() -> None:
        nonlocal reasoning_text_parts, reasoning_signatures
        if not reasoning_text_parts and not reasoning_signatures:
            return
        reasoning_text: dict[str, Any] = {"text": "".join(reasoning_text_parts)}
        signature = "".join(reasoning_signatures)
        if signature:
            reasoning_text["signature"] = signature
        content.append({"reasoningContent": {"reasoningText": reasoning_text}})
        reasoning_text_parts = []
        reasoning_signatures = []

    for block in message.thinking_blocks or ():
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "redacted_thinking":
            flush_reasoning_text()
            content.append(
                {"reasoningContent": {"redactedContent": block.get("data")}},
            )
        elif block_type == "thinking":
            thinking = block.get("thinking") or ""
            if thinking:
                reasoning_text_parts.append(str(thinking))
            signature = block.get("signature")
            if signature:
                reasoning_signatures.append(str(signature))

    flush_reasoning_text()

    text = message.content or ""
    if text:
        content.append({"text": text})

    for tool_call in message.tool_calls or ():
        fn = getattr(tool_call, "function", None) or {}
        if isinstance(tool_call, dict):
            fn = tool_call.get("function") or {}
            tool_id = tool_call.get("id", "")
            tool_name = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
        else:
            tool_id = getattr(tool_call, "id", "")
            tool_name = getattr(fn, "name", "") if fn else ""
            raw_args = getattr(fn, "arguments", "{}") if fn else "{}"
        try:
            parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
        except json.JSONDecodeError:
            parsed_args = {}
        if not isinstance(parsed_args, dict):
            parsed_args = {}
        content.append(
            {
                "toolUse": {
                    "toolUseId": tool_id,
                    "name": tool_name,
                    "input": parsed_args,
                },
            },
        )
    return content


def bedrock_raw_from_stream_builder(
    built: Any,
    *,
    stop_reason: str | None,
    usage: dict[str, Any],
) -> dict[str, Any]:
    message = built.choices[0].message
    content = _bedrock_content_from_litellm_message(message)
    usage_payload = dict(usage)
    if built.usage is not None:
        prompt_tokens = int(getattr(built.usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(built.usage, "completion_tokens", 0) or 0)
        if prompt_tokens and not usage_payload.get("inputTokens"):
            usage_payload["inputTokens"] = prompt_tokens
        if completion_tokens and not usage_payload.get("outputTokens"):
            usage_payload["outputTokens"] = completion_tokens
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": stop_reason,
        "usage": usage_payload,
    }


def yield_litellm_stream_deltas(
    stream: Iterator[Any],
    chunks: list[Any],
) -> Iterator[LlmStreamEvent]:
    for chunk in stream:
        chunks.append(chunk)
        choice = (chunk.choices or [None])[0]
        if choice is None:
            continue
        delta = choice.delta
        reasoning = getattr(delta, "reasoning_content", None)
        if reasoning:
            yield LlmStreamEvent(kind="thinking_delta", text=reasoning)
        content = getattr(delta, "content", None)
        if content:
            yield LlmStreamEvent(kind="text_delta", text=content)


def litellm_response_from_built(
    request: LlmRequest,
    built: Any,
    *,
    provider: str,
) -> LlmResponse:
    message = built.choices[0].message
    tool_calls: list[LlmToolCall] = []
    for tool_call in message.tool_calls or ():
        fn = getattr(tool_call, "function", None) or {}
        if isinstance(tool_call, dict):
            fn = tool_call.get("function") or {}
            tool_id = str(tool_call.get("id", ""))
            tool_name = str(fn.get("name", ""))
            raw_args = fn.get("arguments", "{}")
        else:
            tool_id = str(getattr(tool_call, "id", ""))
            tool_name = str(getattr(fn, "name", ""))
            raw_args = getattr(fn, "arguments", "{}")
        try:
            arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
        except json.JSONDecodeError:
            arguments = {}
        tool_calls.append(
            LlmToolCall(id=tool_id, name=tool_name, arguments=arguments if isinstance(arguments, dict) else {}),
        )

    thinking_parts: list[str] = []
    for block in message.thinking_blocks or ():
        if isinstance(block, dict) and block.get("type") == "thinking":
            part = block.get("thinking") or ""
            if part:
                thinking_parts.append(str(part))

    usage = built.usage
    input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
    output_tokens = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
    text = message.content or ""
    spec = _model_spec(request.model)
    finish_reason = built.choices[0].finish_reason
    return LlmResponse(
        text=text,
        model=request.model,
        provider=provider,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=_compute_cost(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            spec=spec,
        ),
        structured_output=_try_parse_structured(text, request.output_schema),
        raw=built.model_dump() if hasattr(built, "model_dump") else None,
        tool_calls=tuple(tool_calls),
        thinking="".join(thinking_parts),
        stop_reason=finish_reason,
    )


_DETERMINISTIC_STRUCTURED_HANDLERS: list[
    tuple[Callable[[LlmRequest], bool], DeterministicStructuredHandler]
] = []


def register_deterministic_structured_handler(
    predicate: Callable[[LlmRequest], bool],
    handler: DeterministicStructuredHandler,
) -> None:
    for existing_pred, _ in _DETERMINISTIC_STRUCTURED_HANDLERS:
        if existing_pred is predicate:
            return
    _DETERMINISTIC_STRUCTURED_HANDLERS.append((predicate, handler))


def _deterministic_output_entries(request: LlmRequest) -> list[dict[str, Any]]:
    targets = request.metadata.get("targets")
    if isinstance(targets, list) and targets:
        outputs: list[dict[str, Any]] = []
        for index, target in enumerate(targets):
            if not isinstance(target, dict):
                continue
            target_path = target.get("target_path") or target.get("path") or f"targets[{index}]"
            node_kind = target.get("node_kind") or "document"
            collection_mode = target.get("collection_mode")
            default_mode = (
                "append"
                if node_kind == "collection" and collection_mode == "append_only"
                else ("upsert" if node_kind == "collection" else "document")
            )
            outputs.append(
                {
                    "target_path": target_path,
                    "mode": target.get("mode") or default_mode,
                    "key": target.get("key") or f"deterministic-{index + 1}",
                    "title": target.get("title") or f"Deterministic title {index + 1}",
                    "properties": (
                        target.get("properties")
                        if isinstance(target.get("properties"), dict)
                        else {"status": "deterministic"}
                    ),
                    "markdown": target.get("markdown")
                    or f"Deterministic local content for {target_path}.",
                },
            )
        if outputs:
            return outputs
    return [
        {
            "target_path": str(request.metadata.get("target_path") or "output"),
            "mode": "document",
            "key": "default",
            "title": "Deterministic output",
            "properties": {"model": request.model},
            "markdown": "Deterministic local generation.",
        },
    ]


def _deterministic_structured_payload(request: LlmRequest) -> dict[str, Any]:
    schema = request.output_schema or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    if isinstance(props, dict) and "outputs" not in props:
        result: dict[str, Any] = {}
        for key, spec in props.items():
            kind = spec.get("type") if isinstance(spec, dict) else "string"
            if kind == "integer":
                result[key] = 1
            elif kind == "number":
                result[key] = 1.0
            elif kind == "boolean":
                result[key] = True
            elif kind == "array":
                result[key] = []
            elif kind == "object":
                result[key] = {}
            else:
                result[key] = f"Deterministic {key} ({request.model})"
        return result
    return {
        "change_summary": "Deterministic local update",
        "outputs": _deterministic_output_entries(request),
    }


def last_user_message_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content", "")
            return content if isinstance(content, str) else str(content)
    return ""


def _local_deterministic_tool_choice(
    last_user_lower: str,
    available: set[str],
) -> tuple[str, dict[str, Any]] | None:
    if (
        ("append_only" in last_user_lower or "customer accounts" in last_user_lower or "sme_context" in last_user_lower)
        and "mutate_context" in available
    ):
        return (
            "mutate_context",
            {
                "action": "create",
                "title": "Customer Accounts",
                "node_kind": "collection",
                "collection_mode": "append_only",
                "department": "sales",
            },
        )
    if (
        ("dashboard" in last_user_lower or "sme_agent" in last_user_lower or ("wire" in last_user_lower and "conversation" in last_user_lower))
        and "mutate_agent" in available
    ):
        return (
            "mutate_agent",
            {
                "action": "create",
                "name": "Pipeline Dashboard Agent",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "department": "sales",
                "prompt": "Generate a daily pipeline forecast dashboard from CRM opportunities.",
            },
        )
    if (
        "flag" in last_user_lower
        and ("create" in last_user_lower or "add" in last_user_lower or "raise" in last_user_lower)
        and "manage_flags" in available
    ):
        return (
            "manage_flags",
            {"action": "create", "severity": "warning", "summary": "Flag raised from chat"},
        )
    if ("pipeline" in last_user_lower or "forecast" in last_user_lower) and "get_report" in available:
        return ("get_report", {"report_slug": "pipeline-forecast"})
    if "renewal" in last_user_lower and "get_report" in available:
        return ("get_report", {"report_slug": "upcoming-renewals"})
    if "revenue" in last_user_lower and "impact" in last_user_lower and "get_report" in available:
        return ("get_report", {"report_slug": "revenue-impact"})
    if "health" in last_user_lower and "get_report" in available:
        return ("get_report", {"report_slug": "account-health"})
    if "pricing" in last_user_lower and "get_report" in available:
        return ("get_report", {"report_slug": "pricing-insights"})
    if (
        ("account" in last_user_lower or "crm" in last_user_lower or "opportunity" in last_user_lower)
        and "query_crm" in available
    ):
        entity = "opportunities" if "opportunity" in last_user_lower else "accounts"
        return ("query_crm", {"entity": entity})
    if ("search" in last_user_lower or "find" in last_user_lower) and "search_contexts" in available:
        return ("search_contexts", {"query": ""})
    if (
        ("graph" in last_user_lower or "map" in last_user_lower or "org" in last_user_lower or "node" in last_user_lower)
        and "get_org_graph" in available
    ):
        return ("get_org_graph", {})
    return None


def _synthesize_local_tool_result(
    *,
    tool_message: dict[str, Any],
    force_required: bool,
) -> str:
    raw_content = tool_message.get("content", "")
    parsed: dict[str, Any] | None = None
    if isinstance(raw_content, str) and raw_content.strip():
        try:
            candidate = json.loads(raw_content)
            if isinstance(candidate, dict):
                parsed = candidate
        except json.JSONDecodeError:
            parsed = None
    if force_required and parsed:
        assessment = parsed.get("assessment", "worried")
        advice = parsed.get("advice", "Review the proposed change before confirming.")
        return (
            f"The change assessment is {assessment}. {advice} "
            "The change is held as a draft awaiting your confirmation."
        )
    if parsed:
        if "node_count" in parsed or "edge_count" in parsed:
            nodes = parsed.get("node_count", parsed.get("nodes", 0))
            edges = parsed.get("edge_count", parsed.get("edges", 0))
            return f"Org graph summary: {nodes} nodes and {edges} edges."
        if "total" in parsed:
            return f"Report total: {parsed.get('total')}."
        if "count" in parsed:
            return f"Found {parsed.get('count')} record(s)."
        if parsed.get("ok") or parsed.get("success"):
            title = parsed.get("title") or parsed.get("name") or "resource"
            return f"Successfully updated {title}."
        if "summary" in parsed:
            return str(parsed["summary"])
    tool_name = tool_message.get("name", "tool")
    if isinstance(raw_content, str) and raw_content.strip():
        return f"Results from {tool_name}: {raw_content[:500]}"
    return f"Completed {tool_name} successfully."


class LocalDeterministicProvider:
    def list_models(self) -> list[dict[str, str]]:
        return list(MODEL_CATALOG)

    def invoke(self, request: LlmRequest) -> LlmResponse:
        spec = _model_spec(request.model)
        input_tokens = 96
        output_tokens = 192
        cost_usd = _compute_cost(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            spec=spec,
        ) or Decimal("0.0001")

        if request.tools:
            last_user = last_user_message_text(request.messages)
            last_user_lower = last_user.lower()
            simulate_saturation = bool(request.metadata.get("simulate_saturation")) or (
                "simulate saturation" in last_user_lower
            )
            if simulate_saturation:
                input_tokens = int(spec.context_window_tokens * 0.85)
                cost_usd = _compute_cost(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    spec=spec,
                ) or Decimal("0.0001")

            ends_with_tool = bool(request.messages) and request.messages[-1].get("role") == "tool"
            if ends_with_tool:
                force_required = bool(request.metadata.get("force_required"))
                text = _synthesize_local_tool_result(
                    tool_message=request.messages[-1],
                    force_required=force_required,
                )
                output_tokens = max(64, len(text) // 4)
                return LlmResponse(
                    text=text,
                    model=request.model,
                    provider="local_deterministic",
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd,
                    thinking="Synthesized tool results into response.",
                    stop_reason="end_turn",
                )

            available = {tool["name"] for tool in request.tools}
            choice = _local_deterministic_tool_choice(last_user_lower, available)
            if choice is None:
                response_text = (
                    f"Here is a direct answer for your message ({len(last_user)} chars). "
                    f"System context: {len(request.system)} chars."
                )
                if request.metadata:
                    refs = request.metadata.get("references") or request.metadata.get("context_refs")
                    if refs:
                        response_text += f" References: {refs}."
                return LlmResponse(
                    text=response_text,
                    model=request.model,
                    provider="local_deterministic",
                    input_tokens=input_tokens,
                    output_tokens=max(64, len(response_text) // 4),
                    cost_usd=cost_usd,
                    thinking="Answering directly without external tool calls.",
                    stop_reason="end_turn",
                )

            tool_name, tool_args = choice
            return LlmResponse(
                text="",
                model=request.model,
                provider="local_deterministic",
                input_tokens=input_tokens,
                output_tokens=64,
                cost_usd=cost_usd,
                tool_calls=(
                    LlmToolCall(
                        id=f"call_{uuid.uuid4().hex[:12]}",
                        name=tool_name,
                        arguments=tool_args,
                    ),
                ),
                thinking=f"Calling {tool_name} to answer the request.",
                stop_reason="tool_use",
            )

        structured: dict[str, Any] | None = None
        if request.output_schema is not None:
            matched_handler = next(
                (h for pred, h in _DETERMINISTIC_STRUCTURED_HANDLERS if pred(request)),
                None,
            )
            if matched_handler is not None:
                structured, input_tokens, output_tokens, cost_usd = matched_handler(request)
                text = json.dumps(structured, indent=2)
            else:
                structured = _deterministic_structured_payload(request)
                text = json.dumps(structured, indent=2)
                output_tokens = max(output_tokens, len(text) // 4)
        else:
            last_user = last_user_message_text(request.messages)
            text = (
                f"Deterministic local response ({request.model}).\n"
                f"System length: {len(request.system)} chars.\n"
                f"Last user message length: {len(last_user)} chars."
            )

        return LlmResponse(
            text=text,
            model=request.model,
            provider="local_deterministic",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            structured_output=structured,
        )

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        stream_delay_ms = int(
            (request.metadata or {}).get("deterministic_stream_delay_ms")
            or os.environ.get("CHAT_DETERMINISTIC_STREAM_DELAY_MS")
            or 0,
        )
        if stream_delay_ms > 0:
            time.sleep(stream_delay_ms / 1000.0)
        yield from _default_invoke_stream(self, request)