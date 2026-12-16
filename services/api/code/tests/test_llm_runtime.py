from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from aiorg import db
from aiorg.executor import execute_agent_run
from aiorg.llm import (
    MODEL_CATALOG,
    AnthropicProvider,
    BedrockConverseProvider,
    DirectApiRouterProvider,
    GeminiProvider,
    LocalDeterministicProvider,
    LlmRequest,
    LlmResponse,
    assert_llm_config,
    get_llm_provider,
)
from aiorg.seed import PROSPECT_CALLS_PATH, TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app

_EXPECTED_CATALOG = {
    "claude-sonnet-4-6": "anthropic",
    "claude-opus-4-6": "anthropic",
    "gemini-2.5-pro": "google",
    "gemini-2.5-flash": "google",
}

_REQUIRED_DAG_AGENTS = {
    "cx-ear",
    "product-ear",
    "account-ear",
    "product-researcher",
    "cx-evangelist",
    "account-updater",
    "opportunity-updater",
    "bug-triage",
    "product-manager",
    "objection-analyst",
    "battlecard-writer",
    "engineering-planning",
}

_DOCUMENT_OUTPUT_PATHS = (
    "research/product-gaps",
    "research/cx-pains",
    "marketing/objection-handling",
)

_KEYED_COLLECTION_PATHS = (
    "cx/call-notes",
    "product/call-notes",
    "sales/call-notes",
    "product/prds",
    "engineering/bugs",
    "engineering/stories",
)


def _admin_headers() -> dict[str, str]:
    return {"X-Tenant-Slug": TENANT_SLUG, "X-Dev-User-Id": "dev-admin"}


def _model_ids(models: list[Any]) -> list[str]:
    if not models:
        return []
    first = models[0]
    if isinstance(first, str):
        return list(models)
    if hasattr(first, "id"):
        return [m.id for m in models]
    return [m["id"] for m in models]


def _catalog_by_id() -> dict[str, dict[str, str]]:
    if isinstance(MODEL_CATALOG, dict):
        return MODEL_CATALOG
    return {entry["id"]: entry for entry in MODEL_CATALOG}


def _catalog_provider(model_id: str) -> str:
    entry = _catalog_by_id()[model_id]
    if isinstance(entry, dict):
        return entry["provider"]
    return entry.provider


def _sample_messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "Summarize the latest customer call."}]


def test_model_catalog_exactly_four_providers() -> None:
    by_id = _catalog_by_id()
    assert set(by_id.keys()) == set(_EXPECTED_CATALOG.keys())
    assert "gpt-5.4" not in by_id
    for model_id, provider in _EXPECTED_CATALOG.items():
        assert _catalog_provider(model_id) == provider


def test_llm_request_and_response_shapes() -> None:
    req = LlmRequest(
        model="claude-sonnet-4-6",
        system="You are a helpful analyst.",
        messages=_sample_messages(),
    )
    assert req.model == "claude-sonnet-4-6"
    assert req.system == "You are a helpful analyst."
    assert req.messages == _sample_messages()
    assert req.allow_internet_access is False
    assert req.temperature is None
    assert req.max_tokens is None
    assert req.output_schema is None
    assert hasattr(req, "metadata")

    provider = LocalDeterministicProvider()
    response = provider.invoke(req)
    for field in (
        "text",
        "model",
        "provider",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "structured_output",
        "langfuse_trace_id",
    ):
        assert hasattr(response, field)


