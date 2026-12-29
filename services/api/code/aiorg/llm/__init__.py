"""LLM provider seam: direct APIs, Bedrock Converse, or deterministic local."""

from __future__ import annotations

from typing import Any

from aiorg.llm.deterministic import (
    LocalDeterministicProvider,
    last_user_message_text as _last_user_message_text,
    register_deterministic_structured_handler,
)
from collections.abc import Iterator

from aiorg.llm.litellm_provider import (
    AnthropicProvider,
    BedrockConverseProvider,
    GeminiProvider,
)
from aiorg.llm.models import (
    _anthropic_api_key,
    _gemini_api_key,
    BEDROCK_MODEL_IDS,
    COEDITOR_SYSTEM as _COEDITOR_SYSTEM,
    MODEL_CATALOG,
    DeterministicStructuredHandler,
    LlmProvider,
    LlmRequest,
    LlmResponse,
    LlmRuntime,
    LlmStreamEvent,
    LlmToolCall,
    assert_llm_config,
    llm_backend,
    model_context_window_tokens,
    _bedrock_model_map,
    _build_anthropic_tools,
    _compute_cost,
    _default_invoke_stream,
    _encode_anthropic_messages,
    _encode_bedrock_messages,
    _encode_gemini_contents,
    _map_bedrock_model,
    _model_spec,
    _sanitize_gemini_schema,
    _tool_input_schema,
    _try_parse_structured,
)
from aiorg.llm.models import ModelSpec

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


__all__ = [
    "MODEL_CATALOG",
    "BEDROCK_MODEL_IDS",
    "ModelSpec",
    "LlmToolCall",
    "LlmRequest",
    "LlmResponse",
    "LlmStreamEvent",
    "LlmProvider",
    "LlmRuntime",
    "llm_backend",
    "assert_llm_config",
    "_bedrock_model_map",
    "_map_bedrock_model",
    "model_context_window_tokens",
    "_model_spec",
    "_compute_cost",
    "_try_parse_structured",
    "_default_invoke_stream",
    "_encode_bedrock_messages",
    "_encode_anthropic_messages",
    "_encode_gemini_contents",
    "_build_anthropic_tools",
    "_tool_input_schema",
    "_sanitize_gemini_schema",
    "_last_user_message_text",
    "AnthropicProvider",
    "GeminiProvider",
    "DirectApiRouterProvider",
    "BedrockConverseProvider",
    "LocalDeterministicProvider",
    "DeterministicStructuredHandler",
    "register_deterministic_structured_handler",
    "get_llm_provider",
    "coedit_agent",
    "LocalDeterministicLlmRuntime",
    "BedrockConverseLlmRuntime",
    "get_llm_runtime",
    "_ProviderBackedLlmRuntime",
]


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