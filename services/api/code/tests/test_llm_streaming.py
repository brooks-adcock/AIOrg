from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest

from aiorg.chat.turn import _extract_provider_reasoning_blocks
from aiorg.llm import (
    AnthropicProvider,
    BedrockConverseProvider,
    GeminiProvider,
    LlmRequest,
    LlmStreamEvent,
)

_SAMPLE_TOOLS = [
    {
        "name": "get_report",
        "description": "Fetch an operational report",
        "inputSchema": {
            "type": "object",
            "properties": {"report_slug": {"type": "string"}},
            "required": ["report_slug"],
            "additionalProperties": False,
        },
    },
]


def _find_repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "devops/prod/cdk/stacks/aiorg_stack.py").is_file():
            return parent
    return here.parents[4] if len(here.parents) > 4 else here.parents[2]


_REPO_ROOT = _find_repo_root()


class _CloseTrackingStream:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._iter = iter(events)
        self.closed = False

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self

    def __next__(self) -> dict[str, Any]:
        return next(self._iter)

    def close(self) -> None:
        self.closed = True


def _bedrock_stream_request() -> LlmRequest:
    return LlmRequest(
        model="claude-sonnet-4-6",
        system="sys",
        messages=[{"role": "user", "content": "pipeline"}],
        tools=_SAMPLE_TOOLS,
        max_tokens=4096,
    )


def test_bedrock_converse_stream_reassembles_reasoning_signature_redacted_text_and_tools() -> None:
    stream_body = _CloseTrackingStream(
        [
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"text": "Step 1. "}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"signature": "sig_part_1"}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"text": "Step 2."}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"signature": "_part_2"}},
                },
            },
            {
                "contentBlockStart": {
                    "contentBlockIndex": 1,
                    "start": {
                        "reasoningContent": {"redactedContent": b"start-redacted"},
                    },
                },
            },
            {
                "contentBlockStart": {
                    "contentBlockIndex": 2,
                    "start": {"reasoningContent": {}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 2,
                    "delta": {
                        "reasoningContent": {"redactedContent": b"delta-part-1-"},
                    },
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 2,
                    "delta": {
                        "reasoningContent": {"redactedContent": b"delta-part-2"},
                    },
                },
            },
            {
                "contentBlockStart": {
                    "contentBlockIndex": 3,
                    "start": {"reasoningContent": {}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 4,
                    "delta": {"text": "Running "},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 4,
                    "delta": {"text": "tool."},
                },
            },
            {
                "contentBlockStart": {
                    "contentBlockIndex": 5,
                    "start": {
                        "toolUse": {"toolUseId": "tu_1", "name": "get_report"},
                    },
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 5,
                    "delta": {"toolUse": {"input": '{"report_'}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 5,
                    "delta": {"toolUse": {"input": None}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 5,
                    "delta": {"toolUse": {"input": 'slug":"pipeline"}'}},
                },
            },
            {"messageStop": {"stopReason": "tool_use"}},
            {
                "metadata": {
                    "usage": {"inputTokens": 120, "outputTokens": 45},
                },
            },
        ],
    )

    class FakeBedrockStreamClient:
        def converse_stream(self, **_kwargs: Any) -> dict[str, Any]:
            return {"stream": stream_body}

    provider = BedrockConverseProvider(client=FakeBedrockStreamClient())
    collected: list[LlmStreamEvent] = []
    response = None
    for event in provider.invoke_stream(_bedrock_stream_request()):
        collected.append(event)
        if event.kind == "response":
            response = event.response

    assert any(e.kind == "thinking_delta" for e in collected)
    assert response is not None
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].name == "get_report"
    assert response.tool_calls[0].arguments == {"report_slug": "pipeline"}
    assert response.input_tokens == 120
    assert response.output_tokens == 45
    assert response.stop_reason == "tool_use"

    _thinking_blocks, bedrock_blocks = _extract_provider_reasoning_blocks(response.raw)
    assert len(bedrock_blocks) == 3
    reasoning_text_block = bedrock_blocks[0]["reasoningContent"]["reasoningText"]
    assert reasoning_text_block["text"] == "Step 1. Step 2."
    assert reasoning_text_block["signature"] == "sig_part_1_part_2"
    assert bedrock_blocks[1]["reasoningContent"]["redactedContent"] == b"start-redacted"
    assert (
        bedrock_blocks[2]["reasoningContent"]["redactedContent"]
        == b"delta-part-1-delta-part-2"
    )
    assert stream_body.closed is True


def test_bedrock_converse_stream_closes_event_stream_on_early_exit() -> None:
    stream_body = _CloseTrackingStream(
        [
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"text": "Early thought."}},
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 1,
                    "delta": {"text": "Should not be consumed."},
                },
            },
        ],
    )

    class FakeBedrockStreamClient:
        def converse_stream(self, **_kwargs: Any) -> dict[str, Any]:
            return {"stream": stream_body}

    provider = BedrockConverseProvider(client=FakeBedrockStreamClient())
    for event in provider.invoke_stream(_bedrock_stream_request()):
        if event.kind == "thinking_delta":
            break

    assert stream_body.closed is True


