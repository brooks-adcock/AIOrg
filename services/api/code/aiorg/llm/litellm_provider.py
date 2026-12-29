"""Direct API, Bedrock Converse, and LiteLLM streaming providers."""

from __future__ import annotations

import functools
import json
import os
import uuid
from collections.abc import Iterator
from typing import Any

import httpx

from aiorg.llm.deterministic import (
    _split_converse_reasoning_delta,
    _unwrap_converse_stream_event,
    bedrock_raw_from_stream_builder,
    litellm_response_from_built,
    yield_litellm_stream_deltas,
)
from aiorg.llm.models import (
    MODEL_CATALOG,
    LlmRequest,
    LlmResponse,
    LlmStreamEvent,
    LlmToolCall,
    _ANTHROPIC_DEFAULT_MAX_TOKENS,
    _bedrock_model_map,
    _build_anthropic_tools,
    _compute_cost,
    _default_invoke_stream,
    _encode_anthropic_messages,
    _encode_bedrock_messages,
    _encode_gemini_contents,
    _model_spec,
    _sanitize_gemini_schema,
    _tool_input_schema,
    _try_parse_structured,
    anthropic_default_max_tokens,
)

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


def _stream_with_litellm(
    request: LlmRequest,
    completion_kwargs: dict[str, Any],
    *,
    provider: str,
) -> Iterator[LlmStreamEvent]:
    import litellm

    chunks: list[Any] = []
    stream = litellm.completion(**completion_kwargs, stream=True)
    yield from yield_litellm_stream_deltas(stream, chunks)
    if chunks:
        built = litellm.stream_chunk_builder(chunks)
        yield LlmStreamEvent(
            kind="response",
            response=litellm_response_from_built(request, built, provider=provider),
        )


class AnthropicProvider:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
        base_url: str = "https://api.anthropic.com",
    ) -> None:
        self._api_key = (api_key or "").strip()
        if not self._api_key:
            from aiorg.llm.models import _anthropic_api_key

            self._api_key = (_anthropic_api_key() or "").strip()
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
        return [entry for entry in MODEL_CATALOG if entry["provider"] == "anthropic"]

    def _litellm_completion_kwargs(self, request: LlmRequest) -> dict[str, Any]:
        max_tokens = self._resolve_max_tokens(request.model, request.max_tokens)
        kwargs: dict[str, Any] = {
            "model": f"anthropic/{request.model}",
            "max_tokens": max_tokens,
            "messages": _encode_anthropic_messages(request.messages),
            "api_key": self._api_key,
        }
        if request.system:
            kwargs["system"] = request.system
        enable_thinking = bool(
            (request.tools or (request.metadata or {}).get("include_thinking"))
            and request.output_schema is None
            and request.temperature in (None, 1.0)
            and max_tokens >= 2048
        )
        if enable_thinking:
            budget_tokens = min(4096, max(1024, max_tokens - 1024))
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget_tokens}
        elif request.temperature is not None:
            kwargs["temperature"] = request.temperature
        anthropic_tools = _build_anthropic_tools(request)
        if anthropic_tools:
            kwargs["tools"] = anthropic_tools
        return kwargs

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
        if self._client is not None:
            yield from _default_invoke_stream(self, request)
            return
        if not self._api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured")
        yield from _stream_with_litellm(
            request,
            self._litellm_completion_kwargs(request),
            provider="anthropic",
        )


class GeminiProvider:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        client: httpx.Client | None = None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
    ) -> None:
        self._api_key = (api_key or "").strip()
        if not self._api_key:
            from aiorg.llm.models import _gemini_api_key

            self._api_key = (_gemini_api_key() or "").strip()
        self._base_url = base_url.rstrip("/")
        self._client = client

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=120.0)
        return self._client

    def list_models(self) -> list[dict[str, str]]:
        return [entry for entry in MODEL_CATALOG if entry["provider"] == "google"]

    def _litellm_completion_kwargs(self, request: LlmRequest) -> dict[str, Any]:
        contents = _encode_gemini_contents(request.messages)
        messages: list[dict[str, Any]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        for item in contents:
            role = item.get("role", "user")
            parts = item.get("parts") or []
            text_parts = [p.get("text", "") for p in parts if isinstance(p, dict) and "text" in p]
            messages.append({"role": role, "content": "".join(text_parts) or str(parts)})
        kwargs: dict[str, Any] = {
            "model": f"gemini/{request.model}",
            "messages": messages,
            "api_key": self._api_key,
        }
        if request.max_tokens is not None:
            kwargs["max_tokens"] = request.max_tokens
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        return kwargs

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
        if self._client is not None:
            yield from _default_invoke_stream(self, request)
            return
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        yield from _stream_with_litellm(
            request,
            self._litellm_completion_kwargs(request),
            provider="google",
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
        return [entry for entry in MODEL_CATALOG if entry["provider"] == "anthropic"]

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
            else anthropic_default_max_tokens(request.model, None)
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

        import litellm
        from litellm.llms.bedrock.chat.invoke_handler import AWSEventStreamDecoder

        converse_kwargs = self._build_converse_kwargs(request)
        stream_resp = self._client.converse_stream(**converse_kwargs)
        decoder = AWSEventStreamDecoder(model=converse_kwargs["modelId"])
        chunks: list[Any] = []
        stop_reason: str | None = None
        usage: dict[str, Any] = {}

        for event in stream_resp.get("stream") or ():
            if not isinstance(event, dict):
                continue
            chunk_data, meta_usage = _unwrap_converse_stream_event(event)
            if meta_usage is not None:
                usage = meta_usage
                continue
            if chunk_data is None:
                continue
            if "stopReason" in chunk_data:
                stop_reason = str(chunk_data.get("stopReason") or "") or stop_reason
            for piece in _split_converse_reasoning_delta(chunk_data):
                model_stream_chunk = decoder.converse_chunk_parser(piece)
                chunks.append(model_stream_chunk)
                delta = model_stream_chunk.choices[0].delta
                reasoning = getattr(delta, "reasoning_content", None)
                if reasoning:
                    yield LlmStreamEvent(kind="thinking_delta", text=reasoning)
                content_delta = getattr(delta, "content", None)
                if content_delta:
                    yield LlmStreamEvent(kind="text_delta", text=content_delta)

        if chunks:
            built = litellm.stream_chunk_builder(chunks)
            raw = bedrock_raw_from_stream_builder(
                built,
                stop_reason=stop_reason,
                usage=usage,
            )
        else:
            raw = {
                "output": {"message": {"role": "assistant", "content": []}},
                "stopReason": stop_reason,
                "usage": usage,
            }
        yield LlmStreamEvent(
            kind="response",
            response=self._response_from_converse_payload(request, raw),
        )