"""Tenant user directory, invitations, Enterprise SSO connections, and last-admin guard."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.errors import UniqueViolation

from aiorg import auth0_mgmt, db
from aiorg.auth import AuthContext
from aiorg.security_audit import emit_security_audit
from aiorg.tenants import validate_tenant_slug
from aiorg.uuid7 import uuid7

VALID_SSO_STRATEGIES = ("oidc", "samlp", "waad", "google-apps", "okta")
VALID_SSO_STATUSES = ("pending_setup", "active", "disabled")

_SSO_SELECT_COLUMNS = """
    id, name, display_name, strategy, auth0_connection_id, status, domains,
    show_as_button, assign_membership_on_login, ticket_url, ticket_expires_at,
    metadata, created_by, created_at, updated_at
"""

_INVITATION_SELECT_COLUMNS = """
    id, email, group_ids, auth0_invitation_id, invite_url, invited_by,
    status, expires_at, accepted_by_user_id, accepted_at, created_at
"""


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "connection"


def _require_admin(auth: AuthContext) -> None:
    if not auth.is_admin:
        raise PermissionError("tenant admin required")


def _tenant_slug_and_org(conn: Any, tenant_id: UUID) -> tuple[str, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "select slug, auth0_org_id from tenants where id = %s",
            (tenant_id,),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"tenant not found: {tenant_id}")
    return str(row["slug"]), row["auth0_org_id"]


def assert_tenant_has_admin_after(
    conn: Any,
    *,
    tenant_id: UUID,
    exclude_user_id: str | None = None,
    replaced_group_id: UUID | None = None,
    replaced_group_is_admin: bool | None = None,
    replaced_group_members: list[str] | None = None,
    deleted_group_id: UUID | None = None,
) -> None:
    """Reject any mutation that would leave the tenant with zero admin members."""
    excluded_groups: list[UUID] = []
    if deleted_group_id is not None:
        excluded_groups.append(deleted_group_id)
    if replaced_group_id is not None:
        excluded_groups.append(replaced_group_id)

    # Lock admin groups in this tenant so concurrent removals serialize cleanly.
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from rbac_groups
            where tenant_id = %s and is_tenant_admin = true
            for update
            """,
            (tenant_id,),
        )
        cur.execute(
            """
            select exists (
              select 1
              from rbac_groups g
              join rbac_group_members m
                on m.tenant_id = g.tenant_id and m.group_id = g.id
              where g.tenant_id = %s
                and g.is_tenant_admin = true
                and (cardinality(%s::uuid[]) = 0 or not (g.id = any(%s::uuid[])))
                and (%s::text is null or m.user_id <> %s::text)
            ) as has_other_admin
            """,
            (tenant_id, excluded_groups, excluded_groups, exclude_user_id, exclude_user_id),
        )
        has_other_admin = bool(cur.fetchone()["has_other_admin"])

    if has_other_admin:
        return

    if replaced_group_id is not None and replaced_group_is_admin:
        remaining = [
            str(uid)
            for uid in (replaced_group_members or [])
            if exclude_user_id is None or str(uid) != exclude_user_id
        ]
        if remaining:
            return

    raise ValueError("Cannot remove the last tenant administrator")


