"""LLM provider seam: direct APIs, Bedrock Converse, or deterministic local."""

from __future__ import annotations

import functools
import json
import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

import httpx

from aiorg.metering import get_provider_base_cost


def _app_env() -> str:
    return os.environ.get("APP_ENV", "local").strip().lower()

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

_COEDITOR_SYSTEM = (
    "You are the AIOrg Global Chat Co-Editor. Revise the tenant agent prompt according to the "
    "user instruction while preserving intent, structure, and operational guardrails. Return "
    "only the updated prompt text with no preamble."
)

_GEMINI_KEY_PLACEHOLDER = "your_api_key_here"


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


_ANTHROPIC_DEFAULT_MAX_TOKENS: dict[str, int] = {
    "claude-sonnet-4-6": 128000,
    "claude-opus-4-6": 128000,
}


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


class AnthropicProvider:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
        base_url: str = "https://api.anthropic.com",
    ) -> None:
        self._api_key = (api_key or _anthropic_api_key() or "").strip()
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._model_max_tokens: dict[str, int] = {}
        self._models_interrogated = False

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=120.0)
        return self._client

    def _resolve_max_tokens(self, model: str, explicit: int | None) -> int:
        if explicit is not None:
            return explicit
        if model not in self._model_max_tokens and not self._models_interrogated:
            self._models_interrogated = True
            try:
                resp = self._get_client().get(
                    f"{self._base_url}/v1/models",
                    headers={
                        "x-api-key": self._api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
                if resp.status_code == 200:
                    data = resp.json().get("data") or []
                    for item in data:
                        if isinstance(item, dict) and item.get("id") and item.get("max_tokens"):
                            self._model_max_tokens[str(item["id"])] = int(item["max_tokens"])
            except Exception:
                pass
        return (
            self._model_max_tokens.get(model)
            or _ANTHROPIC_DEFAULT_MAX_TOKENS.get(model, 64000)
        )

    def list_models(self) -> list[dict[str, str]]:
        return [
            entry
            for entry in MODEL_CATALOG
            if entry["provider"] == "anthropic"
        ]

    def invoke(self, request: LlmRequest) -> LlmResponse:
        if not self._api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured")
        max_tokens = self._resolve_max_tokens(request.model, request.max_tokens)
        body: dict[str, Any] = {
            "model": request.model,
            "max_tokens": max_tokens,
            "system": request.system,
            "messages": _encode_anthropic_messages(request.messages),
        }
        enable_thinking = bool(
            (request.tools or (request.metadata or {}).get("include_thinking"))
            and request.output_schema is None
            and request.temperature in (None, 1.0)
            and max_tokens >= 2048
        )
        if enable_thinking:
            budget_tokens = min(4096, max(1024, max_tokens - 1024))
            body["thinking"] = {"type": "enabled", "budget_tokens": budget_tokens}
        elif request.temperature is not None:
            body["temperature"] = request.temperature
        anthropic_tools = _build_anthropic_tools(request)
        if anthropic_tools:
            body["tools"] = anthropic_tools
        response = self._get_client().post(
            f"{self._base_url}/v1/messages",
            headers={
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
        )
        response.raise_for_status()
        payload = response.json()
        content_blocks = payload.get("content") or []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[LlmToolCall] = []
        for block in content_blocks:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text":
                text_parts.append(block.get("text", ""))
            elif block_type == "thinking":
                thinking_parts.append(block.get("thinking", ""))
            elif block_type == "tool_use":
                tool_calls.append(
                    LlmToolCall(
                        id=str(block.get("id", "")),
                        name=str(block.get("name", "")),
                        arguments=dict(block.get("input") or {}),
                    ),
                )
        text = "".join(text_parts)
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        spec = _model_spec(request.model)
        return LlmResponse(
            text=text,
            model=request.model,
            provider="anthropic",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=_compute_cost(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                spec=spec,
            ),
            structured_output=_try_parse_structured(text, request.output_schema),
            raw=payload,
            tool_calls=tuple(tool_calls),
            thinking="".join(thinking_parts),
            stop_reason=payload.get("stop_reason"),
        )

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        yield from _default_invoke_stream(self, request)


class GeminiProvider:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    ) -> None:
        self._api_key = (api_key or _gemini_api_key() or "").strip()
        self._base_url = base_url.rstrip("/")
        self._client = client

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=120.0)
        return self._client

    def list_models(self) -> list[dict[str, str]]:
        return [
            entry
            for entry in MODEL_CATALOG
            if entry["provider"] == "google"
        ]

    def invoke(self, request: LlmRequest) -> LlmResponse:
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        contents = _encode_gemini_contents(request.messages)
        generation_config: dict[str, Any] = {}
        if request.max_tokens is not None:
            generation_config["maxOutputTokens"] = request.max_tokens
        if request.temperature is not None:
            generation_config["temperature"] = request.temperature
        if request.output_schema is not None and not request.allow_internet_access:
            generation_config["responseMimeType"] = "application/json"
        elif request.tools or (request.metadata or {}).get("include_thinking"):
            generation_config["thinkingConfig"] = {"includeThoughts": True}
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": contents,
            "generationConfig": generation_config,
        }
        if request.tools:
            declarations = [
                {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": _sanitize_gemini_schema(_tool_input_schema(tool)),
                }
                for tool in request.tools
            ]
            body["tools"] = [{"functionDeclarations": declarations}]
        elif request.allow_internet_access:
            body["tools"] = [{"google_search": {}}]
        response = self._get_client().post(
            f"{self._base_url}/models/{request.model}:generateContent",
            params={"key": self._api_key},
            json=body,
        )
        response.raise_for_status()
        payload = response.json()
        candidates = payload.get("candidates") or []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[LlmToolCall] = []
        if candidates:
            parts = (candidates[0].get("content") or {}).get("parts") or []
            function_call_index = 0
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if part.get("thought") is True:
                    thought_text = part.get("text", "")
                    if thought_text:
                        thinking_parts.append(thought_text)
                    continue
                if "functionCall" in part:
                    function_call = part["functionCall"]
                    tool_calls.append(
                        LlmToolCall(
                            id=f"gemini_call_{function_call_index}",
                            name=str(function_call.get("name", "")),
                            arguments=dict(function_call.get("args") or {}),
                        ),
                    )
                    function_call_index += 1
                    continue
                if "text" in part:
                    text_parts.append(part.get("text", ""))
        text = "".join(text_parts)
        usage = payload.get("usageMetadata") or {}
        input_tokens = int(usage.get("promptTokenCount") or 0)
        output_tokens = int(usage.get("candidatesTokenCount") or 0)
        spec = _model_spec(request.model)
        return LlmResponse(
            text=text,
            model=request.model,
            provider="google",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=_compute_cost(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                spec=spec,
            ),
            structured_output=_try_parse_structured(text, request.output_schema),
            raw=payload,
            tool_calls=tuple(tool_calls),
            thinking="".join(thinking_parts),
        )

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        yield from _default_invoke_stream(self, request)


