"""Canonical tenant provisioning pipeline (Backoffice EA + post-EA self-serve)."""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

import psycopg.errors

from aiorg import auth0_mgmt, db
from aiorg.auth import OnboardingPrincipal
from aiorg.blueprints import DEFAULT_BLUEPRINT_SLUG, load_blueprint, materialize_starter_graph
from aiorg.security_audit import emit_security_audit
from aiorg.uuid7 import uuid7

logger = logging.getLogger(__name__)

TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


def validate_tenant_slug(slug: str, *, field_name: str = "slug") -> str:
    clean = slug.strip().lower()
    if not TENANT_SLUG_RE.match(clean):
        raise ValueError(
            f"{field_name} must match ^[a-z0-9][a-z0-9-]{{1,62}}$ (lowercase letters, digits, hyphens)"
        )
    return clean


def _best_effort_cleanup_org(auth0_org_id: str, slug: str) -> None:
    try:
        auth0_mgmt.delete_organization(auth0_org_id)
    except Exception:
        logger.warning(
            "Failed to clean up Auth0 organization %s after tenant provisioning failure (%s)",
            auth0_org_id,
            slug,
            exc_info=True,
        )


def provision_tenant(
    conn: Any,
    *,
    create_rpc: Literal["backoffice_create_tenant", "create_self_serve_tenant"],
    name: str,
    slug: str,
    grant_amount: Decimal,
    grant_actor_id: str,
    grant_description: str,
    initial_admin_user_id: str,
    blueprint_slug: str = DEFAULT_BLUEPRINT_SLUG,
    add_auth0_member_id: str | None = None,
    upsert_creator_user: tuple[str, str, str] | None = None,
    invite_admin_email: str | None = None,
    inviter_name: str | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("name must be non-empty")
    clean_slug = validate_tenant_slug(slug)

    try:
        load_blueprint(blueprint_slug)
    except Exception as exc:
        raise ValueError(f"invalid blueprint_slug: {blueprint_slug}") from exc

    if grant_amount < 0:
        raise ValueError("initial_tokens must be >= 0")

    clean_admin_email = (invite_admin_email or "").strip()
    if clean_admin_email and "@" not in clean_admin_email:
        raise ValueError("admin_email must contain @")

    # Fail fast before creating an external Auth0 Organization.
    with conn.cursor() as cur:
        cur.execute("select 1 from tenants where slug = %s", (clean_slug,))
        if cur.fetchone():
            raise ValueError(f"tenant slug already exists: {clean_slug}")

    org = auth0_mgmt.ensure_organization(slug=clean_slug, display_name=clean_name)
    auth0_org_id = str(org["id"])

    tenant_id = uuid7()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select id, slug, name, status, auth0_org_id, token_balance, created_at
                from {create_rpc}(%s::uuid, %s::text, %s::text, %s::text)
                """,
                (tenant_id, clean_slug, clean_name, auth0_org_id),
            )
            create_row = cur.fetchone()
    except psycopg.errors.UniqueViolation as exc:
        _best_effort_cleanup_org(auth0_org_id, clean_slug)
        raise ValueError(f"tenant slug already exists: {clean_slug}") from exc
    except Exception as exc:
        _best_effort_cleanup_org(auth0_org_id, clean_slug)
        if "self_signup_disabled" in str(exc).lower():
            raise PermissionError(
                "Self-service signup is disabled during Early Access"
            ) from exc
        raise

    if not create_row:
        _best_effort_cleanup_org(auth0_org_id, clean_slug)
        raise ValueError(f"tenant could not be created: {clean_slug}")

    conn.commit()

    if add_auth0_member_id:
        auth0_mgmt.add_organization_members(
            auth0_org_id=auth0_org_id,
            user_ids=[add_auth0_member_id],
        )

    final_balance = float(create_row["token_balance"])
    initial_invitation: dict[str, Any] | None = None

    with db.connect(tenant_id=tenant_id) as tenant_conn:
        seed_result = materialize_starter_graph(
            tenant_conn,
            tenant_id=tenant_id,
            tenant_slug=clean_slug,
            blueprint_slug=blueprint_slug,
            initial_admin_user_id=initial_admin_user_id,
        )
        ledger_entry_id = uuid7()
        with tenant_conn.cursor() as cur:
            cur.execute(
                """
                select token_balance, ledger_entry_id
                from grant_tenant_starter_tokens(%s::uuid, %s::numeric, %s::uuid, %s::text, %s::text)
                """,
                (
                    tenant_id,
                    grant_amount,
                    ledger_entry_id,
                    grant_actor_id,
                    grant_description,
                ),
            )
            grant_row = cur.fetchone()
            if grant_row:
                final_balance = float(grant_row["token_balance"])

            if upsert_creator_user is not None:
                uid, uemail, uname = upsert_creator_user
                cur.execute(
                    """
                    insert into tenant_users (
                      tenant_id, user_id, email, display_name, status
                    ) values (%s, %s, %s, %s, 'active')
                    on conflict (tenant_id, user_id) do update set
                      email = excluded.email,
                      display_name = excluded.display_name,
                      updated_at = now()
                    """,
                    (tenant_id, uid, uemail, uname),
                )

        if clean_admin_email:
            admins_group_id = UUID(str(seed_result["admins_group_id"]))
            inv = auth0_mgmt.create_organization_invitation(
                auth0_org_id=auth0_org_id,
                inviter_name=inviter_name or grant_actor_id,
                invitee_email=clean_admin_email,
            )
            invitation_id = uuid7()
            with tenant_conn.cursor() as cur:
                cur.execute(
                    """
                    insert into tenant_invitations (
                      id, tenant_id, email, group_ids, auth0_invitation_id,
                      invite_url, invited_by, status
                    ) values (%s, %s, %s, %s, %s, %s, %s, 'pending')
                    """,
                    (
                        invitation_id,
                        tenant_id,
                        clean_admin_email,
                        [admins_group_id],
                        str(inv.get("id") or ""),
                        inv.get("invitation_url"),
                        grant_actor_id,
                    ),
                )
            initial_invitation = {
                "invitation_id": str(invitation_id),
                "email": clean_admin_email,
                "invite_url": inv.get("invitation_url"),
            }

    return {
        "tenant_id": str(tenant_id),
        "id": str(tenant_id),
        "slug": clean_slug,
        "name": clean_name,
        "status": "active",
        "auth0_org_id": auth0_org_id,
        "token_balance": final_balance,
        "blueprint_slug": blueprint_slug,
        "initial_invitation": initial_invitation,
    }


def onboard_self_serve_tenant(
    *,
    principal: OnboardingPrincipal,
    name: str,
    slug: str,
    blueprint_slug: str = DEFAULT_BLUEPRINT_SLUG,
) -> dict[str, Any]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select allow_self_signup, default_starter_tokens from get_public_signup_settings()"
            )
            settings = cur.fetchone()
        if not (settings and settings["allow_self_signup"]):
            raise PermissionError("Self-service signup is disabled during Early Access")

        default_starter_tokens = Decimal(str(settings["default_starter_tokens"]))
        clean_slug = validate_tenant_slug(slug)

        result = provision_tenant(
            conn,
            create_rpc="create_self_serve_tenant",
            name=name,
            slug=clean_slug,
            grant_amount=default_starter_tokens,
            grant_actor_id=principal.actor_id,
            grant_description="Self-service starter token grant",
            initial_admin_user_id=principal.actor_id,
            blueprint_slug=blueprint_slug,
            add_auth0_member_id=principal.actor_id,
            upsert_creator_user=(
                principal.actor_id,
                principal.email or f"{principal.actor_id}@{clean_slug}.local",
                principal.display_name or principal.actor_id,
            ),
        )

    emit_security_audit(
        "tenant.self_signup.created",
        tenant_id=result["tenant_id"],
        actor_id=principal.actor_id,
        ip_address=principal.ip_address,
        detail={
            "slug": result["slug"],
            "blueprint_slug": blueprint_slug,
            "default_starter_tokens": float(default_starter_tokens),
        },
    )
    result.pop("initial_invitation", None)
    return result


__all__ = [
    "TENANT_SLUG_RE",
    "onboard_self_serve_tenant",
    "provision_tenant",
    "validate_tenant_slug",
]
