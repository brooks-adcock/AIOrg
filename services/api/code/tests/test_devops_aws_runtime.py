"""Contract tests for RDS Data API, platform secrets, rate limits, and Lambda runtime."""

from __future__ import annotations

import importlib.util
import json
import os
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from starlette.middleware.cors import CORSMiddleware

from aiorg import db
from aiorg.rds_data_api import (
    RdsDataApiConnection,
    decode_records,
    translate_sql_and_params,
    use_rds_data_api,
)
from aiorg.auth import AuthContext
from aiorg.ratelimit import PostgresTokenBucketLimiter
from aiorg.uuid7 import uuid7
from fastapi import HTTPException
from handlers.graph import (
    EdgeRouteUpdate,
    EdgeRoutesUpdate,
    PositionUpdate,
    PositionsUpdate,
    RoutePoint,
    put_graph_positions,
    put_graph_routes,
)

def _find_repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "devops/prod/cdk/stacks/aiorg_stack.py").is_file():
            return parent
    try:
        return here.parents[4]
    except IndexError:
        return here.parents[2]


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


class FakeRdsClient:
    def __init__(self) -> None:
        self.transaction_id = "tx-abc"
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def begin_transaction(self, **kwargs: Any) -> dict[str, str]:
        self.calls.append(("begin_transaction", kwargs))
        return {"transactionId": self.transaction_id}

    def execute_statement(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("execute_statement", kwargs))
        return {"records": [[{"booleanValue": True}]]}

    def commit_transaction(self, **kwargs: Any) -> dict[str, str]:
        self.calls.append(("commit_transaction", kwargs))
        return {"transactionStatus": "Transaction Committed"}

    def rollback_transaction(self, **kwargs: Any) -> dict[str, str]:
        self.calls.append(("rollback_transaction", kwargs))
        return {"transactionStatus": "Transaction Rolledback"}