class DirectApiRouterProvider:
    def __init__(self, providers: list[LlmProvider] | None = None) -> None:
        if providers is not None:
            self._providers = list(providers)
        else:
            enabled: list[LlmProvider] = []
            anthropic_key = _anthropic_api_key()
            if anthropic_key:
                enabled.append(AnthropicProvider(api_key=anthropic_key))
            gemini_key = _gemini_api_key()
            if gemini_key:
                enabled.append(GeminiProvider(api_key=gemini_key))
            if not enabled:
                raise RuntimeError(
                    "LLM_BACKEND=direct requires at least one configured provider API key "
                    "(ANTHROPIC_API_KEY or GEMINI_API_KEY)",
                )
            self._providers = enabled

    def list_models(self) -> list[dict[str, str]]:
        seen: set[str] = set()
        models: list[dict[str, str]] = []
        for provider in self._providers:
            for entry in provider.list_models():
                model_id = entry["id"]
                if model_id in seen:
                    continue
                seen.add(model_id)
                models.append(entry)
        return models

    def _provider_for_model(self, model_id: str) -> tuple[LlmProvider, str]:
        for provider in self._providers:
            ids = {entry["id"] for entry in provider.list_models()}
            if model_id in ids:
                return provider, model_id
        first = self._providers[0]
        fallback_models = first.list_models()
        if not fallback_models:
            raise RuntimeError("No models available from enabled LLM providers")
        return first, fallback_models[0]["id"]

    def invoke(self, request: LlmRequest) -> LlmResponse:
        provider, model_id = self._provider_for_model(request.model)
        if model_id != request.model:
            request = LlmRequest(
                model=model_id,
                system=request.system,
                messages=request.messages,
                allow_internet_access=request.allow_internet_access,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                output_schema=request.output_schema,
                metadata=request.metadata,
                tools=request.tools,
            )
        return provider.invoke(request)

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        provider, model_id = self._provider_for_model(request.model)
        if model_id != request.model:
            request = LlmRequest(
                model=model_id,
                system=request.system,
                messages=request.messages,
                allow_internet_access=request.allow_internet_access,
                temperature=request.temperature,
                max_tokens=request.max_tokens,
                output_schema=request.output_schema,
                metadata=request.metadata,
                tools=request.tools,
            )
        stream_fn = getattr(provider, "invoke_stream", None)
        if callable(stream_fn):
            yield from stream_fn(request)
        else:
            yield from _default_invoke_stream(provider, request)