def test_anthropic_provider_list_models_and_invoke() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "claude-sonnet-4-6", "max_tokens": 128000},
                        {"id": "claude-opus-4-6", "max_tokens": 128000},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Anthropic summary."}],
                "usage": {"input_tokens": 120, "output_tokens": 48},
                "model": "claude-sonnet-4-6",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = AnthropicProvider(api_key="anthropic-test-key", client=client)

    models = _model_ids(provider.list_models())
    assert set(models) == {"claude-sonnet-4-6", "claude-opus-4-6"}

    request = LlmRequest(
        model="claude-sonnet-4-6",
        system="System prompt",
        messages=_sample_messages(),
        allow_internet_access=True,
        max_tokens=2048,
    )
    response = provider.invoke(request)
    assert response.text == "Anthropic summary."
    assert response.input_tokens == 120
    assert response.output_tokens == 48
    assert response.cost_usd > 0

    assert len(captured) == 1
    outbound = captured[0]
    assert str(outbound.url) == "https://api.anthropic.com/v1/messages"
    assert outbound.headers["x-api-key"] == "anthropic-test-key"
    assert outbound.headers["anthropic-version"]
    body = json.loads(outbound.content.decode())
    assert body["model"] == "claude-sonnet-4-6"
    assert body["system"] == "System prompt"
    assert body["messages"] == _sample_messages()
    assert body["max_tokens"] == 2048
    tools = body.get("tools") or []
    assert any(
        "web" in json.dumps(tool).lower() or "search" in json.dumps(tool).lower()
        for tool in tools
    )

    # When max_tokens is omitted, AnthropicProvider interrogates /v1/models and uses the model ceiling.
    captured.clear()
    default_resp = provider.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="System prompt",
            messages=_sample_messages(),
        )
    )
    assert default_resp.text == "Anthropic summary."
    assert [req.url.path for req in captured] == ["/v1/models", "/v1/messages"]
    default_body = json.loads(captured[1].content.decode())
    assert default_body["max_tokens"] == 128000


def test_gemini_provider_list_models_and_invoke() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": "Gemini synthesis."}]}}
                ],
                "usageMetadata": {
                    "promptTokenCount": 88,
                    "candidatesTokenCount": 44,
                },
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GeminiProvider(api_key="gemini-test-key", client=client)

    models = _model_ids(provider.list_models())
    assert set(models) == {"gemini-2.5-pro", "gemini-2.5-flash"}

    request = LlmRequest(
        model="gemini-2.5-pro",
        system="System prompt",
        messages=_sample_messages(),
        allow_internet_access=True,
    )
    response = provider.invoke(request)
    assert response.text == "Gemini synthesis."
    assert response.input_tokens == 88
    assert response.output_tokens == 44
    assert response.cost_usd > 0

    assert len(captured) == 1
    outbound = captured[0]
    assert ":generateContent" in str(outbound.url)
    assert "gemini-2.5-pro" in str(outbound.url)
    assert "key=gemini-test-key" in str(outbound.url) or outbound.headers.get("x-goog-api-key")
    body = json.loads(outbound.content.decode())
    assert body.get("systemInstruction") is not None
    assert body.get("contents") is not None
    assert body.get("generationConfig") is not None
    tools = body.get("tools") or []
    assert any("google_search" in json.dumps(tool) for tool in tools)


def test_direct_api_router_env_and_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        DirectApiRouterProvider()

    monkeypatch.setenv("GEMINI_API_KEY", "your_api_key_here")
    with pytest.raises(RuntimeError):
        DirectApiRouterProvider()

    anthropic_calls: list[httpx.Request] = []
    gemini_calls: list[httpx.Request] = []

    def anthropic_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "claude-opus-4-6", "max_tokens": 128000}]},
            )
        anthropic_calls.append(request)
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "from anthropic"}],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    def gemini_handler(request: httpx.Request) -> httpx.Response:
        gemini_calls.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": "from gemini"}]}}],
                "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 6},
            },
        )

    anthropic = AnthropicProvider(
        api_key="anthropic-key",
        client=httpx.Client(transport=httpx.MockTransport(anthropic_handler)),
    )
    gemini = GeminiProvider(
        api_key="gemini-key",
        client=httpx.Client(transport=httpx.MockTransport(gemini_handler)),
    )

    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    gemini_only = DirectApiRouterProvider(providers=[gemini])
    assert set(_model_ids(gemini_only.list_models())) == {
        "gemini-2.5-pro",
        "gemini-2.5-flash",
    }
    fallback = gemini_only.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="sys",
            messages=_sample_messages(),
        )
    )
    assert fallback.text == "from gemini"
    assert len(gemini_calls) == 1
    assert not anthropic_calls

    router = DirectApiRouterProvider(providers=[anthropic, gemini])
    assert set(_model_ids(router.list_models())) == set(_EXPECTED_CATALOG.keys())

    router.invoke(
        LlmRequest(model="claude-opus-4-6", system="sys", messages=_sample_messages())
    )
    router.invoke(
        LlmRequest(model="gemini-2.5-flash", system="sys", messages=_sample_messages())
    )
    assert len(anthropic_calls) == 1
    assert len(gemini_calls) == 2


