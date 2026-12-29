"""AppSync Events channel tokens (PyJWT) and SigV4 event publishing."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any
from uuid import UUID

import httpx
import jwt
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

try:
    from aiorg.platform_secrets import is_prod_env
except ImportError:
    from aiorg.auth import app_env

    def is_prod_env() -> bool:
        return app_env() in {"prod", "production"}

logger = logging.getLogger(__name__)

CHANNEL_TOKEN_ISSUER = "aiorg-chat-events"
DEFAULT_TOKEN_TTL_SECONDS = 3600
APPSYNC_MAX_EVENTS_PER_BATCH = 5
APPSYNC_MAX_EVENT_BYTES = 200_000
_LOCAL_DEV_FALLBACK_SECRET = "local-dev-chat-events-signing-secret"

_TRUNCATABLE_STRING_KEYS = ("summary", "content", "text", "arguments", "detail")

_shared_boto_session: Any = None
_shared_http_client: httpx.Client | None = None


def channel_name(tenant_id: UUID | str, thread_id: UUID | str) -> str:
    return f"/chat/{tenant_id}/{thread_id}"


def _signing_secret() -> str:
    secret = os.environ.get("CHAT_EVENTS_SIGNING_SECRET", "").strip()
    if secret:
        return secret
    if is_prod_env():
        raise RuntimeError("CHAT_EVENTS_SIGNING_SECRET is required when APP_ENV=prod")
    return _LOCAL_DEV_FALLBACK_SECRET


def mint_channel_token(
    tenant_id: UUID | str,
    user_id: str,
    thread_id: UUID | str,
    *,
    ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS,
) -> str:
    now = int(time.time())
    channel = channel_name(tenant_id, thread_id)
    payload = {
        "iss": CHANNEL_TOKEN_ISSUER,
        "sub": user_id,
        "tenant_id": str(tenant_id),
        "thread_id": str(thread_id),
        "channel": channel,
        "iat": now,
        "exp": now + int(ttl_seconds),
    }
    return jwt.encode(payload, _signing_secret(), algorithm="HS256")


def verify_channel_token(
    token: str,
    *,
    expected_channel: str | None = None,
) -> dict[str, Any] | None:
    if not token:
        return None
    try:
        claims = jwt.decode(
            token,
            _signing_secret(),
            algorithms=["HS256"],
            issuer=CHANNEL_TOKEN_ISSUER,
            options={
                "require": ["exp", "sub", "tenant_id", "thread_id", "channel"],
            },
        )
    except jwt.PyJWTError:
        return None
    if expected_channel is not None and claims.get("channel") != expected_channel:
        return None
    return claims


def build_realtime_subscription(
    tenant_id: UUID | str,
    user_id: str,
    thread_id: UUID | str,
) -> dict[str, Any]:
    http_domain = os.environ.get("APPSYNC_EVENTS_HTTP_DOMAIN", "").strip()
    realtime_domain = os.environ.get("APPSYNC_EVENTS_REALTIME_DOMAIN", "").strip()
    ch = channel_name(tenant_id, thread_id)
    if http_domain and realtime_domain:
        return {
            "mode": "appsync_events",
            "http_domain": http_domain,
            "realtime_domain": realtime_domain,
            "region": os.environ.get("AWS_REGION", "us-east-1"),
            "channel": ch,
            "authorization_token": mint_channel_token(tenant_id, user_id, thread_id),
        }
    return {"mode": "poll", "channel": ch}


def _truncate_event_value(value: Any, max_chars: int = 4000) -> Any:
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        return value[:max_chars] + "…"
    if isinstance(value, dict):
        return {"_truncated": True, "keys": list(value.keys())[:20]}
    if isinstance(value, list):
        return {"_truncated": True, "length": len(value)}
    return value


def _compact_thinking_steps(steps: Any, max_chars: int = 2000) -> list[Any]:
    if not isinstance(steps, list):
        return []
    out: list[Any] = []
    for step in steps[:50]:
        if isinstance(step, dict):
            compact = dict(step)
            text = compact.get("text")
            if isinstance(text, str) and len(text) > max_chars:
                compact["text"] = text[:max_chars] + "…"
            out.append(compact)
        else:
            out.append(step)
    return out


def _compact_tool_calls(tool_calls: Any, max_chars: int = 2000) -> list[Any]:
    if not isinstance(tool_calls, list):
        return []
    out: list[Any] = []
    for tc in tool_calls[:30]:
        if not isinstance(tc, dict):
            continue
        compact = dict(tc)
        for key in ("summary", "arguments"):
            val = compact.get(key)
            if isinstance(val, str) and len(val) > max_chars:
                compact[key] = val[:max_chars] + "…"
            elif isinstance(val, dict) and len(json.dumps(val, default=str)) > max_chars:
                compact[key] = _truncate_event_value(val, max_chars=max_chars)
        out.append(compact)
    return out


def _compact_done_chat_message(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if isinstance(content, str) and len(content) > 32_000:
        content = content[:32_000] + "…"
    return {
        "id": message.get("id"),
        "role": message.get("role", "assistant"),
        "content": content if content is not None else "",
        "thinking_steps": _compact_thinking_steps(message.get("thinking_steps")),
        "tool_calls": _compact_tool_calls(message.get("tool_calls")),
        "ui_cards": message.get("ui_cards") if isinstance(message.get("ui_cards"), list) else [],
        "ui_effects": message.get("ui_effects") if isinstance(message.get("ui_effects"), dict) else {},
        "truncated": True,
    }


def _prepare_event_json(event: dict[str, Any]) -> str:
    raw = json.dumps(event, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) <= APPSYNC_MAX_EVENT_BYTES:
        return raw

    shrunk = dict(event)
    for key in _TRUNCATABLE_STRING_KEYS:
        if key in shrunk:
            shrunk[key] = _truncate_event_value(shrunk[key])
    for key, value in list(shrunk.items()):
        if key in _TRUNCATABLE_STRING_KEYS:
            continue
        if isinstance(value, (dict, list)) and len(json.dumps(value, default=str)) > 8000:
            if shrunk.get("type") == "done" and key == "message":
                continue
            shrunk[key] = _truncate_event_value(value)
    shrunk["truncated"] = True
    raw = json.dumps(shrunk, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) > APPSYNC_MAX_EVENT_BYTES:
        if shrunk.get("type") == "done" and isinstance(shrunk.get("message"), dict):
            shrunk["message"] = _compact_done_chat_message(shrunk["message"])
            raw = json.dumps(shrunk, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) > APPSYNC_MAX_EVENT_BYTES:
        for key in list(shrunk.keys()):
            if key not in ("type", "seq", "turn_id", "truncated", "status", "message", "thread"):
                shrunk[key] = _truncate_event_value(shrunk[key], max_chars=500)
        raw = json.dumps(shrunk, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) > APPSYNC_MAX_EVENT_BYTES:
        if shrunk.get("type") == "done" and isinstance(shrunk.get("message"), dict):
            shrunk["message"] = _compact_done_chat_message(shrunk["message"])
            raw = json.dumps(shrunk, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) > APPSYNC_MAX_EVENT_BYTES:
        minimal = {
            "type": shrunk.get("type", "unknown"),
            "seq": shrunk.get("seq"),
            "turn_id": shrunk.get("turn_id"),
            "truncated": True,
        }
        if shrunk.get("type") == "done" and isinstance(shrunk.get("message"), dict):
            minimal["message"] = _compact_done_chat_message(shrunk["message"])
        raw = json.dumps(minimal, separators=(",", ":"), default=str)
    return raw


def prepare_event_for_storage(event: dict[str, Any]) -> dict[str, Any]:
    return json.loads(_prepare_event_json(event))


def publish_turn_events(
    tenant_id: UUID | str,
    thread_id: UUID | str,
    events: list[dict[str, Any]],
    *,
    http_client: Any = None,
    session: Any = None,
) -> int:
    http_domain = os.environ.get("APPSYNC_EVENTS_HTTP_DOMAIN", "").strip()
    if not http_domain or not events:
        return 0

    prepared = [_prepare_event_json(ev) for ev in events]
    region = os.environ.get("AWS_REGION", "us-east-1")
    ch = channel_name(tenant_id, thread_id)
    published = 0

    import botocore.session

    global _shared_boto_session, _shared_http_client

    if session is None:
        if _shared_boto_session is None:
            _shared_boto_session = botocore.session.get_session()
        boto_session = _shared_boto_session
    else:
        boto_session = session

    credentials = boto_session.get_credentials()
    if credentials is None:
        logger.warning("publish_turn_events: no AWS credentials; skipping %s events", len(events))
        return 0
    frozen = credentials.get_frozen_credentials()

    if http_client is not None:
        client = http_client
    else:
        if _shared_http_client is None:
            _shared_http_client = httpx.Client(timeout=5.0)
        client = _shared_http_client

    for batch_start in range(0, len(prepared), APPSYNC_MAX_EVENTS_PER_BATCH):
        batch = prepared[batch_start : batch_start + APPSYNC_MAX_EVENTS_PER_BATCH]
        body = json.dumps({"channel": ch, "events": batch}, separators=(",", ":"))
        body_bytes = body.encode("utf-8")
        url = f"https://{http_domain}/event"
        aws_req = AWSRequest(
            method="POST",
            url=url,
            data=body_bytes,
            headers={"Content-Type": "application/json", "Host": http_domain},
        )
        SigV4Auth(frozen, "appsync", region).add_auth(aws_req)
        try:
            response = client.post(
                url,
                content=body_bytes,
                headers=dict(aws_req.headers),
            )
            response.raise_for_status()
            published += len(batch)
        except Exception as exc:
            logger.warning(
                "publish_turn_events: non-fatal publish failure on %s: %s",
                ch,
                exc,
            )

    return published