_BEDROCK_MODEL_PREFIXES = (
    "us.",
    "eu.",
    "ap.",
    "global.",
    "anthropic.",
    "amazon.",
    "meta.",
    "arn:aws:bedrock:",
)


@functools.lru_cache(maxsize=4)
def _get_bedrock_client(region_name: str) -> Any:
    import boto3

    return boto3.client("bedrock-runtime", region_name=region_name)


class BedrockConverseProvider:
    def __init__(self, *, client: Any = None, region_name: str | None = None) -> None:
        if client is not None:
            self._client = client
        else:
            self._client = _get_bedrock_client(
                region_name or os.environ.get("AWS_REGION", "us-east-1"),
            )

    def list_models(self) -> list[dict[str, str]]:
        return [
            entry
            for entry in MODEL_CATALOG
            if entry["provider"] == "anthropic"
        ]

    def _build_converse_kwargs(self, request: LlmRequest) -> dict[str, Any]:
        model_map = _bedrock_model_map()
        if request.model in model_map:
            mapped_id = model_map[request.model]
        elif request.model.startswith(_BEDROCK_MODEL_PREFIXES):
            mapped_id = request.model
        else:
            supported = ", ".join(sorted(model_map))
            raise ValueError(
                f"Model '{request.model}' is not supported on Bedrock (available: {supported})",
            )
        max_tokens = (
            request.max_tokens
            if request.max_tokens is not None
            else _ANTHROPIC_DEFAULT_MAX_TOKENS.get(request.model, 64000)
        )
        inference_config: dict[str, Any] = {"maxTokens": max_tokens}
        if request.temperature is not None:
            inference_config["temperature"] = request.temperature
        messages = _encode_bedrock_messages(request.messages)
        converse_kwargs: dict[str, Any] = {
            "modelId": mapped_id,
            "system": [{"text": request.system}],
            "messages": messages,
            "inferenceConfig": inference_config,
        }
        if request.tools:
            converse_kwargs["toolConfig"] = {
                "tools": [
                    {
                        "toolSpec": {
                            "name": tool["name"],
                            "description": tool.get("description", ""),
                            "inputSchema": {"json": _tool_input_schema(tool)},
                        },
                    }
                    for tool in request.tools
                ],
            }
        if (
            (request.tools or (request.metadata or {}).get("include_thinking"))
            and request.output_schema is None
            and request.temperature in (None, 1.0)
            and max_tokens >= 2048
        ):
            budget_tokens = min(4096, max(1024, max_tokens - 1024))
            converse_kwargs["additionalModelRequestFields"] = {
                "thinking": {"type": "enabled", "budget_tokens": budget_tokens},
            }
        return converse_kwargs

    def _response_from_converse_payload(
        self,
        request: LlmRequest,
        payload: dict[str, Any],
    ) -> LlmResponse:
        content = (payload.get("output") or {}).get("message", {}).get("content") or []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: list[LlmToolCall] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if "text" in block:
                text_parts.append(block.get("text", ""))
            reasoning = block.get("reasoningContent")
            if isinstance(reasoning, dict):
                reasoning_text = (reasoning.get("reasoningText") or {}).get("text", "")
                if reasoning_text:
                    thinking_parts.append(reasoning_text)
            tool_use = block.get("toolUse")
            if isinstance(tool_use, dict):
                tool_calls.append(
                    LlmToolCall(
                        id=str(tool_use.get("toolUseId", "")),
                        name=str(tool_use.get("name", "")),
                        arguments=dict(tool_use.get("input") or {}),
                    ),
                )
        text = "".join(text_parts)
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("inputTokens") or 0)
        output_tokens = int(usage.get("outputTokens") or 0)
        spec = _model_spec(request.model)
        langfuse_trace_id = (
            str(uuid.uuid4())
            if os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
            else None
        )
        return LlmResponse(
            text=text,
            model=request.model,
            provider="bedrock",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=_compute_cost(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                spec=spec,
            ),
            structured_output=_try_parse_structured(text, request.output_schema),
            langfuse_trace_id=langfuse_trace_id,
            raw=payload,
            tool_calls=tuple(tool_calls),
            thinking="".join(thinking_parts),
            stop_reason=payload.get("stopReason"),
        )

    def invoke(self, request: LlmRequest) -> LlmResponse:
        payload = self._client.converse(**self._build_converse_kwargs(request))
        return self._response_from_converse_payload(request, payload)

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        if not callable(getattr(self._client, "converse_stream", None)):
            yield from _default_invoke_stream(self, request)
            return

        stream_resp = self._client.converse_stream(**self._build_converse_kwargs(request))
        blocks: dict[int, dict[str, Any]] = {}
        stop_reason: str | None = None
        usage: dict[str, Any] = {}

        def _ensure_text_block(index: int) -> None:
            block = blocks.get(index)
            if block is None or block.get("kind") != "text":
                blocks[index] = {"kind": "text", "text_parts": []}

        for event in stream_resp.get("stream") or ():
            if not isinstance(event, dict):
                continue
            if "contentBlockStart" in event:
                start_payload = event.get("contentBlockStart") or {}
                start = start_payload.get("start") or {}
                index = int(
                    start_payload.get(
                        "contentBlockIndex",
                        event.get("contentBlockIndex", 0),
                    ),
                )
                if "toolUse" in start:
                    tool_start = start["toolUse"] or {}
                    blocks[index] = {
                        "kind": "toolUse",
                        "toolUseId": tool_start.get("toolUseId", ""),
                        "name": tool_start.get("name", ""),
                        "input_parts": [],
                    }
                continue
            if "contentBlockDelta" in event:
                delta_payload = event.get("contentBlockDelta") or {}
                delta = delta_payload.get("delta") or {}
                index = int(
                    delta_payload.get(
                        "contentBlockIndex",
                        event.get("contentBlockIndex", 0),
                    ),
                )
                if "text" in delta:
                    _ensure_text_block(index)
                    chunk = str(delta.get("text") or "")
                    blocks[index]["text_parts"].append(chunk)
                    if chunk:
                        yield LlmStreamEvent(kind="text_delta", text=chunk)
                if "reasoningContent" in delta:
                    reasoning_delta = delta["reasoningContent"] or {}
                    if (
                        index not in blocks
                        or blocks[index].get("kind") != "reasoningContent"
                    ):
                        blocks[index] = {
                            "kind": "reasoningContent",
                            "text_parts": [],
                            "signature_parts": [],
                            "redacted_content": None,
                        }
                    if "text" in reasoning_delta:
                        chunk = str(reasoning_delta.get("text") or "")
                        blocks[index]["text_parts"].append(chunk)
                        if chunk:
                            yield LlmStreamEvent(kind="thinking_delta", text=chunk)
                    if "signature" in reasoning_delta:
                        blocks[index]["signature_parts"].append(
                            str(reasoning_delta.get("signature") or ""),
                        )
                    if "redactedContent" in reasoning_delta:
                        blocks[index]["redacted_content"] = reasoning_delta[
                            "redactedContent"
                        ]
                if "toolUse" in delta:
                    tool_delta = delta["toolUse"] or {}
                    block = blocks.get(index)
                    if block and block.get("kind") == "toolUse":
                        block["input_parts"].append(str(tool_delta.get("input", "")))
                continue
            if "messageStop" in event:
                stop_reason = (event.get("messageStop") or {}).get("stopReason")
                continue
            if "metadata" in event:
                meta_usage = (event.get("metadata") or {}).get("usage")
                if isinstance(meta_usage, dict):
                    usage = meta_usage

        content: list[dict[str, Any]] = []
        for index in sorted(blocks.keys()):
            block = blocks[index]
            kind = block.get("kind")
            if kind == "text":
                content.append({"text": "".join(block.get("text_parts") or [])})
            elif kind == "reasoningContent":
                if block.get("redacted_content") is not None:
                    content.append(
                        {
                            "reasoningContent": {
                                "redactedContent": block["redacted_content"],
                            },
                        },
                    )
                else:
                    reasoning_text: dict[str, Any] = {
                        "text": "".join(block.get("text_parts") or []),
                    }
                    signature = "".join(block.get("signature_parts") or [])
                    if signature:
                        reasoning_text["signature"] = signature
                    content.append({"reasoningContent": {"reasoningText": reasoning_text}})
            elif kind == "toolUse":
                input_str = "".join(block.get("input_parts") or [])
                try:
                    parsed_input = json.loads(input_str) if input_str.strip() else {}
                except json.JSONDecodeError:
                    parsed_input = {}
                if not isinstance(parsed_input, dict):
                    parsed_input = {}
                content.append(
                    {
                        "toolUse": {
                            "toolUseId": block.get("toolUseId", ""),
                            "name": block.get("name", ""),
                            "input": parsed_input,
                        },
                    },
                )

        raw = {
            "output": {"message": {"role": "assistant", "content": content}},
            "stopReason": stop_reason,
            "usage": usage,
        }
        yield LlmStreamEvent(
            kind="response",
            response=self._response_from_converse_payload(request, raw),
        )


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


