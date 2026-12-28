"""MCP OAuth 2.1 + PKCE, Personal API Keys, and bearer token resolution."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException

from aiorg import db
from aiorg.security_audit import emit_security_audit
from aiorg.uuid7 import uuid7

if TYPE_CHECKING:
    from aiorg.auth import AuthContext

VALID_POLICIES = ("disabled", "read_only", "read_write")
VALID_SCOPES = ("read_only", "read_write")

MCP_TOKEN_PREFIX = "aiorg_mcp_"
MCP_REFRESH_PREFIX = "aiorg_mcpr_"
API_KEY_PREFIX = "aiorg_pat_"

_REDIRECT_URI_KNOWN_PREFIXES = (
    "http://",
    "https://",
    "cursor://",
    "vscode://",
    "claude://",
)
_CUSTOM_URI_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mask_token(token: str) -> str:
    if len(token) <= 18:
        return f"{token[:4]}...{token[-4:]}"
    return f"{token[:14]}...{token[-4:]}"


def verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(computed, code_challenge)


def effective_scope(requested_scope: str, policy: str) -> str:
    if policy == "disabled":
        raise PermissionError("Access disabled by tenant policy")
    if policy == "read_only":
        return "read_only"
    if requested_scope not in VALID_SCOPES:
        raise ValueError(f"invalid scope: {requested_scope}")
    return requested_scope


def _valid_redirect_uri(uri: str) -> bool:
    uri = uri.strip()
    if not uri:
        return False
    if any(uri.startswith(prefix) for prefix in _REDIRECT_URI_KNOWN_PREFIXES):
        return True
    return _CUSTOM_URI_SCHEME.match(uri) is not None


def get_access_policies(conn: Any, *, tenant_id: UUID) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute(
            "select mcp_policy, api_policy from tenants where id = %s",
            (tenant_id,),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"tenant not found: {tenant_id}")
    return {"mcp_policy": row["mcp_policy"], "api_policy": row["api_policy"]}


def update_access_policies(
    conn: Any,
    *,
    auth: AuthContext,
    mcp_policy: str | None = None,
    api_policy: str | None = None,
) -> dict[str, str]:
    if not auth.is_admin:
        raise PermissionError("tenant admin required")
    if mcp_policy is not None and mcp_policy not in VALID_POLICIES:
        raise ValueError(f"invalid mcp_policy: {mcp_policy}")
    if api_policy is not None and api_policy not in VALID_POLICIES:
        raise ValueError(f"invalid api_policy: {api_policy}")

    with conn.cursor() as cur:
        cur.execute(
            """
            select mcp_policy, api_policy
            from update_tenant_access_policies(%s, %s, %s)
            """,
            (auth.tenant_id, mcp_policy, api_policy),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError("tenant not found")
    return {"mcp_policy": row["mcp_policy"], "api_policy": row["api_policy"]}


def register_oauth_client(
    conn: Any,
    *,
    client_name: str,
    redirect_uris: list[str],
) -> dict[str, Any]:
    name = client_name.strip()
    if not name:
        raise ValueError("client_name is required")
    if not redirect_uris:
        raise ValueError("redirect_uris must not be empty")
    normalized_uris: list[str] = []
    for uri in redirect_uris:
        u = uri.strip()
        if not _valid_redirect_uri(u):
            raise ValueError(f"invalid redirect_uri: {uri}")
        normalized_uris.append(u)

    client_id = f"mcp_client_{secrets.token_urlsafe(16)}"
    client_pk = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into mcp_oauth_clients (id, client_id, client_name, redirect_uris)
            values (%s, %s, %s, %s)
            returning created_at
            """,
            (client_pk, client_id, name, normalized_uris),
        )
        created = cur.fetchone()["created_at"]

    return {
        "client_id": client_id,
        "client_name": name,
        "redirect_uris": normalized_uris,
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "created_at": created,
    }