def test_bedrock_converse_provider_invoke(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    class FakeBedrockClient:
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {
                "output": {
                    "message": {
                        "content": [{"text": "Bedrock output."}],
                    }
                },
                "usage": {"inputTokens": 33, "outputTokens": 17},
            }

    provider = BedrockConverseProvider(client=FakeBedrockClient())
    models = _model_ids(provider.list_models())
    assert set(models) == {"claude-sonnet-4-6", "claude-opus-4-6"}

    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    response = provider.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="You update CRM notes.",
            messages=_sample_messages(),
        )
    )
    assert response.text == "Bedrock output."
    assert response.input_tokens == 33
    assert response.output_tokens == 17
    assert response.langfuse_trace_id in (None, "")

    assert calls[0]["modelId"] == "us.anthropic.claude-sonnet-4-6"
    assert calls[0]["system"]
    assert calls[0]["messages"]

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    traced = provider.invoke(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="trace me",
            messages=_sample_messages(),
        )
    )
    assert traced.langfuse_trace_id


def test_local_deterministic_provider_deterministic_and_schema() -> None:
    provider = LocalDeterministicProvider()
    assert set(_model_ids(provider.list_models())) == set(_EXPECTED_CATALOG.keys())

    req = LlmRequest(
        model="gemini-2.5-flash",
        system="system",
        messages=_sample_messages(),
    )
    first = provider.invoke(req)
    second = provider.invoke(req)
    assert first.text == second.text
    assert first.model == "gemini-2.5-flash"
    assert first.input_tokens > 0
    assert first.output_tokens > 0

    schema_req = LlmRequest(
        model="claude-sonnet-4-6",
        system="system",
        messages=_sample_messages(),
        output_schema={
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    )
    structured = provider.invoke(schema_req)
    json.loads(structured.text)
    assert structured.structured_output is not None
    assert "summary" in structured.structured_output


def test_get_llm_provider_env_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("LLM_BACKEND", "local_deterministic")
    with pytest.raises(RuntimeError):
        assert_llm_config()
    with pytest.raises(RuntimeError):
        get_llm_provider()

    monkeypatch.setenv("LLM_BACKEND", "direct")
    with pytest.raises(RuntimeError):
        assert_llm_config()
    with pytest.raises(RuntimeError):
        get_llm_provider()

    monkeypatch.setenv("LLM_BACKEND", "bedrock")
    assert_llm_config()
    assert isinstance(get_llm_provider(), BedrockConverseProvider)

    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("LLM_BACKEND", "local_deterministic")
    assert isinstance(get_llm_provider(), LocalDeterministicProvider)

    monkeypatch.setenv("LLM_BACKEND", "direct")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    assert isinstance(get_llm_provider(), DirectApiRouterProvider)

    monkeypatch.setenv("LLM_BACKEND", "bedrock")
    assert isinstance(get_llm_provider(), BedrockConverseProvider)


def test_execute_agent_run_percolates_across_dag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("LLM_BACKEND", "local_deterministic")

    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()
    provider = LocalDeterministicProvider()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (tenant_id, PROSPECT_CALLS_PATH),
            )
            conversations_id = str(cur.fetchone()["id"])

            keyed_baselines: dict[str, int] = {}
            for col_path in _KEYED_COLLECTION_PATHS:
                cur.execute(
                    """
                    select count(*) as n
                    from contexts
                    where tenant_id = %s and path like %s and id <> (
                      select id from contexts where tenant_id = %s and path = %s
                    )
                    """,
                    (tenant_id, f"{col_path}/%", tenant_id, col_path),
                )
                keyed_baselines[col_path] = cur.fetchone()["n"]

    conversation_markdown = "\n".join(
        [
            "# Enterprise discovery call — Pindrop",
            "",
            "Prospect compared us to a competitor on outbound fraud detection.",
            "They need SCIM provisioning but saw delays in our staging tenant.",
            "Pricing objection: annual commit vs monthly pilot.",
            "Feature request: granular role-based audit exports for security reviews.",
        ]
    )
    post_resp = client.post(
        f"/v1/contexts/{conversations_id}/children",
        headers=headers,
        json={
            "key": f"dogfood-percolation-{uuid7()}",
            "title": "Synthetic Pindrop discovery call",
            "properties": {
                "account": "Pindrop",
                "competitor": "Incumbent vendor",
                "topics": ["scim", "pricing", "feature-request"],
            },
            "markdown": conversation_markdown,
            "change_summary": "Synthetic dogfood percolation conversation",
        },
    )
    assert post_resp.status_code == 201, post_resp.text

    succeeded_agent_ids: set[UUID] = set()
    executed_run_ids: set[UUID] = set()

    for _ in range(50):
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update agent_runs
                    set run_after = now()
                    where tenant_id = %s and status = 'pending'
                    """,
                    (tenant_id,),
                )
                cur.execute(
                    "select * from claim_ready_agent_runs(%s, %s)",
                    (10, "test-worker"),
                )
                claimed = cur.fetchall()

        if not claimed:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select count(*) as n
                        from agent_runs
                        where tenant_id = %s and status = 'pending'
                        """,
                        (tenant_id,),
                    )
                    pending = cur.fetchone()["n"]
            if pending == 0:
                break
            continue

        for run in claimed:
            run_dict = dict(run)
            executed_run_ids.add(run_dict["id"])
            result = execute_agent_run(run_dict, provider=provider)
            assert result["status"] in {"succeeded", "skipped_noop", "failed"}
            if result["status"] == "succeeded":
                succeeded_agent_ids.add(run_dict["agent_id"])

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.slug, r.status, count(*) as n
                from agent_runs r
                join agents a on a.id = r.agent_id
                where r.tenant_id = %s
                group by a.slug, r.status
                """,
                (tenant_id,),
            )
            status_rows = cur.fetchall()
            failed = [row for row in status_rows if row["status"] == "failed"]
            assert failed == [], status_rows

            cur.execute(
                """
                select distinct a.slug
                from agent_runs r
                join agents a on a.id = r.agent_id
                where r.tenant_id = %s and r.status = 'succeeded'
                """,
                (tenant_id,),
            )
            succeeded_slugs = {row["slug"] for row in cur.fetchall()}
            assert len(succeeded_slugs) >= 10
            assert _REQUIRED_DAG_AGENTS.issubset(succeeded_slugs)

            for doc_path in _DOCUMENT_OUTPUT_PATHS:
                cur.execute(
                    """
                    select cv.id
                    from context_versions cv
                    join contexts c on c.id = cv.context_id
                    where c.tenant_id = %s
                      and c.path = %s
                      and cv.actor_type = 'agent'
                    order by cv.created_at desc
                    limit 1
                    """,
                    (tenant_id, doc_path),
                )
                version = cur.fetchone()
                assert version is not None, doc_path
                cur.execute(
                    """
                    select count(*) as n
                    from version_sources
                    where context_version_id = %s
                    """,
                    (version["id"],),
                )
                assert cur.fetchone()["n"] > 0, doc_path

            for col_path in _KEYED_COLLECTION_PATHS:
                cur.execute(
                    """
                    select count(*) as n
                    from contexts
                    where tenant_id = %s and path like %s and id <> (
                      select id from contexts where tenant_id = %s and path = %s
                    )
                    """,
                    (tenant_id, f"{col_path}/%", tenant_id, col_path),
                )
                child_count = cur.fetchone()["n"]
                assert child_count > keyed_baselines[col_path], col_path

            cur.execute(
                """
                select meter_kind, count(*) as n
                from usage_events
                where tenant_id = %s
                  and source_type = 'agent_run'
                  and meter_kind in ('llm_input_tokens', 'llm_output_tokens')
                group by meter_kind
                """,
                (tenant_id,),
            )
            usage_rows = {row["meter_kind"]: row["n"] for row in cur.fetchall()}
            assert usage_rows.get("llm_input_tokens", 0) > 0
            assert usage_rows.get("llm_output_tokens", 0) > 0
            assert len(executed_run_ids) >= len(succeeded_agent_ids)

    seed_dogfood(reset=True)


def test_execute_agent_run_skips_noop() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    provider = MagicMock(spec=LocalDeterministicProvider)

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, active_version_id
                from agents
                where tenant_id = %s and slug = 'product-researcher'
                """,
                (tenant_id,),
            )
            agent = cur.fetchone()
            run_id = uuid7()
            cur.execute(
                """
                insert into agent_runs (
                  id, tenant_id, agent_id, agent_version_id, status,
                  trigger_reason, has_direct_change
                ) values (
                  %s, %s, %s, %s, 'running', 'upstream_wave', false
                )
                """,
                (run_id, tenant_id, agent["id"], agent["active_version_id"]),
            )
            cur.execute("select * from agent_runs where id = %s", (run_id,))
            run = cur.fetchone()

    result = execute_agent_run(dict(run), provider=provider)
    assert result["status"] == "skipped_noop"
    provider.invoke.assert_not_called()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute("select status from agent_runs where id = %s", (run_id,))
            row = cur.fetchone()
    assert row["status"] == "skipped_noop"