def _last_user_message_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            content = message.get("content", "")
            return content if isinstance(content, str) else str(content)
    return ""


DeterministicStructuredHandler = Callable[
    ["LlmRequest"], tuple[dict[str, Any], int, int, Decimal]
]
_DETERMINISTIC_STRUCTURED_HANDLERS: list[
    tuple[Callable[["LlmRequest"], bool], DeterministicStructuredHandler]
] = []


def register_deterministic_structured_handler(
    predicate: Callable[["LlmRequest"], bool],
    handler: DeterministicStructuredHandler,
) -> None:
    for existing_pred, _ in _DETERMINISTIC_STRUCTURED_HANDLERS:
        if existing_pred is predicate:
            return
    _DETERMINISTIC_STRUCTURED_HANDLERS.append((predicate, handler))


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

    def invoke_stream(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        yield from _default_invoke_stream(self, request)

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
            last_user = _last_user_message_text(request.messages)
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
            last_user = _last_user_message_text(request.messages)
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


def get_llm_provider() -> LlmProvider:
    assert_llm_config()
    backend = llm_backend()
    if backend == "local_deterministic":
        return LocalDeterministicProvider()
    if backend == "direct":
        return DirectApiRouterProvider()
    if backend == "bedrock":
        return BedrockConverseProvider()
    raise RuntimeError(f"unknown LLM_BACKEND: {backend}")


def _coedit_summary(
    *,
    template: dict[str, Any] | None,
    instruction: str | None,
) -> str:
    template_name = (template or {}).get("name") or (template or {}).get("slug")
    has_instruction = bool(instruction and instruction.strip())
    if template_name and has_instruction:
        return (
            f"Applied {template_name} template and incorporated co-edit instruction."
        )
    if template_name:
        return f"Applied {template_name} template."
    if has_instruction:
        return "Incorporated co-edit instruction."
    return "No changes applied."


def _resolve_coedit_state(
    *,
    current_prompt: str,
    current_model: str,
    current_allow_internet_access: bool,
    template: dict[str, Any] | None,
    instruction: str | None,
) -> tuple[str, str, bool, str | None]:
    if template is not None:
        model = template.get("default_model") or current_model
        prompt = template.get("default_prompt") or current_prompt
        allow_internet = bool(
            template.get("default_allow_internet_access", current_allow_internet_access),
        )
        template_ref = template.get("slug")
    else:
        model = current_model
        prompt = current_prompt
        allow_internet = current_allow_internet_access
        template_ref = None

    trimmed_instruction = (instruction or "").strip()
    if trimmed_instruction:
        lowered = trimmed_instruction.lower()
        if "internet" in lowered or "web search" in lowered:
            allow_internet = True

    return model, prompt, allow_internet, template_ref


def coedit_agent(
    *,
    agent_name: str,
    current_prompt: str,
    current_model: str,
    current_allow_internet_access: bool,
    template: dict[str, Any] | None = None,
    instruction: str | None = None,
    provider: LlmProvider | None = None,
) -> dict[str, Any]:
    active = provider or get_llm_provider()
    model, prompt, allow_internet, template_ref = _resolve_coedit_state(
        current_prompt=current_prompt,
        current_model=current_model,
        current_allow_internet_access=current_allow_internet_access,
        template=template,
        instruction=instruction,
    )
    trimmed_instruction = (instruction or "").strip()

    if isinstance(active, LocalDeterministicProvider):
        if trimmed_instruction:
            prompt = f"{prompt.rstrip()}\n\n---\nCo-edit refinement:\n{trimmed_instruction}"
        return {
            "model": model,
            "prompt": prompt,
            "allow_internet_access": allow_internet,
            "template_ref": template_ref,
            "summary": _coedit_summary(template=template, instruction=instruction),
        }

    user_lines = [
        f"Agent: {agent_name}",
        f"Current model: {model}",
        f"Allow internet access: {allow_internet}",
    ]
    if template is not None:
        template_label = template.get("name") or template.get("slug") or "template"
        user_lines.append(f"Applied template: {template_label}")
    user_lines.append(f"Current prompt:\n{prompt}")
    if trimmed_instruction:
        user_lines.append(f"Co-edit instruction:\n{trimmed_instruction}")
    user_text = "\n\n".join(user_lines)

    response = active.invoke(
        LlmRequest(
            model=model,
            system=_COEDITOR_SYSTEM,
            messages=[{"role": "user", "content": user_text}],
            allow_internet_access=allow_internet,
        ),
    )

    result: dict[str, Any] = {
        "model": model,
        "prompt": response.text,
        "allow_internet_access": allow_internet,
        "template_ref": template_ref,
        "summary": _coedit_summary(template=template, instruction=instruction),
    }
    if response.langfuse_trace_id:
        result["langfuse_trace_id"] = response.langfuse_trace_id
    return result


class _ProviderBackedLlmRuntime:
    """Delegates list_models / coedit_agent to a shared LlmProvider."""

    def __init__(self, provider: LlmProvider) -> None:
        self._provider = provider

    def list_models(self) -> list[dict[str, str]]:
        return self._provider.list_models()

    def coedit_agent(
        self,
        *,
        agent_name: str,
        current_prompt: str,
        current_model: str,
        current_allow_internet_access: bool,
        template: dict[str, Any] | None = None,
        instruction: str | None = None,
    ) -> dict[str, Any]:
        return coedit_agent(
            agent_name=agent_name,
            current_prompt=current_prompt,
            current_model=current_model,
            current_allow_internet_access=current_allow_internet_access,
            template=template,
            instruction=instruction,
            provider=self._provider,
        )


class LocalDeterministicLlmRuntime(_ProviderBackedLlmRuntime):
    def __init__(self) -> None:
        super().__init__(LocalDeterministicProvider())


class BedrockConverseLlmRuntime(_ProviderBackedLlmRuntime):
    def __init__(self, *, client: Any = None, region_name: str | None = None) -> None:
        super().__init__(BedrockConverseProvider(client=client, region_name=region_name))


def get_llm_runtime() -> LlmRuntime:
    assert_llm_config()
    backend = llm_backend()
    if backend == "local_deterministic":
        return LocalDeterministicLlmRuntime()
    if backend == "bedrock":
        return BedrockConverseLlmRuntime()
    if backend == "direct":
        return _ProviderBackedLlmRuntime(get_llm_provider())
    raise RuntimeError(f"unknown LLM_BACKEND: {backend}")