class FakeCursor:
    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.statements: list[tuple[str, tuple[Any, ...] | None]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        self.statements.append((sql, params))

    def fetchone(self) -> dict[str, Any] | None:
        return {"allowed": True}

    def fetchall(self) -> list[dict[str, Any]]:
        return []


class JsonbOverviewCursor(FakeCursor):
    def fetchone(self) -> dict[str, Any] | None:
        return {"overview": {}, "audit_log": []}


class GraphAuthCursor(FakeCursor):
    def __init__(self, conn: Any, *, agent_rows: list[dict[str, Any]] | None = None) -> None:
        super().__init__(conn)
        self.agent_rows = agent_rows or []
        self.execute_count = 0

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        self.execute_count += 1
        super().execute(sql, params)

    def fetchall(self) -> list[dict[str, Any]]:
        last_sql = self.statements[-1][0].lower() if self.statements else ""
        if "from agents" in last_sql:
            return self.agent_rows
        return []


def _graph_connect_factory(conn: FakeConn):  # type: ignore[no-untyped-def]
    @contextmanager
    def _connect(**_kwargs: Any):
        yield conn

    return _connect


def _tenant_auth(tenant_id: UUID) -> AuthContext:
    return AuthContext(
        tenant_id=tenant_id,
        actor_id="devops-runtime-test",
        tenant_slug="dogfood",
        mode="dev_bypass",
    )




class FakeConn:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False
        self._cursor = FakeCursor(self)

    def cursor(self) -> FakeCursor:
        return self._cursor

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class TestUseRdsDataApi:
    def test_true_when_db_backend_rds_data_api(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv("DB_BACKEND", "rds_data_api")
        assert use_rds_data_api() is True

    def test_true_when_cluster_and_secret_without_database_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("DB_BACKEND", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv("DB_CLUSTER_ARN", "arn:aws:rds:us-east-1:1:cluster:x")
        monkeypatch.setenv("DB_SECRET_ARN", "arn:aws:secretsmanager:us-east-1:1:secret:y")
        assert use_rds_data_api() is True

    def test_false_when_database_url_set_without_backend(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("DB_BACKEND", raising=False)
        monkeypatch.setenv("DATABASE_URL", "postgresql://app@db:5432/aiorg")
        monkeypatch.setenv("DB_CLUSTER_ARN", "arn:aws:rds:us-east-1:1:cluster:x")
        assert use_rds_data_api() is False


class TestTranslateSqlAndParams:
    def test_percent_s_and_jsonb_cast(self) -> None:
        uid = uuid4()
        payload = db.jsonb({"nested": True})
        sql, params = translate_sql_and_params(
            "insert into rows (id, meta) values (%s, %s::jsonb) where note like %%done%%",
            (uid, payload),
        )
        assert sql == (
            "insert into rows (id, meta) values (:p0, :p1::jsonb) where note like %done%"
        )
        assert params[0]["name"] == "p0"
        assert params[0]["typeHint"] == "UUID"
        assert params[1]["typeHint"] == "JSON"
        assert json.loads(params[1]["value"]["stringValue"]) == {"nested": True}

    def test_psycopg_named_params_and_jsonb_cast(self) -> None:
        sql, params = translate_sql_and_params(
            "insert into t (slug, meta) values (%(slug)s, %(meta)s::jsonb)",
            {"slug": "node-a", "meta": db.jsonb({"k": 1})},
        )
        assert sql == "insert into t (slug, meta) values (:slug, :meta::jsonb)"
        by_name = {p["name"]: p for p in params}
        assert by_name["slug"]["value"]["stringValue"] == "node-a"
        assert by_name["meta"]["typeHint"] == "JSON"

    def test_text_array_parameters(self) -> None:
        sql, params = translate_sql_and_params(
            "insert into t (paths) values (%s)",
            (["a/b", "c/d"],),
        )
        assert sql == "insert into t (paths) values (:p0::text[])"
        assert params[0]["value"] == {"stringValue": '{"a/b","c/d"}'}
        assert "typeHint" not in params[0]

    def test_any_array_gets_cast(self) -> None:
        uid = uuid4()
        sql, params = translate_sql_and_params(
            "select id from t where id = any(%s)",
            ([uid],),
        )
        assert "any(CAST(:p0 AS uuid[]))" in sql
        assert params[0]["value"]["stringValue"] == "{" + str(uid) + "}"

    def test_empty_uuid_array_preserves_explicit_cast(self) -> None:
        sql, params = translate_sql_and_params(
            "insert into chat_messages (referenced_thread_ids) values (%s::uuid[])",
            ([],),
        )
        assert sql == "insert into chat_messages (referenced_thread_ids) values (:p0::uuid[])"
        assert params[0]["value"] == {"stringValue": "{}"}

    def test_uncast_empty_array_inlines_untyped_literal(self) -> None:
        sql, params = translate_sql_and_params(
            "insert into t (ids, name) values (%s, %s)",
            ([], "alpha"),
        )
        assert sql == "insert into t (ids, name) values ('{}', :p1)"
        assert [p["name"] for p in params] == ["p1"]

    def test_uncast_empty_array_in_any_inlines_untyped_literal(self) -> None:
        sql, params = translate_sql_and_params(
            "select id from t where id = any(%s)",
            ([],),
        )
        assert sql == "select id from t where id = any('{}')"
        assert params == []

    def test_array_cast_word_boundary_does_not_corrupt_p10(self) -> None:
        values = tuple(["a"] if i == 1 else f"v{i}" for i in range(11))
        placeholders = ", ".join(["%s"] * 11)
        sql, params = translate_sql_and_params(f"insert into t values ({placeholders})", values)
        assert ":p1::text[]" in sql
        assert ":p10::text[]" not in sql
        assert ":p10" in sql
        assert len(params) == 11

    @pytest.mark.parametrize(
        "value,expected_hint,expected_key",
        [
            (Decimal("12.5"), "DECIMAL", "stringValue"),
            (True, None, "booleanValue"),
            (42, None, "longValue"),
            (3.14, None, "doubleValue"),
            ("text", None, "stringValue"),
            (None, None, "isNull"),
        ],
    )
    def test_scalar_parameter_mapping(
        self, value: Any, expected_hint: str | None, expected_key: str
    ) -> None:
        _, params = translate_sql_and_params("select %s", (value,))
        param_value = params[0]["value"]
        if expected_hint:
            assert params[0].get("typeHint") == expected_hint
        assert expected_key in param_value


class TestDecodeRecords:
    def test_uuid_and_jsonb_columns(self) -> None:
        uid = uuid4()
        response = {
            "columnMetadata": [
                {"name": "id", "typeName": "uuid"},
                {"name": "meta", "typeName": "jsonb"},
            ],
            "records": [
                [
                    {"stringValue": str(uid)},
                    {"stringValue": json.dumps({"ok": 1})},
                ]
            ],
        }
        rows = decode_records(response)
        assert len(rows) == 1
        assert rows[0]["id"] == UUID(str(uid))
        assert rows[0]["meta"] == {"ok": 1}


class TestRdsDataApiConnection:
    def test_begin_transaction_and_set_role_when_not_admin(self) -> None:
        client = FakeRdsClient()
        RdsDataApiConnection(
            "arn:cluster",
            "arn:secret",
            client=client,
            admin=False,
        )
        assert client.calls[0][0] == "begin_transaction"
        role_calls = [
            c for c in client.calls if c[0] == "execute_statement" and "SET LOCAL ROLE" in str(c[1])
        ]
        assert role_calls

    def test_skips_set_role_when_admin(self) -> None:
        client = FakeRdsClient()
        RdsDataApiConnection(
            "arn:cluster",
            "arn:secret",
            client=client,
            admin=True,
        )
        role_calls = [c for c in client.calls if "SET LOCAL ROLE" in str(c[1])]
        assert not role_calls


class TestDbConnectRdsDataApi:
    def test_tenant_commit_and_after_commit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("DB_BACKEND", "rds_data_api")
        monkeypatch.setenv("DB_CLUSTER_ARN", "arn:cluster")
        monkeypatch.setenv("DB_SECRET_ARN", "arn:secret")
        monkeypatch.delenv("DATABASE_URL", raising=False)

        client = FakeRdsClient()
        hook_ran = {"value": False}

        def _factory(*_args: Any, **_kwargs: Any) -> RdsDataApiConnection:
            return RdsDataApiConnection(
                "arn:cluster",
                "arn:secret",
                client=client,
                admin=False,
            )

        monkeypatch.setattr("aiorg.db.RdsDataApiConnection", _factory)

        tenant_id = uuid7()
        with db.connect(tenant_id=tenant_id) as conn:
            db.after_commit(conn, lambda: hook_ran.__setitem__("value", True))

        assert any(c[0] == "commit_transaction" for c in client.calls)
        assert hook_ran["value"] is True
        tenant_set = [
            c
            for c in client.calls
            if c[0] == "execute_statement"
            and "app.current_tenant_id" in str(c[1].get("sql", ""))
        ]
        assert tenant_set

    def test_rollback_on_exception(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DB_BACKEND", "rds_data_api")
        monkeypatch.setenv("DB_CLUSTER_ARN", "arn:cluster")
        monkeypatch.setenv("DB_SECRET_ARN", "arn:secret")
        monkeypatch.delenv("DATABASE_URL", raising=False)

        client = FakeRdsClient()
        hook_ran = {"value": False}

        def _factory(*_args: Any, **_kwargs: Any) -> RdsDataApiConnection:
            return RdsDataApiConnection(
                "arn:cluster",
                "arn:secret",
                client=client,
                admin=False,
            )

        monkeypatch.setattr("aiorg.db.RdsDataApiConnection", _factory)

        with pytest.raises(RuntimeError):
            with db.connect(tenant_id=uuid7()) as conn:
                db.after_commit(conn, lambda: hook_ran.__setitem__("value", True))
                raise RuntimeError("boom")

        assert any(c[0] == "rollback_transaction" for c in client.calls)
        assert hook_ran["value"] is False


class TestPlatformSecrets:
    def test_loads_json_secret_into_missing_or_dl_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiorg import platform_secrets

        monkeypatch.setenv("SECRET_BACKEND", "aws_secrets_manager")
        monkeypatch.delenv("AWS_PLATFORM_SECRET_ARN", raising=False)
        monkeypatch.setenv("STRIPE_SECRET_KEY", "dl://stripe")
        monkeypatch.delenv("TAVUS_API_KEY", raising=False)
        monkeypatch.setenv("AUTH0_MGMT_CLIENT_SECRET", "existing")

        sm = MagicMock()
        sm.get_secret_value.return_value = {
            "SecretString": json.dumps(
                {
                    "STRIPE_SECRET_KEY": "sk_live_x",
                    "TAVUS_API_KEY": "tv_live",
                    "AUTH0_MGMT_CLIENT_SECRET": "ignored",
                }
            )
        }

        loaded = platform_secrets.load_platform_secrets_from_aws(client=sm, force=True)
        assert loaded["STRIPE_SECRET_KEY"] == "sk_live_x"
        assert loaded["TAVUS_API_KEY"] == "tv_live"
        assert os.environ["STRIPE_SECRET_KEY"] == "sk_live_x"
        assert os.environ["TAVUS_API_KEY"] == "tv_live"
        assert os.environ["AUTH0_MGMT_CLIENT_SECRET"] == "existing"
        sm.get_secret_value.assert_called_once()
        secret_id = sm.get_secret_value.call_args.kwargs.get("SecretId") or sm.get_secret_value.call_args[0][0]
        assert secret_id in {"aiorg/prod/platform", os.environ.get("AWS_PLATFORM_SECRET_ARN", "")}


class TestPostgresTokenBucketLimiter:
    def test_calls_check_embed_rate_limit_on_conn(self) -> None:
        conn = FakeConn()
        limiter = PostgresTokenBucketLimiter()
        allowed = limiter.allow("embed:1.2.3.4", rate_per_minute=5.0, burst=2.0, conn=conn)
        assert allowed is True
        assert conn._cursor.statements
        sql, params = conn._cursor.statements[0]
        assert "check_embed_rate_limit" in sql
        assert params == ("embed:1.2.3.4", 5.0, 2.0)


class TestRdsDataApiSqlParameterCasts:
    @pytest.mark.parametrize(
        "sql,params,expected_fragment",
        [
            (
                "select * from claim_ready_agent_runs(%s::int, %s::text)",
                (10, "lambda-dispatcher"),
                ":p0::int, :p1::text",
            ),
            (
                "select backoffice_platform_overview(%s::int) as overview",
                (30,),
                ":p0::int",
            ),
            (
                "select backoffice_list_audit_log(%s::int, %s::uuid) as audit_log",
                (50, None),
                ":p0::int, :p1::uuid",
            ),
            (
                """
            select coalesce(sum(aiorg_tokens), 0) as total_tokens
            from usage_events
            where tenant_id = %s
              and created_at >= now() - make_interval(days => %s::int)
            """,
                (uuid4(), 30),
                "make_interval(days => :p1::int)",
            ),
            (
                "select check_embed_rate_limit(%s::text, %s::double precision, %s::double precision) as allowed",
                ("203.0.113.1", 5.0, 2.0),
                ":p0::text, :p1::double precision, :p2::double precision",
            ),
        ],
    )
    def test_translate_sql_preserves_postgres_casts(
        self, sql: str, params: tuple[Any, ...], expected_fragment: str
    ) -> None:
        translated, _ = translate_sql_and_params(sql, params)
        assert expected_fragment in " ".join(translated.split())

    def test_dispatch_due_work_claim_ready_agent_runs_casts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiorg import aws_runtime

        captured: list[tuple[str, tuple[Any, ...] | None]] = []

        class ClaimCursor:
            def __enter__(self) -> ClaimCursor:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def execute(self, sql: str, params: Any = None) -> None:
                if "claim_ready_agent_runs" in sql:
                    captured.append((sql, params))

            def fetchall(self) -> list[dict[str, Any]]:
                return []

        class EmptyConn:
            def cursor(self) -> ClaimCursor:
                return ClaimCursor()

        @contextmanager
        def _connect(**_kwargs: Any):  # type: ignore[no-untyped-def]
            yield EmptyConn()

        monkeypatch.setattr(aws_runtime, "db", MagicMock(connect=_connect))
        monkeypatch.setenv(
            "AGENT_RUNS_QUEUE_URL",
            "https://sqs.us-east-1.amazonaws.com/371544405947/agent-runs",
        )

        aws_runtime.dispatch_due_work(limit=7, sqs_client=MagicMock())
        assert captured
        sql, params = captured[0]
        assert "%s::int" in sql and "%s::text" in sql
        assert params == (7, "lambda-dispatcher")
        translated, _ = translate_sql_and_params(sql, params)
        assert ":p0::int" in translated and ":p1::text" in translated

    def test_rds_data_api_connection_executes_casted_claim_sql(self) -> None:
        client = FakeRdsClient()
        conn = RdsDataApiConnection(
            "arn:cluster",
            "arn:secret",
            client=client,
            admin=True,
        )
        with conn.cursor() as cur:
            cur.execute(
                "select * from claim_ready_agent_runs(%s::int, %s::text)",
                (12, "worker-a"),
            )
        exec_calls = [c for c in client.calls if c[0] == "execute_statement"]
        claim_calls = [c for c in exec_calls if "claim_ready_agent_runs" in c[1].get("sql", "")]
        assert claim_calls
        sql = claim_calls[0][1]["sql"]
        assert ":p0::int" in sql and ":p1::text" in sql

    def test_backoffice_platform_overview_sql_cast(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiorg import backoffice

        conn = FakeConn()
        conn._cursor = JsonbOverviewCursor(conn)
        monkeypatch.setattr(
            backoffice,
            "get_aws_billing_insight",
            lambda **_kwargs: {"mtd_spend_usd": 0.0},
        )
        backoffice.get_platform_overview(conn, days=30)
        sql, params = conn._cursor.statements[0]
        assert "backoffice_platform_overview(%s::int)" in sql
        assert params == (30,)

    def test_backoffice_list_audit_log_sql_cast(self) -> None:
        from aiorg import backoffice

        conn = FakeConn()
        conn._cursor = JsonbOverviewCursor(conn)
        tenant_id = uuid4()
        backoffice.list_audit_log(conn, limit=50, target_tenant_id=tenant_id)
        sql, params = conn._cursor.statements[0]
        assert "backoffice_list_audit_log(%s::int, %s::uuid)" in sql
        assert params == (50, tenant_id)

    def test_billing_overview_make_interval_cast(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiorg import billing

        tenant_id = uuid7()

        class BillingCursor(FakeCursor):
            def fetchone(self) -> dict[str, Any] | None:
                return {"total_tokens": 0}

            def fetchall(self) -> list[dict[str, Any]]:
                return []

        conn = FakeConn()
        conn._cursor = BillingCursor(conn)
        monkeypatch.setattr(
            billing.service,
            "fetch_billing_state",
            lambda _conn, _tenant_id: {"plan": "free"},
        )
        auth = _tenant_auth(tenant_id)
        billing.service.get_billing_overview(conn, auth=auth, days=30)
        interval_sql = [
            sql for sql, _ in conn._cursor.statements if "make_interval(days => %s::int)" in sql
        ]
        assert interval_sql
        for sql, params in conn._cursor.statements:
            if "make_interval(days => %s::int)" in sql:
                assert params[1] == 30

    def test_embed_rate_limiter_sql_cast(self) -> None:
        """Postgres embed limiter (EmbedRateLimiter) uses typed check_embed_rate_limit args."""
        conn = FakeConn()
        limiter = PostgresTokenBucketLimiter()
        limiter.allow("203.0.113.9", rate_per_minute=6.0, burst=3.0, conn=conn)
        sql, params = conn._cursor.statements[0]
        assert (
            "check_embed_rate_limit(%s::text, %s::double precision, %s::double precision)"
            in sql
        )
        assert params == ("203.0.113.9", 6.0, 3.0)
        translated, _ = translate_sql_and_params(sql, params)
        assert ":p0::text" in translated
        assert ":p1::double precision" in translated
        assert ":p2::double precision" in translated

    def test_chat_user_message_insert_casts_empty_referenced_thread_ids(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from contextlib import contextmanager
        from aiorg import chat, db, llm

        tenant_id = uuid7()
        thread_id = uuid7()
        auth = _tenant_auth(tenant_id)

        class ChatInsertCursor(FakeCursor):
            def fetchone(self) -> dict[str, Any] | None:
                return {
                    "id": thread_id,
                    "tenant_id": tenant_id,
                    "user_id": auth.actor_id,
                    "title": "New chat",
                    "model": "claude-sonnet-4-6",
                    "context_tokens": 0,
                    "context_window_tokens": 128000,
                }

            def fetchall(self) -> list[dict[str, Any]]:
                return []

        conn = FakeConn()
        conn._cursor = ChatInsertCursor(conn)

        @contextmanager
        def _fake_connect(*, tenant_id: Any = None, admin: bool = False):
            yield conn

        monkeypatch.setattr(db, "connect", _fake_connect)
        monkeypatch.setattr(chat.usage_meter, "require_allowance", lambda *_a, **_kw: None)
        monkeypatch.setattr(chat.usage_meter, "record", lambda *_a, **_kw: uuid7())
        monkeypatch.setattr(chat.usage_meter, "record_compute", lambda *_a, **_kw: None)
        monkeypatch.setattr(chat.mcp_tools, "list_mcp_tools", lambda _auth: [])

        events = list(
            chat.iter_chat_turn_events(
                auth=auth,
                thread_id=thread_id,
                message="hello prod",
                referenced_thread_ids=[],
                provider=llm.LocalDeterministicProvider(),
            )
        )
        assert any(e.get("type") == "done" for e in events)
        user_inserts = [
            (sql, params)
            for sql, params in conn._cursor.statements
            if "insert into chat_messages" in sql and "'user'" in sql
        ]
        assert len(user_inserts) == 1
        sql, params = user_inserts[0]
        translated, rds_params = translate_sql_and_params(sql, params)
        assert ":p4::uuid[]" in translated
        assert ":p4::text[]" not in translated
        by_name = {p["name"]: p for p in rds_params}
        assert by_name["p4"]["value"] == {"stringValue": "{}"}


class TestGraphLayoutBatchSql:
    def test_put_graph_positions_bounded_execute_count(self) -> None:
        auth = _tenant_auth(uuid7())
        node_ids = [uuid4() for _ in range(12)]
        agent_rows = [{"id": node_id, "department": "platform"} for node_id in node_ids]
        conn = FakeConn()
        conn._cursor = GraphAuthCursor(conn, agent_rows=agent_rows)
        agent_perms = {node_id: "view" for node_id in node_ids}

        with patch("handlers.graph.db.connect", _graph_connect_factory(conn)):
            with patch(
                "handlers.graph.resolve_all_node_permissions",
                return_value=({}, agent_perms),
            ):
                result = put_graph_positions(
                    PositionsUpdate(
                        positions=[
                            PositionUpdate(
                                node_type="agent",
                                node_id=node_id,
                                x=float(index),
                                y=float(index) + 0.5,
                            )
                            for index, node_id in enumerate(node_ids)
                        ]
                    ),
                    auth,
                )

        assert result == {"ok": True, "updated": 12}
        assert conn._cursor.execute_count <= 8
        batch_insert_sql = [sql for sql, _ in conn._cursor.statements if "graph_node_positions" in sql]
        assert len(batch_insert_sql) == 1

    def test_put_graph_routes_bounded_execute_count(self) -> None:
        auth = _tenant_auth(uuid7())
        endpoints = [uuid4() for _ in range(12)]
        agent_rows = [{"id": node_id, "department": "platform"} for node_id in endpoints]
        conn = FakeConn()
        conn._cursor = GraphAuthCursor(conn, agent_rows=agent_rows)
        agent_perms = {node_id: "view" for node_id in endpoints}

        routes = [
            EdgeRouteUpdate(
                source=endpoints[index],
                target=endpoints[(index + 1) % len(endpoints)],
                points=[RoutePoint(x=10.0 + index, y=20.0 + index)],
            )
            for index in range(12)
        ]

        with patch("handlers.graph.db.connect", _graph_connect_factory(conn)):
            with patch(
                "handlers.graph.resolve_all_node_permissions",
                return_value=({}, agent_perms),
            ):
                result = put_graph_routes(EdgeRoutesUpdate(routes=routes), auth)

        assert result == {"ok": True, "updated": 12}
        assert conn._cursor.execute_count <= 8
        batch_route_sql = [sql for sql, _ in conn._cursor.statements if "graph_edge_routes" in sql]
        assert len(batch_route_sql) == 1

    def test_put_graph_positions_unknown_node_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        missing = uuid4()
        auth = _tenant_auth(uuid7())
        conn = FakeConn()
        conn._cursor = GraphAuthCursor(conn, agent_rows=[])

        with patch("handlers.graph.db.connect", _graph_connect_factory(conn)):
            with pytest.raises(HTTPException) as exc:
                put_graph_positions(
                    PositionsUpdate(
                        positions=[
                            PositionUpdate(
                                node_type="agent",
                                node_id=missing,
                                x=1.0,
                                y=2.0,
                            )
                        ]
                    ),
                    auth,
                )
        assert exc.value.status_code == 404
        assert exc.value.detail == "graph node not found"

    def test_put_graph_positions_minimum_permission_403(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        node_id = uuid4()
        auth = _tenant_auth(uuid7())
        conn = FakeConn()
        conn._cursor = GraphAuthCursor(
            conn,
            agent_rows=[{"id": node_id, "department": "platform"}],
        )

        with patch("handlers.graph.db.connect", _graph_connect_factory(conn)):
            with patch(
                "handlers.graph.resolve_all_node_permissions",
                return_value=({}, {node_id: "minimum"}),
            ):
                with pytest.raises(HTTPException) as exc:
                    put_graph_positions(
                        PositionsUpdate(
                            positions=[
                                PositionUpdate(
                                    node_type="agent",
                                    node_id=node_id,
                                    x=3.0,
                                    y=4.0,
                                )
                            ]
                        ),
                        auth,
                    )
        assert exc.value.status_code == 403
        assert exc.value.detail == "insufficient permission"


class TestBedrockModelIdSpecification:
    def test_claude_opus_4_6_bedrock_model_id(self) -> None:
        from aiorg.llm import BEDROCK_MODEL_IDS

        assert BEDROCK_MODEL_IDS["claude-opus-4-6"] == "us.anthropic.claude-opus-4-6-v1"

    def test_aiorg_stack_includes_bedrock_model_permissions(self) -> None:
        assert _AIORG_STACK.is_file(), f"missing stack file: {_AIORG_STACK}"
        stack_source = _AIORG_STACK.read_text(encoding="utf-8")
        assert '"arn:aws:bedrock:*::foundation-model/*"' in stack_source
        assert "us.anthropic.claude-opus-4-6-v1" in stack_source


class TestTavusSignatureProd:
    def test_unsigned_webhooks_forbidden_in_prod(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from specialist_agents import tavus_sdr

        monkeypatch.setenv("APP_ENV", "prod")
        monkeypatch.setenv("ALLOW_UNSIGNED_WEBHOOKS", "1")
        with pytest.raises(RuntimeError):
            tavus_sdr.verify_tavus_signature(b"{}", "sig")

    @pytest.mark.parametrize("secret", ["", "dl://tavus"])
    def test_returns_false_when_secret_unresolved(
        self, monkeypatch: pytest.MonkeyPatch, secret: str
    ) -> None:
        from specialist_agents import tavus_sdr

        monkeypatch.setenv("APP_ENV", "prod")
        monkeypatch.setenv("ALLOW_UNSIGNED_WEBHOOKS", "0")
        monkeypatch.setenv("TAVUS_WEBHOOK_SECRET", secret)
        assert tavus_sdr.verify_tavus_signature(b"{}", "sig") is False


class TestQueueEnvelope:
    def test_schema_version_one_kinds(self) -> None:
        from aiorg.aws_runtime import build_queue_envelope, parse_queue_envelope

        tenant_id = uuid7()
        for kind in ("agent_run", "tenant_purge"):
            if kind == "agent_run":
                env = build_queue_envelope(
                    kind=kind,
                    tenant_id=tenant_id,
                    agent_run_id=uuid7(),
                )
            else:
                env = build_queue_envelope(kind=kind, tenant_id=tenant_id)
            parsed = parse_queue_envelope(json.dumps(env))
            assert parsed["schema_version"] == 1
            assert parsed["kind"] == kind

    @pytest.mark.parametrize("version", [2, 99])
    def test_unsupported_schema_version_fail_closed(self, version: int) -> None:
        from aiorg.aws_runtime import (
            UnsupportedEnvelopeVersionError,
            parse_queue_envelope,
        )

        with pytest.raises(UnsupportedEnvelopeVersionError):
            parse_queue_envelope(
                json.dumps({"schema_version": version, "kind": "agent_run", "tenant_id": str(uuid7())})
            )


class TestDispatchDueWork:
    def test_enqueues_agent_runs_and_due_tenant_purges(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aiorg import aws_runtime

        run_id = uuid7()
        tenant_id = uuid7()
        purge_tid = uuid7()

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
                    return [{"id": run_id, "tenant_id": tenant_id}]
                if self.phase and "flagged_for_deletion" in self.phase[-1]:
                    return [{"id": purge_tid}]
                return []

        class DispatchConn:
            def cursor(self) -> DispatchCursor:
                return DispatchCursor(self._phase)

            def __init__(self) -> None:
                self._phase: list[str] = []

        sqs = MagicMock()
        queue_url = "https://sqs.us-east-1.amazonaws.com/371544405947/agent-runs"

        @contextmanager
        def _connect(**_kwargs: Any):  # type: ignore[no-untyped-def]
            yield DispatchConn()

        monkeypatch.setattr(aws_runtime, "db", MagicMock(connect=_connect))

        result = aws_runtime.dispatch_due_work(
            limit=10,
            queue_url=queue_url,
            sqs_client=sqs,
        )
        assert len(result["enqueued_runs"]) >= 1
        assert len(result["enqueued_tenant_purges"]) >= 1
        assert sqs.send_message.call_count >= 2
        bodies = [json.loads(c.kwargs["MessageBody"]) for c in sqs.send_message.call_args_list]
        kinds = {b["kind"] for b in bodies}
        assert "agent_run" in kinds
        assert "tenant_purge" in kinds
        for body in bodies:
            assert body["schema_version"] == 1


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
        sse_sub = events_bus.build_realtime_subscription(tenant_id, user_id, thread_id)
        assert sse_sub["mode"] == "sse"
        assert sse_sub["channel"] == channel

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

    expired = events_bus.mint_channel_token(
        tenant_id,
        user_id,
        thread_id,
        ttl_seconds=-5,
    )
    assert lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": expired,
            "requestContext": {"operation": "EVENT_CONNECT"},
        },
        None,
    ) == {"isAuthorized": False}

    header_b64, payload_b64, sig_b64 = token.split(".")
    tampered = f"{header_b64}.{payload_b64}.{('A' if sig_b64[0] != 'A' else 'B')}{sig_b64[1:]}"
    assert lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": tampered,
            "requestContext": {"operation": "EVENT_CONNECT"},
        },
        None,
    ) == {"isAuthorized": False}

    assert lambda_handlers.appsync_authorizer_handler(
        {
            "authorizationToken": "",
            "requestContext": {"operation": "EVENT_CONNECT"},
        },
        None,
    ) == {"isAuthorized": False}


_BEDROCK_SAMPLE_TOOLS: list[dict[str, Any]] = [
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
            "contentBlockDelta": {
                "contentBlockIndex": 1,
                "delta": {"reasoningContent": {"redactedContent": b"redacted-bytes"}},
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
            tools=_BEDROCK_SAMPLE_TOOLS,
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
    assert (
        bedrock_blocks[1]["reasoningContent"]["redactedContent"] == b"redacted-bytes"
    )