def test_execute_agent_run_retries_and_reports_human_status_and_error() -> None:
    from decimal import Decimal

    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _admin_headers()

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, active_version_id
                from agents
                where tenant_id = %s and slug = 'product-ear'
                """,
                (tenant_id,),
            )
            agent = cur.fetchone()
            cur.execute(
                """
                delete from agent_runs
                where tenant_id = %s and agent_id = %s and status in ('pending', 'running')
                """,
                (tenant_id, agent["id"]),
            )
            run_id = uuid7()
            cur.execute(
                """
                insert into agent_runs (
                  id, tenant_id, agent_id, agent_version_id, status,
                  trigger_reason, has_direct_change, attempt_count
                ) values (
                  %s, %s, %s, %s, 'running', 'commit', true, 1
                )
                """,
                (run_id, tenant_id, agent["id"], agent["active_version_id"]),
            )
            cur.execute("select * from agent_runs where id = %s", (run_id,))
            run = dict(cur.fetchone())

    observed_running_status: list[str | None] = []

    class TruncatingThenFailingProvider:
        def list_models(self) -> list[dict[str, str]]:
            return list(MODEL_CATALOG)

        def invoke(self, request: LlmRequest) -> LlmResponse:
            with db.connect(tenant_id=tenant_id) as check_conn:
                with check_conn.cursor() as check_cur:
                    check_cur.execute(
                        "select error_message from agent_runs where id = %s",
                        (run_id,),
                    )
                    observed_running_status.append(check_cur.fetchone()["error_message"])
            return LlmResponse(
                text='{"change_summary": "cut off',
                model=request.model,
                provider="anthropic",
                input_tokens=100,
                output_tokens=200,
                cost_usd=Decimal("0.003300"),
                raw={"stop_reason": "max_tokens"},
            )

    provider = TruncatingThenFailingProvider()

    # Attempt 1 -> transitions back to pending with retry message
    res1 = execute_agent_run(run, provider=provider)
    assert res1["status"] == "retrying"
    assert res1["error"] == "LLM call failure (token limit exceeded)"
    assert observed_running_status and observed_running_status[0]

    detail_retry = client.get(f"/v1/agents/{agent['id']}", headers=headers).json()
    retry_row = next(r for r in detail_retry["status"]["runs"] if r["id"] == str(run_id))
    assert retry_row["status"] == "pending"
    assert retry_row["error_message"] == (
        "Retrying (attempt 1/3): LLM call failure (token limit exceeded)"
    )
    assert retry_row["input_tokens"] == 100
    assert retry_row["output_tokens"] == 200

    # Simulate worker claiming attempt 3 (final attempt) -> marks failed
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update agent_runs
                set status = 'running', attempt_count = 3
                where id = %s
                returning *
                """,
                (run_id,),
            )
            run_attempt_3 = dict(cur.fetchone())

    res3 = execute_agent_run(run_attempt_3, provider=provider)
    assert res3["status"] == "failed"
    assert res3["error"] == "LLM call failure (token limit exceeded)"

    detail_failed = client.get(f"/v1/agents/{agent['id']}", headers=headers).json()
    failed_row = next(r for r in detail_failed["status"]["runs"] if r["id"] == str(run_id))
    assert failed_row["status"] == "failed"
    assert failed_row["attempt_count"] == 3
    assert failed_row["error_message"] == "LLM call failure (token limit exceeded)"
    assert failed_row["input_tokens"] == 200
    assert failed_row["output_tokens"] == 400

    # Clean up test run row
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute("delete from usage_events where source_id = %s", (run_id,))
            cur.execute("delete from agent_runs where id = %s", (run_id,))