def list_tenant_users(conn: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select user_id, email, display_name, status, first_seen_at, last_seen_at
            from tenant_users
            where tenant_id = %s
            """,
            (tenant_id,),
        )
        user_rows = cur.fetchall()
        cur.execute(
            """
            select m.user_id, g.id, g.slug, g.name, g.is_tenant_admin
            from rbac_group_members m
            join rbac_groups g
              on g.id = m.group_id and g.tenant_id = m.tenant_id
            where m.tenant_id = %s
            order by g.slug
            """,
            (tenant_id,),
        )
        membership_rows = cur.fetchall()

    merged: dict[str, dict[str, Any]] = {}
    for row in user_rows:
        merged[row["user_id"]] = {
            "user_id": row["user_id"],
            "email": row["email"],
            "display_name": row["display_name"],
            "status": row["status"],
            "groups": [],
            "first_seen_at": _iso(row.get("first_seen_at")),
            "last_seen_at": _iso(row.get("last_seen_at")),
        }
    for row in membership_rows:
        user_id = row["user_id"]
        entry = merged.setdefault(
            user_id,
            {
                "user_id": user_id,
                "email": None,
                "display_name": None,
                "status": "active",
                "groups": [],
                "first_seen_at": None,
                "last_seen_at": None,
            },
        )
        entry["groups"].append(
            {
                "id": str(row["id"]),
                "slug": row["slug"],
                "name": row["name"],
                "is_tenant_admin": bool(row["is_tenant_admin"]),
            }
        )

    return sorted(
        merged.values(),
        key=lambda item: ((item.get("email") or "").lower(), item["user_id"]),
    )


def remove_tenant_user(conn: Any, *, auth: AuthContext, user_id: str) -> dict[str, Any]:
    _require_admin(auth)
    assert_tenant_has_admin_after(
        conn,
        tenant_id=auth.tenant_id,
        exclude_user_id=user_id,
    )

    _, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    if auth0_org_id:
        auth0_mgmt.remove_organization_member(
            auth0_org_id=auth0_org_id,
            user_id=user_id,
        )

    with conn.cursor() as cur:
        cur.execute(
            "delete from rbac_group_members where tenant_id = %s and user_id = %s",
            (auth.tenant_id, user_id),
        )
        cur.execute(
            "delete from tenant_users where tenant_id = %s and user_id = %s",
            (auth.tenant_id, user_id),
        )
        cur.execute(
            """
            update mcp_oauth_grants
            set revoked_at = now()
            where tenant_id = %s and user_id = %s and revoked_at is null
            """,
            (auth.tenant_id, user_id),
        )
        revoked_oauth_grants = cur.rowcount
        cur.execute(
            """
            update api_keys
            set revoked_at = now()
            where tenant_id = %s and user_id = %s and revoked_at is null
            """,
            (auth.tenant_id, user_id),
        )
        revoked_api_keys = cur.rowcount

    emit_security_audit(
        "rbac.user.removed",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={
            "removed_user_id": user_id,
            "revoked_oauth_grants": revoked_oauth_grants,
            "revoked_api_keys": revoked_api_keys,
        },
    )
    return {
        "ok": True,
        "removed_user_id": user_id,
        "revoked_oauth_grants": revoked_oauth_grants,
        "revoked_api_keys": revoked_api_keys,
    }


def _resolve_invitation_groups(
    conn: Any,
    *,
    tenant_id: UUID,
    group_ids: list[str] | None,
) -> list[UUID]:
    if group_ids:
        resolved: list[UUID] = []
        for raw in group_ids:
            try:
                resolved.append(UUID(str(raw)))
            except ValueError as exc:
                raise ValueError(f"invalid group_id: {raw}") from exc
        with conn.cursor() as cur:
            cur.execute(
                "select id from rbac_groups where tenant_id = %s and id = any(%s)",
                (tenant_id, resolved),
            )
            found = {row["id"] for row in cur.fetchall()}
        missing = [str(gid) for gid in resolved if gid not in found]
        if missing:
            raise ValueError(f"unknown group_ids for tenant: {', '.join(missing)}")
        return resolved

    with conn.cursor() as cur:
        cur.execute(
            "select id from rbac_groups where tenant_id = %s and slug = 'admins'",
            (tenant_id,),
        )
        admin_row = cur.fetchone()
    if not admin_row:
        raise ValueError("admins group not found for tenant")
    return [admin_row["id"]]


def _group_map_by_ids(
    conn: Any,
    *,
    tenant_id: UUID,
    group_ids: set[UUID],
) -> dict[UUID, dict[str, Any]]:
    if not group_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, name
            from rbac_groups
            where tenant_id = %s and id = any(%s)
            order by slug
            """,
            (tenant_id, list(group_ids)),
        )
        return {
            row["id"]: {"id": str(row["id"]), "slug": row["slug"], "name": row["name"]}
            for row in cur.fetchall()
        }


