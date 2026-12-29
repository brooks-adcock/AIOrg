from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from aiorg import chat, db, mcp_tools
from aiorg.auth import AuthContext
from aiorg.chat.turn import execute_queued_chat_turn
from aiorg.llm import LlmResponse, LlmStreamEvent, LlmToolCall
from aiorg.metering import AllowanceExceededError
from aiorg.chat.store import (
    ChatTurnConflictError,
    append_turn_events,
    claim_chat_turn_by_id,
    create_queued_turn,
    create_thread,
    fail_stale_turns_batch,
    get_thread,
    is_turn_cancel_requested,
    list_orphaned_queued_turns_batch,
    list_turn_events_after,
    request_cancel_turn,
)
from aiorg.llm import (
    MODEL_CATALOG,
    AnthropicProvider,
    BedrockConverseProvider,
    GeminiProvider,
    LlmRequest,
    model_context_window_tokens,
)
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app


def _headers(user_id: str = "dev-admin", tenant_slug: str = TENANT_SLUG) -> dict[str, str]:
    return {"X-Tenant-Slug": tenant_slug, "X-Dev-User-Id": user_id}


_SAMPLE_TOOLS: list[dict[str, Any]] = [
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


def _count_contexts_title(conn, tenant_id: UUID, title: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from contexts
            where tenant_id = %s and title = %s and not is_archived
            """,
            (tenant_id, title),
        )
        return int(cur.fetchone()["n"])


def _count_agents_name(conn, tenant_id: UUID, name: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from agents
            where tenant_id = %s and name = %s
            """,
            (tenant_id, name),
        )
        return int(cur.fetchone()["n"])


def _usage_event_count(conn, tenant_id: UUID, source_type: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from usage_events
            where tenant_id = %s and source_type = %s
            """,
            (tenant_id, source_type),
        )
        return int(cur.fetchone()["n"])


@contextmanager
def _isolated_tenant():
    tenant_id = uuid7()
    slug = f"chat-test-{tenant_id}"
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into tenants (id, slug, name) values (%s, %s, %s)",
                (tenant_id, slug, "Chat Isolation Tenant"),
            )
    try:
        yield tenant_id, slug
    finally:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute("delete from tenants where id = %s", (tenant_id,))


def _parse_sse_events(raw: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _count_table_rows(conn, table: str, tenant_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            f"select count(*)::int as n from {table} where tenant_id = %s",
            (tenant_id,),
        )
        return int(cur.fetchone()["n"])


def _user_headers(user_id: str, group_slug: str, *, tenant_slug: str = TENANT_SLUG) -> dict[str, str]:
    return {
        "X-Tenant-Slug": tenant_slug,
        "X-Dev-User-Id": user_id,
        "X-Dev-Group-Slug": group_slug,
    }


class _StubBatchToolProvider:
    """LLM stub: two-tool batch then a final summary iteration."""

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "claude-sonnet-4-6", "label": "Stub", "provider": "test"}]

    def invoke_stream(self, request: Any) -> Iterator[LlmStreamEvent]:
        ends_with_tool = bool(request.messages) and request.messages[-1].get("role") == "tool"
        if ends_with_tool:
            text = "Completed both tool steps successfully."
            resp = LlmResponse(
                text=text,
                model=request.model,
                provider="test_stub",
                input_tokens=50,
                output_tokens=30,
                stop_reason="end_turn",
            )
            yield LlmStreamEvent(kind="text_delta", text=text)
            yield LlmStreamEvent(kind="response", response=resp)
            return

        resp = LlmResponse(
            text="",
            model=request.model,
            provider="test_stub",
            input_tokens=80,
            output_tokens=40,
            stop_reason="tool_use",
            tool_calls=(
                LlmToolCall(id="tc_graph", name="get_org_graph", arguments={}),
                LlmToolCall(
                    id="tc_flags",
                    name="manage_flags",
                    arguments={"action": "list"},
                ),
            ),
        )
        yield LlmStreamEvent(kind="response", response=resp)


class _StubDualToolCancelProvider:
    """LLM stub: always returns two tool calls on the first (non-tool-result) turn."""

    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "claude-sonnet-4-6", "label": "Stub", "provider": "test"}]

    def invoke_stream(self, request: Any) -> Iterator[LlmStreamEvent]:
        ends_with_tool = bool(request.messages) and request.messages[-1].get("role") == "tool"
        if ends_with_tool:
            text = "Should not reach a second summary after cancel."
            resp = LlmResponse(
                text=text,
                model=request.model,
                provider="test_stub",
                input_tokens=10,
                output_tokens=10,
                stop_reason="end_turn",
            )
            yield LlmStreamEvent(kind="response", response=resp)
            return

        resp = LlmResponse(
            text="",
            model=request.model,
            provider="test_stub",
            input_tokens=60,
            output_tokens=20,
            stop_reason="tool_use",
            tool_calls=(
                LlmToolCall(id="tc_a", name="get_org_graph", arguments={}),
                LlmToolCall(
                    id="tc_b",
                    name="manage_flags",
                    arguments={"action": "list"},
                ),
            ),
        )
        yield LlmStreamEvent(kind="response", response=resp)


def test_llm_multi_provider_tool_calling_and_context_windows() -> None:
    for entry in MODEL_CATALOG:
        model_id = entry["id"]
        window = int(entry.get("context_window_tokens") or 0)
        assert window > 0, model_id
        assert model_context_window_tokens(model_id) == window

    anthropic_calls: list[httpx.Request] = []

    def anthropic_handler(request: httpx.Request) -> httpx.Response:
        anthropic_calls.append(request)
        if len(anthropic_calls) == 1:
            return httpx.Response(
                200,
                json={
                    "content": [
                        {"type": "thinking", "thinking": "Fetching the report."},
                        {
                            "type": "tool_use",
                            "id": "tu_report_1",
                            "name": "get_report",
                            "input": {"report_slug": "pipeline-forecast"},
                        },
                    ],
                    "usage": {"input_tokens": 42, "output_tokens": 18},
                    "stop_reason": "tool_use",
                },
            )
        body = json.loads(request.content.decode())
        messages = body.get("messages") or []
        tool_result_blocks = [
            block
            for msg in messages
            if msg.get("role") == "user"
            for block in (msg.get("content") if isinstance(msg.get("content"), list) else [])
            if isinstance(block, dict) and block.get("type") == "tool_result"
        ]
        assert tool_result_blocks, body
        assert tool_result_blocks[0]["tool_use_id"] == "tu_report_1"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Report ready."}],
                "usage": {"input_tokens": 20, "output_tokens": 10},
                "stop_reason": "end_turn",
            },
        )

    anthropic = AnthropicProvider(
        api_key="anthropic-test",
        client=httpx.Client(transport=httpx.MockTransport(anthropic_handler)),
    )
    first = anthropic.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="sys",
            messages=[{"role": "user", "content": "pipeline forecast"}],
            tools=_SAMPLE_TOOLS,
            max_tokens=1024,
        ),
    )
    assert first.thinking == "Fetching the report."
    assert len(first.tool_calls) == 1
    assert first.tool_calls[0].name == "get_report"
    assert first.tool_calls[0].arguments == {"report_slug": "pipeline-forecast"}

    first_body = json.loads(anthropic_calls[0].content.decode())
    assert first_body["tools"][0]["name"] == "get_report"
    assert "input_schema" in first_body["tools"][0]

    second = anthropic.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="sys",
            messages=[
                {"role": "user", "content": "pipeline forecast"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "tu_report_1",
                            "name": "get_report",
                            "arguments": {"report_slug": "pipeline-forecast"},
                        },
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "tu_report_1",
                    "name": "get_report",
                    "content": '{"total": 42}',
                },
            ],
            tools=_SAMPLE_TOOLS,
            max_tokens=1024,
        ),
    )
    assert second.text == "Report ready."
    assert len(anthropic_calls) == 2

    gemini_calls: list[httpx.Request] = []

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        gemini_calls.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": "get_report",
                                        "args": {"report_slug": "pipeline-forecast"},
                                    },
                                },
                            ],
                        },
                    },
                ],
                "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 12},
            },
        )

    gemini = GeminiProvider(
        api_key="gemini-test",
        client=httpx.Client(transport=httpx.MockTransport(gemini_handler)),
    )
    gem_resp = gemini.invoke(
        LlmRequest(
            model="gemini-2.5-pro",
            system="sys",
            messages=[{"role": "user", "content": "forecast"}],
            tools=_SAMPLE_TOOLS,
        ),
    )
    assert len(gem_resp.tool_calls) == 1
    assert gem_resp.tool_calls[0].name == "get_report"

    gem_body = json.loads(gemini_calls[0].content.decode())
    decl = gem_body["tools"][0]["functionDeclarations"][0]
    assert "additionalProperties" not in json.dumps(decl["parameters"])

    gemini.invoke(
        LlmRequest(
            model="gemini-2.5-pro",
            system="sys",
            messages=[
                {"role": "user", "content": "forecast"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "g1",
                            "name": "get_report",
                            "arguments": {"report_slug": "pipeline-forecast"},
                        },
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "g1",
                    "name": "get_report",
                    "content": '{"total": 1}',
                },
            ],
            tools=_SAMPLE_TOOLS,
        ),
    )
    gem_roundtrip = json.loads(gemini_calls[1].content.decode())
    fn_resp_parts = [
        part
        for content in gem_roundtrip.get("contents") or []
        for part in content.get("parts") or []
        if "functionResponse" in part
    ]
    assert fn_resp_parts
    assert fn_resp_parts[0]["functionResponse"]["name"] == "get_report"

    bedrock_calls: list[dict[str, Any]] = []

    class FakeBedrockClient:
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            bedrock_calls.append(kwargs)
            if len(bedrock_calls) == 1:
                return {
                    "output": {
                        "message": {
                            "content": [
                                {
                                    "reasoningContent": {
                                        "reasoningText": {"text": "Query CRM health."},
                                    },
                                },
                                {
                                    "toolUse": {
                                        "toolUseId": "br_1",
                                        "name": "get_report",
                                        "input": {"report_slug": "account-health"},
                                    },
                                },
                            ],
                        },
                    },
                    "usage": {"inputTokens": 25, "outputTokens": 15},
                    "stopReason": "tool_use",
                }
            messages = kwargs.get("messages") or []
            has_tool_result = any(
                block.get("toolResult")
                for msg in messages
                for block in (msg.get("content") or [])
                if isinstance(block, dict)
            )
            assert has_tool_result
            return {
                "output": {"message": {"content": [{"text": "Bedrock done."}]}},
                "usage": {"inputTokens": 12, "outputTokens": 8},
                "stopReason": "end_turn",
            }

    bedrock = BedrockConverseProvider(client=FakeBedrockClient())
    br1 = bedrock.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="sys",
            messages=[{"role": "user", "content": "account health"}],
            tools=_SAMPLE_TOOLS,
        ),
    )
    assert br1.thinking == "Query CRM health."
    assert br1.tool_calls[0].name == "get_report"
    assert bedrock_calls[0]["toolConfig"]["tools"][0]["toolSpec"]["name"] == "get_report"

    br2 = bedrock.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="sys",
            messages=[
                {"role": "user", "content": "account health"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "br_1",
                            "name": "get_report",
                            "arguments": {"report_slug": "account-health"},
                        },
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "br_1",
                    "name": "get_report",
                    "content": '{"total": 9}',
                },
            ],
            tools=_SAMPLE_TOOLS,
        ),
    )
    assert br2.text == "Bedrock done."
    assert len(bedrock_calls) == 2


def test_chat_thread_crud_isolation_and_referenced_threads() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    user_a = _headers("chat-user-a")
    user_b = _headers("chat-user-b")

    created = client.post(
        "/v1/chat/threads",
        headers=user_a,
        json={"title": "Thread A"},
    )
    assert created.status_code == 201, created.text
    thread_a_id = created.json()["id"]

    listed = client.get("/v1/chat/threads", headers=user_a)
    assert listed.status_code == 200
    listed_ids = {t["id"] for t in listed.json()["threads"]}
    assert thread_a_id in listed_ids

    detail = client.get(f"/v1/chat/threads/{thread_a_id}", headers=user_a)
    assert detail.status_code == 200
    assert detail.json()["id"] == thread_a_id

    assert client.get(f"/v1/chat/threads/{thread_a_id}", headers=user_b).status_code == 404
    assert (
        client.post(
            f"/v1/chat/threads/{thread_a_id}/messages",
            headers=user_b,
            json={"message": "hi", "stream": False, "deterministic": True},
        ).status_code
        == 404
    )
    assert client.delete(f"/v1/chat/threads/{thread_a_id}", headers=user_b).status_code == 404

    with _isolated_tenant() as (_tenant_b_id, tenant_b_slug):
        isolated = client.post(
            "/v1/chat/threads",
            headers=_headers("dev-admin", tenant_b_slug),
            json={"title": "Tenant B thread"},
        )
        assert isolated.status_code == 201
        tenant_b_thread = isolated.json()["id"]
        assert (
            client.get(
                f"/v1/chat/threads/{tenant_b_thread}",
                headers=_headers("dev-admin", TENANT_SLUG),
            ).status_code
            == 404
        )

    msg1 = client.post(
        f"/v1/chat/threads/{thread_a_id}/messages",
        headers=user_a,
        json={
            "message": "First turn context for @ reference",
            "stream": False,
            "deterministic": True,
        },
    )
    assert msg1.status_code == 200, msg1.text

    thread2 = client.post(
        "/v1/chat/threads",
        headers=user_a,
        json={"title": "Child thread", "parent_thread_id": thread_a_id},
    )
    assert thread2.status_code == 201, thread2.text
    thread2_id = thread2.json()["id"]

    msg2 = client.post(
        f"/v1/chat/threads/{thread2_id}/messages",
        headers=user_a,
        json={
            "message": "Follow-up with referenced prior chat",
            "stream": False,
            "deterministic": True,
            "referenced_thread_ids": [thread_a_id],
        },
    )
    assert msg2.status_code == 200, msg2.text

    thread2_detail = client.get(f"/v1/chat/threads/{thread2_id}", headers=user_a).json()
    user_messages = [m for m in thread2_detail["messages"] if m["role"] == "user"]
    assert user_messages
    refs = user_messages[-1].get("referenced_thread_ids") or []
    assert str(thread_a_id) in [str(r) for r in refs]

    deleted = client.delete(f"/v1/chat/threads/{thread_a_id}", headers=user_a)
    assert deleted.status_code == 200
    assert client.get(f"/v1/chat/threads/{thread_a_id}", headers=user_a).status_code == 404

    # Tenant A still intact for later tests in same module run.
    assert tenant_id is not None


def test_chat_tool_loop_sse_and_json_modes_and_usage_events() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _headers()

    with db.connect(tenant_id=tenant_id) as conn:
        before_chat_usage = _usage_event_count(conn, tenant_id, "chat_turn")
        before_mcp_usage = _usage_event_count(conn, tenant_id, "mcp_tool")

    json_thread = client.post("/v1/chat/threads", headers=headers, json={"title": "JSON tool loop"})
    assert json_thread.status_code == 201
    json_thread_id = json_thread.json()["id"]

    json_turn = client.post(
        f"/v1/chat/threads/{json_thread_id}/messages",
        headers=headers,
        json={
            "message": "Show me the pipeline forecast report",
            "stream": False,
            "deterministic": True,
            "ui_context": {"active_view": "map"},
        },
    )
    assert json_turn.status_code == 200, json_turn.text
    payload = json_turn.json()
    assistant = payload["message"]
    usage = payload["usage"]
    assert usage.get("input_tokens", 0) + usage.get("output_tokens", 0) > 0

    tool_calls = assistant.get("tool_calls") or []
    assert any(tc.get("name") == "get_report" for tc in tool_calls)
    assert assistant.get("thinking_steps")
    assert any(
        e.get("type") == "tool_call_result" and e.get("name") == "get_report"
        for e in payload.get("events") or []
    )

    with db.connect(tenant_id=tenant_id) as conn:
        assert _usage_event_count(conn, tenant_id, "chat_turn") > before_chat_usage
        assert _usage_event_count(conn, tenant_id, "mcp_tool") > before_mcp_usage

    sse_thread = client.post("/v1/chat/threads", headers=headers, json={"title": "SSE graph"})
    assert sse_thread.status_code == 201
    sse_thread_id = sse_thread.json()["id"]

    with client.stream(
        "POST",
        f"/v1/chat/threads/{sse_thread_id}/messages",
        headers=headers,
        json={
            "message": "Show me the org graph",
            "stream": True,
            "deterministic": True,
        },
    ) as response:
        assert response.status_code == 200
        raw = "".join(response.iter_text())

    events = _parse_sse_events(raw)
    types = [e.get("type") for e in events]
    for required in (
        "thinking_delta",
        "tool_call_start",
        "tool_call_result",
        "text_delta",
        "ui_effects",
        "usage_snapshot",
        "done",
    ):
        assert required in types, types


def test_chat_sme_draft_card_and_deterministic_confirm_draft() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _headers()
    accounts_title = "Customer Accounts"
    agent_name = "Pipeline Dashboard Agent"

    with db.connect(tenant_id=tenant_id) as conn:
        before_accounts = _count_contexts_title(conn, tenant_id, accounts_title)
        before_agents = _count_agents_name(conn, tenant_id, agent_name)

    created_agent_id: str | None = None
    ephemeral_thread_ids: list[str] = []
    try:
        cancel_thread = client.post(
            "/v1/chat/threads",
            headers=headers,
            json={"title": "SME cancel"},
        )
        assert cancel_thread.status_code == 201
        cancel_thread_id = cancel_thread.json()["id"]
        ephemeral_thread_ids.append(cancel_thread_id)

        cancel_turn = client.post(
            f"/v1/chat/threads/{cancel_thread_id}/messages",
            headers=headers,
            json={
                "message": "Create an append_only collection titled Customer Accounts",
                "stream": False,
                "deterministic": True,
            },
        )
        assert cancel_turn.status_code == 200, cancel_turn.text
        cancel_assistant = cancel_turn.json()["message"]
        cancel_cards = [
            c
            for c in (cancel_assistant.get("ui_cards") or [])
            if c.get("kind") == "sme_draft_review"
        ]
        assert len(cancel_cards) == 1
        cancel_card = cancel_cards[0]
        assert cancel_card["status"] == "pending"
        assert cancel_card["assessment"] in {"worried", "terrified"}
        assert (cancel_card.get("advice") or "").strip()

        with db.connect(tenant_id=tenant_id) as conn:
            assert _count_contexts_title(conn, tenant_id, accounts_title) == before_accounts

        cancel_resp = client.post(
            f"/v1/chat/threads/{cancel_thread_id}/confirm-draft",
            headers=headers,
            json={
                "message_id": cancel_assistant["id"],
                "card_id": cancel_card["id"],
                "decision": "cancel",
            },
        )
        assert cancel_resp.status_code == 200, cancel_resp.text
        assert cancel_resp.json()["status"] == "cancelled"
        assert cancel_resp.json()["card"]["status"] == "cancelled"

        with db.connect(tenant_id=tenant_id) as conn:
            assert _count_contexts_title(conn, tenant_id, accounts_title) == before_accounts

        force_thread = client.post(
            "/v1/chat/threads",
            headers=headers,
            json={"title": "SME force"},
        )
        assert force_thread.status_code == 201
        force_thread_id = force_thread.json()["id"]
        ephemeral_thread_ids.append(force_thread_id)

        force_turn = client.post(
            f"/v1/chat/threads/{force_thread_id}/messages",
            headers=headers,
            json={
                "message": "Create a Pipeline Dashboard Agent",
                "stream": False,
                "deterministic": True,
            },
        )
        assert force_turn.status_code == 200, force_turn.text
        force_assistant = force_turn.json()["message"]
        force_cards = [
            c
            for c in (force_assistant.get("ui_cards") or [])
            if c.get("kind") == "sme_draft_review"
        ]
        assert len(force_cards) == 1
        force_card = force_cards[0]
        assert force_card["status"] == "pending"
        assert force_card["assessment"] in {"worried", "terrified"}
        assert (force_card.get("advice") or "").strip()
        assert force_card.get("tool") == "mutate_agent"

        with db.connect(tenant_id=tenant_id) as conn:
            assert _count_agents_name(conn, tenant_id, agent_name) == before_agents

        force_resp = client.post(
            f"/v1/chat/threads/{force_thread_id}/confirm-draft",
            headers=headers,
            json={
                "message_id": force_assistant["id"],
                "card_id": force_card["id"],
                "decision": "force",
            },
        )
        assert force_resp.status_code == 200, force_resp.text
        force_body = force_resp.json()
        assert force_body["status"] == "committed"
        invalidate = force_body.get("ui_effects", {}).get("invalidate_keys") or []
        assert invalidate

        persisted = client.get(f"/v1/chat/threads/{force_thread_id}", headers=headers).json()
        persisted_cards = [
            c
            for c in persisted["messages"][-1].get("ui_cards") or []
            if c.get("id") == force_card["id"]
        ]
        assert persisted_cards[0]["status"] == "committed"

        with db.connect(tenant_id=tenant_id) as conn:
            assert _count_agents_name(conn, tenant_id, agent_name) == before_agents + 1

        dup = client.post(
            f"/v1/chat/threads/{force_thread_id}/confirm-draft",
            headers=headers,
            json={
                "message_id": force_assistant["id"],
                "card_id": force_card["id"],
                "decision": "force",
            },
        )
        assert dup.status_code == 400

        commit_result = force_body.get("card", {}).get("commit_result") or {}
        result = commit_result.get("result") if isinstance(commit_result, dict) else None
        if isinstance(result, dict) and result.get("id"):
            created_agent_id = str(result["id"])
    finally:
        if created_agent_id is not None:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "delete from agents where tenant_id = %s and id = %s",
                        (tenant_id, UUID(created_agent_id)),
                    )
        for thread_id in ephemeral_thread_ids:
            client.delete(f"/v1/chat/threads/{thread_id}", headers=headers)


def test_chat_context_saturation_recommendation() -> None:
    client = TestClient(create_app())
    headers = _headers()

    thread = client.post("/v1/chat/threads", headers=headers, json={"title": "Saturation"})
    assert thread.status_code == 201
    thread_id = thread.json()["id"]

    turn = client.post(
        f"/v1/chat/threads/{thread_id}/messages",
        headers=headers,
        json={
            "message": "Summarize open opportunities",
            "stream": False,
            "deterministic": True,
            "simulate_saturation": True,
        },
    )
    assert turn.status_code == 200, turn.text
    usage = turn.json()["usage"]
    assert usage["saturation_pct"] >= 80.0
    assert usage["recommend_new_chat"] is True

    listed = client.get("/v1/chat/threads", headers=headers).json()["threads"]
    row = next(t for t in listed if t["id"] == thread_id)
    assert row["saturation_pct"] >= 80.0
    assert row["recommend_new_chat"] is True


def test_chat_system_prompt_communication_and_decision_rules() -> None:
    auth = AuthContext(
        tenant_id=uuid7(),
        actor_id="dev-admin",
        tenant_slug=TENANT_SLUG,
        mode="dev_bypass",
    )
    prompt = chat._build_system_prompt(
        auth=auth,
        ui_context={"active_view": "map"},
        referenced_excerpt="",
    )
    assert "## Communication style" in prompt
    assert "Default to 1–2 complete sentences." in prompt
    assert "**What I understand**" in prompt
    assert "**What I need from you**" in prompt
    assert "**Recommendation:**" in prompt
    assert prompt.index("## Communication style") < prompt.index("## MCP tools")
    assert "without repeating the full card text" in prompt


def test_chat_stream_error_logs_exception_and_emits_sse_error(monkeypatch, caplog) -> None:
    import handlers.chat as chat_handler

    thread_id = uuid7()
    auth = AuthContext(
        tenant_id=uuid7(),
        actor_id="dev-admin",
        tenant_slug=TENANT_SLUG,
        mode="dev_bypass",
    )

    monkeypatch.setattr(chat_handler.chat, "prepare_chat_turn", lambda **_kwargs: object())

    def _boom(_prepared):
        raise RuntimeError("simulated chat turn failure")
        yield  # pragma: no cover

    monkeypatch.setattr(chat_handler.chat, "stream_chat_turn", _boom)

    app = create_app()
    app.dependency_overrides[chat_handler.get_auth_context] = lambda: auth
    client = TestClient(app)

    monkeypatch.setenv("APP_ENV", "dev")
    with caplog.at_level("ERROR", logger="handlers.chat"):
        res = client.post(
            f"/v1/chat/threads/{thread_id}/messages",
            json={"message": "hello", "stream": True},
        )

    assert res.status_code == 200
    events = _parse_sse_events(res.text)
    assert events == [{"type": "error", "detail": "simulated chat turn failure"}]
    assert any("chat stream error" in rec.getMessage() for rec in caplog.records)

    # Production sanitizes unexpected exception messages behind a log reference ID.
    caplog.clear()
    monkeypatch.setenv("APP_ENV", "prod")
    with caplog.at_level("ERROR", logger="handlers.chat"):
        prod_res = client.post(
            f"/v1/chat/threads/{thread_id}/messages",
            json={"message": "hello", "stream": True},
        )

    assert prod_res.status_code == 200
    prod_events = _parse_sse_events(prod_res.text)
    assert len(prod_events) == 1
    assert prod_events[0]["type"] == "error"
    assert "simulated chat turn failure" not in prod_events[0]["detail"]
    assert "ref " in prod_events[0]["detail"]


def test_bedrock_parallel_tool_results_grouped_and_blank_text_omitted() -> None:
    """Consecutive tool messages must merge into one Bedrock user turn with multiple toolResults."""
    from aiorg.llm import _encode_bedrock_messages

    encoded = _encode_bedrock_messages(
        [
            {"role": "user", "content": "Run two tools"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tc-1", "name": "list_accounts", "arguments": {}},
                    {"id": "tc-2", "name": "get_report", "arguments": {"report_slug": "pipeline"}},
                ],
            },
            {"role": "tool", "tool_call_id": "tc-1", "content": '{"ok": true}'},
            {"role": "tool", "tool_call_id": "tc-2", "content": ""},
            {"role": "assistant", "content": "Done."},
        ]
    )

    assert [m["role"] for m in encoded] == ["user", "assistant", "user", "assistant"]
    # Assistant turn has no empty text block.
    assert all("text" not in b or b["text"] for b in encoded[1]["content"])
    assert [b["toolUse"]["toolUseId"] for b in encoded[1]["content"]] == ["tc-1", "tc-2"]
    # Tool results grouped into ONE user message, and blank result defaulted to non-empty text.
    tool_results = [b["toolResult"] for b in encoded[2]["content"]]
    assert [r["toolUseId"] for r in tool_results] == ["tc-1", "tc-2"]
    assert tool_results[1]["content"][0]["text"] == "ok"


def test_append_history_after_tool_turn_produces_strict_alternating_bedrock_messages() -> None:
    """Prior tool-calling assistant turns replay cleanly as text so Bedrock Converse stays valid."""
    from aiorg.chat import append_history_to_llm_messages
    from aiorg.llm import _encode_bedrock_messages

    llm_messages: list[dict[str, Any]] = []
    append_history_to_llm_messages(
        llm_messages,
        [
            {"role": "user", "content": "Check pipeline"},
            {
                "role": "assistant",
                "content": "Pipeline is $1.2M.",
                "tool_calls": [
                    {"name": "get_report", "ok": True, "summary": "get_report returned pipeline-forecast"}
                ],
            },
        ],
    )
    llm_messages.append({"role": "user", "content": "And what about Acme?"})

    encoded = _encode_bedrock_messages(llm_messages)
    assert [m["role"] for m in encoded] == ["user", "assistant", "user"]
    # No fabricated unsigned toolUse/toolResult blocks from history.
    assert all("toolUse" not in b and "toolResult" not in b for m in encoded for b in m["content"])
    assert "[Tools used:" in encoded[1]["content"][0]["text"]


def test_bedrock_provider_rejects_unsupported_model() -> None:
    import pytest
    from aiorg.llm import BedrockConverseProvider, LlmRequest

    provider = BedrockConverseProvider(region_name="us-west-2")
    with pytest.raises(ValueError, match="not supported on Bedrock"):
        provider.invoke(
            LlmRequest(
                model="gemini-2.5-pro",
                system="You are helpful.",
                messages=[{"role": "user", "content": "hi"}],
            )
        )


def test_chat_blank_message_returns_400_and_failed_turn_leaves_no_orphan_user_row(
    monkeypatch,
) -> None:
    app = create_app()
    client = TestClient(app)

    create_res = client.post("/v1/chat/threads", json={"model": "claude-sonnet-4-6"})
    assert create_res.status_code == 201
    thread_id = create_res.json()["id"]

    blank_res = client.post(
        f"/v1/chat/threads/{thread_id}/messages",
        json={"message": "   ", "stream": True},
    )
    assert blank_res.status_code == 400

    # Simulate an LLM provider crash mid-turn and confirm no orphaned user message is persisted.
    class _FailingProvider:
        def list_models(self):
            return [{"id": "claude-sonnet-4-6", "label": "Claude Sonnet 4.6", "provider": "test"}]

        def invoke(self, _req):
            raise RuntimeError("boom during invoke")

    monkeypatch.setattr("aiorg.llm.get_llm_provider", lambda: _FailingProvider())

    monkeypatch.setenv("APP_ENV", "dev")
    fail_res = client.post(
        f"/v1/chat/threads/{thread_id}/messages",
        json={"message": "will fail", "stream": True},
    )
    assert fail_res.status_code == 200
    events = _parse_sse_events(fail_res.text)
    assert any(e.get("type") == "error" for e in events)

    thread_after = client.get(f"/v1/chat/threads/{thread_id}").json()
    assert thread_after["messages"] == []


def test_ui_effects_accumulator_skips_invalidation_when_force_required() -> None:
    from aiorg.chat.effects import UiEffectsAccumulator

    acc = UiEffectsAccumulator()
    cards = acc.record_tool_result(
        tool_name="mutate_agent",
        tool_arguments={"agent_id": "a-1", "name": "Risky"},
        tool_result={
            "force_required": True,
            "applied": False,
            "assessment": "worried",
            "advice": "Too broad.",
        },
    )
    assert len(cards) == 1
    assert cards[0]["kind"] == "sme_draft_review"
    assert acc.to_dict() == {"invalidate_keys": [], "affected_node_ids": [], "navigate": None}


def _tenant_auth(tenant_id: UUID, slug: str, *, actor_id: str = "async-chat-user") -> AuthContext:
    return AuthContext(
        tenant_id=tenant_id,
        actor_id=actor_id,
        tenant_slug=slug,
        mode="dev_bypass",
    )


def test_async_chat_turns_rls_and_store_lifecycle() -> None:
    with _isolated_tenant() as (tenant_a, slug_a):
        with _isolated_tenant() as (tenant_b, _slug_b):
            auth_a = _tenant_auth(tenant_a, slug_a)
            with db.connect(tenant_id=tenant_a) as conn:
                thread = create_thread(conn, auth=auth_a, title="Async lifecycle")
                thread_id = UUID(thread["id"])
                turn, user_msg = create_queued_turn(
                    conn,
                    auth=auth_a,
                    thread_id=thread_id,
                    content="Hello async",
                    model="claude-sonnet-4-6",
                )
                turn_id = UUID(turn["id"])

                assert turn["status"] == "queued"
                assert user_msg["role"] == "user"
                assert "auth_snapshot" not in turn

                with conn.cursor() as cur:
                    cur.execute("savepoint sp_turn_conflict")
                with pytest.raises(ChatTurnConflictError):
                    create_queued_turn(
                        conn,
                        auth=auth_a,
                        thread_id=thread_id,
                        content="Second turn",
                        model="claude-sonnet-4-6",
                    )
                with conn.cursor() as cur:
                    cur.execute("rollback to savepoint sp_turn_conflict")

                hydrated = get_thread(conn, auth=auth_a, thread_id=thread_id)
                assert hydrated["active_turn"] is not None
                assert hydrated["active_turn"]["id"] == str(turn_id)
                assert hydrated["realtime"]["mode"] == "sse"

                claimed = claim_chat_turn_by_id(
                    conn,
                    tenant_id=tenant_a,
                    turn_id=turn_id,
                    worker_id="test-worker",
                )
                assert claimed is not None
                assert claimed["status"] == "running"

                dup_claim = claim_chat_turn_by_id(
                    conn,
                    tenant_id=tenant_a,
                    turn_id=turn_id,
                    worker_id="test-worker-2",
                )
                assert dup_claim is None

                append_turn_events(
                    conn,
                    tenant_id=tenant_a,
                    turn_id=turn_id,
                    events=[
                        {"type": "text_delta", "seq": 1, "turn_id": str(turn_id), "text": "a"},
                        {"type": "text_delta", "seq": 2, "turn_id": str(turn_id), "text": "b"},
                    ],
                )
                events = list_turn_events_after(
                    conn,
                    tenant_id=tenant_a,
                    turn_id=turn_id,
                    after_seq=0,
                )
                seqs = [int(e["seq"]) for e in events]
                assert seqs == sorted(seqs)
                assert seqs == [1, 2]
                after_one = list_turn_events_after(
                    conn,
                    tenant_id=tenant_a,
                    turn_id=turn_id,
                    after_seq=1,
                )
                assert [int(e["seq"]) for e in after_one] == [2]

                with conn.cursor() as cur:
                    cur.execute(
                        "select last_seq from chat_turns where id = %s",
                        (turn_id,),
                    )
                    assert int(cur.fetchone()["last_seq"]) == 2

            with db.connect(admin=True) as admin_conn:
                with admin_conn.cursor() as cur:
                    cur.execute(
                        "select count(*)::int as n from chat_turns where tenant_id = %s",
                        (tenant_a,),
                    )
                    assert cur.fetchone()["n"] >= 1

            with db.connect(tenant_id=tenant_b) as conn_b:
                with conn_b.cursor() as cur:
                    cur.execute("select count(*)::int as n from chat_turns")
                    assert cur.fetchone()["n"] == 0
                    cur.execute("select count(*)::int as n from chat_turn_events")
                    assert cur.fetchone()["n"] == 0

        with _isolated_tenant() as (tenant_c, slug_c):
            auth_c = _tenant_auth(tenant_c, slug_c)
            with db.connect(tenant_id=tenant_c) as conn:
                thread = create_thread(conn, auth=auth_c, title="Cancel tests")
                thread_id = UUID(thread["id"])
                queued_turn, _ = create_queued_turn(
                    conn,
                    auth=auth_c,
                    thread_id=thread_id,
                    content="Cancel me queued",
                    model="claude-sonnet-4-6",
                )
                queued_id = UUID(queued_turn["id"])
                cancelled = request_cancel_turn(
                    conn,
                    auth=auth_c,
                    thread_id=thread_id,
                    turn_id=queued_id,
                )
                assert cancelled["status"] == "cancelled"
                done_events = list_turn_events_after(
                    conn,
                    tenant_id=tenant_c,
                    turn_id=queued_id,
                    after_seq=0,
                )
                assert any(e.get("type") == "done" and e.get("status") == "cancelled" for e in done_events)

                thread2 = create_thread(conn, auth=auth_c, title="Cancel running")
                thread2_id = UUID(thread2["id"])
                running_turn, _ = create_queued_turn(
                    conn,
                    auth=auth_c,
                    thread_id=thread2_id,
                    content="Cancel me running",
                    model="claude-sonnet-4-6",
                )
                running_id = UUID(running_turn["id"])
                claim_chat_turn_by_id(
                    conn,
                    tenant_id=tenant_c,
                    turn_id=running_id,
                    worker_id="cancel-worker",
                )
                request_cancel_turn(
                    conn,
                    auth=auth_c,
                    thread_id=thread2_id,
                    turn_id=running_id,
                )
                assert is_turn_cancel_requested(
                    conn,
                    tenant_id=tenant_c,
                    turn_id=running_id,
                )


def test_async_chat_orphan_sweep_and_stale_turn_failure() -> None:
    with _isolated_tenant() as (tenant_id, slug):
        auth = _tenant_auth(tenant_id, slug)
        with db.connect(tenant_id=tenant_id) as conn:
            thread = create_thread(conn, auth=auth, title="Orphan sweep")
            thread_id = UUID(thread["id"])
            orphan_turn, _ = create_queued_turn(
                conn,
                auth=auth,
                thread_id=thread_id,
                content="Orphan candidate",
                model="claude-sonnet-4-6",
            )
            orphan_id = UUID(orphan_turn["id"])

        with db.connect(admin=True) as admin_conn:
            with admin_conn.cursor() as cur:
                cur.execute(
                    """
                    update chat_turns
                    set created_at = now() - interval '2 minutes'
                    where id = %s and tenant_id = %s
                    """,
                    (orphan_id, tenant_id),
                )

        orphans = list_orphaned_queued_turns_batch(limit=50, min_age_seconds=30)
        orphan_ids = {str(row["turn_id"]) for row in orphans}
        assert str(orphan_id) in orphan_ids

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select status from chat_turns where id = %s",
                    (orphan_id,),
                )
                assert cur.fetchone()["status"] == "queued"

        with db.connect(tenant_id=tenant_id) as conn:
            stale_thread = create_thread(conn, auth=auth, title="Stale running")
            stale_thread_id = UUID(stale_thread["id"])
            stale_turn, _ = create_queued_turn(
                conn,
                auth=auth,
                thread_id=stale_thread_id,
                content="Go stale",
                model="claude-sonnet-4-6",
            )
            stale_id = UUID(stale_turn["id"])
            claimed = claim_chat_turn_by_id(
                conn,
                tenant_id=tenant_id,
                turn_id=stale_id,
                worker_id="stale-worker",
            )
            assert claimed is not None

        with db.connect(admin=True) as admin_conn:
            with admin_conn.cursor() as cur:
                cur.execute(
                    """
                    update chat_turns
                    set updated_at = now() - interval '20 minutes'
                    where id = %s and tenant_id = %s
                    """,
                    (stale_id, tenant_id),
                )

        failed_rows = fail_stale_turns_batch(stale_minutes=16)
        failed_ids = {str(row["turn_id"]) for row in failed_rows}
        assert str(stale_id) in failed_ids

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select status, error_detail from chat_turns where id = %s",
                    (stale_id,),
                )
                row = cur.fetchone()
                assert row["status"] == "failed"
                assert row["error_detail"] == "Chat turn timed out before completing"

            error_events = list_turn_events_after(
                conn,
                tenant_id=tenant_id,
                turn_id=stale_id,
                after_seq=0,
            )
            assert any(e.get("type") == "error" for e in error_events)


def test_auth_context_snapshot_round_trip_and_fail_closed() -> None:
    group_a = uuid7()
    group_b = uuid7()
    original = AuthContext(
        tenant_id=uuid7(),
        actor_id="actor-snapshot",
        tenant_slug="snapshot-tenant",
        mode="dev_bypass",
        group_ids=(group_a, group_b),
        group_slugs=("eng", "ops"),
        is_admin=False,
        can_manage_secrets=False,
        token_scope="read_write",
        auth_channel="pat",
        email="snapshot@example.com",
        display_name="Snapshot User",
    )
    restored = AuthContext.from_snapshot(original.to_snapshot())
    assert restored == original

    minimal = AuthContext.from_snapshot(
        {"tenant_id": str(uuid7()), "actor_id": "u1"},
    )
    assert minimal.is_admin is False
    assert minimal.can_manage_secrets is False
    assert minimal.token_scope == "read_only"
    assert minimal.group_ids == ()

    with pytest.raises(ValueError):
        AuthContext.from_snapshot({"tenant_id": str(uuid7())})
    with pytest.raises(ValueError):
        AuthContext.from_snapshot({"actor_id": "u1"})


def test_async_chat_turn_full_lifecycle_events_and_sse_stream() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = {**_headers(), "X-Chat-Deterministic": "1"}

    with db.connect(tenant_id=tenant_id) as conn:
        before_chat_usage = _usage_event_count(conn, tenant_id, "chat_turn")
        before_compute_usage = _usage_event_count(conn, tenant_id, "compute")

    thread_res = client.post(
        "/v1/chat/threads",
        headers=headers,
        json={"title": "Async lifecycle"},
    )
    assert thread_res.status_code == 201, thread_res.text
    thread_id = thread_res.json()["id"]

    turn_res = client.post(
        f"/v1/chat/threads/{thread_id}/turns",
        headers=headers,
        json={"message": "Please show me the org graph map of our nodes"},
    )
    assert turn_res.status_code == 202, turn_res.text
    body = turn_res.json()
    turn = body["turn"]
    assert turn["status"] == "queued"
    assert body["user_message"]["role"] == "user"
    assert body["realtime"]["mode"] == "sse"
    turn_id = turn["id"]

    thread_active = client.get(f"/v1/chat/threads/{thread_id}", headers=headers).json()
    assert thread_active["active_turn"] is not None
    assert thread_active["active_turn"]["id"] == turn_id

    outcome = execute_queued_chat_turn(
        tenant_id,
        UUID(turn_id),
        worker_id="test-worker",
    )
    assert outcome["status"] == "succeeded"

    turn_detail = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}",
        headers=headers,
    )
    assert turn_detail.status_code == 200, turn_detail.text
    assert turn_detail.json()["turn"]["status"] == "succeeded"
    assert turn_detail.json()["turn"]["assistant_message_id"]

    events_res = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
        headers=headers,
        params={"after_seq": 0},
    )
    assert events_res.status_code == 200, events_res.text
    events = events_res.json()["events"]
    seqs = [int(e["seq"]) for e in events]
    assert seqs == list(range(1, len(seqs) + 1))

    tool_starts = [e for e in events if e.get("type") == "tool_call_start"]
    assert tool_starts
    start = tool_starts[0]
    assert start.get("tool_call_id")
    assert start.get("name")
    assert isinstance(start.get("arguments"), dict)

    tool_results = [e for e in events if e.get("type") == "tool_call_result"]
    assert tool_results
    result = tool_results[0]
    assert result.get("tool_call_id") == start["tool_call_id"]
    assert result.get("name") == start["name"]
    assert "ok" in result
    assert isinstance(result.get("summary"), str)

    assert any(e.get("type") == "text_delta" for e in events)
    assert any(e.get("type") == "usage_snapshot" for e in events)
    done_events = [e for e in events if e.get("type") == "done"]
    assert len(done_events) == 1
    assert done_events[0].get("status") == "succeeded"

    tail_res = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
        headers=headers,
        params={"after_seq": 2},
    )
    assert tail_res.status_code == 200
    tail_seqs = [int(e["seq"]) for e in tail_res.json()["events"]]
    assert all(seq > 2 for seq in tail_seqs)

    stream_res = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}/stream",
        headers=headers,
        params={"after_seq": 0},
    )
    assert stream_res.status_code == 200
    assert stream_res.headers.get("content-type", "").startswith("text/event-stream")
    sse_events = _parse_sse_events(stream_res.text)
    assert {int(e["seq"]) for e in sse_events if "seq" in e} >= set(seqs)
    assert any(e.get("type") == "done" for e in sse_events)

    thread_done = client.get(f"/v1/chat/threads/{thread_id}", headers=headers).json()
    assert thread_done["active_turn"] is None
    assert len(thread_done["messages"]) == 2
    user_msgs = [m for m in thread_done["messages"] if m["role"] == "user"]
    assert len(user_msgs) == 1

    with db.connect(tenant_id=tenant_id) as conn:
        assert _usage_event_count(conn, tenant_id, "chat_turn") > before_chat_usage
        assert _usage_event_count(conn, tenant_id, "compute") > before_compute_usage


def test_async_chat_turn_multi_tool_batch_and_non_admin_rbac() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    member_id = f"async-member-{secrets.token_hex(4)}"
    headers = _user_headers(member_id, "sales")

    thread_res = client.post(
        "/v1/chat/threads",
        headers=headers,
        json={"title": "Multi-tool RBAC"},
    )
    assert thread_res.status_code == 201, thread_res.text
    thread_id = thread_res.json()["id"]

    turn_res = client.post(
        f"/v1/chat/threads/{thread_id}/turns",
        headers=headers,
        json={"message": "Run tooling for my request"},
    )
    assert turn_res.status_code == 202, turn_res.text
    turn_id = UUID(turn_res.json()["turn"]["id"])

    captured_auths: list[AuthContext] = []
    real_call = mcp_tools.call_mcp_tool

    def _recording_call(conn, *, auth, name, arguments, record_usage=True):
        captured_auths.append(auth)
        return real_call(
            conn,
            auth=auth,
            name=name,
            arguments=arguments,
            record_usage=record_usage,
        )

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select auth_snapshot from chat_turns where id = %s and tenant_id = %s",
                (turn_id, tenant_id),
            )
            snapshot_row = cur.fetchone()
    assert snapshot_row
    restored = AuthContext.from_snapshot(snapshot_row["auth_snapshot"])
    assert restored.can_manage_secrets is False
    assert restored.is_admin is False

    import aiorg.chat.turn as turn_module

    turn_module.mcp_tools.call_mcp_tool = _recording_call
    try:
        outcome = execute_queued_chat_turn(
            tenant_id,
            turn_id,
            worker_id="rbac-worker",
            provider=_StubBatchToolProvider(),
        )
    finally:
        turn_module.mcp_tools.call_mcp_tool = real_call

    assert outcome["status"] == "succeeded"
    assert captured_auths
    assert all(not auth.can_manage_secrets for auth in captured_auths)
    assert all(not auth.is_admin for auth in captured_auths)

    with db.connect(tenant_id=tenant_id) as conn:
        with pytest.raises(PermissionError):
            mcp_tools.call_mcp_tool(
                conn,
                auth=restored,
                name="manage_secrets",
                arguments={
                    "action": "create",
                    "name": "rbac-blocked-secret",
                    "connector_type": "zendesk",
                    "secret_value": "must-not-persist",
                },
            )

    turn_get = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}",
        headers=headers,
    ).json()["turn"]
    assert turn_get["status"] == "succeeded"
    assert len(turn_get.get("tool_calls") or []) == 2
    ui_effects = turn_get.get("ui_effects") or {}
    assert ui_effects.get("invalidate_keys") or ui_effects.get("affected_node_ids")


def test_async_chat_turn_cooperative_cancellation_queued_and_running() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _headers()

    queued_thread = client.post(
        "/v1/chat/threads",
        headers=headers,
        json={"title": "Queued cancel"},
    ).json()["id"]
    queued_turn = client.post(
        f"/v1/chat/threads/{queued_thread}/turns",
        headers=headers,
        json={"message": "Cancel while queued"},
    )
    assert queued_turn.status_code == 202
    queued_turn_id = UUID(queued_turn.json()["turn"]["id"])

    cancel_queued = client.post(
        f"/v1/chat/threads/{queued_thread}/turns/{queued_turn_id}/cancel",
        headers=headers,
    )
    assert cancel_queued.status_code == 200
    assert cancel_queued.json()["turn"]["status"] == "cancelled"

    noop = execute_queued_chat_turn(
        tenant_id,
        queued_turn_id,
        worker_id="cancel-test-worker",
    )
    assert noop["status"] == "noop"

    queued_events = client.get(
        f"/v1/chat/threads/{queued_thread}/turns/{queued_turn_id}/events",
        headers=headers,
        params={"after_seq": 0},
    ).json()["events"]
    assert any(
        e.get("type") == "done" and e.get("status") == "cancelled" for e in queued_events
    )

    running_thread = client.post(
        "/v1/chat/threads",
        headers=headers,
        json={"title": "Running cancel"},
    ).json()["id"]
    running_turn = client.post(
        f"/v1/chat/threads/{running_thread}/turns",
        headers=headers,
        json={"message": "Cancel while running"},
    )
    assert running_turn.status_code == 202
    running_turn_id = UUID(running_turn.json()["turn"]["id"])

    tool_invocations: list[str] = []
    real_call = mcp_tools.call_mcp_tool

    def _cancel_after_first(conn, *, auth, name, arguments, record_usage=True):
        result = real_call(
            conn,
            auth=auth,
            name=name,
            arguments=arguments,
            record_usage=record_usage,
        )
        tool_invocations.append(name)
        if len(tool_invocations) == 1:
            cancel_running = client.post(
                f"/v1/chat/threads/{running_thread}/turns/{running_turn_id}/cancel",
                headers=headers,
            )
            assert cancel_running.status_code == 200
        return result

    import aiorg.chat.turn as turn_module

    turn_module.mcp_tools.call_mcp_tool = _cancel_after_first
    try:
        running_outcome = execute_queued_chat_turn(
            tenant_id,
            running_turn_id,
            worker_id="cancel-running-worker",
            provider=_StubDualToolCancelProvider(),
        )
    finally:
        turn_module.mcp_tools.call_mcp_tool = real_call

    assert running_outcome["status"] == "cancelled"
    assert tool_invocations == ["get_org_graph"]

    running_detail = client.get(
        f"/v1/chat/threads/{running_thread}/turns/{running_turn_id}",
        headers=headers,
    ).json()["turn"]
    assert running_detail["status"] == "cancelled"

    running_events = client.get(
        f"/v1/chat/threads/{running_thread}/turns/{running_turn_id}/events",
        headers=headers,
        params={"after_seq": 0},
    ).json()["events"]
    assert any(
        e.get("type") == "done" and e.get("status") == "cancelled" for e in running_events
    )


def test_async_chat_turn_guards_conflict_isolation_readonly_and_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    owner_headers = _headers("guard-owner")
    other_headers = _headers("other-user")

    thread_id = client.post(
        "/v1/chat/threads",
        headers=owner_headers,
        json={"title": "Guards"},
    ).json()["id"]

    first = client.post(
        f"/v1/chat/threads/{thread_id}/turns",
        headers={**owner_headers, "X-Chat-Deterministic": "1"},
        json={"message": "Show me the org graph map"},
    )
    assert first.status_code == 202
    turn_id = first.json()["turn"]["id"]

    conflict = client.post(
        f"/v1/chat/threads/{thread_id}/turns",
        headers={**owner_headers, "X-Chat-Deterministic": "1"},
        json={"message": "Second concurrent turn"},
    )
    assert conflict.status_code == 409

    assert (
        client.post(
            f"/v1/chat/threads/{thread_id}/turns",
            headers={**other_headers, "X-Chat-Deterministic": "1"},
            json={"message": "cross-user"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/chat/threads/{thread_id}/turns/{turn_id}",
            headers=other_headers,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
            headers=other_headers,
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/v1/chat/threads/{thread_id}/turns/{turn_id}/stream",
            headers=other_headers,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/chat/threads/{thread_id}/turns/{turn_id}/cancel",
            headers=other_headers,
        ).status_code
        == 404
    )

    with _isolated_tenant() as (_foreign_tenant, foreign_slug):
        foreign_headers = _headers("dev-admin", foreign_slug)
        assert (
            client.post(
                f"/v1/chat/threads/{thread_id}/turns",
                headers={**foreign_headers, "X-Chat-Deterministic": "1"},
                json={"message": "cross-tenant"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/v1/chat/threads/{thread_id}/turns/{turn_id}",
                headers=foreign_headers,
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
                headers=foreign_headers,
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/v1/chat/threads/{thread_id}/turns/{turn_id}/stream",
                headers=foreign_headers,
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/v1/chat/threads/{thread_id}/turns/{turn_id}/cancel",
                headers=foreign_headers,
            ).status_code
            == 404
        )

    admin_headers = _headers()
    ro_create = client.post(
        "/v1/access/api-keys",
        headers=admin_headers,
        json={"name": f"pytest-ro-chat-{secrets.token_hex(4)}", "scope": "read_only"},
    )
    assert ro_create.status_code == 201, ro_create.text
    ro_pat = ro_create.json()["token"]

    iso_thread = client.post(
        "/v1/chat/threads",
        headers=admin_headers,
        json={"title": "Read-only guard"},
    ).json()["id"]
    assert (
        client.post(
            f"/v1/chat/threads/{iso_thread}/turns",
            headers={**_bearer(ro_pat), "X-Tenant-Slug": TENANT_SLUG},
            json={"message": "read only post"},
        ).status_code
        == 403
    )

    rw_turn = client.post(
        f"/v1/chat/threads/{iso_thread}/turns",
        headers={**admin_headers, "X-Chat-Deterministic": "1"},
        json={"message": "rw setup turn"},
    )
    assert rw_turn.status_code == 202
    iso_turn_id = rw_turn.json()["turn"]["id"]
    assert (
        client.post(
            f"/v1/chat/threads/{iso_thread}/turns/{iso_turn_id}/cancel",
            headers={**_bearer(ro_pat), "X-Tenant-Slug": TENANT_SLUG},
        ).status_code
        == 403
    )

    allowance_thread = client.post(
        "/v1/chat/threads",
        headers=admin_headers,
        json={"title": "Allowance guard"},
    ).json()["id"]

    with db.connect(tenant_id=tenant_id) as conn:
        before_msgs = _count_table_rows(conn, "chat_messages", tenant_id)
        before_turns = _count_table_rows(conn, "chat_turns", tenant_id)

    def _deny_allowance(*_args, **_kwargs):
        raise AllowanceExceededError("allowance exhausted")

    monkeypatch.setattr("handlers.chat.usage_meter.require_allowance", _deny_allowance)
    denied = client.post(
        f"/v1/chat/threads/{allowance_thread}/turns",
        headers={**admin_headers, "X-Chat-Deterministic": "1"},
        json={"message": "should not enqueue"},
    )
    assert denied.status_code == 402

    with db.connect(tenant_id=tenant_id) as conn:
        assert _count_table_rows(conn, "chat_messages", tenant_id) == before_msgs
        assert _count_table_rows(conn, "chat_turns", tenant_id) == before_turns

    client.post(f"/v1/chat/threads/{thread_id}/turns/{turn_id}/cancel", headers=owner_headers)
    client.post(f"/v1/chat/threads/{iso_thread}/turns/{iso_turn_id}/cancel", headers=admin_headers)
    client.delete(f"/v1/chat/threads/{thread_id}", headers=owner_headers)
    client.delete(f"/v1/chat/threads/{iso_thread}", headers=admin_headers)
    client.delete(f"/v1/chat/threads/{allowance_thread}", headers=admin_headers)