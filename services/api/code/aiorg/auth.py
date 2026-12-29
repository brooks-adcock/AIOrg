"""Auth seam: local dev_bypass and Auth0 RS256 verification with one dependency shape."""

from __future__ import annotations

import functools
import os
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

import jwt
from fastapi import Header, HTTPException, Request
from jwt import PyJWKClient

from aiorg import db, jwt_verify
from aiorg.security_audit import emit_security_audit

_CLAIMS_NS = "https://aiorg.ceptionlabs.ai"


@dataclass(frozen=True)
class AuthContext:
    tenant_id: UUID
    actor_id: str
    tenant_slug: str
    mode: str
    group_ids: tuple[UUID, ...] = ()
    group_slugs: tuple[str, ...] = ()
    is_admin: bool = True
    can_manage_secrets: bool = True
    token_scope: str = "read_write"
    auth_channel: str = "session"
    email: str | None = None
    display_name: str | None = None

    @property
    def is_tenant_admin(self) -> bool:
        return self.is_admin

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "tenant_id": str(self.tenant_id),
            "actor_id": self.actor_id,
            "tenant_slug": self.tenant_slug,
            "mode": self.mode,
            "group_ids": [str(g) for g in self.group_ids],
            "group_slugs": list(self.group_slugs),
            "is_admin": self.is_admin,
            "can_manage_secrets": self.can_manage_secrets,
            "token_scope": self.token_scope,
            "auth_channel": self.auth_channel,
            "email": self.email,
            "display_name": self.display_name,
        }

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> AuthContext:
        tenant_raw = data.get("tenant_id")
        actor_id = data.get("actor_id")
        if not tenant_raw or not actor_id:
            raise ValueError("auth snapshot requires tenant_id and actor_id")
        group_ids_raw = data.get("group_ids") or []
        group_slugs_raw = data.get("group_slugs") or []
        return cls(
            tenant_id=UUID(str(tenant_raw)),
            actor_id=str(actor_id),
            tenant_slug=str(data.get("tenant_slug") or ""),
            mode=str(data.get("mode") or "snapshot"),
            group_ids=tuple(UUID(str(g)) for g in group_ids_raw),
            group_slugs=tuple(str(s) for s in group_slugs_raw),
            is_admin=bool(data.get("is_admin", False)),
            can_manage_secrets=bool(data.get("can_manage_secrets", False)),
            token_scope=str(data.get("token_scope") or "read_only"),
            auth_channel=str(data.get("auth_channel") or "session"),
            email=data.get("email"),
            display_name=data.get("display_name"),
        )


@dataclass(frozen=True)
class OnboardingPrincipal:
    actor_id: str
    email: str | None
    display_name: str | None
    mode: str
    tenant_id: UUID | None = None
    tenant_slug: str | None = None
    ip_address: str | None = None


@dataclass(frozen=True)
class _VerifiedJwt:
    actor_id: str
    email: str | None
    display_name: str | None
    org_id: str | None
    idp_groups: list[str] | None


class IdentityProvider(Protocol):
    def resolve(
        self,
        *,
        tenant_slug: str | None = None,
        authorization: str | None = None,
        dev_user_id: str | None = None,
        dev_group_slug: str | None = None,
        dev_email: str | None = None,
        dev_name: str | None = None,
        ip_address: str | None = None,
    ) -> AuthContext: ...


def auth_mode() -> str:
    return os.environ.get("AUTH_MODE", "dev_bypass").strip().lower()


def app_env() -> str:
    return os.environ.get("APP_ENV", "local").strip().lower()


def assert_auth_config() -> None:
    if app_env() in {"prod", "production"} and auth_mode() == "dev_bypass":
        raise RuntimeError("AUTH_MODE=dev_bypass is forbidden when APP_ENV=prod")


def get_identity_provider() -> IdentityProvider:
    assert_auth_config()
    mode = auth_mode()
    if mode == "dev_bypass":
        return DevBypassIdentityProvider()
    if mode == "auth0":
        return Auth0IdentityProvider()
    raise RuntimeError(f"unknown AUTH_MODE: {mode}")


