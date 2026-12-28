"""Isolated Ception Labs backoffice staff authentication for /v1/backoffice/*."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import jwt
from fastapi import Header, HTTPException, Request

from aiorg import db, jwt_verify
from aiorg.auth import app_env, auth_mode
from aiorg.security_audit import emit_security_audit

_DEFAULT_BACKOFFICE_ORIGINS = frozenset(
    {
        "http://localhost:3002",
        "http://127.0.0.1:3002",
        "https://backoffice.aiorg.ceptionlabs.ai",
    }
)
_DEFAULT_STAFF_ALLOWLIST = "brooks@ceptionlabs.ai,dev-staff"
_DEV_STAFF_BEARER_PREFIX = "bo_dev_"


@dataclass(frozen=True)
class BackofficeStaffContext:
    email: str
    display_name: str
    role: str
    ip_address: str | None = None
    request_id: str | None = None


def allowed_staff_emails() -> set[str]:
    raw = os.environ.get("BACKOFFICE_STAFF_ALLOWLIST", _DEFAULT_STAFF_ALLOWLIST)
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def allowed_backoffice_origins() -> set[str]:
    override = os.environ.get("BACKOFFICE_ALLOWED_ORIGINS", "").strip()
    if override:
        return {origin.strip().rstrip("/") for origin in override.split(",") if origin.strip()}
    return set(_DEFAULT_BACKOFFICE_ORIGINS)


def backoffice_auth0_audience() -> str:
    return os.environ.get("BACKOFFICE_AUTH0_AUDIENCE", "aiorg-backoffice").strip()


def _use_auth0_staff_auth() -> bool:
    return (
        app_env() in {"prod", "production"}
        or auth_mode() == "auth0"
        or os.environ.get("BACKOFFICE_AUTH_MODE", "").strip().lower() == "auth0"
    )


def clear_jwks_cache() -> None:
    cache_clear = getattr(_auth0_jwks_client, "cache_clear", None)
    if callable(cache_clear):
        cache_clear()
    jwt_verify.clear_jwks_cache()


@lru_cache(maxsize=1)
def _auth0_jwks_client():
    return jwt_verify.get_jwks_client(_auth0_issuer())


def _auth0_issuer() -> str:
    domain = (
        os.environ.get("BACKOFFICE_AUTH0_DOMAIN", "").strip()
        or os.environ.get("AUTH0_DOMAIN", "").strip()
    )
    issuer = jwt_verify.normalize_issuer(
        explicit_issuer=os.environ.get("AUTH0_ISSUER", ""),
        domain=domain,
    )
    if not issuer:
        raise RuntimeError(
            "AUTH0_DOMAIN or AUTH0_ISSUER is required for backoffice Auth0 JWT verification"
        )
    return issuer


def _deny(
    status_code: int,
    detail: str,
    *,
    reason: str,
    ip_address: str | None = None,
    actor_id: str | None = None,
    cause: Exception | None = None,
) -> HTTPException:
    emit_security_audit(
        "backoffice.auth.denied",
        actor_id=actor_id,
        ip_address=ip_address,
        outcome="denied",
        detail={"reason": reason},
    )
    exc = HTTPException(status_code=status_code, detail=detail)
    if cause is not None:
        exc.__cause__ = cause
    return exc


def _reject_customer_bearer(
    token: str,
    *,
    ip_address: str | None = None,
    actor_id: str | None = None,
) -> None:
    if token.startswith("aiorg_pat_") or token.startswith("aiorg_mcp_"):
        raise _deny(
            403,
            "Customer tokens are forbidden on /v1/backoffice/*",
            reason="customer_token_forbidden",
            ip_address=ip_address,
            actor_id=actor_id,
        )


def _email_from_jwt_claims(claims: dict[str, Any]) -> str | None:
    for key in ("email", "https://aiorg.ceptionlabs.ai/email"):
        value = claims.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _verify_backoffice_jwt(token: str, *, ip_address: str | None = None) -> str:
    _reject_customer_bearer(token, ip_address=ip_address)
    if token.startswith(_DEV_STAFF_BEARER_PREFIX):
        raise _deny(
            403,
            "Customer tokens are forbidden on /v1/backoffice/*",
            reason="customer_token_forbidden",
            ip_address=ip_address,
        )
    try:
        claims = jwt_verify.decode_rs256_jwt(
            token,
            issuer=_auth0_issuer(),
            audience=backoffice_auth0_audience(),
            jwks_client=_auth0_jwks_client,
        )
    except jwt.InvalidAudienceError as exc:
        raise _deny(
            403,
            "Customer tokens are forbidden on /v1/backoffice/*",
            reason="invalid_audience",
            ip_address=ip_address,
            cause=exc,
        ) from exc
    except jwt.PyJWTError as exc:
        raise _deny(
            401,
            "Missing or invalid Bearer token",
            reason="invalid_bearer_token",
            ip_address=ip_address,
            cause=exc,
        ) from exc

    email = _email_from_jwt_claims(claims)
    if not email:
        raise _deny(
            403,
            "Backoffice staff account is not active",
            reason="staff_account_not_active",
            ip_address=ip_address,
        )
    return email


def _extract_staff_email_dev(
    *,
    authorization: str | None,
    x_backoffice_staff: str | None,
    ip_address: str | None = None,
) -> str:
    header_email = (x_backoffice_staff or "").strip()
    token = jwt_verify.extract_bearer(authorization)
    if token is not None:
        _reject_customer_bearer(token, ip_address=ip_address)
        if token.startswith(_DEV_STAFF_BEARER_PREFIX):
            email = token[len(_DEV_STAFF_BEARER_PREFIX) :].strip()
            if email:
                return email
        raise _deny(
            403,
            "Customer tokens are forbidden on /v1/backoffice/*",
            reason="customer_token_forbidden",
            ip_address=ip_address,
        )
    if header_email:
        return header_email
    raise _deny(
        401,
        "Backoffice staff authentication required",
        reason="staff_authentication_required",
        ip_address=ip_address,
    )


def _verify_staff_row(
    candidate_email: str,
    *,
    ip_address: str | None = None,
) -> dict[str, Any]:
    normalized = candidate_email.strip().lower()
    if normalized not in allowed_staff_emails():
        raise _deny(
            403,
            "Principal is not in BACKOFFICE_STAFF_ALLOWLIST",
            reason="not_in_staff_allowlist",
            ip_address=ip_address,
            actor_id=candidate_email,
        )

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select email, display_name, role, is_active
                from backoffice_verify_staff(%s)
                """,
                (normalized,),
            )
            row = cur.fetchone()

    if not row or not row.get("is_active"):
        raise _deny(
            403,
            "Backoffice staff account is not active",
            reason="staff_account_not_active",
            ip_address=ip_address,
            actor_id=candidate_email,
        )
    return row