def test_bedrock_converse_stream_malformed_tool_json_logs_warning_and_defaults_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stream_body = _CloseTrackingStream(
        [
            {
                "contentBlockStart": {
                    "contentBlockIndex": 0,
                    "start": {
                        "toolUse": {"toolUseId": "tu_bad", "name": "get_report"},
                    },
                },
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"toolUse": {"input": '{"report_'}},
                },
            },
            {"messageStop": {"stopReason": "tool_use"}},
            {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1}}},
        ],
    )

    class FakeBedrockStreamClient:
        def converse_stream(self, **_kwargs: Any) -> dict[str, Any]:
            return {"stream": stream_body}

    provider = BedrockConverseProvider(client=FakeBedrockStreamClient())
    caplog.set_level(logging.WARNING)

    response = None
    for event in provider.invoke_stream(_bedrock_stream_request()):
        if event.kind == "response":
            response = event.response

    assert response is not None
    assert response.tool_calls[0].arguments == {}
    assert any(record.levelno == logging.WARNING for record in caplog.records)
    assert stream_body.closed is True


def test_bedrock_converse_stream_falls_back_to_converse_without_converse_stream() -> None:
    class FakeBedrockClient:
        def converse(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "output": {
                    "message": {
                        "content": [
                            {
                                "reasoningContent": {
                                    "reasoningText": {"text": "Fallback think."},
                                },
                            },
                            {"text": "Fallback answer."},
                        ],
                    },
                },
                "usage": {"inputTokens": 9, "outputTokens": 4},
                "stopReason": "end_turn",
            }

    provider = BedrockConverseProvider(client=FakeBedrockClient())
    kinds = [event.kind for event in provider.invoke_stream(_bedrock_stream_request())]

    assert kinds == ["thinking_delta", "text_delta", "response"]


def test_anthropic_and_gemini_invoke_stream_emit_thinking_text_and_response() -> None:
    anthropic_calls: list[httpx.Request] = []

    def anthropic_handler(request: httpx.Request) -> httpx.Response:
        anthropic_calls.append(request)
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "thinking", "thinking": "Plan the reply."},
                    {"type": "text", "text": "Hello from Anthropic."},
                ],
                "usage": {"input_tokens": 15, "output_tokens": 7},
                "stop_reason": "end_turn",
            },
        )

    anthropic = AnthropicProvider(
        api_key="anthropic-test-key",
        client=httpx.Client(transport=httpx.MockTransport(anthropic_handler)),
    )
    anthropic_events = list(
        anthropic.invoke_stream(
            LlmRequest(
                model="claude-sonnet-4-6",
                system="sys",
                messages=[{"role": "user", "content": "hi"}],
                metadata={"include_thinking": True},
                max_tokens=4096,
            ),
        ),
    )
    assert [e.kind for e in anthropic_events] == [
        "thinking_delta",
        "text_delta",
        "response",
    ]
    assert anthropic_events[0].text == "Plan the reply."
    assert anthropic_events[1].text == "Hello from Anthropic."
    assert anthropic_events[2].response is not None
    assert anthropic_events[2].response.text == "Hello from Anthropic."

    assert len(anthropic_calls) == 1
    anthropic_body = json.loads(anthropic_calls[0].content.decode())
    thinking = anthropic_body.get("thinking") or {}
    assert thinking.get("type") == "enabled"
    assert isinstance(thinking.get("budget_tokens"), int)
    assert thinking["budget_tokens"] > 0

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Gemini thought.", "thought": True},
                                {"text": "Gemini says hi."},
                            ],
                        },
                    },
                ],
                "usageMetadata": {
                    "promptTokenCount": 11,
                    "candidatesTokenCount": 6,
                },
            },
        )

    gemini = GeminiProvider(
        api_key="gemini-test-key",
        client=httpx.Client(transport=httpx.MockTransport(gemini_handler)),
    )
    gemini_events = list(
        gemini.invoke_stream(
            LlmRequest(
                model="gemini-2.5-pro",
                system="sys",
                messages=[{"role": "user", "content": "hi"}],
                metadata={"include_thinking": True},
                max_tokens=4096,
            ),
        ),
    )
    assert [e.kind for e in gemini_events] == [
        "thinking_delta",
        "text_delta",
        "response",
    ]
    assert gemini_events[0].text == "Gemini thought."
    assert gemini_events[1].text == "Gemini says hi."
    assert gemini_events[2].response is not None
    assert gemini_events[2].response.thinking == "Gemini thought."


def test_zero_litellm_in_llm_package_requirements_and_lambda_bundling() -> None:
    llm_pkg = Path(__file__).resolve().parents[1] / "aiorg" / "llm"
    assert llm_pkg.is_dir()
    assert not (llm_pkg / "litellm_provider.py").exists()
    assert not any(
        "litellm" in path.read_text(encoding="utf-8") for path in llm_pkg.rglob("*.py")
    )
    if (_REPO_ROOT / "devops/prod/cdk/stacks/lambda_bundling.py").is_file():
        for rel in (
            "services/api/requirements.txt",
            "services/worker/requirements.txt",
            "devops/prod/cdk/stacks/lambda_bundling.py",
        ):
            assert "litellm" not in (_REPO_ROOT / rel).read_text(encoding="utf-8")