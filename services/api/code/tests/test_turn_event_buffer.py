from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Iterator
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from aiorg import db
from aiorg.auth import AuthContext
from aiorg.chat.store import (
    append_turn_events,
    claim_chat_turn_by_id,
    create_queued_turn,
    create_thread,
    finalize_chat_turn_atomic,
    list_turn_events_after,
)
from aiorg.chat.turn import (
    _TurnEventBuffer,
    _TurnLoopState,
    _run_turn_loop,
    execute_queued_chat_turn,
)
from aiorg.llm import LlmResponse, LlmStreamEvent, LlmToolCall
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app

_HEADERS = {"X-Tenant-Slug": TENANT_SLUG, "X-Dev-User-Id": "dev-admin"}
_USAGE_SNAPSHOT = {
    "context_tokens": 10,
    "context_window_tokens": 200_000,
    "saturation_pct": 0.0,
    "recommend_new_chat": False,
    "input_tokens": 1,
    "output_tokens": 1,
    "cost_usd": 0.0,
}


def _auth(tenant_id: UUID) -> AuthContext:
    return AuthContext(
        tenant_id=tenant_id, actor_id="turn-buffer-user", tenant_slug=TENANT_SLUG, mode="dev_bypass"
    )


def _enqueue_turn(client: TestClient, title: str, message: str) -> tuple[str, UUID]:
    thread_id = client.post("/v1/chat/threads", headers=_HEADERS, json={"title": title}).json()[
        "id"
    ]
    turn_id = UUID(
        client.post(
            f"/v1/chat/threads/{thread_id}/turns", headers=_HEADERS, json={"message": message}
        ).json()["turn"]["id"]
    )
    return thread_id, turn_id


class _StubProvider:
    def list_models(self) -> list[dict[str, str]]:
        return [{"id": "claude-sonnet-4-6", "label": "Stub", "provider": "test"}]


def test_turn_event_buffer_coalesces_deltas_and_flushes_on_interval() -> None:
    tenant_id, thread_id, turn_id = uuid7(), uuid7(), uuid7()
    clock = [0.0]
    persisted: list[list[dict[str, Any]]] = []
    published: list[list[dict[str, Any]]] = []
    buf = _TurnEventBuffer(
        tenant_id=tenant_id,
        thread_id=thread_id,
        turn_id=turn_id,
        flush_interval_seconds=0.12,
        clock=lambda: clock[0],
        persist_fn=lambda batch: persisted.append(list(batch)),
        publish_fn=lambda batch: published.append(list(batch)),
    )
    for t, text in ((0.01, "A "), (0.02, "B "), (0.03, None), (0.05, "C")):
        clock[0] = t
        buf.emit({"type": "thinking_delta", "text": text})
    assert persisted == published == []
    assert len(buf.pending) == 1 and buf.pending[0]["text"] == "A B C"
    assert buf.pending[0]["seq"] == 1 and buf.last_seq == 1

    clock[0] = 0.13
    buf.emit({"type": "thinking_delta", "text": "D"})
    assert len(persisted) == len(published) == 1
    flushed = persisted[0][0]
    assert flushed == {
        "type": "thinking_delta",
        "text": "A B CD",
        "seq": 1,
        "turn_id": str(turn_id),
    }
    assert buf.pending == []

    clock[0] = 0.14
    buf.emit({"type": "text_delta", "text": "Hello "})
    buf.emit({"type": "text_delta", "text": "world"})
    assert buf.pending[0]["text"] == "Hello world" and buf.pending[0]["seq"] == 2

    buf.emit({"type": "tool_call_start", "name": "get_org_graph"}, force_flush=True)
    batch = persisted[1]
    assert [e["seq"] for e in batch] == [2, 3]
    assert batch[0]["text"] == "Hello world" and batch[1]["type"] == "tool_call_start"

    clock[0] = 0.15
    buf.emit({"type": "text_delta", "text": "tail"})
    drained = buf.drain()
    assert drained[0]["seq"] == 4 and drained[0]["text"] == "tail" and not buf.pending
    assert len(persisted) == len(published) == 2


class _TripleTextProvider(_StubProvider):
    def invoke_stream(self, request: Any) -> Iterator[LlmStreamEvent]:
        for piece in ("One ", "two ", "three"):
            yield LlmStreamEvent(kind="text_delta", text=piece)
        yield LlmStreamEvent(
            kind="response",
            response=LlmResponse(
                text="One two three",
                model=request.model,
                provider="test_stub",
                input_tokens=3,
                output_tokens=3,
                stop_reason="end_turn",
            ),
        )