def get_oauth_client(conn: Any, *, client_id: str) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select client_id, client_name, redirect_uris, created_at
            from mcp_oauth_clients
            where client_id = %s
            """,
            (client_id,),
        )
        row = cur.fetchone()
    if not row:
        return None
    return {
        "client_id": row["client_id"],
        "client_name": row["client_name"],
        "redirect_uris": list(row["redirect_uris"] or []),
        "created_at": row["created_at"],
    }


def issue_authorization_code(
    conn: Any,
    *,
    auth: AuthContext,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str,
    scope: str,
) -> dict[str, Any]:
    if code_challenge_method != "S256":
        raise ValueError("code_challenge_method must be S256")
    if not code_challenge.strip():
        raise ValueError("code_challenge is required")
    if scope not in VALID_SCOPES:
        raise ValueError(f"invalid scope: {scope}")

    client = get_oauth_client(conn, client_id=client_id)
    if not client:
        raise ValueError(f"unknown client_id: {client_id}")
    if redirect_uri not in client["redirect_uris"]:
        raise ValueError("redirect_uri does not match client registration")

    policies = get_access_policies(conn, tenant_id=auth.tenant_id)
    mcp_policy = policies["mcp_policy"]
    if mcp_policy == "disabled":
        raise PermissionError("MCP access is disabled by tenant policy")
    granted_scope = effective_scope(scope, mcp_policy)

    raw_code = secrets.token_urlsafe(32)
    code_hash = hash_token(raw_code)
    expires_at = _utcnow() + timedelta(minutes=5)

    with conn.cursor() as cur:
        cur.execute(
            """
            insert into mcp_oauth_codes (
              code_hash, tenant_id, client_id, user_id, group_slugs,
              scope, code_challenge, code_challenge_method, redirect_uri, expires_at
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                code_hash,
                auth.tenant_id,
                client_id,
                auth.actor_id,
                list(auth.group_slugs),
                granted_scope,
                code_challenge,
                code_challenge_method,
                redirect_uri,
                expires_at,
            ),
        )

    return {
        "code": raw_code,
        "scope": granted_scope,
        "redirect_uri": redirect_uri,
        "expires_in": 300,
    }


def exchange_authorization_code(
    *,
    code: str,
    client_id: str,
    redirect_uri: str,
    code_verifier: str,
) -> dict[str, Any]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select * from resolve_mcp_oauth_code_by_hash(%s)",
                (hash_token(code),),
            )
            row = cur.fetchone()

    if not row:
        raise ValueError("invalid authorization code")
    if row["used_at"] is not None:
        raise ValueError("authorization code already used")
    if _ensure_aware(row["expires_at"]) <= _utcnow():
        raise ValueError("authorization code has expired")
    if row["client_id"] != client_id:
        raise ValueError("client_id does not match authorization code")
    if row["redirect_uri"] != redirect_uri:
        raise ValueError("redirect_uri does not match authorization code")
    if not verify_pkce_s256(code_verifier, row["code_challenge"]):
        raise ValueError("PKCE verification failed")
    if row["mcp_policy"] == "disabled":
        raise PermissionError("MCP access is disabled by tenant policy")

    granted_scope = effective_scope(row["scope"], row["mcp_policy"])
    tenant_id = row["tenant_id"]
    code_hash = row["code_hash"]

    access_token = f"{MCP_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    refresh_token = f"{MCP_REFRESH_PREFIX}{secrets.token_urlsafe(32)}"
    grant_id = uuid7()
    expires_at = _utcnow() + timedelta(hours=1)

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update mcp_oauth_codes
                set used_at = now()
                where code_hash = %s and used_at is null
                returning code_hash
                """,
                (code_hash,),
            )
            if not cur.fetchone():
                raise ValueError("authorization code already used")

            cur.execute(
                """
                insert into mcp_oauth_grants (
                  id, tenant_id, client_id, client_name, user_id, group_slugs, scope,
                  access_token_hash, refresh_token_hash, masked_hint, expires_at
                )
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    grant_id,
                    tenant_id,
                    row["client_id"],
                    row["client_name"],
                    row["user_id"],
                    list(row["group_slugs"] or []),
                    granted_scope,
                    hash_token(access_token),
                    hash_token(refresh_token),
                    mask_token(access_token),
                    expires_at,
                ),
            )

    emit_security_audit(
        "access_token.oauth.authorized",
        tenant_id=tenant_id,
        actor_id=row["user_id"],
        outcome="success",
        detail={
            "grant_id": str(grant_id),
            "client_id": client_id,
            "token_scope": granted_scope,
        },
    )

    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": 3600,
        "refresh_token": refresh_token,
        "scope": granted_scope,
        "grant_id": str(grant_id),
    }


