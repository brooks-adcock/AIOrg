"""Structured security audit logging with secret-safe redaction."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

SECURITY_AUDIT_LOGGER_NAME = "aiorg.security_audit"
LOG_GROUP = "aiorg-prod-security-audit"

_SENSITIVE_KEY_SUBSTRINGS = (
    "secret",
    "token",
    "password",
    "private_key",
    "authorization",
    "api_key",
    "credential",
    "client_secret",
)

_SAFE_METADATA_KEYS = frozenset(
    {
        "token_scope",
        "token_balance",
        "default_starter_tokens",
        "initial_tokens",
        "amount_tokens",
        "delta_tokens",
        "tokens_burned",
        "auth_channel",
    }
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _SAFE_METADATA_KEYS:
        return False
    return any(fragment in lowered for fragment in _SENSITIVE_KEY_SUBSTRINGS)


def _redact(value: Any, *, key: str | None = None) -> Any:
    if key is not None and _is_sensitive_key(key):
        return "[REDACTED]"
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, tuple):
        return [_redact(item) for item in value]
    return value


def emit_security_audit(
    event_type: str,
    *,
    tenant_id: UUID | str | None = None,
    actor_id: str | None = None,
    ip_address: str | None = None,
    outcome: str = "success",
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "log_group": LOG_GROUP,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event_type": event_type,
        "tenant_id": str(tenant_id) if tenant_id is not None else None,
        "actor_id": actor_id,
        "ip_address": ip_address,
        "outcome": outcome,
        "detail": _redact(detail or {}),
    }
    payload = json.dumps(record, default=str, sort_keys=True)
    logger = logging.getLogger(SECURITY_AUDIT_LOGGER_NAME)
    if outcome in ("denied", "failure"):
        logger.warning(payload)
    else:
        logger.info(payload)
    return record


__all__ = [
    "LOG_GROUP",
    "SECURITY_AUDIT_LOGGER_NAME",
    "emit_security_audit",
]