def _serialize_invitation_row(
    row: dict[str, Any],
    group_map: dict[UUID, dict[str, Any]],
) -> dict[str, Any]:
    raw_group_ids = [UUID(str(gid)) for gid in (row.get("group_ids") or [])]
    invite_groups = sorted(
        (group_map[gid] for gid in raw_group_ids if gid in group_map),
        key=lambda g: g["slug"],
    )
    return {
        "id": str(row["id"]),
        "email": row["email"],
        "group_ids": [str(gid) for gid in raw_group_ids],
        "groups": invite_groups,
        "auth0_invitation_id": row.get("auth0_invitation_id"),
        "invite_url": row.get("invite_url"),
        "invited_by": row["invited_by"],
        "status": row["status"],
        "expires_at": _iso(row.get("expires_at")),
        "accepted_by_user_id": row.get("accepted_by_user_id"),
        "accepted_at": _iso(row.get("accepted_at")),
        "created_at": _iso(row.get("created_at")),
    }


def _serialize_invitations(
    conn: Any,
    *,
    tenant_id: UUID,
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    referenced_ids: set[UUID] = set()
    for row in rows:
        for gid in row.get("group_ids") or []:
            referenced_ids.add(UUID(str(gid)))
    group_map = _group_map_by_ids(conn, tenant_id=tenant_id, group_ids=referenced_ids)
    return [_serialize_invitation_row(row, group_map) for row in rows]


def list_tenant_invitations(conn: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select {_INVITATION_SELECT_COLUMNS}
            from tenant_invitations
            where tenant_id = %s
            order by created_at desc
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()
    return _serialize_invitations(conn, tenant_id=tenant_id, rows=rows)


def create_tenant_invitation(
    conn: Any,
    *,
    auth: AuthContext,
    email: str,
    group_ids: list[str] | None = None,
) -> dict[str, Any]:
    _require_admin(auth)

    clean_email = email.strip().lower()
    if "@" not in clean_email:
        raise ValueError("email must contain @")

    resolved_group_ids = _resolve_invitation_groups(
        conn,
        tenant_id=auth.tenant_id,
        group_ids=group_ids,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select id from tenant_invitations
            where tenant_id = %s and lower(email) = %s and status = 'pending'
            """,
            (auth.tenant_id, clean_email),
        )
        if cur.fetchone():
            raise ValueError("A pending invitation already exists for this email")

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    inv = auth0_mgmt.create_organization_invitation(
        auth0_org_id=org_id,
        inviter_name=auth.display_name or auth.email or auth.actor_id,
        invitee_email=clean_email,
    )

    invitation_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            f"""
            insert into tenant_invitations (
              id, tenant_id, email, group_ids, auth0_invitation_id, invite_url,
              invited_by, status, expires_at
            ) values (%s, %s, %s, %s, %s, %s, %s, 'pending', coalesce(%s, now() + interval '7 days'))
            returning {_INVITATION_SELECT_COLUMNS}
            """,
            (
                invitation_id,
                auth.tenant_id,
                clean_email,
                resolved_group_ids,
                str(inv.get("id") or ""),
                inv.get("invitation_url"),
                auth.actor_id,
                inv.get("expires_at"),
            ),
        )
        row = cur.fetchone()

    emit_security_audit(
        "rbac.invitation.created",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"invitation_id": str(invitation_id), "email": clean_email},
    )
    return _serialize_invitations(conn, tenant_id=auth.tenant_id, rows=[row])[0]


def revoke_tenant_invitation(
    conn: Any,
    *,
    auth: AuthContext,
    invitation_id: UUID,
) -> dict[str, Any]:
    _require_admin(auth)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            select {_INVITATION_SELECT_COLUMNS}
            from tenant_invitations
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, invitation_id),
        )
        row = cur.fetchone()
        if not row:
            raise LookupError(f"invitation not found: {invitation_id}")

        cur.execute(
            f"""
            update tenant_invitations
            set status = 'revoked', updated_at = now()
            where tenant_id = %s and id = %s
            returning {_INVITATION_SELECT_COLUMNS}
            """,
            (auth.tenant_id, invitation_id),
        )
        updated = cur.fetchone()

    _, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    auth0_invitation_id = row.get("auth0_invitation_id")
    if auth0_invitation_id and auth0_org_id:
        auth0_mgmt.revoke_organization_invitation(
            auth0_org_id=auth0_org_id,
            auth0_invitation_id=str(auth0_invitation_id),
        )

    emit_security_audit(
        "rbac.invitation.revoked",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"invitation_id": str(invitation_id), "email": row["email"]},
    )
    return _serialize_invitations(conn, tenant_id=auth.tenant_id, rows=[updated or row])[0]


def _serialize_sso_connection(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "display_name": row["display_name"],
        "strategy": row["strategy"],
        "auth0_connection_id": row.get("auth0_connection_id"),
        "status": row["status"],
        "domains": list(row.get("domains") or []),
        "show_as_button": bool(row.get("show_as_button", True)),
        "assign_membership_on_login": bool(row.get("assign_membership_on_login", True)),
        "ticket_url": row.get("ticket_url"),
        "ticket_expires_at": _iso(row.get("ticket_expires_at")),
        "metadata": row.get("metadata") or {},
        "created_by": row["created_by"],
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
    }


def _normalize_sso_domains(domains: Any) -> list[str]:
    if domains is None:
        raise ValueError("domains is required")
    if not isinstance(domains, list):
        raise ValueError("domains must be a list")
    normalized = [str(d).strip().lower() for d in domains if str(d).strip()]
    if not normalized:
        raise ValueError("domains must include at least one domain")
    return normalized


def list_sso_connections(conn: Any, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select {_SSO_SELECT_COLUMNS}
            from tenant_sso_connections
            where tenant_id = %s
            order by created_at desc
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()
    return [_serialize_sso_connection(row) for row in rows]


def create_sso_connection(
    conn: Any,
    *,
    auth: AuthContext,
    body: dict[str, Any],
) -> dict[str, Any]:
    _require_admin(auth)

    display_name = str(body.get("display_name") or "").strip()
    if not display_name:
        raise ValueError("display_name is required")

    raw_name = body.get("name")
    candidate_name = _slugify(display_name) if (raw_name is None or not str(raw_name).strip()) else str(raw_name)
    name = validate_tenant_slug(candidate_name, field_name="name")

    strategy = str(body.get("strategy") or "").strip().lower()
    if strategy not in VALID_SSO_STRATEGIES:
        raise ValueError(f"strategy must be one of: {', '.join(VALID_SSO_STRATEGIES)}")

    domains = _normalize_sso_domains(body.get("domains"))
    show_as_button = bool(body.get("show_as_button", True))
    assign_membership_on_login = bool(body.get("assign_membership_on_login", True))
    options = body.get("options")
    if options is not None and not isinstance(options, dict):
        raise ValueError("options must be an object")

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    created = auth0_mgmt.create_enterprise_sso_connection(
        auth0_org_id=org_id,
        tenant_slug=tenant_slug,
        name=name,
        display_name=display_name,
        strategy=strategy,
        domains=domains,
        show_as_button=show_as_button,
        assign_membership_on_login=assign_membership_on_login,
        options=options,
    )

    connection_id = uuid7()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                insert into tenant_sso_connections (
                  id, tenant_id, name, display_name, strategy, auth0_connection_id, status,
                  domains, show_as_button, assign_membership_on_login, ticket_url,
                  ticket_expires_at, metadata, created_by
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                returning {_SSO_SELECT_COLUMNS}
                """,
                (
                    connection_id,
                    auth.tenant_id,
                    name,
                    display_name,
                    strategy,
                    created.get("auth0_connection_id"),
                    created.get("status") or "pending_setup",
                    domains,
                    show_as_button,
                    assign_membership_on_login,
                    created.get("ticket_url"),
                    created.get("ticket_expires_at"),
                    db.jsonb(created.get("metadata") or {}),
                    auth.actor_id,
                ),
            )
            row = cur.fetchone()
    except UniqueViolation as exc:
        raise ValueError("SSO connection name already exists") from exc

    emit_security_audit(
        "rbac.sso_connection.created",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"connection_id": str(connection_id), "name": name, "strategy": strategy},
    )
    return _serialize_sso_connection(row)


def update_sso_connection(
    conn: Any,
    *,
    auth: AuthContext,
    connection_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    _require_admin(auth)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            select {_SSO_SELECT_COLUMNS}
            from tenant_sso_connections
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, connection_id),
        )
        row = cur.fetchone()
        if not row:
            raise LookupError(f"SSO connection not found: {connection_id}")

    status: str | None = None
    if body.get("status") is not None:
        status = str(body["status"]).strip().lower()
        if status not in VALID_SSO_STATUSES:
            raise ValueError(f"status must be one of: {', '.join(VALID_SSO_STATUSES)}")

    display_name: str | None = None
    if body.get("display_name") is not None:
        display_name = str(body["display_name"]).strip()
        if not display_name:
            raise ValueError("display_name must be non-empty")

    domains = _normalize_sso_domains(body.get("domains")) if "domains" in body else None
    show_as_button = bool(body["show_as_button"]) if body.get("show_as_button") is not None else None
    assign_membership_on_login = (
        bool(body["assign_membership_on_login"])
        if body.get("assign_membership_on_login") is not None
        else None
    )

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    auth0_connection_id = row.get("auth0_connection_id")
    if auth0_connection_id:
        auth0_mgmt.update_enterprise_sso_connection(
            auth0_org_id=org_id,
            auth0_connection_id=str(auth0_connection_id),
            display_name=display_name,
            domains=domains,
            show_as_button=show_as_button,
            assign_membership_on_login=assign_membership_on_login,
            status=status,
        )

    field_values = {
        "display_name": display_name,
        "domains": domains,
        "show_as_button": show_as_button,
        "assign_membership_on_login": assign_membership_on_login,
        "status": status,
    }
    updates = [f"{col} = %s" for col, val in field_values.items() if val is not None]
    params: list[Any] = [val for val in field_values.values() if val is not None]

    if updates:
        updates.append("updated_at = now()")
        params.extend([auth.tenant_id, connection_id])
        with conn.cursor() as cur:
            cur.execute(
                f"""
                update tenant_sso_connections
                set {', '.join(updates)}
                where tenant_id = %s and id = %s
                returning {_SSO_SELECT_COLUMNS}
                """,
                params,
            )
            row = cur.fetchone()

    emit_security_audit(
        "rbac.sso_connection.updated",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"connection_id": str(connection_id), "name": row["name"]},
    )
    return _serialize_sso_connection(row)