def refresh_oauth_grant(
    *,
    refresh_token: str,
    client_id: str | None = None,
) -> dict[str, Any]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select * from resolve_mcp_oauth_grant_by_refresh_hash(%s)",
                (hash_token(refresh_token),),
            )
            row = cur.fetchone()

    if not row:
        raise ValueError("invalid refresh token")
    if row["revoked_at"] is not None:
        raise ValueError("refresh token has been revoked")
    if client_id is not None and row["client_id"] != client_id:
        raise ValueError("client_id does not match grant")
    if row["mcp_policy"] == "disabled":
        raise PermissionError("MCP access is disabled by tenant policy")

    granted_scope = effective_scope(row["scope"], row["mcp_policy"])
    tenant_id = row["tenant_id"]
    grant_id = row["id"]

    new_access = f"{MCP_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    new_refresh = f"{MCP_REFRESH_PREFIX}{secrets.token_urlsafe(32)}"
    expires_at = _utcnow() + timedelta(hours=1)

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                update mcp_oauth_grants
                set
                  access_token_hash = %s,
                  refresh_token_hash = %s,
                  masked_hint = %s,
                  expires_at = %s,
                  last_used_at = now()
                where id = %s and revoked_at is null
                returning id
                """,
                (
                    hash_token(new_access),
                    hash_token(new_refresh),
                    mask_token(new_access),
                    expires_at,
                    grant_id,
                ),
            )
            if not cur.fetchone():
                raise ValueError("grant has been revoked")

    return {
        "access_token": new_access,
        "token_type": "Bearer",
        "expires_in": 3600,
        "refresh_token": new_refresh,
        "scope": granted_scope,
        "grant_id": str(grant_id),
    }


def _token_row_is_active(row: dict[str, Any]) -> bool:
    if row.get("revoked_at") is not None:
        return False
    expires = row.get("expires_at")
    if expires is not None and _ensure_aware(expires) <= _utcnow():
        return False
    return True


def _serialize_oauth_grant(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "client_id": row["client_id"],
        "client_name": row["client_name"],
        "user_id": row["user_id"],
        "group_slugs": list(row["group_slugs"] or []),
        "scope": row["scope"],
        "masked_hint": row["masked_hint"],
        "last_used_at": row.get("last_used_at"),
        "expires_at": row["expires_at"],
        "revoked_at": row.get("revoked_at"),
        "created_at": row["created_at"],
        "is_active": _token_row_is_active(row),
    }


def list_oauth_grants(
    conn: Any,
    *,
    auth: AuthContext,
    include_all: bool = False,
) -> list[dict[str, Any]]:
    if include_all and auth.is_admin:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id, client_id, client_name, user_id, group_slugs, scope,
                  masked_hint, last_used_at, expires_at, revoked_at, created_at
                from mcp_oauth_grants
                where tenant_id = %s
                order by created_at desc
                """,
                (auth.tenant_id,),
            )
            rows = cur.fetchall()
    else:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id, client_id, client_name, user_id, group_slugs, scope,
                  masked_hint, last_used_at, expires_at, revoked_at, created_at
                from mcp_oauth_grants
                where tenant_id = %s and user_id = %s
                order by created_at desc
                """,
                (auth.tenant_id, auth.actor_id),
            )
            rows = cur.fetchall()
    return [_serialize_oauth_grant(r) for r in rows]


def revoke_oauth_grant(
    conn: Any,
    *,
    auth: AuthContext,
    grant_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              id, client_id, client_name, user_id, group_slugs, scope,
              masked_hint, last_used_at, expires_at, revoked_at, created_at
            from mcp_oauth_grants
            where id = %s and tenant_id = %s
            """,
            (grant_id, auth.tenant_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError("oauth grant not found")
    if not auth.is_admin and row["user_id"] != auth.actor_id:
        raise PermissionError("cannot revoke another user's grant")

    with conn.cursor() as cur:
        cur.execute(
            """
            update mcp_oauth_grants
            set revoked_at = coalesce(revoked_at, now())
            where id = %s and tenant_id = %s
            returning
              id, client_id, client_name, user_id, group_slugs, scope,
              masked_hint, last_used_at, expires_at, revoked_at, created_at
            """,
            (grant_id, auth.tenant_id),
        )
        updated = cur.fetchone()
    emit_security_audit(
        "access_token.oauth.revoked",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        outcome="success",
        detail={"grant_id": str(grant_id)},
    )
    return _serialize_oauth_grant(updated)


def _serialize_api_key(row: dict[str, Any], *, include_token: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(row["id"]),
        "user_id": row["user_id"],
        "group_slugs": list(row["group_slugs"] or []),
        "name": row["name"],
        "scope": row["scope"],
        "masked_hint": row["masked_hint"],
        "last_used_at": row.get("last_used_at"),
        "expires_at": row.get("expires_at"),
        "revoked_at": row.get("revoked_at"),
        "created_at": row["created_at"],
        "is_active": _token_row_is_active(row),
    }
    if include_token is not None:
        out["token"] = include_token
    return out


def create_api_key(
    conn: Any,
    *,
    auth: AuthContext,
    name: str,
    scope: str = "read_only",
    expires_in_days: int | None = None,
) -> dict[str, Any]:
    key_name = name.strip()
    if not key_name:
        raise ValueError("name is required")
    if scope not in VALID_SCOPES:
        raise ValueError(f"invalid scope: {scope}")

    policies = get_access_policies(conn, tenant_id=auth.tenant_id)
    if policies["api_policy"] == "disabled":
        raise PermissionError("API access is disabled by tenant policy")

    expires_at: datetime | None = None
    if expires_in_days is not None:
        if expires_in_days <= 0:
            raise ValueError("expires_in_days must be positive")
        expires_at = _utcnow() + timedelta(days=expires_in_days)

    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    key_id = uuid7()

    with conn.cursor() as cur:
        cur.execute(
            """
            insert into api_keys (
              id, tenant_id, user_id, group_slugs, name, scope,
              token_hash, masked_hint, expires_at
            )
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            returning
              id, user_id, group_slugs, name, scope, masked_hint,
              last_used_at, expires_at, revoked_at, created_at
            """,
            (
                key_id,
                auth.tenant_id,
                auth.actor_id,
                list(auth.group_slugs),
                key_name,
                scope,
                hash_token(raw_key),
                mask_token(raw_key),
                expires_at,
            ),
        )
        row = cur.fetchone()

    emit_security_audit(
        "access_token.pat.created",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        outcome="success",
        detail={
            "key_id": str(key_id),
            "name": key_name,
            "token_scope": scope,
        },
    )

    return _serialize_api_key(row, include_token=raw_key)


def list_api_keys(
    conn: Any,
    *,
    auth: AuthContext,
    include_all: bool = False,
) -> list[dict[str, Any]]:
    if include_all and auth.is_admin:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id, user_id, group_slugs, name, scope, masked_hint,
                  last_used_at, expires_at, revoked_at, created_at
                from api_keys
                where tenant_id = %s
                order by created_at desc
                """,
                (auth.tenant_id,),
            )
            rows = cur.fetchall()
    else:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id, user_id, group_slugs, name, scope, masked_hint,
                  last_used_at, expires_at, revoked_at, created_at
                from api_keys
                where tenant_id = %s and user_id = %s
                order by created_at desc
                """,
                (auth.tenant_id, auth.actor_id),
            )
            rows = cur.fetchall()
    return [_serialize_api_key(r) for r in rows]


