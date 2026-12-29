from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from aiorg import chat, db, mcp_tools
from aiorg.auth import AuthContext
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


def test_auth_context_snapshot_round_trip_and_fail_closed() -> None:
    from aiorg.auth import AuthContext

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


