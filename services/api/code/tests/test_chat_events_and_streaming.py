from __future__ import annotations

import importlib.util
import json
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest
from starlette.middleware.cors import CORSMiddleware

from aiorg.uuid7 import uuid7


def _find_repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "devops/prod/cdk/stacks/aiorg_stack.py").is_file():
            return parent
    return here.parents[4] if len(here.parents) > 4 else here.parents[2]


_REPO_ROOT = _find_repo_root()
_LAMBDA_PROXY = _REPO_ROOT / "devops/prod/lambda/website_form_proxy.py"
_AIORG_STACK = _REPO_ROOT / "devops/prod/cdk/stacks/aiorg_stack.py"
_HARDCODED_DEV_AUTH0_DOMAIN = "dev-wyluhxl7weu18rqi.us.auth0.com"


def _cors_allow_origins(app: Any) -> list[str]:
    for middleware in app.user_middleware:
        if middleware.cls is CORSMiddleware:
            origins = middleware.kwargs.get("allow_origins") or []
            return [str(origin) for origin in origins]
    raise AssertionError("CORSMiddleware not configured on app")


def _load_website_form_proxy() -> ModuleType:
    spec = importlib.util.spec_from_file_location("website_form_proxy", _LAMBDA_PROXY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestHandleSqsMessage:
    def test_agent_run_nodelet_fanout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from aiorg import aws_runtime

        tenant_id = uuid7()
        run_id = uuid7()
        envelope = aws_runtime.build_queue_envelope(
            kind="agent_run",
            tenant_id=tenant_id,
            agent_run_id=run_id,
        )
        sqs = MagicMock()
        queue_url = "https://sqs.us-east-1.amazonaws.com/371544405947/agent-runs"

        class RunCursor:
            def __init__(self) -> None:
                self.fetched = False

            def __enter__(self) -> RunCursor:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def execute(self, sql: str, params: Any = None) -> None:
                return None

            def fetchone(self) -> dict[str, Any] | None:
                if not self.fetched:
                    self.fetched = True
                    return {
                        "id": run_id,
                        "tenant_id": tenant_id,
                        "nodelet_count": 3,
                        "max_concurrent_runs": 5,
                    }
                return None

        class RunConn:
            def cursor(self) -> RunCursor:
                return RunCursor()

        @contextmanager
        def _connect(**_kwargs: Any):  # type: ignore[no-untyped-def]
            yield RunConn()

        monkeypatch.setattr(aws_runtime, "db", MagicMock(connect=_connect))

        out = aws_runtime.handle_sqs_message(
            json.dumps(envelope),
            sqs_client=sqs,
            queue_url=queue_url,
        )
        assert out["status"] == "fanned_out"
        assert out["nodelet_count"] == 3
        assert sqs.send_message.call_count == 3

    def test_tenant_purge_kind(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from aiorg import aws_runtime

        tenant_id = uuid7()
        envelope = aws_runtime.build_queue_envelope(kind="tenant_purge", tenant_id=tenant_id)

        class PurgeCursor:
            def __enter__(self) -> PurgeCursor:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def execute(self, sql: str, params: Any = None) -> None:
                return None

            def fetchone(self) -> dict[str, str]:
                return {"status": "flagged_for_deletion"}

        class PurgeConn:
            def cursor(self) -> PurgeCursor:
                return PurgeCursor()

        @contextmanager
        def _connect(**_kwargs: Any):  # type: ignore[no-untyped-def]
            yield PurgeConn()

        purge = MagicMock(return_value={"purged": True})
        monkeypatch.setattr(aws_runtime, "db", MagicMock(connect=_connect))
        monkeypatch.setattr(aws_runtime, "purge_tenant", purge)

        out = aws_runtime.handle_sqs_message(json.dumps(envelope))
        assert out["status"] == "purged"
        purge.assert_called_once()


class TestRunForwardMigrations:
    def test_applies_sorted_sql_and_records_schema_migrations(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from aiorg import aws_runtime

        (tmp_path / "002_b.sql").write_text("create table b(id int);", encoding="utf-8")
        (tmp_path / "001_a.sql").write_text("create table a(id int);", encoding="utf-8")

        applied: list[str] = []

        class MigCursor:
            def __init__(self, conn: Any) -> None:
                self.conn = conn

            def __enter__(self) -> MigCursor:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def execute(self, sql: str, params: Any = None) -> None:
                lower = sql.lower()
                if "select version from schema_migrations" in lower:
                    return None
                if "insert into schema_migrations" in lower:
                    applied.append(str(params[0]))
                    return None
                if "create table if not exists schema_migrations" in lower:
                    return None
                applied.append(sql.strip())

            def fetchall(self) -> list[dict[str, str]]:
                return [{"version": v} for v in sorted(getattr(self.conn, "_known", set()))]

        class MigConn:
            def __init__(self) -> None:
                self._known: set[str] = set()
                self.committed = False

            def cursor(self) -> MigCursor:
                return MigCursor(self)

            def commit(self) -> None:
                self.committed = True

        conn = MigConn()

        @contextmanager
        def _connect(**_kwargs: Any):  # type: ignore[no-untyped-def]
            yield conn

        monkeypatch.setattr(aws_runtime, "db", MagicMock(connect=_connect))

        result = aws_runtime.run_forward_migrations(migrations_dir=tmp_path)
        assert result["applied"] == ["001_a.sql", "002_b.sql"]
        assert "001_a.sql" in applied and "002_b.sql" in applied


class TestCreateAppCors:
    def test_allow_origins_prod_excludes_localhost(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app import create_app

        monkeypatch.setenv("APP_ENV", "prod")
        origins = _cors_allow_origins(create_app())
        expected = {
            "https://app.aiorg.ceptionlabs.ai",
            "https://backoffice.aiorg.ceptionlabs.ai",
            "https://aiorg.ceptionlabs.ai",
        }
        assert expected.issubset(set(origins))
        forbidden = {
            "http://localhost:3000",
            "http://localhost:3002",
        }
        assert forbidden.isdisjoint(set(origins))

    def test_allow_origins_local_includes_localhost_customer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app import create_app

        monkeypatch.setenv("APP_ENV", "local")
        origins = _cors_allow_origins(create_app())
        assert "http://localhost:3000" in origins
        assert "https://app.aiorg.ceptionlabs.ai" in origins


class TestLambdaHandlers:
    def test_migrate_handler_reestablish_dogfood_tenant(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import lambda_handlers

        from aiorg import seed

        migrations = MagicMock(return_value={"applied": ["001_a.sql"]})
        reestablish = MagicMock(return_value={"slug": "dogfood"})
        monkeypatch.setattr(lambda_handlers, "run_forward_migrations", migrations)
        monkeypatch.setattr(seed, "reestablish_dogfood_tenant", reestablish)

        event = {
            "reestablish_dogfood": True,
            "dogfood_auth0_org_id": "org_prod_clean",
            "dogfood_admin_email": "brooks@ceptionlabs.ai",
            "dogfood_admin_user_id": "auth0|brooks1",
        }
        result = lambda_handlers.migrate_handler(event, None)

        migrations.assert_called_once()
        reestablish.assert_called_once_with(
            wipe=True,
            auth0_org_id="org_prod_clean",
            admin_email="brooks@ceptionlabs.ai",
            admin_user_id="auth0|brooks1",
        )
        assert "dogfood" in result

    @pytest.mark.parametrize(
        "env",
        [
            {"AUTH_MODE": "dev_bypass"},
            {"BACKOFFICE_AUTH_MODE": "dev_bypass"},
            {"SECRET_BACKEND": "local_vault"},
            {"ALLOW_UNSIGNED_WEBHOOKS": "1"},
            {"LLM_BACKEND": "local_deterministic"},
        ],
    )
    def test_assert_prod_runtime_config_fail_closed(
        self, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
    ) -> None:
        import lambda_handlers

        monkeypatch.setenv("APP_ENV", "prod")
        for key in (
            "AUTH_MODE",
            "BACKOFFICE_AUTH_MODE",
            "SECRET_BACKEND",
            "ALLOW_UNSIGNED_WEBHOOKS",
            "LLM_BACKEND",
        ):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        defaults = {
            "AUTH_MODE": "auth0",
            "BACKOFFICE_AUTH_MODE": "auth0",
            "SECRET_BACKEND": "aws_secrets_manager",
            "ALLOW_UNSIGNED_WEBHOOKS": "0",
            "LLM_BACKEND": "bedrock",
        }
        for key, value in defaults.items():
            if key not in env:
                monkeypatch.setenv(key, value)
        with pytest.raises(RuntimeError):
            lambda_handlers.assert_prod_runtime_config()

    def test_worker_handler_batch_item_failures_on_bad_schema(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import lambda_handlers

        monkeypatch.setenv("APP_ENV", "local")
        event = {
            "Records": [
                {
                    "messageId": "msg-bad",
                    "body": json.dumps(
                        {
                            "schema_version": 99,
                            "kind": "agent_run",
                            "tenant_id": str(uuid7()),
                        }
                    ),
                }
            ]
        }
        result = lambda_handlers.worker_handler(event, None)
        assert result["batchItemFailures"] == [{"itemIdentifier": "msg-bad"}]


@pytest.mark.skipif(not _LAMBDA_PROXY.is_file(), reason="website_form_proxy.py unavailable")
class TestWebsiteFormProxy:
    def test_options_204_and_get_405(self, monkeypatch: pytest.MonkeyPatch) -> None:
        proxy = _load_website_form_proxy()
        monkeypatch.setenv("FORM_REQUEST_API_KEY", "aiorg_pat_test")
        monkeypatch.setenv("FORM_REQUEST_CONTEXT_ID", str(uuid7()))
        opt = proxy.handler({"requestContext": {"http": {"method": "OPTIONS"}}}, None)
        assert opt["statusCode"] == 204
        get_resp = proxy.handler({"requestContext": {"http": {"method": "GET"}}}, None)
        assert get_resp["statusCode"] == 405

    def test_missing_config_503(self, monkeypatch: pytest.MonkeyPatch) -> None:
        proxy = _load_website_form_proxy()
        monkeypatch.delenv("FORM_REQUEST_API_KEY", raising=False)
        monkeypatch.delenv("FORM_REQUEST_CONTEXT_ID", raising=False)
        resp = proxy.handler(
            {
                "requestContext": {"http": {"method": "POST"}},
                "body": json.dumps({"name": "A", "email": "a@example.com"}),
            },
            None,
        )
        assert resp["statusCode"] == 503

    def test_missing_name_or_email_400(self, monkeypatch: pytest.MonkeyPatch) -> None:
        proxy = _load_website_form_proxy()
        monkeypatch.setenv("FORM_REQUEST_API_KEY", "aiorg_pat_test")
        monkeypatch.setenv("FORM_REQUEST_CONTEXT_ID", str(uuid7()))
        resp = proxy.handler(
            {
                "requestContext": {"http": {"method": "POST"}},
                "body": json.dumps({"name": "Only Name"}),
            },
            None,
        )
        assert resp["statusCode"] == 400

    def test_valid_post_forwards_bearer_and_returns_201(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proxy = _load_website_form_proxy()
        api_key = "aiorg_pat_forward"
        context_id = str(uuid7())
        monkeypatch.setenv("FORM_REQUEST_API_KEY", api_key)
        monkeypatch.setenv("FORM_REQUEST_CONTEXT_ID", context_id)
        monkeypatch.setenv("FORM_REQUEST_API_URL", "https://api.aiorg.ceptionlabs.ai")

        captured: dict[str, Any] = {}

        class FakeResponse:
            status = 201

            def __enter__(self) -> FakeResponse:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def read(self) -> bytes:
                return b"{}"

        def fake_urlopen(req: Any, timeout: float = 10.0) -> FakeResponse:
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            captured["data"] = req.data
            return FakeResponse()

        monkeypatch.setattr(proxy.urllib.request, "urlopen", fake_urlopen)

        resp = proxy.handler(
            {
                "requestContext": {"http": {"method": "POST"}},
                "body": json.dumps({"name": "Ada", "email": "ada@example.com"}),
            },
            None,
        )
        assert resp["statusCode"] == 201
        assert json.loads(resp["body"]) == {"status": "ok"}
        assert captured["url"] == (
            f"https://api.aiorg.ceptionlabs.ai/v1/contexts/{context_id}/children"
        )
        assert captured["headers"].get("Authorization") == f"Bearer {api_key}"


@pytest.mark.skipif(not _AIORG_STACK.is_file(), reason="aiorg_stack.py unavailable")
class TestAiorgStackAuth0Hygiene:
    def test_does_not_hardcode_dev_auth0_domain(self) -> None:
        assert _AIORG_STACK.is_file(), f"missing stack file: {_AIORG_STACK}"
        stack_source = _AIORG_STACK.read_text(encoding="utf-8")
        assert _HARDCODED_DEV_AUTH0_DOMAIN not in stack_source


class TestChatEventsBus:
    def test_chat_events_pyjwt_channel_tokens_and_prod_fail_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiorg.chat import events_bus
        from aiorg.platform_secrets import PLATFORM_SECRET_KEYS

        assert "CHAT_EVENTS_SIGNING_SECRET" in PLATFORM_SECRET_KEYS

        monkeypatch.setenv("APP_ENV", "local")
        monkeypatch.setenv("CHAT_EVENTS_SIGNING_SECRET", "unit-test-chat-events-secret")
        tenant_id = uuid7()
        thread_id = uuid7()
        user_id = "events-user"
        channel = events_bus.channel_name(tenant_id, thread_id)

        token = events_bus.mint_channel_token(tenant_id, user_id, thread_id)
        assert len(token.split(".")) == 3
        claims = events_bus.verify_channel_token(token, expected_channel=channel)
        assert claims is not None
        assert claims["sub"] == user_id
        assert claims["channel"] == channel

        expired = events_bus.mint_channel_token(
            tenant_id, user_id, thread_id, ttl_seconds=-5
        )
        assert events_bus.verify_channel_token(expired, expected_channel=channel) is None

        header_b64, payload_b64, sig_b64 = token.split(".")
        bad_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
        tampered = f"{header_b64}.{payload_b64}.{bad_sig}"
        assert events_bus.verify_channel_token(tampered, expected_channel=channel) is None
        assert events_bus.verify_channel_token("", expected_channel=channel) is None
        assert (
            events_bus.verify_channel_token(
                token,
                expected_channel="/chat/wrong/tenant/wrong-thread",
            )
            is None
        )

        monkeypatch.setenv("APP_ENV", "prod")
        monkeypatch.delenv("CHAT_EVENTS_SIGNING_SECRET", raising=False)
        with pytest.raises(RuntimeError):
            events_bus.mint_channel_token(tenant_id, user_id, thread_id)

        monkeypatch.setenv("APP_ENV", "local")
        monkeypatch.setenv("CHAT_EVENTS_SIGNING_SECRET", "unit-test-chat-events-secret")
        monkeypatch.setenv(
            "APPSYNC_EVENTS_HTTP_DOMAIN",
            "abc.appsync-api.us-east-1.amazonaws.com",
        )
        monkeypatch.setenv(
            "APPSYNC_EVENTS_REALTIME_DOMAIN",
            "abc.appsync-realtime-api.us-east-1.amazonaws.com",
        )
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        appsync_sub = events_bus.build_realtime_subscription(tenant_id, user_id, thread_id)
        assert appsync_sub["mode"] == "appsync_events"
        assert appsync_sub["http_domain"] == "abc.appsync-api.us-east-1.amazonaws.com"
        assert appsync_sub["realtime_domain"] == (
            "abc.appsync-realtime-api.us-east-1.amazonaws.com"
        )
        assert appsync_sub["region"] == "us-east-1"
        assert appsync_sub["channel"] == channel
        assert events_bus.verify_channel_token(
            appsync_sub["authorization_token"],
            expected_channel=channel,
        )

        monkeypatch.delenv("APPSYNC_EVENTS_HTTP_DOMAIN", raising=False)
        monkeypatch.delenv("APPSYNC_EVENTS_REALTIME_DOMAIN", raising=False)
        poll_sub = events_bus.build_realtime_subscription(tenant_id, user_id, thread_id)
        assert poll_sub["mode"] == "poll"
        assert poll_sub["channel"] == channel

    def test_publish_turn_events_sigv4_batching_and_size_guard(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from botocore.credentials import Credentials

        from aiorg.chat import events_bus

        http_domain = "abc.appsync-api.us-east-1.amazonaws.com"
        monkeypatch.setenv("APPSYNC_EVENTS_HTTP_DOMAIN", http_domain)
        monkeypatch.setenv("AWS_REGION", "us-east-1")

        captured_posts: list[dict[str, Any]] = []

        class StubHttpClient:
            def post(self, url: str, content: bytes | None = None, headers: Any = None) -> Any:
                captured_posts.append(
                    {"url": url, "headers": dict(headers or {}), "content": content}
                )

                class _Resp:
                    def raise_for_status(self) -> None:
                        return None

                return _Resp()

        session = MagicMock()
        credentials = Credentials("AKIATESTKEYID", "secret")
        session.get_credentials.return_value = credentials

        tenant_id = uuid7()
        thread_id = uuid7()
        huge_blob = "x" * 300_000
        events = [
            {"type": "text_delta", "seq": index, "turn_id": str(uuid7()), "text": f"e{index}"}
            for index in range(1, 8)
        ]
        events[3] = {
            "type": "tool_call_result",
            "seq": 4,
            "turn_id": str(thread_id),
            "summary": huge_blob,
        }

        published = events_bus.publish_turn_events(
            tenant_id,
            thread_id,
            events,
            http_client=StubHttpClient(),
            session=session,
        )
        assert published == 7
        assert len(captured_posts) == 2
        for post in captured_posts:
            assert post["url"] == f"https://{http_domain}/event"
            auth = post["headers"].get("Authorization", "")
            assert auth.startswith("AWS4-HMAC-SHA256")
            assert "/appsync/aws4_request" in auth
            assert post["headers"].get("X-Amz-Date")

        all_serialized: list[str] = []
        for post in captured_posts:
            body = json.loads((post["content"] or b"").decode())
            all_serialized.extend(body.get("events") or [])

        oversized = next(
            serialized
            for serialized in all_serialized
            if json.loads(serialized).get("seq") == 4
        )
        oversized_bytes = oversized.encode("utf-8")
        assert len(oversized_bytes) <= 200_000
        oversized_payload = json.loads(oversized)
        assert oversized_payload.get("truncated") is True

    def test_prepare_event_json_compacts_oversized_done_message(self) -> None:
        from aiorg.chat import events_bus

        huge = "z" * 220_000
        msg_id = str(uuid7())
        message = {
            "id": msg_id,
            "role": "assistant",
            "content": huge,
            "tool_calls": [{"name": "get_report", "summary": huge}],
        }
        event = {
            "type": "done",
            "seq": 99,
            "turn_id": str(uuid7()),
            "status": "succeeded",
            "message": message,
        }
        msg = json.loads(events_bus._prepare_event_json(event))["message"]
        assert msg["id"] == msg_id and msg["role"] == "assistant" and msg["content"]
        assert msg.get("truncated") is True and msg.get("_truncated") is not True


def test_chat_turn_sqs_envelope_dispatch_and_worker_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiorg import aws_runtime

    tenant_id = uuid7()
    thread_id = uuid7()
    turn_id = uuid7()

    chat_env = aws_runtime.build_queue_envelope(
        kind="chat_turn",
        tenant_id=tenant_id,
        thread_id=thread_id,
        chat_turn_id=turn_id,
    )
    parsed_chat = aws_runtime.parse_queue_envelope(json.dumps(chat_env))
    assert parsed_chat["schema_version"] == 1
    assert parsed_chat["kind"] == "chat_turn"
    assert parsed_chat["tenant_id"] == str(tenant_id)
    assert parsed_chat["thread_id"] == str(thread_id)
    assert parsed_chat["chat_turn_id"] == str(turn_id)

    bad_chat = dict(chat_env)
    bad_chat.pop("chat_turn_id")
    with pytest.raises(ValueError):
        aws_runtime.parse_queue_envelope(json.dumps(bad_chat))

    agent_env = aws_runtime.build_queue_envelope(
        kind="agent_run",
        tenant_id=tenant_id,
        agent_run_id=uuid7(),
    )
    assert aws_runtime.parse_queue_envelope(json.dumps(agent_env))["kind"] == "agent_run"

    purge_env = aws_runtime.build_queue_envelope(kind="tenant_purge", tenant_id=tenant_id)
    assert aws_runtime.parse_queue_envelope(json.dumps(purge_env))["kind"] == "tenant_purge"

    monkeypatch.delenv("AGENT_RUNS_QUEUE_URL", raising=False)
    assert (
        aws_runtime.enqueue_chat_turn(
            tenant_id=tenant_id,
            thread_id=thread_id,
            turn_id=turn_id,
        )
        is False
    )

    queue_url = "https://sqs.us-east-1.amazonaws.com/371544405947/agent-runs"
    sqs = MagicMock()
    monkeypatch.setenv("AGENT_RUNS_QUEUE_URL", queue_url)
    assert (
        aws_runtime.enqueue_chat_turn(
            tenant_id=tenant_id,
            thread_id=thread_id,
            turn_id=turn_id,
            sqs_client=sqs,
        )
        is True
    )
    sent_body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
    assert sent_body["kind"] == "chat_turn"
    assert sent_body["chat_turn_id"] == str(turn_id)

    orphaned_tid = uuid7()
    orphaned_thread = uuid7()
    orphaned_turn = uuid7()
    fail_stale_calls: list[Any] = []
    orphan_calls: list[int] = []

    class DispatchCursor:
        def __init__(self, phase: list[str]) -> None:
            self.phase = phase

        def __enter__(self) -> DispatchCursor:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def execute(self, sql: str, params: Any = None) -> None:
            self.phase.append(sql)

        def fetchall(self) -> list[dict[str, Any]]:
            if self.phase and "claim_ready_agent_runs" in self.phase[-1]:
                return []
            if self.phase and "flagged_for_deletion" in self.phase[-1]:
                return []
            return []

    class DispatchConn:
        def __init__(self) -> None:
            self._phase: list[str] = []

        def cursor(self) -> DispatchCursor:
            return DispatchCursor(self._phase)

    @contextmanager
    def _connect(**_kwargs: Any):  # type: ignore[no-untyped-def]
        yield DispatchConn()

    monkeypatch.setattr(aws_runtime, "db", MagicMock(connect=_connect))

    def _fail_stale(**kwargs: Any) -> list[dict[str, Any]]:
        fail_stale_calls.append(kwargs)
        return []

    def _list_orphans(limit: int, min_age_seconds: int = 30) -> list[dict[str, Any]]:
        orphan_calls.append(limit)
        return [
            {
                "turn_id": orphaned_turn,
                "tenant_id": orphaned_tid,
                "thread_id": orphaned_thread,
            },
        ]

    monkeypatch.setattr(
        "aiorg.chat.store.fail_stale_turns_batch",
        _fail_stale,
    )
    monkeypatch.setattr(
        "aiorg.chat.store.list_orphaned_queued_turns_batch",
        _list_orphans,
    )

    dispatched = aws_runtime.dispatch_due_work(
        limit=7,
        queue_url=queue_url,
        sqs_client=sqs,
    )
    assert fail_stale_calls
    assert orphan_calls == [7]
    assert len(dispatched["enqueued_chat_turns"]) == 1
    chat_bodies = [
        json.loads(call.kwargs["MessageBody"])
        for call in sqs.send_message.call_args_list
        if json.loads(call.kwargs["MessageBody"]).get("kind") == "chat_turn"
    ]
    assert chat_bodies
    assert chat_bodies[-1]["chat_turn_id"] == str(orphaned_turn)
    assert chat_bodies[-1]["thread_id"] == str(orphaned_thread)

    executed: list[dict[str, Any]] = []

    def _fake_execute(
        tenant_uuid: UUID,
        turn_uuid: UUID,
        worker_id: str = "worker",
        *,
        already_claimed: bool = False,
        provider: Any = None,
    ) -> dict[str, Any]:
        executed.append(
            {
                "tenant_id": str(tenant_uuid),
                "turn_id": str(turn_uuid),
                "worker_id": worker_id,
                "already_claimed": already_claimed,
            },
        )
        return {"status": "succeeded"}

    monkeypatch.setattr(
        "aiorg.chat.turn.execute_queued_chat_turn",
        _fake_execute,
    )
    envelope = aws_runtime.build_queue_envelope(
        kind="chat_turn",
        tenant_id=tenant_id,
        thread_id=thread_id,
        chat_turn_id=turn_id,
    )
    routed = aws_runtime.handle_sqs_message(json.dumps(envelope))
    assert routed["status"] == "succeeded"
    assert len(executed) == 1
    assert executed[0]["tenant_id"] == str(tenant_id)
    assert executed[0]["turn_id"] == str(turn_id)
    assert executed[0]["already_claimed"] is False
    assert executed[0]["worker_id"]


def test_appsync_authorizer_handler_and_prod_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lambda_handlers
    from aiorg.chat import events_bus

    def _prod_baseline_env() -> None:
        monkeypatch.setenv("APP_ENV", "prod")
        monkeypatch.setenv("AUTH_MODE", "auth0_jwt")
        monkeypatch.setenv("BACKOFFICE_AUTH_MODE", "auth0_jwt")
        monkeypatch.setenv("SECRET_BACKEND", "aws_secrets_manager")
        monkeypatch.setenv("ALLOW_UNSIGNED_WEBHOOKS", "0")
        monkeypatch.setenv("LLM_BACKEND", "bedrock")
        monkeypatch.setenv("APPSYNC_EVENTS_HTTP_DOMAIN", "chat.events.example.com")

    _prod_baseline_env()
    monkeypatch.delenv("CHAT_EVENTS_SIGNING_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="CHAT_EVENTS_SIGNING_SECRET"):
        lambda_handlers.assert_prod_runtime_config()

    monkeypatch.setenv("CHAT_EVENTS_SIGNING_SECRET", "prod-chat-events-secret")
    lambda_handlers.assert_prod_runtime_config()

    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("CHAT_EVENTS_SIGNING_SECRET", "unit-test-chat-events-secret")
    tenant_id = uuid7()
    thread_id = uuid7()
    user_id = "authorizer-user"
    channel = events_bus.channel_name(tenant_id, thread_id)
    token = events_bus.mint_channel_token(tenant_id, user_id, thread_id)

    prod_config_calls = {"n": 0}
    real_assert_prod = lambda_handlers.assert_prod_runtime_config

    def _counting_assert_prod() -> None:
        prod_config_calls["n"] += 1
        real_assert_prod()

    monkeypatch.setattr(lambda_handlers, "assert_prod_runtime_config", _counting_assert_prod)
    _prod_baseline_env()
    monkeypatch.setenv("CHAT_EVENTS_SIGNING_SECRET", "prod-chat-events-secret")
    for req_ctx in ({}, {"operation": ""}):
        assert lambda_handlers.appsync_authorizer_handler(
            {"authorizationToken": token, "requestContext": req_ctx},
            None,
        ) == {"isAuthorized": False}
    assert prod_config_calls["n"] >= 2

    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("CHAT_EVENTS_SIGNING_SECRET", "unit-test-chat-events-secret")

    connect_ok = lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": token,
            "requestContext": {"operation": "EVENT_CONNECT"},
        },
        None,
    )
    assert connect_ok == {
        "isAuthorized": True,
        "handlerContext": {
            "tenant_id": str(tenant_id),
            "user_id": user_id,
            "thread_id": str(thread_id),
        },
    }

    subscribe_ok = lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": token,
            "requestContext": {"operation": "EVENT_SUBSCRIBE", "channel": channel},
        },
        None,
    )
    assert subscribe_ok["isAuthorized"] is True
    assert subscribe_ok["handlerContext"]["thread_id"] == str(thread_id)

    subscribe_mismatch = lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": token,
            "requestContext": {
                "operation": "EVENT_SUBSCRIBE",
                "channel": "/chat/wrong/wrong",
            },
        },
        None,
    )
    assert subscribe_mismatch == {"isAuthorized": False}

    subscribe_empty = lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": token,
            "requestContext": {"operation": "EVENT_SUBSCRIBE", "channel": ""},
        },
        None,
    )
    assert subscribe_empty == {"isAuthorized": False}

    publish_denied = lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": token,
            "requestContext": {"operation": "EVENT_PUBLISH", "channel": channel},
        },
        None,
    )
    assert publish_denied == {"isAuthorized": False}


