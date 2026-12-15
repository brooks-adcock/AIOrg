"""LLM provider seam: direct APIs, Bedrock Converse, or deterministic local."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

import httpx


def _app_env() -> str:
    return os.environ.get("APP_ENV", "local").strip().lower()

MODEL_CATALOG: list[dict[str, str]] = [
    {"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "provider": "anthropic"},
    {"id": "claude-opus-4-6", "label": "Claude Opus 4.6", "provider": "anthropic"},
    {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro", "provider": "google"},
    {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash", "provider": "google"},
]

BEDROCK_MODEL_IDS: dict[str, str] = {
    "claude-sonnet-4-6": "us.anthropic.claude-sonnet-4-6",
    "claude-opus-4-6": "us.anthropic.claude-opus-4-6",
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

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "label": self.label, "provider": self.provider}


@dataclass(frozen=True)
class LlmRequest:
    model: str
    system: str
    messages: list[dict[str, str]]
    allow_internet_access: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    output_schema: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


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


class LlmProvider(Protocol):
    def list_models(self) -> list[dict[str, str]]: ...

    def invoke(self, request: LlmRequest) -> LlmResponse: ...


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


_MODEL_PRICING_PER_MILLION: dict[str, tuple[float, float]] = {
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-opus-4-6": (15.0, 75.0),
    "gemini-2.5-pro": (1.25, 10.0),
    "gemini-2.5-flash": (0.30, 2.50),
}


def _model_spec(model_id: str) -> ModelSpec:
    in_rate, out_rate = _MODEL_PRICING_PER_MILLION.get(model_id, (1.0, 5.0))
    for entry in MODEL_CATALOG:
        if entry["id"] == model_id:
            return ModelSpec(
                id=entry["id"],
                label=entry["label"],
                provider=entry["provider"],
                input_cost_per_million=in_rate,
                output_cost_per_million=out_rate,
            )
    return ModelSpec(
        id=model_id,
        label=model_id,
        provider="unknown",
        input_cost_per_million=in_rate,
        output_cost_per_million=out_rate,
    )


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
            "messages": request.messages,
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.allow_internet_access:
            body["tools"] = [
                {
                    "type": "web_search_20250305",
                    "name": "web_search",
                    "max_uses": 3,
                },
            ]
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
        text_parts = [
            block.get("text", "")
            for block in content_blocks
            if isinstance(block, dict) and block.get("type") == "text"
        ]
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
        )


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
        contents: list[dict[str, Any]] = []
        for message in request.messages:
            role = message.get("role", "user")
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
        generation_config: dict[str, Any] = {}
        if request.max_tokens is not None:
            generation_config["maxOutputTokens"] = request.max_tokens
        if request.temperature is not None:
            generation_config["temperature"] = request.temperature
        if request.output_schema is not None and not request.allow_internet_access:
            generation_config["responseMimeType"] = "application/json"
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": contents,
            "generationConfig": generation_config,
        }
        if request.allow_internet_access:
            body["tools"] = [{"google_search": {}}]
        response = self._get_client().post(
            f"{self._base_url}/models/{request.model}:generateContent",
            params={"key": self._api_key},
            json=body,
        )
        response.raise_for_status()
        payload = response.json()
        candidates = payload.get("candidates") or []
        text = ""
        if candidates:
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(
                part.get("text", "")
                for part in parts
                if isinstance(part, dict)
            )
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
        )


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
            )
        return provider.invoke(request)


class BedrockConverseProvider:
    def __init__(self, *, client: Any = None, region_name: str | None = None) -> None:
        if client is not None:
            self._client = client
        else:
            import boto3

            self._client = boto3.client(
                "bedrock-runtime",
                region_name=region_name or os.environ.get("AWS_REGION", "us-east-1"),
            )

    def list_models(self) -> list[dict[str, str]]:
        return [
            entry
            for entry in MODEL_CATALOG
            if entry["provider"] == "anthropic"
        ]

    def invoke(self, request: LlmRequest) -> LlmResponse:
        mapped_id = _map_bedrock_model(request.model)
        max_tokens = (
            request.max_tokens
            if request.max_tokens is not None
            else _ANTHROPIC_DEFAULT_MAX_TOKENS.get(request.model, 64000)
        )
        inference_config: dict[str, Any] = {"maxTokens": max_tokens}
        if request.temperature is not None:
            inference_config["temperature"] = request.temperature
        messages = [
            {
                "role": message.get("role", "user"),
                "content": [{"text": message.get("content", "")}],
            }
            for message in request.messages
        ]
        payload = self._client.converse(
            modelId=mapped_id,
            system=[{"text": request.system}],
            messages=messages,
            inferenceConfig=inference_config,
        )
        content = payload["output"]["message"]["content"]
        text = content[0]["text"] if content else ""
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

        structured: dict[str, Any] | None = None
        if request.output_schema is not None:
            structured = _deterministic_structured_payload(request)
            text = json.dumps(structured, indent=2)
            output_tokens = max(output_tokens, len(text) // 4)
        else:
            last_user = ""
            for message in reversed(request.messages):
                if message.get("role") == "user":
                    last_user = message.get("content", "")
                    break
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


class LocalDeterministicLlmRuntime:
    def __init__(self) -> None:
        self._provider = LocalDeterministicProvider()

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


class BedrockConverseLlmRuntime:
    def __init__(self, *, client: Any = None, region_name: str | None = None) -> None:
        self._provider = BedrockConverseProvider(client=client, region_name=region_name)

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