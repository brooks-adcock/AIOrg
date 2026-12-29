"""LLM types, catalog, and message-encoding helpers."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

from aiorg.metering import get_provider_base_cost

MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "claude-sonnet-4-6",
        "label": "Claude Sonnet 4.6",
        "provider": "anthropic",
        "context_window_tokens": 200000,
    },
    {
        "id": "claude-opus-4-6",
        "label": "Claude Opus 4.6",
        "provider": "anthropic",
        "context_window_tokens": 200000,
    },
    {
        "id": "gemini-2.5-pro",
        "label": "Gemini 2.5 Pro",
        "provider": "google",
        "context_window_tokens": 1000000,
    },
    {
        "id": "gemini-2.5-flash",
        "label": "Gemini 2.5 Flash",
        "provider": "google",
        "context_window_tokens": 1000000,
    },
]

BEDROCK_MODEL_IDS: dict[str, str] = {
    "claude-sonnet-4-6": "us.anthropic.claude-sonnet-4-6",
    "claude-opus-4-6": "us.anthropic.claude-opus-4-6-v1",
}

COEDITOR_SYSTEM = (
    "You are the AIOrg Global Chat Co-Editor. Revise the tenant agent prompt according to the "
    "user instruction while preserving intent, structure, and operational guardrails. Return "
    "only the updated prompt text with no preamble."
)

_GEMINI_KEY_PLACEHOLDER = "your_api_key_here"

_ANTHROPIC_DEFAULT_MAX_TOKENS: dict[str, int] = {
    "claude-sonnet-4-6": 128000,
    "claude-opus-4-6": 128000,
}


def _app_env() -> str:
    return os.environ.get("APP_ENV", "local").strip().lower()


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    provider: str
    provider_model_id: str | None = None
    input_cost_per_million: float = 0.0
    output_cost_per_million: float = 0.0
    context_window_tokens: int = 200000

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "provider": self.provider,
            "context_window_tokens": self.context_window_tokens,
        }


@dataclass(frozen=True)
class LlmToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LlmRequest:
    model: str
    system: str
    messages: list[dict[str, Any]]
    allow_internet_access: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    output_schema: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    tools: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class LlmResponse:
    text: str
    model: str
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    structured_output: dict[str, Any] | None = None
    langfuse_trace_id: str | None = None
    raw: dict[str, Any] | None = None
    tool_calls: tuple[LlmToolCall, ...] = ()
    thinking: str = ""
    stop_reason: str | None = None


@dataclass(frozen=True)
class LlmStreamEvent:
    kind: Literal["thinking_delta", "text_delta", "response"]
    text: str = ""
    response: LlmResponse | None = None


def _default_invoke_stream(provider: Any, request: LlmRequest) -> Iterator[LlmStreamEvent]:
    resp = provider.invoke(request)
    if resp.thinking:
        yield LlmStreamEvent(kind="thinking_delta", text=resp.thinking)
    if resp.text and not resp.tool_calls:
        yield LlmStreamEvent(kind="text_delta", text=resp.text)
    yield LlmStreamEvent(kind="response", response=resp)


class LlmProvider(Protocol):
    def list_models(self) -> list[dict[str, str]]: ...

    def invoke(self, request: LlmRequest) -> LlmResponse: ...

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]: ...


class LlmRuntime(Protocol):
    def list_models(self) -> list[dict[str, str]]: ...

    def coedit_agent(
        self,
        *,
        agent_name: str,
        current_prompt: str,
        current_model: str,
        current_allow_internet_access: bool,
        template: dict[str, Any] | None = None,
        instruction: str | None = None,
    ) -> dict[str, Any]: ...


def llm_backend() -> str:
    return os.environ.get("LLM_BACKEND", "local_deterministic").strip().lower()


def assert_llm_config() -> None:
    if _app_env() in {"prod", "production"} and llm_backend() != "bedrock":
        raise RuntimeError(
            f"LLM_BACKEND={llm_backend()} is forbidden when APP_ENV=prod",
        )


def _bedrock_model_map() -> dict[str, str]:
    merged = dict(BEDROCK_MODEL_IDS)
    raw = os.environ.get("BEDROCK_MODEL_MAP_JSON", "").strip()
    if raw:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            merged.update({str(k): str(v) for k, v in parsed.items()})
    return merged


def _map_bedrock_model(model_id: str) -> str:
    return _bedrock_model_map().get(model_id, model_id)


_MILLION = Decimal("1000000")


def _per_million_from_meter_key(meter_key: str, fallback_per_million: float) -> float:
    raw = get_provider_base_cost(None, meter_key)
    if raw is None:
        return fallback_per_million
    return float((raw * _MILLION).quantize(Decimal("0.000001")))


def _llm_rates_per_million(model_id: str, catalog_provider: str) -> tuple[float, float]:
    in_rate = _per_million_from_meter_key(f"{catalog_provider}:{model_id}:input", 1.0)
    out_rate = _per_million_from_meter_key(f"{catalog_provider}:{model_id}:output", 5.0)
    return in_rate, out_rate


def _model_spec(model_id: str) -> ModelSpec:
    in_rate, out_rate = (1.0, 5.0)
    for entry in MODEL_CATALOG:
        if entry["id"] == model_id:
            provider = str(entry["provider"])
            in_rate, out_rate = _llm_rates_per_million(model_id, provider)
            return ModelSpec(
                id=entry["id"],
                label=entry["label"],
                provider=provider,
                input_cost_per_million=in_rate,
                output_cost_per_million=out_rate,
                context_window_tokens=int(entry.get("context_window_tokens", 200000)),
            )
    in_rate, out_rate = _llm_rates_per_million(model_id, "unknown")
    return ModelSpec(
        id=model_id,
        label=model_id,
        provider="unknown",
        input_cost_per_million=in_rate,
        output_cost_per_million=out_rate,
    )


def model_context_window_tokens(model_id: str) -> int:
    return _model_spec(model_id).context_window_tokens


def _compute_cost(
    *,
    input_tokens: int,
    output_tokens: int,
    spec: ModelSpec,
) -> Decimal:
    input_cost = Decimal(input_tokens) * Decimal(str(spec.input_cost_per_million)) / Decimal(
        "1000000",
    )
    output_cost = Decimal(output_tokens) * Decimal(str(spec.output_cost_per_million)) / Decimal(
        "1000000",
    )
    return input_cost + output_cost


def _try_parse_structured(text: str, output_schema: dict[str, Any] | None) -> dict[str, Any] | None:
    if output_schema is None:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _anthropic_api_key() -> str | None:
    value = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not value or value == _GEMINI_KEY_PLACEHOLDER:
        return None
    return value


def _gemini_api_key() -> str | None:
    value = os.environ.get("GEMINI_API_KEY", "").strip()
    if not value or value == _GEMINI_KEY_PLACEHOLDER:
        return None
    return value


def anthropic_default_max_tokens(model: str, explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    return _ANTHROPIC_DEFAULT_MAX_TOKENS.get(model, 64000)


def _tool_input_schema(tool: dict[str, Any]) -> dict[str, Any]:
    schema = tool.get("inputSchema") or tool.get("input_schema")
    if schema:
        return schema
    return {"type": "object", "properties": {}}


def _append_merged_anthropic_message(
    encoded: list[dict[str, Any]],
    role: str,
    content: str | list[dict[str, Any]],
) -> None:
    if isinstance(content, str):
        if not content:
            return
        blocks: list[dict[str, Any]] = [{"type": "text", "text": content}]
    else:
        blocks = content
        if not blocks:
            return

    if encoded and encoded[-1]["role"] == role:
        prev_content = encoded[-1]["content"]
        prev_blocks = (
            [{"type": "text", "text": prev_content}]
            if isinstance(prev_content, str)
            else list(prev_content)
        )
        encoded[-1]["content"] = [*prev_blocks, *blocks]
        return

    encoded.append({"role": role, "content": content})


def _encode_anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    encoded: list[dict[str, Any]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get("role", "user")
        if role == "tool":
            tool_results: list[dict[str, Any]] = []
            while index < len(messages) and messages[index].get("role") == "tool":
                tool_message = messages[index]
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_message["tool_call_id"],
                        "content": str(tool_message.get("content", "")),
                    },
                )
                index += 1
            _append_merged_anthropic_message(encoded, "user", tool_results)
            continue
        if role == "assistant" and message.get("tool_calls"):
            content_blocks: list[dict[str, Any]] = []
            for raw_thinking in message.get("thinking_blocks") or ():
                if isinstance(raw_thinking, dict) and raw_thinking.get("type") in (
                    "thinking",
                    "redacted_thinking",
                ):
                    content_blocks.append(raw_thinking)
            text_content = message.get("content", "")
            if text_content:
                content_blocks.append({"type": "text", "text": text_content})
            for tool_call in message["tool_calls"]:
                content_blocks.append(
                    {
                        "type": "tool_use",
                        "id": tool_call["id"],
                        "name": tool_call["name"],
                        "input": tool_call["arguments"],
                    },
                )
            _append_merged_anthropic_message(encoded, "assistant", content_blocks)
        else:
            _append_merged_anthropic_message(encoded, role, message.get("content", ""))
        index += 1
    return encoded


def _build_anthropic_tools(request: LlmRequest) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    if request.tools:
        for tool in request.tools:
            tools.append(
                {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "input_schema": _tool_input_schema(tool),
                },
            )
    if request.allow_internet_access:
        tools.append(
            {
                "type": "web_search_20250305",
                "name": "web_search",
                "max_uses": 3,
            },
        )
    return tools


def _sanitize_gemini_schema(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _sanitize_gemini_schema(nested)
            for key, nested in value.items()
            if key != "additionalProperties"
        }
    if isinstance(value, list):
        return [_sanitize_gemini_schema(item) for item in value]
    return value


def _encode_gemini_contents(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    contents: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role", "user")
        if role == "assistant" and message.get("tool_calls"):
            gemini_role = "model"
            parts: list[dict[str, Any]] = []
            text_content = message.get("content", "")
            if text_content:
                parts.append({"text": text_content})
            for tool_call in message["tool_calls"]:
                parts.append(
                    {
                        "functionCall": {
                            "name": tool_call["name"],
                            "args": tool_call["arguments"],
                        },
                    },
                )
            contents.append({"role": gemini_role, "parts": parts})
            continue
        if role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": message.get("name", "tool"),
                                "response": {"result": message.get("content", "")},
                            },
                        },
                    ],
                },
            )
            continue
        if role == "assistant":
            role = "model"
        elif role != "model":
            role = "user"
        contents.append(
            {
                "role": role,
                "parts": [{"text": message.get("content", "")}],
            },
        )
    return contents


def _append_merged_bedrock_message(
    encoded: list[dict[str, Any]],
    role: str,
    blocks: list[dict[str, Any]],
) -> None:
    if not blocks:
        return
    if encoded and encoded[-1]["role"] == role:
        encoded[-1]["content"].extend(blocks)
        return
    encoded.append({"role": role, "content": list(blocks)})


def _encode_bedrock_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    encoded: list[dict[str, Any]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get("role", "user")
        if role == "tool":
            tool_results: list[dict[str, Any]] = []
            while index < len(messages) and messages[index].get("role") == "tool":
                tool_message = messages[index]
                raw_text = str(tool_message.get("content", ""))
                tool_results.append(
                    {
                        "toolResult": {
                            "toolUseId": tool_message["tool_call_id"],
                            "content": [{"text": raw_text if raw_text.strip() else "ok"}],
                        },
                    },
                )
                index += 1
            _append_merged_bedrock_message(encoded, "user", tool_results)
            continue
        if role == "assistant" and message.get("tool_calls"):
            content: list[dict[str, Any]] = []
            for raw_reasoning in message.get("bedrock_reasoning_blocks") or ():
                if isinstance(raw_reasoning, dict) and "reasoningContent" in raw_reasoning:
                    content.append({"reasoningContent": raw_reasoning["reasoningContent"]})
            text_content = str(message.get("content") or "")
            if text_content.strip():
                content.append({"text": text_content})
            for tool_call in message["tool_calls"]:
                content.append(
                    {
                        "toolUse": {
                            "toolUseId": tool_call["id"],
                            "name": tool_call["name"],
                            "input": tool_call["arguments"],
                        },
                    },
                )
            _append_merged_bedrock_message(encoded, "assistant", content)
        else:
            text_content = str(message.get("content") or "")
            if text_content.strip():
                _append_merged_bedrock_message(encoded, role, [{"text": text_content}])
        index += 1
    return encoded


DeterministicStructuredHandler = Callable[
    ["LlmRequest"], tuple[dict[str, Any], int, int, Decimal]
]