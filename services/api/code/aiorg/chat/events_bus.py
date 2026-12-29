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

logger = logging.getLogger(__name__)

CHANNEL_TOKEN_ISSUER = "aiorg-chat-events"
DEFAULT_TOKEN_TTL_SECONDS = 3600
APPSYNC_MAX_EVENTS_PER_BATCH = 5
APPSYNC_MAX_EVENT_BYTES = 200_000
_LOCAL_DEV_FALLBACK_SECRET = "local-dev-chat-events-signing-secret"

_TRUNCATABLE_STRING_KEYS = ("summary", "content", "text", "arguments", "detail")


def channel_name(tenant_id: UUID | str, thread_id: UUID | str) -> str:
    return f"/chat/{tenant_id}/{thread_id}"


def _is_prod_env() -> bool:
    return os.environ.get("APP_ENV", "local").strip().lower() in {"prod", "production"}


def _signing_secret() -> str:
    secret = os.environ.get("CHAT_EVENTS_SIGNING_SECRET", "").strip()
    if secret:
        return secret
    if _is_prod_env():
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
    return {"mode": "sse", "channel": ch}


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
            shrunk[key] = _truncate_event_value(value)
    shrunk["truncated"] = True
    raw = json.dumps(shrunk, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) > APPSYNC_MAX_EVENT_BYTES:
        for key in list(shrunk.keys()):
            if key not in ("type", "seq", "turn_id", "truncated"):
                shrunk[key] = _truncate_event_value(shrunk[key], max_chars=500)
        raw = json.dumps(shrunk, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) > APPSYNC_MAX_EVENT_BYTES:
        raw = json.dumps(
            {
                "type": shrunk.get("type", "unknown"),
                "seq": shrunk.get("seq"),
                "turn_id": shrunk.get("turn_id"),
                "truncated": True,
            },
            separators=(",", ":"),
            default=str,
        )
    return raw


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

    boto_session = session or botocore.session.get_session()
    credentials = boto_session.get_credentials()
    if credentials is None:
        logger.warning("publish_turn_events: no AWS credentials; skipping %s events", len(events))
        return 0
    frozen = credentials.get_frozen_credentials()

    own_client = False
    client = http_client
    if client is None:
        client = httpx.Client(timeout=5.0)
        own_client = True

    try:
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
    finally:
        if own_client:
            client.close()

    return published