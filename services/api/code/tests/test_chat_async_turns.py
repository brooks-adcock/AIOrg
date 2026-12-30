from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from typing import Any, Iterator
from unittest.mock import MagicMock
from uuid import UUID

import psycopg.errors
import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from aiorg import db, mcp_tools
from aiorg.auth import AuthContext
from aiorg.chat.turn import execute_queued_chat_turn
from aiorg.llm import LlmResponse, LlmStreamEvent, LlmToolCall
from aiorg.metering import AllowanceExceededError
from aiorg.rds_data_api import RdsDataApiConnection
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
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app


def _headers(user_id: str = "dev-admin", tenant_slug: str = TENANT_SLUG) -> dict[str, str]:
    return {"X-Tenant-Slug": tenant_slug, "X-Dev-User-Id": user_id}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _count_table_rows(conn, table: str, tenant_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            f"select count(*)::int as n from {table} where tenant_id = %s",
            (tenant_id,),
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


def _user_headers(user_id: str, group_slug: str, *, tenant_slug: str = TENANT_SLUG) -> dict[str, str]:
    return {
        "X-Tenant-Slug": tenant_slug,
        "X-Dev-User-Id": user_id,
        "X-Dev-Group-Slug": group_slug,
    }


def _assert_cross_actor_turn_endpoints_blocked(
    client: TestClient,
    *,
    thread_id: str,
    turn_id: str,
    headers: dict[str, str],
    post_turn: bool = False,
) -> None:
    if post_turn:
        assert (
            client.post(
                f"/v1/chat/threads/{thread_id}/turns",
                headers={**headers, "X-Chat-Deterministic": "1"},
                json={"message": "nope"},
            ).status_code
            == 404
        )
    endpoints = (
        ("get", f"/v1/chat/threads/{thread_id}/turns/{turn_id}"),
        ("get", f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events"),
        ("get", f"/v1/chat/threads/{thread_id}/turns/{turn_id}/stream"),
        ("post", f"/v1/chat/threads/{thread_id}/turns/{turn_id}/cancel"),
    )
    for method, path in endpoints:
        res = getattr(client, method)(path, headers=headers)
        if path.endswith("/stream"):
            assert res.status_code in (404, 405)
        elif method == "post":
            assert res.status_code == 404
        else:
            assert res.status_code == 404


class _StubBatchToolProvider:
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
                assert hydrated["realtime"]["mode"] == "poll"
                assert hydrated["realtime"]["channel"] == f"/chat/{tenant_a}/{thread_id}"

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


def test_async_chat_orphan_sweep_lists_old_queued_turns() -> None:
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


def test_async_chat_turn_full_lifecycle_events_and_poll_catchup() -> None:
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
    assert body["realtime"]["mode"] == "poll"
    assert body["realtime"]["channel"] == f"/chat/{tenant_id}/{thread_id}"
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

    removed_stream = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}/stream",
        headers=headers,
        params={"after_seq": 0},
    )
    assert removed_stream.status_code in (404, 405)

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

    assert client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}",
        headers=headers,
    ).json()["turn"]["status"] == "succeeded"
    event_types = [
        e.get("type")
        for e in client.get(
            f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
            headers=headers,
            params={"after_seq": 0},
        ).json()["events"]
    ]
    assert event_types.count("tool_call_start") == 2
    assert "text_delta" in event_types and "done" in event_types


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

    _assert_cross_actor_turn_endpoints_blocked(
        client,
        thread_id=thread_id,
        turn_id=turn_id,
        headers=other_headers,
        post_turn=True,
    )

    with _isolated_tenant() as (_foreign_tenant, foreign_slug):
        _assert_cross_actor_turn_endpoints_blocked(
            client,
            thread_id=thread_id,
            turn_id=turn_id,
            headers=_headers("dev-admin", foreign_slug),
            post_turn=True,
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


def test_tool_preamble_text_delta_becomes_thinking_before_tool_call_start() -> None:
    preamble = "Let me inspect the org graph first."
    think_a, think_b = "Think A. ", "Think B."
    text_parts = ("Org ", "graph ", "ready.")
    final_answer = "".join(text_parts)
    final_thinking = f"{think_a}{think_b}"
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _headers()
    thread_id = client.post("/v1/chat/threads", headers=headers, json={"title": "Preamble"}).json()["id"]
    turn_id = UUID(
        client.post(
            f"/v1/chat/threads/{thread_id}/turns",
            headers=headers,
            json={"message": "Inspect org graph"},
        ).json()["turn"]["id"],
    )

    class _PreambleProvider:
        def list_models(self) -> list[dict[str, str]]:
            return [{"id": "claude-sonnet-4-6", "label": "Stub", "provider": "test"}]

        def invoke_stream(self, request: Any) -> Iterator[LlmStreamEvent]:
            if request.messages and request.messages[-1].get("role") == "tool":
                yield LlmStreamEvent(kind="thinking_delta", text=think_a)
                yield LlmStreamEvent(kind="thinking_delta", text=think_b)
                for piece in text_parts:
                    yield LlmStreamEvent(kind="text_delta", text=piece)
                yield LlmStreamEvent(
                    kind="response",
                    response=LlmResponse(
                        text=final_answer,
                        thinking=final_thinking,
                        model=request.model,
                        provider="test_stub",
                        input_tokens=10,
                        output_tokens=10,
                        stop_reason="end_turn",
                    ),
                )
                return
            yield LlmStreamEvent(kind="text_delta", text=preamble)
            yield LlmStreamEvent(
                kind="response",
                response=LlmResponse(
                    text=preamble,
                    model=request.model,
                    provider="test_stub",
                    input_tokens=10,
                    output_tokens=10,
                    stop_reason="tool_use",
                    tool_calls=(LlmToolCall(id="tc_graph", name="get_org_graph", arguments={}),),
                ),
            )

    assert (
        execute_queued_chat_turn(
            tenant_id,
            turn_id,
            worker_id="preamble-worker",
            provider=_PreambleProvider(),
        )["status"]
        == "succeeded"
    )
    events = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
        headers=headers,
        params={"after_seq": 0},
    ).json()["events"]
    first_tool_idx = next(i for i, e in enumerate(events) if e.get("type") == "tool_call_start")
    iter_one = events[:first_tool_idx]
    iter_one_types = [e.get("type") for e in iter_one]
    assert any(
        e.get("type") == "thinking_delta" and preamble in (e.get("text") or "") for e in iter_one
    )
    assert "text_delta" not in iter_one_types
    post_tool = events[first_tool_idx:]
    post_thinking = [e for e in post_tool if e.get("type") == "thinking_delta"]
    post_text = [e for e in post_tool if e.get("type") == "text_delta"]
    assert len(post_thinking) == 1 and post_thinking[0].get("text") == final_thinking
    assert len(post_text) == 1 and post_text[0].get("text") == final_answer
    assert post_text[0].get("text") != "Org graph graph ready.ready."
    assert [e.get("seq") for e in events] == list(range(1, len(events) + 1))