def revoke_api_key(
    conn: Any,
    *,
    auth: AuthContext,
    key_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select
              id, user_id, group_slugs, name, scope, masked_hint,
              last_used_at, expires_at, revoked_at, created_at
            from api_keys
            where id = %s and tenant_id = %s
            """,
            (key_id, auth.tenant_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError("api key not found")
    if not auth.is_admin and row["user_id"] != auth.actor_id:
        raise PermissionError("cannot revoke another user's api key")

    with conn.cursor() as cur:
        cur.execute(
            """
            update api_keys
            set revoked_at = coalesce(revoked_at, now())
            where id = %s and tenant_id = %s
            returning
              id, user_id, group_slugs, name, scope, masked_hint,
              last_used_at, expires_at, revoked_at, created_at
            """,
            (key_id, auth.tenant_id),
        )
        updated = cur.fetchone()
    emit_security_audit(
        "access_token.pat.revoked",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        outcome="success",
        detail={"key_id": str(key_id)},
    )
    return _serialize_api_key(updated)


def resolve_bearer_token(token: str) -> dict[str, Any] | None:
    if token.startswith(MCP_TOKEN_PREFIX):
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select * from resolve_mcp_oauth_grant_by_access_hash(%s)",
                    (hash_token(token),),
                )
                row = cur.fetchone()

        if not row:
            emit_security_audit(
                "access_token.verify.denied",
                outcome="denied",
                detail={"reason": "invalid_mcp_access_token"},
            )
            raise HTTPException(status_code=401, detail="Invalid MCP access token")
        if row["revoked_at"] is not None:
            emit_security_audit(
                "access_token.verify.denied",
                tenant_id=row.get("tenant_id"),
                actor_id=row.get("user_id"),
                outcome="denied",
                detail={"reason": "mcp_access_token_revoked"},
            )
            raise HTTPException(status_code=401, detail="MCP access token has been revoked")
        if _ensure_aware(row["expires_at"]) <= _utcnow():
            emit_security_audit(
                "access_token.verify.denied",
                tenant_id=row.get("tenant_id"),
                actor_id=row.get("user_id"),
                outcome="denied",
                detail={"reason": "mcp_access_token_expired"},
            )
            raise HTTPException(status_code=401, detail="MCP access token has expired")
        if row["mcp_policy"] == "disabled":
            emit_security_audit(
                "access_token.verify.denied",
                tenant_id=row.get("tenant_id"),
                actor_id=row.get("user_id"),
                outcome="denied",
                detail={"reason": "mcp_access_disabled"},
            )
            raise HTTPException(
                status_code=403,
                detail="MCP access is disabled by tenant policy",
            )

        eff_scope = effective_scope(row["scope"], row["mcp_policy"])

        with db.connect(tenant_id=row["tenant_id"]) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update mcp_oauth_grants set last_used_at = now() where id = %s",
                    (row["id"],),
                )

        return {
            "channel": "mcp_oauth",
            "tenant_id": row["tenant_id"],
            "tenant_slug": row["tenant_slug"],
            "user_id": row["user_id"],
            "group_slugs": tuple(row["group_slugs"] or ()),
            "token_scope": eff_scope,
            "grant_id": row["id"],
        }

    if token.startswith(API_KEY_PREFIX):
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select * from resolve_api_key_by_hash(%s)",
                    (hash_token(token),),
                )
                row = cur.fetchone()

        if not row:
            emit_security_audit(
                "access_token.verify.denied",
                outcome="denied",
                detail={"reason": "invalid_api_key"},
            )
            raise HTTPException(status_code=401, detail="Invalid API key")
        if row["revoked_at"] is not None:
            emit_security_audit(
                "access_token.verify.denied",
                tenant_id=row.get("tenant_id"),
                actor_id=row.get("user_id"),
                outcome="denied",
                detail={"reason": "api_key_revoked"},
            )
            raise HTTPException(status_code=401, detail="API key has been revoked")
        if row["expires_at"] is not None and _ensure_aware(row["expires_at"]) <= _utcnow():
            emit_security_audit(
                "access_token.verify.denied",
                tenant_id=row.get("tenant_id"),
                actor_id=row.get("user_id"),
                outcome="denied",
                detail={"reason": "api_key_expired"},
            )
            raise HTTPException(status_code=401, detail="API key has expired")
        if row["api_policy"] == "disabled":
            emit_security_audit(
                "access_token.verify.denied",
                tenant_id=row.get("tenant_id"),
                actor_id=row.get("user_id"),
                outcome="denied",
                detail={"reason": "api_access_disabled"},
            )
            raise HTTPException(
                status_code=403,
                detail="API access is disabled by tenant policy",
            )

        eff_scope = effective_scope(row["scope"], row["api_policy"])

        with db.connect(tenant_id=row["tenant_id"]) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update api_keys set last_used_at = now() where id = %s",
                    (row["id"],),
                )

        return {
            "channel": "api_key",
            "tenant_id": row["tenant_id"],
            "tenant_slug": row["tenant_slug"],
            "user_id": row["user_id"],
            "group_slugs": tuple(row["group_slugs"] or ()),
            "token_scope": eff_scope,
            "key_id": row["id"],
        }

    return None