def test_bedrock_converse_stream_reassembles_reasoning_signature_text_and_tools() -> None:
    from aiorg.chat.turn import _extract_provider_reasoning_blocks
    from aiorg.llm import BedrockConverseProvider, LlmRequest, LlmStreamEvent

    stream_events = [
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
                "start": {"reasoningContent": {"redactedContent": b"redacted-bytes"}},
            },
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 2,
                "delta": {"text": "Running "},
            },
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 2,
                "delta": {"text": "tool."},
            },
        },
        {
            "contentBlockStart": {
                "contentBlockIndex": 3,
                "start": {
                    "toolUse": {"toolUseId": "tu_1", "name": "get_report"},
                },
            },
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 3,
                "delta": {"toolUse": {"input": '{"report_'}},
            },
        },
        {
            "contentBlockDelta": {
                "contentBlockIndex": 3,
                "delta": {"toolUse": {"input": 'slug":"pipeline"}'}},
            },
        },
        {"messageStop": {"stopReason": "tool_use"}},
        {
            "metadata": {
                "usage": {"inputTokens": 120, "outputTokens": 45},
            },
        },
    ]

    class FakeBedrockStreamClient:
        def converse_stream(self, **_kwargs: Any) -> dict[str, Any]:
            return {"stream": stream_events}

    provider = BedrockConverseProvider(client=FakeBedrockStreamClient())
    collected: list[LlmStreamEvent] = []
    response = None
    for event in provider.invoke_stream(
        LlmRequest(
            model="claude-sonnet-4-6",
            system="sys",
            messages=[{"role": "user", "content": "pipeline"}],
            tools=[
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
            ],
        ),
    ):
        collected.append(event)
        if event.kind == "response":
            response = event.response

    assert any(e.kind == "thinking_delta" for e in collected)
    assert any(e.kind == "text_delta" for e in collected)
    assert response is not None
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].name == "get_report"
    assert response.tool_calls[0].arguments == {"report_slug": "pipeline"}
    assert response.input_tokens == 120
    assert response.output_tokens == 45
    assert response.stop_reason == "tool_use"

    _thinking_blocks, bedrock_blocks = _extract_provider_reasoning_blocks(response.raw)
    assert len(bedrock_blocks) == 2
    reasoning_text_block = bedrock_blocks[0]["reasoningContent"]["reasoningText"]
    assert reasoning_text_block["text"] == "Step 1. Step 2."
    assert reasoning_text_block["signature"] == "sig_part_1_part_2"
    assert bedrock_blocks[1]["reasoningContent"]["redactedContent"] == b"redacted-bytes"
    llm_pkg = _REPO_ROOT / "services/api/code/aiorg/llm"
    assert not (llm_pkg / "litellm_provider.py").exists()
    assert not any("litellm" in p.read_text(encoding="utf-8") for p in llm_pkg.rglob("*.py"))