def _auth0_domain() -> str:
    return jwt_verify.normalize_domain(os.environ.get("AUTH0_DOMAIN", ""))


def _auth0_issuer() -> str:
    return jwt_verify.normalize_issuer(
        explicit_issuer=os.environ.get("AUTH0_ISSUER", ""),
        domain=os.environ.get("AUTH0_DOMAIN", ""),
    )


def _auth0_audience() -> str:
    return os.environ.get(
        "AUTH0_AUDIENCE",
        "https://api.aiorg.ceptionlabs.ai",
    ).strip()


@functools.lru_cache(maxsize=4)
def _get_jwks_client(issuer: str) -> PyJWKClient:
    return jwt_verify.get_jwks_client(issuer)


def clear_jwks_cache() -> None:
    cache_clear = getattr(_get_jwks_client, "cache_clear", None)
    if callable(cache_clear):
        cache_clear()
    jwt_verify.clear_jwks_cache()


def _decode_auth0_jwt(token: str, *, ip_address: str | None = None) -> dict[str, Any]:
    if not _auth0_domain():
        emit_security_audit(
            "auth.jwt_invalid",
            ip_address=ip_address,
            outcome="denied",
            detail={"error": "MissingAuth0Domain"},
        )
        raise HTTPException(status_code=401, detail="Invalid or expired Bearer token")
    issuer = _auth0_issuer()
    try:
        return jwt_verify.decode_rs256_jwt(
            token,
            issuer=issuer,
            audience=_auth0_audience(),
            jwks_client=_get_jwks_client(issuer),
            required_claims=["exp", "sub"],
        )
    except jwt.PyJWTError as exc:
        emit_security_audit(
            "auth.jwt_invalid",
            ip_address=ip_address,
            outcome="denied",
            detail={"error": type(exc).__name__},
        )
        raise HTTPException(status_code=401, detail="Invalid or expired Bearer token") from exc


def _extract_jwt_identity(claims: dict[str, Any]) -> _VerifiedJwt:
    sub = str(claims["sub"]).strip()
    raw_email = claims.get("email") or claims.get(f"{_CLAIMS_NS}/email")
    email = str(raw_email).strip() if raw_email else None
    raw_name = claims.get("name") or claims.get(f"{_CLAIMS_NS}/name")
    display_name = str(raw_name).strip() if raw_name else None
    raw_org = claims.get("org_id") or claims.get(f"{_CLAIMS_NS}/org_id")
    org_id = str(raw_org).strip() if raw_org else None

    raw_groups = claims.get(f"{_CLAIMS_NS}/groups")
    if raw_groups is None:
        raw_groups = claims.get("groups")
    idp_groups: list[str] | None = (
        [str(g).strip() for g in raw_groups if str(g).strip()]
        if isinstance(raw_groups, list)
        else None
    )
    return _VerifiedJwt(
        actor_id=sub,
        email=email,
        display_name=display_name,
        org_id=org_id,
        idp_groups=idp_groups,
    )


def _verify_auth0_bearer(
    authorization: str | None,
    *,
    ip_address: str | None = None,
    forbid_aiorg_tokens: bool = False,
) -> _VerifiedJwt:
    token = jwt_verify.extract_bearer(authorization)
    if not token:
        emit_security_audit("auth.jwt_missing", ip_address=ip_address, outcome="denied")
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
    if forbid_aiorg_tokens and (
        token.startswith("aiorg_pat_") or token.startswith("aiorg_mcp_")
    ):
        raise HTTPException(status_code=403, detail="Invalid token for onboarding")
    claims = _decode_auth0_jwt(token, ip_address=ip_address)
    return _extract_jwt_identity(claims)