def delete_sso_connection(
    conn: Any,
    *,
    auth: AuthContext,
    connection_id: UUID,
) -> dict[str, Any]:
    _require_admin(auth)

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, name, auth0_connection_id
            from tenant_sso_connections
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, connection_id),
        )
        row = cur.fetchone()
        if not row:
            raise LookupError(f"SSO connection not found: {connection_id}")

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    auth0_connection_id = row.get("auth0_connection_id")
    if auth0_connection_id:
        auth0_mgmt.delete_enterprise_sso_connection(
            auth0_org_id=org_id,
            auth0_connection_id=str(auth0_connection_id),
        )

    with conn.cursor() as cur:
        cur.execute(
            "delete from tenant_sso_connections where tenant_id = %s and id = %s",
            (auth.tenant_id, connection_id),
        )

    emit_security_audit(
        "rbac.sso_connection.deleted",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"connection_id": str(connection_id), "name": row["name"]},
    )
    return {"ok": True, "deleted_connection_id": str(connection_id)}


__all__ = [
    "VALID_SSO_STATUSES",
    "VALID_SSO_STRATEGIES",
    "assert_tenant_has_admin_after",
    "create_sso_connection",
    "create_tenant_invitation",
    "delete_sso_connection",
    "list_sso_connections",
    "list_tenant_invitations",
    "list_tenant_users",
    "remove_tenant_user",
    "revoke_tenant_invitation",
    "update_sso_connection",
]