def _run_loop(tools: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], _TurnLoopState]:
    state = _TurnLoopState(llm_messages=[{"role": "user", "content": "Hi"}])
    events = list(
        _run_turn_loop(
            state,
            auth=_auth(uuid7()),
            active_model="claude-sonnet-4-6",
            system_prompt="You are helpful.",
            active_provider=_TripleTextProvider(),
            tools=tools,
            ref_ids=[],
            simulate_saturation=False,
            started_at=time.monotonic(),
            max_iterations=1,
            budget_s=None,
        )
    )
    return events, state


def test_run_turn_loop_streams_text_delta_without_tools_and_buffers_with_tools() -> None:
    state = _TurnLoopState(llm_messages=[{"role": "user", "content": "Hi"}])
    gen = _run_turn_loop(
        state,
        auth=_auth(uuid7()),
        active_model="claude-sonnet-4-6",
        system_prompt="You are helpful.",
        active_provider=_TripleTextProvider(),
        tools=[],
        ref_ids=[],
        simulate_saturation=False,
        started_at=time.monotonic(),
        max_iterations=1,
        budget_s=None,
    )
    assert [next(gen), next(gen), next(gen)] == [
        {"type": "text_delta", "text": "One "},
        {"type": "text_delta", "text": "two "},
        {"type": "text_delta", "text": "three"},
    ]
    assert list(gen) == [] and state.final_text == "One two three"

    tools = [{"name": "get_org_graph", "description": "x", "inputSchema": {"type": "object", "properties": {}}}]
    buffered, buffered_state = _run_loop(tools)
    text_events = [e for e in buffered if e.get("type") == "text_delta"]
    assert len(text_events) == 1 and text_events[0]["text"] == "One two three"
    assert buffered_state.final_text == "One two three"


class _CoalesceThinkingProvider(_StubProvider):
    def invoke_stream(self, request: Any) -> Iterator[LlmStreamEvent]:
        if request.messages and request.messages[-1].get("role") == "tool":
            yield LlmStreamEvent(kind="thinking_delta", text="Think 1. ")
            yield LlmStreamEvent(kind="thinking_delta", text="Think 2.")
            yield LlmStreamEvent(kind="text_delta", text="Done.")
            yield LlmStreamEvent(
                kind="response",
                response=LlmResponse(
                    text="Done.",
                    thinking="Think 1. Think 2.",
                    model=request.model,
                    provider="test_stub",
                    input_tokens=10,
                    output_tokens=10,
                    stop_reason="end_turn",
                ),
            )
            return
        yield LlmStreamEvent(
            kind="response",
            response=LlmResponse(
                text="",
                model=request.model,
                provider="test_stub",
                input_tokens=10,
                output_tokens=10,
                stop_reason="tool_use",
                tool_calls=(LlmToolCall(id="tc_graph", name="get_org_graph", arguments={}),),
            ),
        )


def _assert_coalesced_turn_events(events: list[dict[str, Any]], *, label: str) -> None:
    thinking = [e for e in events if e.get("type") == "thinking_delta" and e.get("text") == "Think 1. Think 2."]
    text = [e for e in events if e.get("type") == "text_delta" and e.get("text") == "Done."]
    assert len(thinking) == len(text) == 1, label
    seqs = [int(e["seq"]) for e in events if "seq" in e]
    assert seqs == list(range(1, len(seqs) + 1)), label


def test_execute_queued_chat_turn_coalesces_thinking_in_db_and_appsync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiorg.chat import events_bus

    published_batches: list[list[dict[str, Any]]] = []
    real_publish = events_bus.publish_turn_events

    def capture_publish(tenant_id: UUID, thread_id: UUID, events: list[dict[str, Any]]) -> None:
        published_batches.append(list(events))
        real_publish(tenant_id, thread_id, events)

    monkeypatch.setattr(events_bus, "publish_turn_events", capture_publish)
    tenant_id = UUID(seed_dogfood()["tenant_id"])
    client = TestClient(create_app())
    thread_id, turn_id = _enqueue_turn(client, "Coalesce", "Run tool then think")
    assert (
        execute_queued_chat_turn(
            tenant_id, turn_id, worker_id="coalesce-worker", provider=_CoalesceThinkingProvider()
        )["status"]
        == "succeeded"
    )
    db_events = client.get(
        f"/v1/chat/threads/{thread_id}/turns/{turn_id}/events",
        headers=_HEADERS,
        params={"after_seq": 0},
    ).json()["events"]
    published = [ev for batch in published_batches for ev in batch]
    _assert_coalesced_turn_events(db_events, label="db")
    _assert_coalesced_turn_events(published, label="appsync")