def _lookup_tenant_by_org_id(org_id: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, slug, name, status
                from resolve_tenant_by_auth0_org_id(%s)
                """,
                (org_id,),
            )
            return cur.fetchone()


def _upsert_tenant_user_and_claim_invitations(
    conn: Any,
    *,
    tenant_id: UUID,
    user_id: str,
    email: str | None,
    display_name: str | None,
    ip_address: str | None = None,
) -> tuple[str, str | None]:
    eff_email = (email or "").strip() or f"{user_id}@unknown.local"

    with conn.cursor() as cur:
        cur.execute(
            """
            select email, display_name, status,
                   (last_seen_at < now() - interval '5 minutes') as needs_touch
            from tenant_users
            where tenant_id = %s and user_id = %s
            """,
            (tenant_id, user_id),
        )
        existing = cur.fetchone()
        if existing and existing["status"] == "suspended":
            emit_security_audit(
                "auth.user_suspended",
                tenant_id=tenant_id,
                actor_id=user_id,
                ip_address=ip_address,
                outcome="denied",
            )
            raise HTTPException(status_code=403, detail="User is suspended")

        metadata_changed = (
            existing is None
            or (eff_email != "" and existing["email"] != eff_email)
            or (display_name is not None and existing["display_name"] != display_name)
        )
        if existing is None or metadata_changed or existing["needs_touch"]:
            cur.execute(
                """
                insert into tenant_users (
                  tenant_id, user_id, email, display_name, status,
                  first_seen_at, last_seen_at, created_at, updated_at
                )
                values (%s, %s, %s, %s, 'active', now(), now(), now(), now())
                on conflict (tenant_id, user_id) do update set
                  email = case
                    when excluded.email <> '' then excluded.email
                    else tenant_users.email
                  end,
                  display_name = coalesce(excluded.display_name, tenant_users.display_name),
                  last_seen_at = now(),
                  updated_at = now()
                """,
                (tenant_id, user_id, eff_email, display_name),
            )

        clean_email = (email or "").strip()
        if clean_email:
            cur.execute(
                """
                select id, group_ids
                from tenant_invitations
                where tenant_id = %s
                  and lower(email) = lower(%s)
                  and status = 'pending'
                  and expires_at > now()
                """,
                (tenant_id, clean_email),
            )
            invitations = cur.fetchall()
            if invitations:
                all_group_ids: list[UUID] = []
                for inv in invitations:
                    all_group_ids.extend(inv["group_ids"] or [])
                if all_group_ids:
                    cur.execute(
                        """
                        insert into rbac_group_members (tenant_id, group_id, user_id)
                        select g.tenant_id, g.id, %s
                        from rbac_groups g
                        where g.tenant_id = %s and g.id = any(%s)
                        on conflict do nothing
                        """,
                        (user_id, tenant_id, list(set(all_group_ids))),
                    )
                cur.execute(
                    """
                    update tenant_invitations
                    set status = 'accepted',
                        accepted_by_user_id = %s,
                        accepted_at = now(),
                        updated_at = now()
                    where tenant_id = %s and id = any(%s)
                    """,
                    (user_id, tenant_id, [inv["id"] for inv in invitations]),
                )
                for inv in invitations:
                    emit_security_audit(
                        "rbac.invitation.accepted",
                        tenant_id=tenant_id,
                        actor_id=user_id,
                        ip_address=ip_address,
                        detail={
                            "invitation_id": str(inv["id"]),
                            "email": eff_email,
                            "group_count": len(inv["group_ids"] or []),
                        },
                    )

    return eff_email, display_name


def _reconcile_idp_groups(
    conn: Any,
    *,
    tenant_id: UUID,
    user_id: str,
    idp_groups: list[str],
) -> None:
    claim_list = list(set(idp_groups))
    with conn.cursor() as cur:
        if claim_list:
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                select g.tenant_id, g.id, %s
                from rbac_groups g
                where g.tenant_id = %s
                  and nullif(trim(g.idp_group_name), '') is not null
                  and trim(g.idp_group_name) = any(%s)
                on conflict do nothing
                """,
                (user_id, tenant_id, claim_list),
            )
            cur.execute(
                """
                delete from rbac_group_members m
                using rbac_groups g
                where m.tenant_id = %s
                  and m.user_id = %s
                  and g.id = m.group_id
                  and g.tenant_id = m.tenant_id
                  and nullif(trim(g.idp_group_name), '') is not null
                  and not (trim(g.idp_group_name) = any(%s))
                """,
                (tenant_id, user_id, claim_list),
            )
        else:
            cur.execute(
                """
                delete from rbac_group_members m
                using rbac_groups g
                where m.tenant_id = %s
                  and m.user_id = %s
                  and g.id = m.group_id
                  and g.tenant_id = m.tenant_id
                  and nullif(trim(g.idp_group_name), '') is not null
                """,
                (tenant_id, user_id),
            )