def require_backoffice_staff(
    request: Request,
    authorization: str | None = Header(default=None),
    x_backoffice_staff: str | None = Header(default=None, alias="X-Backoffice-Staff"),
    x_dev_user_id: str | None = Header(default=None, alias="X-Dev-User-Id"),
    x_dev_group_slug: str | None = Header(default=None, alias="X-Dev-Group-Slug"),
    origin: str | None = Header(default=None, alias="Origin"),
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
) -> BackofficeStaffContext:
    ip = jwt_verify.client_ip(request)
    if origin is not None:
        normalized_origin = origin.strip().rstrip("/")
        if normalized_origin and normalized_origin not in allowed_backoffice_origins():
            raise _deny(
                403,
                "Origin not allowed on /v1/backoffice/*",
                reason="origin_not_allowed",
                ip_address=ip,
            )

    token = jwt_verify.extract_bearer(authorization)
    if token is not None:
        _reject_customer_bearer(token, ip_address=ip)

    if x_dev_user_id is not None or x_dev_group_slug is not None:
        raise _deny(
            403,
            "Customer auth headers are forbidden on /v1/backoffice/*",
            reason="customer_auth_headers_forbidden",
            ip_address=ip,
        )

    if _use_auth0_staff_auth():
        if token is None:
            raise _deny(
                401,
                "Missing or invalid Bearer token",
                reason="missing_bearer_token",
                ip_address=ip,
            )
        candidate_email = _verify_backoffice_jwt(token, ip_address=ip)
    else:
        candidate_email = _extract_staff_email_dev(
            authorization=authorization,
            x_backoffice_staff=x_backoffice_staff,
            ip_address=ip,
        )

    row = _verify_staff_row(candidate_email, ip_address=ip)
    emit_security_audit(
        "backoffice.auth.success",
        actor_id=row["email"],
        ip_address=ip,
        outcome="success",
        detail={"role": row["role"]},
    )
    return BackofficeStaffContext(
        email=row["email"],
        display_name=row["display_name"],
        role=row["role"],
        ip_address=ip,
        request_id=(x_request_id or str(uuid.uuid4())),
    )