def test_rds_data_api_execute_maps_active_turn_unique_to_unique_violation() -> None:
    client = MagicMock()
    client.begin_transaction.return_value = {"transactionId": "tx-1"}
    duplicate_msg = (
        'ERROR: duplicate key value violates unique constraint '
        '"chat_turns_one_active_per_thread_idx" (SQLSTATE 23505)'
    )
    client.execute_statement.side_effect = ClientError(
        {"Error": {"Code": "DatabaseErrorException", "Message": duplicate_msg}},
        "ExecuteStatement",
    )
    conn = RdsDataApiConnection("arn:cluster", "arn:secret", client=client, admin=True)
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn._execute("insert into chat_turns default values", None)


def test_queued_cancel_and_stale_turn_failure_publish_appsync_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published: list[tuple[Any, ...]] = []

    def _capture_publish(tenant_id: Any, thread_id: Any, events: list[dict[str, Any]], **_kw: Any) -> int:
        published.append((tenant_id, thread_id, events))
        return len(events)

    monkeypatch.setattr("aiorg.chat.events_bus.publish_turn_events", _capture_publish)

    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    headers = _headers()
    q_thread = client.post("/v1/chat/threads", headers=headers, json={"title": "Pub cancel"}).json()["id"]
    q_turn = UUID(
        client.post(
            f"/v1/chat/threads/{q_thread}/turns",
            headers=headers,
            json={"message": "cancel me"},
        ).json()["turn"]["id"],
    )
    assert (
        client.post(f"/v1/chat/threads/{q_thread}/turns/{q_turn}/cancel", headers=headers).status_code
        == 200
    )
    assert published
    cancel_events = published[-1][2]
    assert any(e.get("type") == "done" and e.get("status") == "cancelled" for e in cancel_events)

    published.clear()
    auth = _tenant_auth(tenant_id, TENANT_SLUG)
    with db.connect(tenant_id=tenant_id) as conn:
        stale_thread = create_thread(conn, auth=auth, title="Pub stale")
        stale_turn, _ = create_queued_turn(
            conn,
            auth=auth,
            thread_id=UUID(stale_thread["id"]),
            content="stale",
            model="claude-sonnet-4-6",
        )
        stale_id = UUID(stale_turn["id"])
        claim_chat_turn_by_id(conn, tenant_id=tenant_id, turn_id=stale_id, worker_id="stale-pub")
    with db.connect(admin=True) as admin_conn:
        with admin_conn.cursor() as cur:
            cur.execute(
                "update chat_turns set updated_at = now() - interval '20 minutes' where id = %s",
                (stale_id,),
            )
    assert str(stale_id) in {str(row["turn_id"]) for row in fail_stale_turns_batch(stale_minutes=16)}
    assert published and any(e.get("type") == "error" for e in published[-1][2])
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute("select status from chat_turns where id = %s", (stale_id,))
            assert cur.fetchone()["status"] == "failed"