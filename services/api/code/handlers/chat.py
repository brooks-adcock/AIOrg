"""Chat REST API and SSE streaming."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from aiorg import aws_runtime, chat, db, llm
from aiorg.auth import AuthContext, app_env, get_auth_context
from aiorg.chat.store import (
    DEFAULT_MODEL,
    TERMINAL_TURN_STATUSES,
    fetch_thread_row,
    resolve_chat_model,
)
from aiorg.metering import AllowanceExceededError, usage_meter
from aiorg.uuid7 import uuid7

logger = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])


class ThreadCreateBody(BaseModel):
    title: str | None = None
    model: str | None = None
    parent_thread_id: UUID | None = None


class ChatMessageBody(BaseModel):
    message: str = Field(min_length=1)
    model: str | None = None
    stream: bool = True
    ui_context: dict[str, Any] | None = None
    referenced_thread_ids: list[UUID] = Field(default_factory=list)
    deterministic: bool = False
    simulate_saturation: bool = False


class ConfirmDraftBody(BaseModel):
    message_id: UUID
    card_id: str
    decision: Literal["force", "cancel"]


class ChatTurnCreateBody(BaseModel):
    message: str = Field(min_length=1)
    model: str | None = None
    ui_context: dict[str, Any] | None = None
    referenced_thread_ids: list[UUID] = Field(default_factory=list)
    deterministic: bool = False
    simulate_saturation: bool = False


def _http_from_chat_error(exc: Exception) -> HTTPException:
    if isinstance(exc, chat.ChatTurnConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, AllowanceExceededError):
        return HTTPException(status_code=402, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    raise exc


def _optional_deterministic_provider(
    body: ChatMessageBody,
    x_chat_deterministic: str | None,
) -> llm.LlmProvider | None:
    if app_env() in {"prod", "production"}:
        return None
    if body.deterministic or (x_chat_deterministic or "").strip() in {"1", "true", "yes"}:
        return llm.LocalDeterministicProvider()
    return None


@router.get("/v1/chat/threads")
def list_threads_route(
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        threads = chat.list_threads(conn, auth=auth, limit=limit)
    return {"threads": threads}


@router.post("/v1/chat/threads", status_code=201)
def create_thread_route(
    body: ThreadCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return chat.create_thread(
                conn,
                auth=auth,
                title=body.title,
                model=body.model,
                parent_thread_id=body.parent_thread_id,
            )
    except (LookupError, ValueError) as exc:
        raise _http_from_chat_error(exc) from exc


@router.get("/v1/chat/threads/{thread_id}")
def get_thread_route(
    thread_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return chat.get_thread(conn, auth=auth, thread_id=thread_id)
    except LookupError as exc:
        raise _http_from_chat_error(exc) from exc


@router.delete("/v1/chat/threads/{thread_id}")
def delete_thread_route(
    thread_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return chat.delete_thread(conn, auth=auth, thread_id=thread_id)
    except LookupError as exc:
        raise _http_from_chat_error(exc) from exc


@router.post("/v1/chat/threads/{thread_id}/messages", response_model=None)
def post_thread_message_route(
    thread_id: UUID,
    body: ChatMessageBody,
    x_chat_deterministic: str | None = Header(default=None, alias="X-Chat-Deterministic"),
    auth: AuthContext = Depends(get_auth_context),
) -> StreamingResponse | dict[str, Any]:
    provider = _optional_deterministic_provider(body, x_chat_deterministic)
    ref_ids = body.referenced_thread_ids or None

    try:
        prepared = chat.prepare_chat_turn(
            auth=auth,
            thread_id=thread_id,
            message=body.message,
            model=body.model,
            ui_context=body.ui_context,
            referenced_thread_ids=ref_ids,
            provider=provider,
            simulate_saturation=body.simulate_saturation,
        )
    except (LookupError, ValueError, PermissionError, AllowanceExceededError) as exc:
        raise _http_from_chat_error(exc) from exc

    if not body.stream:
        try:
            return chat.run_prepared_chat_turn(prepared)
        except (LookupError, ValueError, PermissionError, AllowanceExceededError) as exc:
            raise _http_from_chat_error(exc) from exc

    def event_generator():
        try:
            for event in chat.stream_chat_turn(prepared):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        except (LookupError, ValueError, PermissionError, AllowanceExceededError) as exc:
            logger.warning("chat stream domain error for thread %s: %s", thread_id, exc)
            payload = {"type": "error", "detail": str(exc)}
            yield f"data: {json.dumps(payload, default=str)}\n\n"
        except Exception as exc:  # noqa: BLE001
            error_id = uuid7().hex[:8]
            logger.exception("chat stream error [%s] for thread %s", error_id, thread_id)
            detail = (
                f"Chat request failed (ref {error_id}). Please try again."
                if app_env() in {"prod", "production"}
                else str(exc)
            )
            payload = {"type": "error", "detail": detail}
            yield f"data: {json.dumps(payload, default=str)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/v1/chat/threads/{thread_id}/turns", status_code=202)
def create_chat_turn_route(
    thread_id: UUID,
    body: ChatTurnCreateBody,
    x_chat_deterministic: str | None = Header(default=None, alias="X-Chat-Deterministic"),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    text = body.message.strip()
    if not text:
        raise HTTPException(status_code=400, detail="message must not be blank")

    is_deterministic = bool(
        app_env() not in {"prod", "production"}
        and (
            body.deterministic
            or (x_chat_deterministic or "").strip() in {"1", "true", "yes"}
        )
    )
    active_provider = (
        llm.LocalDeterministicProvider()
        if is_deterministic
        else llm.get_llm_provider()
    )

    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            thread = fetch_thread_row(conn, auth=auth, thread_id=thread_id)
            active_model = resolve_chat_model(
                body.model,
                fallback_model=str(thread.get("model") or DEFAULT_MODEL),
                provider=active_provider,
            )
            usage_meter.require_allowance(conn, tenant_id=auth.tenant_id)
            turn, user_message = chat.create_queued_turn(
                conn,
                auth=auth,
                thread_id=thread_id,
                content=text,
                model=active_model,
                ui_context=body.ui_context,
                referenced_thread_ids=body.referenced_thread_ids or None,
                deterministic=is_deterministic,
                simulate_saturation=body.simulate_saturation,
            )
    except (LookupError, ValueError, PermissionError, AllowanceExceededError, chat.ChatTurnConflictError) as exc:
        raise _http_from_chat_error(exc) from exc

    try:
        aws_runtime.enqueue_chat_turn(
            tenant_id=auth.tenant_id,
            thread_id=thread_id,
            turn_id=UUID(str(turn["id"])),
        )
    except Exception:
        logger.warning(
            "non-fatal SQS enqueue failed for chat turn %s on thread %s",
            turn.get("id"),
            thread_id,
            exc_info=True,
        )

    realtime = chat.events_bus.build_realtime_subscription(
        auth.tenant_id,
        auth.actor_id,
        thread_id,
    )
    return {"turn": turn, "user_message": user_message, "realtime": realtime}


@router.get("/v1/chat/threads/{thread_id}/turns/{turn_id}")
def get_chat_turn_route(
    thread_id: UUID,
    turn_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            turn = chat.get_chat_turn(
                conn,
                auth=auth,
                thread_id=thread_id,
                turn_id=turn_id,
            )
    except LookupError as exc:
        raise _http_from_chat_error(exc) from exc
    return {"turn": turn}


@router.get("/v1/chat/threads/{thread_id}/turns/{turn_id}/events")
def list_chat_turn_events_route(
    thread_id: UUID,
    turn_id: UUID,
    after_seq: int = Query(default=0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            turn = chat.get_chat_turn(
                conn,
                auth=auth,
                thread_id=thread_id,
                turn_id=turn_id,
            )
            events = chat.list_turn_events_after(
                conn,
                tenant_id=auth.tenant_id,
                turn_id=turn_id,
                after_seq=after_seq,
            )
    except LookupError as exc:
        raise _http_from_chat_error(exc) from exc
    return {"turn": turn, "events": events}


@router.get("/v1/chat/threads/{thread_id}/turns/{turn_id}/stream")
def stream_chat_turn_route(
    thread_id: UUID,
    turn_id: UUID,
    after_seq: int = Query(default=0, ge=0),
    auth: AuthContext = Depends(get_auth_context),
) -> StreamingResponse:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            chat.get_chat_turn(
                conn,
                auth=auth,
                thread_id=thread_id,
                turn_id=turn_id,
            )
    except LookupError as exc:
        raise _http_from_chat_error(exc) from exc

    def event_generator():
        cursor_seq = after_seq
        started = time.monotonic()
        try:
            while True:
                with db.connect(tenant_id=auth.tenant_id) as conn:
                    events = chat.list_turn_events_after(
                        conn,
                        tenant_id=auth.tenant_id,
                        turn_id=turn_id,
                        after_seq=cursor_seq,
                    )
                    turn = chat.get_chat_turn(
                        conn,
                        auth=auth,
                        thread_id=thread_id,
                        turn_id=turn_id,
                    )
                for event in events:
                    seq = int(event.get("seq") or 0)
                    if seq > cursor_seq:
                        cursor_seq = seq
                    yield f"data: {json.dumps(event, default=str)}\n\n"
                if turn["status"] in TERMINAL_TURN_STATUSES and not events:
                    break
                if time.monotonic() - started >= 900:
                    break
                time.sleep(0.15)
        except Exception as exc:  # noqa: BLE001
            error_id = uuid7().hex[:8]
            logger.exception(
                "async chat turn stream error [%s] for turn %s",
                error_id,
                turn_id,
            )
            detail = (
                f"Chat stream failed (ref {error_id}). Please try again."
                if app_env() in {"prod", "production"}
                else str(exc)
            )
            payload = {"type": "error", "detail": detail}
            yield f"data: {json.dumps(payload, default=str)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/v1/chat/threads/{thread_id}/turns/{turn_id}/cancel")
def cancel_chat_turn_route(
    thread_id: UUID,
    turn_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            turn = chat.request_cancel_turn(
                conn,
                auth=auth,
                thread_id=thread_id,
                turn_id=turn_id,
            )
    except LookupError as exc:
        raise _http_from_chat_error(exc) from exc
    return {"turn": turn}


@router.post("/v1/chat/threads/{thread_id}/confirm-draft")
def confirm_draft_route(
    thread_id: UUID,
    body: ConfirmDraftBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return chat.confirm_draft(
                conn,
                auth=auth,
                thread_id=thread_id,
                message_id=body.message_id,
                card_id=body.card_id,
                decision=body.decision,
            )
    except (LookupError, ValueError, PermissionError) as exc:
        raise _http_from_chat_error(exc) from exc