def _tenant_from_slug(slug: str) -> tuple[UUID, str, str]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id, slug, status from tenants where slug = %s",
                (slug,),
            )
            row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"tenant not found: {slug}")
    return row["id"], row["slug"], row["status"]


def _permissions_from_group_rows(rows: list[dict[str, Any]]) -> tuple[bool, bool]:
    is_admin = any(bool(r["is_tenant_admin"]) for r in rows)
    can_manage_secrets = is_admin or any(bool(r["can_manage_secrets"]) for r in rows)
    return is_admin, can_manage_secrets


def _rows_to_groups(rows: list[dict[str, Any]]) -> tuple[tuple[UUID, ...], tuple[str, ...]]:
    return (
        tuple(r["id"] for r in rows),
        tuple(r["slug"] for r in rows),
    )


def _membership_group_rows(
    conn: Any,
    *,
    tenant_id: UUID,
    user_id: str,
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select g.id, g.slug, g.is_tenant_admin, g.can_manage_secrets
            from rbac_group_members m
            join rbac_groups g
              on g.id = m.group_id and g.tenant_id = m.tenant_id
            where m.tenant_id = %s and m.user_id = %s
            order by g.slug
            """,
            (tenant_id, user_id),
        )
        return cur.fetchall()


def _admins_group_rows(conn: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, is_tenant_admin, can_manage_secrets
            from rbac_groups
            where tenant_id = %s and slug = 'admins'
            """,
            (tenant_id,),
        )
        return cur.fetchall()


def _rbac_groups_empty(conn: Any, *, tenant_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from rbac_groups where tenant_id = %s limit 1",
            (tenant_id,),
        )
        return cur.fetchone() is None


def _dev_admin_fallback_groups(
    conn: Any,
    *,
    tenant_id: UUID,
) -> tuple[tuple[UUID, ...], tuple[str, ...], bool, bool]:
    if _rbac_groups_empty(conn, tenant_id=tenant_id):
        return (), (), True, True
    admin_rows = _admins_group_rows(conn, tenant_id=tenant_id)
    if admin_rows:
        group_ids, group_slugs = _rows_to_groups(admin_rows)
        is_admin, can_manage_secrets = _permissions_from_group_rows(admin_rows)
        return group_ids, group_slugs, is_admin, can_manage_secrets
    return (), (), True, True


def _resolve_verified_auth0_tenant_context(
    verified: _VerifiedJwt,
    *,
    ip_address: str | None = None,
) -> AuthContext:
    if not verified.org_id:
        emit_security_audit(
            "auth.tenant_unresolved",
            actor_id=verified.actor_id,
            ip_address=ip_address,
            outcome="denied",
            detail={"reason": "missing_org_id"},
        )
        raise HTTPException(
            status_code=403,
            detail="Auth0 organization (org_id) is required",
        )

    row = _lookup_tenant_by_org_id(verified.org_id)
    if not row:
        emit_security_audit(
            "auth.tenant_unresolved",
            actor_id=verified.actor_id,
            ip_address=ip_address,
            outcome="denied",
            detail={"org_id": verified.org_id},
        )
        raise HTTPException(status_code=403, detail="Unknown Auth0 organization")

    tenant_id = row["id"]
    tenant_slug_resolved = row["slug"]
    if row["status"] != "active":
        emit_security_audit(
            "auth.tenant_suspended",
            tenant_id=tenant_id,
            actor_id=verified.actor_id,
            ip_address=ip_address,
            outcome="denied",
            detail={"status": row["status"]},
        )
        raise HTTPException(status_code=403, detail="tenant is suspended")

    with db.connect(tenant_id=tenant_id) as conn:
        eff_email, eff_name = _upsert_tenant_user_and_claim_invitations(
            conn,
            tenant_id=tenant_id,
            user_id=verified.actor_id,
            email=verified.email,
            display_name=verified.display_name,
            ip_address=ip_address,
        )
        if verified.idp_groups is not None:
            _reconcile_idp_groups(
                conn,
                tenant_id=tenant_id,
                user_id=verified.actor_id,
                idp_groups=verified.idp_groups,
            )
        rows = _membership_group_rows(conn, tenant_id=tenant_id, user_id=verified.actor_id)
        group_ids, group_slugs = _rows_to_groups(rows)
        is_admin, can_manage_secrets = _permissions_from_group_rows(rows)

    return AuthContext(
        tenant_id=tenant_id,
        actor_id=verified.actor_id,
        tenant_slug=tenant_slug_resolved,
        mode="auth0",
        group_ids=group_ids,
        group_slugs=group_slugs,
        is_admin=is_admin,
        can_manage_secrets=can_manage_secrets,
        email=eff_email,
        display_name=eff_name,
    )