def test_finalize_chat_turn_atomic_preserves_prestamped_pending_seq() -> None:
    tenant_id = UUID(seed_dogfood()["tenant_id"])
    auth = _auth(tenant_id)
    with db.connect(tenant_id=tenant_id) as conn:
        thread_id = UUID(create_thread(conn, auth=auth, title="Prestamped seq")["id"])
        turn_id = UUID(
            create_queued_turn(conn, auth=auth, thread_id=thread_id, content="prestamp", model="claude-sonnet-4-6")[0][
                "id"
            ]
        )
        assert claim_chat_turn_by_id(conn, tenant_id=tenant_id, turn_id=turn_id, worker_id="w")
        append_turn_events(
            conn,
            tenant_id=tenant_id,
            turn_id=turn_id,
            events=[
                {"type": "text_delta", "seq": 1, "turn_id": str(turn_id), "text": "a"},
                {"type": "text_delta", "seq": 2, "turn_id": str(turn_id), "text": "b"},
            ],
        )
        finalize_chat_turn_atomic(
            conn,
            tenant_id=tenant_id,
            thread_id=thread_id,
            turn_id=turn_id,
            assistant_msg_id=uuid7(),
            final_status="succeeded",
            next_title="Prestamped seq",
            active_model="claude-sonnet-4-6",
            final_text="final",
            thinking_steps=[],
            recorded_tool_calls=[],
            ui_cards=[],
            ui_effects={},
            turn_input_tokens=1,
            turn_output_tokens=1,
            turn_cost_usd=Decimal("0"),
            new_context_tokens=10,
            context_window=200_000,
            pending_events=[
                {"type": "text_delta", "text": "final", "seq": 3, "turn_id": str(turn_id)}
            ],
            last_seq=3,
            usage_snapshot=_USAGE_SNAPSHOT,
            cancelled=False,
        )
        events = list_turn_events_after(conn, tenant_id=tenant_id, turn_id=turn_id, after_seq=0)
    seqs = [int(e["seq"]) for e in events]
    assert seqs == list(range(1, len(seqs) + 1))
    at_three = next(e for e in events if int(e["seq"]) == 3)
    assert at_three["type"] == "text_delta" and at_three["text"] == "final"


class _BoomAfterThinkingProvider(_StubProvider):
    def invoke_stream(self, request: Any) -> Iterator[LlmStreamEvent]:
        yield LlmStreamEvent(kind="thinking_delta", text="partial think")
        raise RuntimeError("boom")


def test_execute_queued_chat_turn_failure_commits_status_before_appsync_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aiorg.chat import events_bus

    statuses_at_error: list[str] = []

    def spy_publish(tenant_id: UUID, _thread_id: UUID, events: list[dict[str, Any]]) -> None:
        for event in events:
            if event.get("type") != "error":
                continue
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute("select status from chat_turns where id = %s", (turn_id,))
                    row = cur.fetchone()
                    statuses_at_error.append(row["status"] if row else "")

    monkeypatch.setattr(events_bus, "publish_turn_events", spy_publish)
    tenant_id = UUID(seed_dogfood()["tenant_id"])
    client = TestClient(create_app())
    _thread_id, turn_id = _enqueue_turn(client, "Fail turn", "This will fail")
    assert (
        execute_queued_chat_turn(
            tenant_id, turn_id, worker_id="fail-worker", provider=_BoomAfterThinkingProvider()
        )["status"]
        == "failed"
    )
    assert statuses_at_error == ["failed"]
    with db.connect(tenant_id=tenant_id) as conn:
        events = list_turn_events_after(conn, tenant_id=tenant_id, turn_id=turn_id, after_seq=0)
    assert [int(e["seq"]) for e in events] == list(range(1, len(events) + 1))
    assert {"thinking_delta", "error"} <= {e.get("type") for e in events}