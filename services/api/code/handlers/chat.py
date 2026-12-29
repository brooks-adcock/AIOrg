"""Chat REST API and SSE streaming."""

from __future__ import annotations

import json
import logging
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from aiorg import chat, db
from aiorg import llm
from aiorg.auth import AuthContext, app_env, get_auth_context
from aiorg.metering import AllowanceExceededError, usage_meter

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


def _http_from_chat_error(exc: Exception) -> HTTPException:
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


def _ensure_thread_exists(auth: AuthContext, thread_id: UUID) -> None:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        chat.get_thread(conn, auth=auth, thread_id=thread_id)
        usage_meter.require_allowance(conn, tenant_id=auth.tenant_id)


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
        _ensure_thread_exists(auth, thread_id)
    except (LookupError, ValueError, PermissionError, AllowanceExceededError) as exc:
        raise _http_from_chat_error(exc) from exc

    if not body.stream:
        try:
            return chat.run_chat_turn(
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

    def event_generator():
        try:
            for event in chat.iter_chat_turn_events(
                auth=auth,
                thread_id=thread_id,
                message=body.message,
                model=body.model,
                ui_context=body.ui_context,
                referenced_thread_ids=ref_ids,
                provider=provider,
                simulate_saturation=body.simulate_saturation,
            ):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        except Exception as exc:  # noqa: BLE001
            logger.exception("chat stream error for thread %s", thread_id)
            payload = {"type": "error", "detail": str(exc)}
            yield f"data: {json.dumps(payload, default=str)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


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