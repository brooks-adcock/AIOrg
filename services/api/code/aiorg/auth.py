"""Auth seam: local bypass now, Auth0 later with the same dependency shape."""

from __future__ import annotations

import os
from dataclasses import dataclass
from uuid import UUID

from fastapi import Header, HTTPException, Request

from aiorg import db


@dataclass(frozen=True)
class AuthContext:
    tenant_id: UUID
    actor_id: str
    tenant_slug: str
    mode: str


def auth_mode() -> str:
    return os.environ.get("AUTH_MODE", "dev_bypass").strip().lower()


def app_env() -> str:
    return os.environ.get("APP_ENV", "local").strip().lower()


def assert_auth_config() -> None:
    if app_env() in {"prod", "production"} and auth_mode() == "dev_bypass":
        raise RuntimeError("AUTH_MODE=dev_bypass is forbidden when APP_ENV=prod")


def get_auth_context(
    request: Request,
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
    authorization: str | None = Header(default=None),
) -> AuthContext:
    mode = auth_mode()
    if mode == "dev_bypass":
        slug = (x_tenant_slug or os.environ.get("DEFAULT_TENANT_SLUG") or "dogfood").strip()
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("select id, slug from tenants where slug = %s", (slug,))
                row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"tenant not found: {slug}")
        return AuthContext(
            tenant_id=row["id"],
            actor_id="dev-bypass",
            tenant_slug=row["slug"],
            mode=mode,
        )

    if mode == "auth0":
        # Placeholder until Auth0 is wired: reject so prod cannot silently open.
        raise HTTPException(
            status_code=501,
            detail="AUTH_MODE=auth0 is not configured yet",
        )

    raise HTTPException(status_code=500, detail=f"unknown AUTH_MODE: {mode}")
