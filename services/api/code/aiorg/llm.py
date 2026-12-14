"""LLM runtime seam: deterministic local co-edit vs Bedrock Converse in production."""

from __future__ import annotations

import os
import uuid
from typing import Any, Protocol

from aiorg.auth import app_env

MODEL_CATALOG: list[dict[str, str]] = [
    {"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "provider": "anthropic"},
    {"id": "claude-opus-4-6", "label": "Claude Opus 4.6", "provider": "anthropic"},
    {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro", "provider": "google"},
    {"id": "gpt-5.4", "label": "GPT-5.4", "provider": "openai"},
]

_COEDITOR_SYSTEM = (
    "You are the AIOrg Global Chat Co-Editor. Revise the tenant agent prompt according to the "
    "user instruction while preserving intent, structure, and operational guardrails. Return "
    "only the updated prompt text with no preamble."
)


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
    if app_env() in {"prod", "production"} and llm_backend() == "local_deterministic":
        raise RuntimeError(
            "LLM_BACKEND=local_deterministic is forbidden when APP_ENV=prod",
        )


def get_llm_runtime() -> LlmRuntime:
    assert_llm_config()
    backend = llm_backend()
    if backend == "local_deterministic":
        return LocalDeterministicLlmRuntime()
    if backend == "bedrock":
        return BedrockConverseLlmRuntime()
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


class LocalDeterministicLlmRuntime:
    def list_models(self) -> list[dict[str, str]]:
        return list(MODEL_CATALOG)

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
        del agent_name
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
            prompt = f"{prompt.rstrip()}\n\n---\nCo-edit refinement:\n{trimmed_instruction}"

        return {
            "model": model,
            "prompt": prompt,
            "allow_internet_access": allow_internet,
            "template_ref": template_ref,
            "summary": _coedit_summary(template=template, instruction=instruction),
        }


class BedrockConverseLlmRuntime:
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
        return list(MODEL_CATALOG)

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

        response = self._client.converse(
            modelId=model,
            system=[{"text": _COEDITOR_SYSTEM}],
            messages=[{"role": "user", "content": [{"text": user_text}]}],
        )
        content = response["output"]["message"]["content"]
        updated_prompt = content[0]["text"]

        result: dict[str, Any] = {
            "model": model,
            "prompt": updated_prompt,
            "allow_internet_access": allow_internet,
            "template_ref": template_ref,
            "summary": _coedit_summary(template=template, instruction=instruction),
        }
        if os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip():
            result["langfuse_trace_id"] = str(uuid.uuid4())
        return result