"""Auth configuration, session identity, and dev bypass personas."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, Header, HTTPException

from aiorg import db, nodes
from aiorg.blueprints import list_blueprints
from aiorg.auth import (
    AuthContext,
    OnboardingPrincipal,
    auth_mode,
    get_me_context,
)

router = APIRouter(tags=["auth"])


@router.get("/v1/auth/config")
def auth_config():
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select allow_self_signup, default_starter_tokens from get_public_signup_settings()"
            )
            row = cur.fetchone()
    return {
        "auth_mode": auth_mode(),
        "auth0_domain": os.environ.get("AUTH0_DOMAIN", "").strip(),
        "auth0_client_id": os.environ.get("AUTH0_CLIENT_ID", "").strip(),
        "auth0_audience": os.environ.get(
            "AUTH0_AUDIENCE", "https://api.aiorg.ceptionlabs.ai"
        ).strip(),
        "allow_self_signup": bool(row["allow_self_signup"]) if row else False,
        "default_starter_tokens": float(row["default_starter_tokens"])
        if row
        else 1000000.0,
        "available_blueprints": list_blueprints(),
    }


@router.get("/v1/auth/me")
def auth_me(
    principal: AuthContext | OnboardingPrincipal = Depends(get_me_context),
):
    if isinstance(principal, OnboardingPrincipal):
        return {
            "actor_id": principal.actor_id,
            "user_id": principal.actor_id,
            "email": principal.email,
            "display_name": principal.display_name,
            "tenant_id": None,
            "tenant_slug": None,
            "is_admin": False,
            "is_tenant_admin": False,
            "can_manage_secrets": False,
            "groups": [],
            "group_slugs": [],
            "swimlane_permissions": {},
            "department_permissions": {},
            "auth_mode": auth_mode(),
            "needs_onboarding": True,
        }

    with db.connect(tenant_id=principal.tenant_id) as conn:
        rbac = nodes.get_rbac_me(conn, auth=principal)

    return {
        "actor_id": principal.actor_id,
        "user_id": principal.actor_id,
        "email": principal.email,
        "display_name": principal.display_name,
        "tenant_id": str(principal.tenant_id),
        "tenant_slug": principal.tenant_slug,
        "is_admin": principal.is_admin,
        "is_tenant_admin": principal.is_admin,
        "can_manage_secrets": principal.can_manage_secrets,
        "groups": list(principal.group_slugs),
        "group_slugs": list(principal.group_slugs),
        "swimlane_permissions": rbac.get("swimlane_permissions", {}),
        "department_permissions": rbac.get("swimlane_permissions", {}),
        "auth_mode": auth_mode(),
        "needs_onboarding": False,
    }


@router.get("/v1/auth/dev-personas")
def auth_dev_personas(
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
):
    if auth_mode() != "dev_bypass":
        raise HTTPException(status_code=404, detail="Not found")

    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id, slug, name, token_balance from list_active_tenants_for_dev()"
            )
            tenants = cur.fetchall()

    active_slug: str | None = None
    active_tenant_id = None
    preferred_slugs: list[str] = []
    if x_tenant_slug:
        preferred_slugs.append(x_tenant_slug.strip())
    default_slug = os.environ.get("DEFAULT_TENANT_SLUG", "").strip()
    if default_slug:
        preferred_slugs.append(default_slug)
    preferred_slugs.append("dogfood")

    for slug in preferred_slugs:
        for tenant in tenants:
            if tenant["slug"] == slug:
                active_slug = tenant["slug"]
                active_tenant_id = tenant["id"]
                break
        if active_tenant_id is not None:
            break

    if active_tenant_id is None and tenants:
        active_slug = tenants[0]["slug"]
        active_tenant_id = tenants[0]["id"]

    groups: list[dict] = []
    if active_tenant_id is not None:
        with db.connect(tenant_id=active_tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, slug, name, is_tenant_admin, can_manage_secrets
                    from rbac_groups
                    where tenant_id = %s
                    order by slug
                    """,
                    (active_tenant_id,),
                )
                groups = cur.fetchall()

    return {
        "active_tenant_slug": active_slug,
        "tenants": [
            {
                "id": str(t["id"]),
                "slug": t["slug"],
                "name": t["name"],
                "token_balance": float(t["token_balance"]),
            }
            for t in tenants
        ],
        "personas": [
            {
                "id": "dev-admin",
                "label": "Admin (dev-admin)",
                "user_id": "dev-admin",
                "email": f"dev-admin@{active_slug}.local",
                "group_slug": "admins",
                "role": "Admin",
            },
            {
                "id": "sales",
                "label": "Alice — Sales",
                "user_id": "alice@dogfood.local",
                "email": "alice@dogfood.local",
                "group_slug": "sales",
                "role": "Sales",
            },
            {
                "id": "engineering",
                "label": "Bob — Engineering",
                "user_id": "bob@dogfood.local",
                "email": "bob@dogfood.local",
                "group_slug": "engineering",
                "role": "Engineering",
            },
            {
                "id": "viewer",
                "label": "Carol — Read-Only",
                "user_id": "carol@dogfood.local",
                "email": "carol@dogfood.local",
                "group_slug": "",
                "role": "Read-Only",
            },
        ],
        "groups": [
            {
                "id": str(g["id"]),
                "slug": g["slug"],
                "name": g["name"],
                "is_tenant_admin": bool(g["is_tenant_admin"]),
                "can_manage_secrets": bool(g["can_manage_secrets"]),
            }
            for g in groups
        ],
    }