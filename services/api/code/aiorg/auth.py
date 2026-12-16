"""Auth seam: local bypass now, Auth0 later with the same dependency shape."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from fastapi import Header, HTTPException, Request

from aiorg import db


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


class IdentityProvider(Protocol):
    def resolve(
        self,
        *,
        tenant_slug: str | None = None,
        authorization: str | None = None,
        dev_user_id: str | None = None,
        dev_group_slug: str | None = None,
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


def _tenant_from_slug(slug: str) -> tuple[UUID, str]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("select id, slug from tenants where slug = %s", (slug,))
            row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"tenant not found: {slug}")
    return row["id"], row["slug"]


def _permissions_from_group_rows(rows: list[dict[str, Any]]) -> tuple[bool, bool]:
    is_admin = any(bool(r["is_tenant_admin"]) for r in rows)
    can_manage_secrets = is_admin or any(bool(r["can_manage_secrets"]) for r in rows)
    return is_admin, can_manage_secrets


def _rows_to_groups(rows: list[dict[str, Any]]) -> tuple[tuple[UUID, ...], tuple[str, ...]]:
    return (
        tuple(r["id"] for r in rows),
        tuple(r["slug"] for r in rows),
    )


class DevBypassIdentityProvider:
    def resolve(
        self,
        *,
        tenant_slug: str | None = None,
        authorization: str | None = None,
        dev_user_id: str | None = None,
        dev_group_slug: str | None = None,
    ) -> AuthContext:
        del authorization  # dev bypass ignores Bearer tokens
        if app_env() in {"prod", "production"}:
            raise RuntimeError("AUTH_MODE=dev_bypass is forbidden when APP_ENV=prod")

        mode = auth_mode()
        slug = (tenant_slug or os.environ.get("DEFAULT_TENANT_SLUG") or "dogfood").strip()
        tenant_id, resolved_slug = _tenant_from_slug(slug)
        actor_id = (dev_user_id or "dev-admin").strip()

        group_ids: tuple[UUID, ...] = ()
        group_slugs: tuple[str, ...] = ()
        is_admin = True
        can_manage_secrets = True

        with db.connect(tenant_id=tenant_id) as conn:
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
                    else:
                        is_admin = False
                        can_manage_secrets = False
                else:
                    is_admin = False
                    can_manage_secrets = False
            elif dev_user_id is not None:
                rows = _membership_group_rows(conn, tenant_id=tenant_id, user_id=actor_id)
                if rows:
                    group_ids, group_slugs = _rows_to_groups(rows)
                    is_admin, can_manage_secrets = _permissions_from_group_rows(rows)
                elif actor_id == "dev-admin":
                    if _rbac_groups_empty(conn, tenant_id=tenant_id):
                        is_admin = True
                        can_manage_secrets = True
                    else:
                        admin_rows = _admins_group_rows(conn, tenant_id=tenant_id)
                        if admin_rows:
                            group_ids, group_slugs = _rows_to_groups(admin_rows)
                            is_admin, can_manage_secrets = _permissions_from_group_rows(admin_rows)
                        else:
                            is_admin = True
                            can_manage_secrets = True
                else:
                    is_admin = False
                    can_manage_secrets = False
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


class Auth0IdentityProvider:
    def resolve(
        self,
        *,
        tenant_slug: str | None = None,
        authorization: str | None = None,
        dev_user_id: str | None = None,
        dev_group_slug: str | None = None,
    ) -> AuthContext:
        del tenant_slug, dev_user_id, dev_group_slug
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
        raise HTTPException(
            status_code=501,
            detail="AUTH_MODE=auth0 JWKS verification is not configured in this environment",
        )


def _dev_admin_bearer_groups(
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


def _resolve_aiorg_bearer(authorization: str | None) -> AuthContext | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    raw_token = authorization[7:].strip()
    if not (
        raw_token.startswith("aiorg_mcp_")
        or raw_token.startswith("aiorg_pat_")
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

    with db.connect(tenant_id=tenant_id) as conn:
        rows = _membership_group_rows(conn, tenant_id=tenant_id, user_id=user_id)
        if not rows and info["group_slugs"]:
            slug_list = list(info["group_slugs"])
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, slug, is_tenant_admin, can_manage_secrets
                    from rbac_groups
                    where tenant_id = %s and slug = any(%s)
                    order by slug
                    """,
                    (tenant_id, slug_list),
                )
                rows = cur.fetchall()
        if rows:
            group_ids, group_slugs = _rows_to_groups(rows)
            is_admin, can_manage_secrets = _permissions_from_group_rows(rows)
        elif user_id == "dev-admin":
            group_ids, group_slugs, is_admin, can_manage_secrets = _dev_admin_bearer_groups(
                conn,
                tenant_id=tenant_id,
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
    )


def get_auth_context(
    request: Request,
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
    x_dev_user_id: str | None = Header(default=None, alias="X-Dev-User-Id"),
    x_dev_group_slug: str | None = Header(default=None, alias="X-Dev-Group-Slug"),
    authorization: str | None = Header(default=None),
) -> AuthContext:
    auth = _resolve_aiorg_bearer(authorization)
    if auth is None:
        auth = get_identity_provider().resolve(
            tenant_slug=x_tenant_slug,
            authorization=authorization,
            dev_user_id=x_dev_user_id,
            dev_group_slug=x_dev_group_slug,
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