class DevBypassIdentityProvider:
    def resolve(
        self,
        *,
        tenant_slug: str | None = None,
        authorization: str | None = None,
        dev_user_id: str | None = None,
        dev_group_slug: str | None = None,
        dev_email: str | None = None,
        dev_name: str | None = None,
        ip_address: str | None = None,
    ) -> AuthContext:
        del authorization
        if app_env() in {"prod", "production"}:
            raise RuntimeError("AUTH_MODE=dev_bypass is forbidden when APP_ENV=prod")

        mode = auth_mode()
        slug = (tenant_slug or os.environ.get("DEFAULT_TENANT_SLUG") or "dogfood").strip()
        tenant_id, resolved_slug, _status = _tenant_from_slug(slug)
        actor_id = (dev_user_id or "dev-admin").strip()

        eff_email = (
            dev_email.strip()
            if dev_email and dev_email.strip()
            else (actor_id if "@" in actor_id else f"{actor_id}@{resolved_slug}.local")
        )
        eff_name = dev_name.strip() if dev_name and dev_name.strip() else actor_id

        group_ids: tuple[UUID, ...] = ()
        group_slugs: tuple[str, ...] = ()
        is_admin = False
        can_manage_secrets = False

        with db.connect(tenant_id=tenant_id) as conn:
            eff_email, eff_name = _upsert_tenant_user_and_claim_invitations(
                conn,
                tenant_id=tenant_id,
                user_id=actor_id,
                email=eff_email,
                display_name=eff_name,
                ip_address=ip_address,
            )

            if dev_group_slug is not None:
                slug_list = [s.strip() for s in dev_group_slug.split(",") if s.strip()]
                if slug_list:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            select id, slug, is_tenant_admin, can_manage_secrets
                            from rbac_groups
                            where tenant_id = %s and slug = any(%s)
                            """,
                            (tenant_id, slug_list),
                        )
                        rows = cur.fetchall()
                    if rows:
                        group_ids, group_slugs = _rows_to_groups(rows)
                        is_admin, can_manage_secrets = _permissions_from_group_rows(rows)
            elif dev_user_id is not None:
                rows = _membership_group_rows(conn, tenant_id=tenant_id, user_id=actor_id)
                if rows:
                    group_ids, group_slugs = _rows_to_groups(rows)
                    is_admin, can_manage_secrets = _permissions_from_group_rows(rows)
                elif actor_id == "dev-admin":
                    group_ids, group_slugs, is_admin, can_manage_secrets = (
                        _dev_admin_fallback_groups(conn, tenant_id=tenant_id)
                    )
            else:
                rows = _membership_group_rows(conn, tenant_id=tenant_id, user_id="dev-admin")
                if not rows:
                    rows = _admins_group_rows(conn, tenant_id=tenant_id)
                if rows:
                    group_ids, group_slugs = _rows_to_groups(rows)
                    is_admin, can_manage_secrets = _permissions_from_group_rows(rows)
                else:
                    is_admin = True
                    can_manage_secrets = True

        return AuthContext(
            tenant_id=tenant_id,
            actor_id=actor_id,
            tenant_slug=resolved_slug,
            mode=mode,
            group_ids=group_ids,
            group_slugs=group_slugs,
            is_admin=is_admin,
            can_manage_secrets=can_manage_secrets,
            email=eff_email,
            display_name=eff_name,
        )


class Auth0IdentityProvider:
    def resolve(
        self,
        *,
        tenant_slug: str | None = None,
        authorization: str | None = None,
        dev_user_id: str | None = None,
        dev_group_slug: str | None = None,
        dev_email: str | None = None,
        dev_name: str | None = None,
        ip_address: str | None = None,
    ) -> AuthContext:
        del tenant_slug, dev_user_id, dev_group_slug, dev_email, dev_name
        verified = _verify_auth0_bearer(authorization, ip_address=ip_address)
        return _resolve_verified_auth0_tenant_context(verified, ip_address=ip_address)


def _resolve_aiorg_bearer(
    authorization: str | None,
    *,
    ip_address: str | None = None,
) -> AuthContext | None:
    raw_token = jwt_verify.extract_bearer(authorization)
    if not raw_token or not (
        raw_token.startswith("aiorg_mcp_") or raw_token.startswith("aiorg_pat_")
    ):
        return None

    from aiorg import access_tokens

    info = access_tokens.resolve_bearer_token(raw_token)
    if info is None:
        return None

    tenant_id = info["tenant_id"]
    user_id = info["user_id"]

    group_ids: tuple[UUID, ...] = ()
    group_slugs: tuple[str, ...] = ()
    is_admin = False
    can_manage_secrets = False
    email: str | None = None
    display_name: str | None = None

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select email, display_name, status
                from tenant_users
                where tenant_id = %s and user_id = %s
                """,
                (tenant_id, user_id),
            )
            tu_row = cur.fetchone()
        if tu_row and tu_row["status"] == "suspended":
            emit_security_audit(
                "auth.user_suspended",
                tenant_id=tenant_id,
                actor_id=user_id,
                ip_address=ip_address,
                outcome="denied",
            )
            raise HTTPException(status_code=403, detail="User is suspended")
        if tu_row:
            email = tu_row["email"]
            display_name = tu_row["display_name"]

        rows = _membership_group_rows(conn, tenant_id=tenant_id, user_id=user_id)
        if not rows and info["group_slugs"]:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, slug, is_tenant_admin, can_manage_secrets
                    from rbac_groups
                    where tenant_id = %s and slug = any(%s)
                    order by slug
                    """,
                    (tenant_id, list(info["group_slugs"])),
                )
                rows = cur.fetchall()
        if rows:
            group_ids, group_slugs = _rows_to_groups(rows)
            is_admin, can_manage_secrets = _permissions_from_group_rows(rows)
        elif user_id == "dev-admin":
            group_ids, group_slugs, is_admin, can_manage_secrets = (
                _dev_admin_fallback_groups(conn, tenant_id=tenant_id)
            )

    return AuthContext(
        tenant_id=tenant_id,
        actor_id=user_id,
        tenant_slug=info["tenant_slug"],
        mode=info["channel"],
        group_ids=group_ids,
        group_slugs=group_slugs,
        is_admin=is_admin,
        can_manage_secrets=can_manage_secrets,
        token_scope=info["token_scope"],
        auth_channel=info["channel"],
        email=email,
        display_name=display_name,
    )


def get_auth_context(
    request: Request,
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
    x_dev_user_id: str | None = Header(default=None, alias="X-Dev-User-Id"),
    x_dev_group_slug: str | None = Header(default=None, alias="X-Dev-Group-Slug"),
    x_dev_email: str | None = Header(default=None, alias="X-Dev-Email"),
    x_dev_name: str | None = Header(default=None, alias="X-Dev-Name"),
    authorization: str | None = Header(default=None),
) -> AuthContext:
    ip_address = jwt_verify.client_ip(request)
    auth = _resolve_aiorg_bearer(authorization, ip_address=ip_address)
    if auth is None:
        auth = get_identity_provider().resolve(
            tenant_slug=x_tenant_slug,
            authorization=authorization,
            dev_user_id=x_dev_user_id,
            dev_group_slug=x_dev_group_slug,
            dev_email=x_dev_email,
            dev_name=x_dev_name,
            ip_address=ip_address,
        )

    if auth.token_scope == "read_only" and request.method.upper() in {
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
    }:
        path = request.url.path
        if path != "/mcp" and not path.startswith("/mcp/"):
            raise HTTPException(
                status_code=403,
                detail="Token scope is read_only; mutating REST requests are not permitted",
            )

    return auth


def get_onboarding_principal(
    request: Request,
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
    x_dev_user_id: str | None = Header(default=None, alias="X-Dev-User-Id"),
    x_dev_email: str | None = Header(default=None, alias="X-Dev-Email"),
    x_dev_name: str | None = Header(default=None, alias="X-Dev-Name"),
    authorization: str | None = Header(default=None),
) -> OnboardingPrincipal:
    del x_tenant_slug
    assert_auth_config()
    ip_address = jwt_verify.client_ip(request)
    mode = auth_mode()

    if mode == "dev_bypass":
        actor_id = (x_dev_user_id or "dev-admin").strip()
        email = x_dev_email or (actor_id if "@" in actor_id else f"{actor_id}@local")
        display_name = x_dev_name or actor_id
        return OnboardingPrincipal(
            actor_id=actor_id,
            email=email,
            display_name=display_name,
            mode="dev_bypass",
            ip_address=ip_address,
        )

    if mode == "auth0":
        verified = _verify_auth0_bearer(
            authorization,
            ip_address=ip_address,
            forbid_aiorg_tokens=True,
        )
        tenant_id: UUID | None = None
        tenant_slug: str | None = None
        if verified.org_id:
            row = _lookup_tenant_by_org_id(verified.org_id)
            if row and row["status"] == "active":
                tenant_id = row["id"]
                tenant_slug = row["slug"]

        return OnboardingPrincipal(
            actor_id=verified.actor_id,
            email=verified.email,
            display_name=verified.display_name,
            mode="auth0",
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            ip_address=ip_address,
        )

    raise RuntimeError(f"unknown AUTH_MODE: {mode}")


def get_me_context(
    request: Request,
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
    x_dev_user_id: str | None = Header(default=None, alias="X-Dev-User-Id"),
    x_dev_group_slug: str | None = Header(default=None, alias="X-Dev-Group-Slug"),
    x_dev_email: str | None = Header(default=None, alias="X-Dev-Email"),
    x_dev_name: str | None = Header(default=None, alias="X-Dev-Name"),
    authorization: str | None = Header(default=None),
) -> AuthContext | OnboardingPrincipal:
    assert_auth_config()
    ip_address = jwt_verify.client_ip(request)
    auth = _resolve_aiorg_bearer(authorization, ip_address=ip_address)
    if auth is not None:
        return auth

    mode = auth_mode()
    if mode == "dev_bypass":
        return DevBypassIdentityProvider().resolve(
            tenant_slug=x_tenant_slug,
            authorization=authorization,
            dev_user_id=x_dev_user_id,
            dev_group_slug=x_dev_group_slug,
            dev_email=x_dev_email,
            dev_name=x_dev_name,
            ip_address=ip_address,
        )

    if mode == "auth0":
        verified = _verify_auth0_bearer(authorization, ip_address=ip_address)
        if verified.org_id:
            return _resolve_verified_auth0_tenant_context(
                verified,
                ip_address=ip_address,
            )
        return OnboardingPrincipal(
            actor_id=verified.actor_id,
            email=verified.email,
            display_name=verified.display_name,
            mode="auth0",
            tenant_id=None,
            tenant_slug=None,
            ip_address=ip_address,
        )

    raise RuntimeError(f"unknown AUTH_MODE: {mode}")