def test_executor_aborts_if_stopped_or_disabled_mid_flight() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = {"X-Tenant-Slug": "dogfood", "X-Dev-User-Id": "dev-admin"}

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, active_version_id
                from agents
                where tenant_id = %s and slug = 'product-ear'
                """,
                (tenant_id,),
            )
            agent = cur.fetchone()
            run_id = uuid7()
            cur.execute(
                """
                insert into agent_runs (
                  id, tenant_id, agent_id, agent_version_id, status, trigger_reason,
                  has_direct_change, attempt_count, nodelet_count,
                  run_after, first_marked_at, started_at
                ) values (
                  %s, %s, %s, %s, 'running', 'manual',
                  true, 1, 1,
                  now(), now(), now()
                )
                returning *
                """,
                (run_id, tenant_id, agent["id"], agent["active_version_id"]),
            )
            run = dict(cur.fetchone())

    class StopMidFlightProvider:
        def invoke(self, request: LlmRequest) -> LlmResponse:
            stop_resp = client.post(f"/v1/agents/{agent['id']}/stop", headers=headers)
            assert stop_resp.status_code == 200, stop_resp.text
            return LlmResponse(
                text=json.dumps(
                    {
                        "change_summary": "Should not commit",
                        "outputs": [
                            {
                                "target_path": "product/call-notes",
                                "slug": "should-not-exist",
                                "title": "Should Not Exist",
                                "markdown": "# Should Not Exist\n",
                            }
                        ],
                    }
                ),
                model=request.model,
                provider="anthropic",
                input_tokens=50,
                output_tokens=50,
                cost_usd=Decimal("0.000900"),
                raw={"stop_reason": "end_turn"},
            )

    try:
        res = execute_agent_run(run, provider=StopMidFlightProvider())
        assert res["status"] == "skipped_noop"
        assert res["committed_version_ids"] == []
        assert res["reason"] == "Stopped by user"
    finally:
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute("delete from usage_events where source_id = %s", (run_id,))
                cur.execute("delete from agent_runs where id = %s", (run_id,))
