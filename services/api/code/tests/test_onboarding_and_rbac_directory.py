"""Spec-driven tests for Auth0 Phase 3 (Steps 3A & 3B): onboarding, RBAC directory, dogfood guard."""

from __future__ import annotations

import secrets
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from aiorg import auth0_mgmt, db
from aiorg.uuid7 import uuid7
from app import create_app
from tests.test_auth0_db_rpcs_and_rls import (
    _purge_tenant,
    _restore_platform_signup_settings,
    platform_signup_snapshot,
)
from tests.test_backoffice import STAFF_EMAIL, _audit_actions, _client, _staff_headers
from tests.test_mcp_and_api_auth import (
    _admin_headers,
    _full_oauth_tokens,
    _user_headers,
)


def _onb_slug() -> str:
    return f"test-onb-{uuid4().hex[:8]}"


def _staff_bo() -> dict[str, str]:
    return _staff_headers(origin="http://localhost:3002")


def _onboarding_headers(user_id: str) -> dict[str, str]:
    return {"X-Dev-User-Id": user_id}


def _tenant_id_from_body(body: dict[str, Any]) -> UUID:
    for key in ("tenant_id", "id"):
        if body.get(key) is not None:
            return UUID(str(body[key]))
    raise AssertionError(f"missing tenant id in response: {body!r}")


def _delete_test_tenant(tenant_id: UUID) -> None:
    with db.connect(admin=True) as admin:
        with admin.cursor() as cur:
            cur.execute("select id from tenants where id = %s", (tenant_id,))
            if not cur.fetchone():
                return
        _purge_tenant(admin, tenant_id)


def _create_ea_tenant(
    client: TestClient,
    staff: dict[str, str],
    *,
    slug: str | None = None,
    **payload_extra: Any,
) -> tuple[UUID, str, dict[str, Any]]:
    slug = slug or _onb_slug()
    payload = {
        "name": f"Pytest EA {slug}",
        "slug": slug,
        "reason": f"pytest ea tenant {slug}",
        **payload_extra,
    }
    resp = client.post("/v1/backoffice/tenants", headers=staff, json=payload)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return _tenant_id_from_body(body), slug, body


def _assert_clean_starter_org_graph(conn, tenant_id: UUID, slug: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from contexts
            where tenant_id = %s and parent_context_id is not null
            """,
            (tenant_id,),
        )
        assert cur.fetchone()["n"] == 0
        for table in (
            "crm_accounts",
            "crm_opportunities",
            "crm_contacts",
            "node_flags",
            "usage_events",
        ):
            cur.execute(
                f"select count(*)::int as n from {table} where tenant_id = %s",
                (tenant_id,),
            )
            assert cur.fetchone()["n"] == 0
        cur.execute(
            """
            select slug, is_enabled
            from agents
            where tenant_id = %s
            order by slug
            """,
            (tenant_id,),
        )
        agents = {row["slug"]: bool(row["is_enabled"]) for row in cur.fetchall()}
        assert agents.get("agent-supervisor") is True
        for agent_slug, enabled in agents.items():
            if agent_slug != "agent-supervisor":
                assert enabled is False
        cur.execute(
            "select public_key from agent_surfaces where tenant_id = %s",
            (tenant_id,),
        )
        keys = {row["public_key"] for row in cur.fetchall()}
    assert f"pk_{slug}_inbound_sdr" in keys
    assert f"pk_{slug}_in_app_support" in keys


def _assert_seed_grant_economics(
    conn, tenant_id: UUID, *, expected_tokens: Decimal
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select token_balance from tenants where id = %s",
            (tenant_id,),
        )
        balance = Decimal(str(cur.fetchone()["token_balance"]))
        cur.execute(
            """
            select count(*)::int as n
            from billing_ledger_entries
            where tenant_id = %s and entry_type = 'seed_grant'
            """,
            (tenant_id,),
        )
        seed_rows = int(cur.fetchone()["n"])
        cur.execute(
            "select count(*)::int as n from usage_events where tenant_id = %s",
            (tenant_id,),
        )
        usage_n = int(cur.fetchone()["n"])
    assert usage_n == 0
    if expected_tokens > 0:
        assert seed_rows == 1
        assert balance == expected_tokens
    else:
        assert seed_rows == 0
        assert balance == Decimal("0")


def _admins_group_id(client: TestClient, admin_headers: dict[str, str]) -> str:
    groups = client.get("/v1/rbac/groups", headers=admin_headers).json()["groups"]
    admins = next(g for g in groups if g["slug"] == "admins")
    return str(admins["id"])


def _add_tenant_member(
    tenant_id: UUID,
    *,
    user_id: str,
    email: str,
    group_id: UUID,
) -> None:
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into tenant_users (
                  tenant_id, user_id, email, display_name, status
                ) values (%s, %s, %s, %s, 'active')
                on conflict (tenant_id, user_id) do update
                set email = excluded.email,
                    display_name = excluded.display_name,
                    status = 'active'
                """,
                (tenant_id, user_id, email, email.split("@")[0]),
            )
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                values (%s, %s, %s)
                on conflict do nothing
                """,
                (tenant_id, group_id, user_id),
            )
        conn.commit()


def test_seed_dogfood_rejects_non_dogfood_tenant_slug() -> None:
    client = _client()
    headers = {"X-Tenant-Slug": "some-other-tenant", "X-Dev-User-Id": "dev-admin"}
    resp = client.post("/v1/seed/dogfood", headers=headers, json={"reset": False})
    assert resp.status_code == 403, resp.text


def test_self_onboarding_respects_allow_self_signup(
    platform_signup_snapshot,
) -> None:
    client = _client()
    original = platform_signup_snapshot
    created_ids: list[UUID] = []
    founder = f"founder-{uuid4().hex[:6]}"
    try:
        with db.connect(admin=True) as conn:
            _restore_platform_signup_settings(
                conn, {**original, "allow_self_signup": False}
            )
        slug_off = _onb_slug()
        blocked = client.post(
            "/v1/onboarding/tenant",
            headers=_onboarding_headers(founder),
            json={"name": "Blocked Self Serve", "slug": slug_off},
        )
        assert blocked.status_code == 403, blocked.text

        with db.connect(admin=True) as conn:
            _restore_platform_signup_settings(
                conn, {**original, "allow_self_signup": True}
            )
        slug_on = _onb_slug()
        ok = client.post(
            "/v1/onboarding/tenant",
            headers=_onboarding_headers(founder),
            json={"name": "Self Serve Workspace", "slug": slug_on},
        )
        assert ok.status_code == 201, ok.text
        body = ok.json()
        tenant_id = _tenant_id_from_body(body)
        created_ids.append(tenant_id)
        assert body.get("slug") == slug_on
        assert body.get("auth0_org_id")

        expected = original["default_starter_tokens"]
        with db.connect(admin=True) as conn:
            _assert_clean_starter_org_graph(conn, tenant_id, slug_on)
            _assert_seed_grant_economics(conn, tenant_id, expected_tokens=expected)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select 1
                    from rbac_group_members m
                    join rbac_groups g on g.id = m.group_id
                    where m.tenant_id = %s
                      and m.user_id = %s
                      and g.slug = 'admins'
                    """,
                    (tenant_id, founder),
                )
                assert cur.fetchone() is not None
                cur.execute(
                    """
                    select status from tenant_users
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, founder),
                )
                tu = cur.fetchone()
                assert tu is not None
                assert tu["status"] == "active"
    finally:
        for tid in created_ids:
            _delete_test_tenant(tid)
        with db.connect(admin=True) as conn:
            _restore_platform_signup_settings(conn, original)


def test_rbac_users_delete_revokes_credentials_and_calls_auth0(
    platform_signup_snapshot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    staff = _staff_bo()
    tenant_id: UUID | None = None
    removed: list[tuple[str, str]] = []

    def _spy_remove(*, auth0_org_id: str, user_id: str, **kwargs: Any) -> None:
        removed.append((auth0_org_id, user_id))

    monkeypatch.setattr(auth0_mgmt, "remove_organization_member", _spy_remove)

    try:
        tenant_id, slug, _ = _create_ea_tenant(
            client,
            staff,
            initial_tokens=1000.0,
        )
        admin_h = _admin_headers(slug)
        groups = client.get("/v1/rbac/groups", headers=admin_h).json()["groups"]
        sales = next(g for g in groups if g["slug"] == "sales")
        member_id = f"member-{uuid4().hex[:8]}"
        member_email = f"{member_id}@example.test"
        _add_tenant_member(
            tenant_id,
            user_id=member_id,
            email=member_email,
            group_id=UUID(str(sales["id"])),
        )
        member_h = _user_headers(member_id, "sales", tenant_slug=slug)

        key_resp = client.post(
            "/v1/access/api-keys",
            headers=member_h,
            json={"name": f"pytest-member-{secrets.token_hex(3)}", "scope": "read_only"},
        )
        assert key_resp.status_code == 201, key_resp.text
        key_id = key_resp.json()["id"]

        oauth = _full_oauth_tokens(client, member_h, scope="read_write")

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select count(*)::int as n from mcp_oauth_grants
                    where tenant_id = %s and user_id = %s and revoked_at is null
                    """,
                    (tenant_id, member_id),
                )
                assert cur.fetchone()["n"] >= 1
                cur.execute(
                    """
                    select count(*)::int as n from api_keys
                    where tenant_id = %s and user_id = %s and revoked_at is null
                    """,
                    (tenant_id, member_id),
                )
                assert cur.fetchone()["n"] >= 1
                cur.execute(
                    "select auth0_org_id from tenants where id = %s",
                    (tenant_id,),
                )
                auth0_org_id = cur.fetchone()["auth0_org_id"]

        delete_resp = client.delete(f"/v1/rbac/users/{member_id}", headers=admin_h)
        assert delete_resp.status_code in (200, 204), delete_resp.text

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select count(*)::int as n
                    from rbac_group_members
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, member_id),
                )
                assert cur.fetchone()["n"] == 0
                cur.execute(
                    """
                    select count(*)::int as n from tenant_users
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, member_id),
                )
                assert cur.fetchone()["n"] == 0
                cur.execute(
                    """
                    select count(*)::int as n from mcp_oauth_grants
                    where tenant_id = %s and user_id = %s and revoked_at is null
                    """,
                    (tenant_id, member_id),
                )
                assert cur.fetchone()["n"] == 0
                cur.execute(
                    """
                    select count(*)::int as n from api_keys
                    where id = %s and revoked_at is null
                    """,
                    (UUID(str(key_id)),),
                )
                assert cur.fetchone()["n"] == 0

        assert auth0_org_id
        assert removed == [(auth0_org_id, member_id)]
        assert oauth  # exercised grant existed before revoke
    finally:
        if tenant_id is not None:
            _delete_test_tenant(tenant_id)


def test_rbac_users_and_invitations_admin_guards(
    platform_signup_snapshot,
) -> None:
    client = _client()
    staff = _staff_bo()
    tenant_id: UUID | None = None
    invitation_id: str | None = None
    try:
        tenant_id, slug, _ = _create_ea_tenant(client, staff)
        admin_h = _admin_headers(slug)
        sales_h = _user_headers("sales-only", "sales", tenant_slug=slug)
        groups = client.get("/v1/rbac/groups", headers=admin_h).json()["groups"]
        sales = next(g for g in groups if g["slug"] == "sales")
        _add_tenant_member(
            tenant_id,
            user_id="sales-only",
            email="sales-only@example.test",
            group_id=UUID(str(sales["id"])),
        )

        users = client.get("/v1/rbac/users", headers=admin_h)
        assert users.status_code == 200, users.text
        assert "users" in users.json()
        assert any(u.get("user_id") == "dev-admin" for u in users.json()["users"])

        forbidden_inv = client.post(
            "/v1/rbac/invitations",
            headers=sales_h,
            json={"email": "blocked@example.test"},
        )
        assert forbidden_inv.status_code == 403, forbidden_inv.text

        invite = client.post(
            "/v1/rbac/invitations",
            headers=admin_h,
            json={"email": f"invite-{slug}@example.test"},
        )
        assert invite.status_code == 201, invite.text
        invitation_id = str(invite.json().get("id") or invite.json().get("invitation_id"))

        listed = client.get("/v1/rbac/invitations", headers=admin_h)
        assert listed.status_code == 200, listed.text
        inv_rows = listed.json().get("invitations") or listed.json()
        if isinstance(inv_rows, dict):
            inv_rows = inv_rows.get("invitations", [])
        assert any(
            (row.get("email") or "").lower() == f"invite-{slug}@example.test".lower()
            for row in inv_rows
        )

        forbidden_revoke = client.delete(
            f"/v1/rbac/invitations/{invitation_id}",
            headers=sales_h,
        )
        assert forbidden_revoke.status_code == 403, forbidden_revoke.text

        revoked = client.delete(
            f"/v1/rbac/invitations/{invitation_id}",
            headers=admin_h,
        )
        assert revoked.status_code in (200, 204), revoked.text
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select status from tenant_invitations where id = %s",
                    (UUID(invitation_id),),
                )
                row = cur.fetchone()
        assert row is not None
        assert row["status"] == "revoked"

        forbidden_delete_user = client.delete(
            "/v1/rbac/users/dev-admin",
            headers=sales_h,
        )
        assert forbidden_delete_user.status_code == 403, forbidden_delete_user.text
    finally:
        if tenant_id is not None:
            _delete_test_tenant(tenant_id)


def test_rbac_last_admin_lockout_protection(
    platform_signup_snapshot,
) -> None:
    client = _client()
    staff = _staff_bo()
    tenant_id: UUID | None = None
    try:
        tenant_id, slug, _ = _create_ea_tenant(client, staff)
        admin_h = _admin_headers(slug)
        admins_id = _admins_group_id(client, admin_h)

        last_admin_delete = client.delete(
            "/v1/rbac/users/dev-admin",
            headers=admin_h,
        )
        assert last_admin_delete.status_code == 400, last_admin_delete.text

        clear_members = client.patch(
            f"/v1/rbac/groups/{admins_id}",
            headers=admin_h,
            json={"members": []},
        )
        assert clear_members.status_code == 400, clear_members.text

        demote_admins = client.patch(
            f"/v1/rbac/groups/{admins_id}",
            headers=admin_h,
            json={"is_tenant_admin": False},
        )
        assert demote_admins.status_code == 400, demote_admins.text

        delete_admins_group = client.delete(
            f"/v1/rbac/groups/{admins_id}",
            headers=admin_h,
        )
        assert delete_admins_group.status_code == 400, delete_admins_group.text
    finally:
        if tenant_id is not None:
            _delete_test_tenant(tenant_id)


def test_rbac_group_idp_group_name_trim_and_clear(
    platform_signup_snapshot,
) -> None:
    client = _client()
    staff = _staff_bo()
    tenant_id: UUID | None = None
    extra_group_id: str | None = None
    try:
        tenant_id, slug, _ = _create_ea_tenant(client, staff)
        admin_h = _admin_headers(slug)
        created = client.post(
            "/v1/rbac/groups",
            headers=admin_h,
            json={
                "slug": "okta-mapped",
                "name": "Okta Mapped",
                "description": "IdP mapping test",
            },
        )
        assert created.status_code == 201, created.text
        extra_group_id = str(created.json()["id"])

        trimmed = client.patch(
            f"/v1/rbac/groups/{extra_group_id}",
            headers=admin_h,
            json={"idp_group_name": "  okta-sales  "},
        )
        assert trimmed.status_code == 200, trimmed.text
        assert trimmed.json().get("idp_group_name") == "okta-sales"

        cleared_empty = client.patch(
            f"/v1/rbac/groups/{extra_group_id}",
            headers=admin_h,
            json={"idp_group_name": ""},
        )
        assert cleared_empty.status_code == 200, cleared_empty.text
        assert cleared_empty.json().get("idp_group_name") is None

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select idp_group_name from rbac_groups where id = %s",
                    (UUID(extra_group_id),),
                )
                assert cur.fetchone()["idp_group_name"] is None

        cleared_null = client.patch(
            f"/v1/rbac/groups/{extra_group_id}",
            headers=admin_h,
            json={"idp_group_name": None},
        )
        assert cleared_null.status_code == 200, cleared_null.text
        assert cleared_null.json().get("idp_group_name") is None
    finally:
        if tenant_id is not None:
            _delete_test_tenant(tenant_id)


def test_rbac_sso_connections_crud_and_tenant_isolation(
    platform_signup_snapshot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    staff = _staff_bo()
    tenant_a_id: UUID | None = None
    tenant_b_id: UUID | None = None
    conn_id: str | None = None

    def _fake_create(**kwargs: Any) -> dict[str, Any]:
        return {
            "auth0_connection_id": f"con_{uuid4().hex[:8]}",
            "status": "pending_setup",
            "ticket_url": f"https://auth.test/tickets/{uuid4().hex[:8]}",
        }

    monkeypatch.setattr(
        auth0_mgmt,
        "create_enterprise_sso_connection",
        lambda **kwargs: _fake_create(**kwargs),
    )
    monkeypatch.setattr(
        auth0_mgmt,
        "update_enterprise_sso_connection",
        lambda **kwargs: None,
    )
    monkeypatch.setattr(
        auth0_mgmt,
        "delete_enterprise_sso_connection",
        lambda **kwargs: None,
    )

    try:
        tenant_a_id, slug_a, _ = _create_ea_tenant(client, staff)
        tenant_b_id, slug_b, _ = _create_ea_tenant(client, staff)
        admin_a = _admin_headers(slug_a)
        admin_b = _admin_headers(slug_b)
        sales_b = _user_headers("sso-sales", "sales", tenant_slug=slug_b)
        with db.connect(admin=True) as conn:
            groups = client.get("/v1/rbac/groups", headers=admin_b).json()["groups"]
            sales = next(g for g in groups if g["slug"] == "sales")
            _add_tenant_member(
                tenant_b_id,
                user_id="sso-sales",
                email="sso-sales@example.test",
                group_id=UUID(str(sales["id"])),
            )

        forbidden = client.post(
            "/v1/rbac/sso-connections",
            headers=sales_b,
            json={
                "name": f"sso-{slug_b}",
                "display_name": "Blocked SSO",
                "strategy": "okta",
                "domains": ["example.com"],
            },
        )
        assert forbidden.status_code == 403, forbidden.text

        created = client.post(
            "/v1/rbac/sso-connections",
            headers=admin_a,
            json={
                "name": f"sso-{slug_a}",
                "display_name": "Tenant A SSO",
                "strategy": "okta",
                "domains": ["a.example.com"],
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        conn_id = str(body.get("id") or body.get("connection_id"))
        assert body.get("ticket_url")

        listed_a = client.get("/v1/rbac/sso-connections", headers=admin_a)
        assert listed_a.status_code == 200, listed_a.text
        data_a = listed_a.json()
        rows_a = (
            data_a["connections"]
            if "connections" in data_a
            else data_a.get("sso_connections")
        )
        if rows_a is None and isinstance(data_a, list):
            rows_a = data_a
        assert rows_a is not None
        assert any(str(r.get("id")) == conn_id for r in rows_a)

        listed_b = client.get("/v1/rbac/sso-connections", headers=admin_b)
        assert listed_b.status_code == 200, listed_b.text
        data_b = listed_b.json()
        rows_b = (
            data_b["connections"]
            if "connections" in data_b
            else data_b.get("sso_connections")
        )
        if rows_b is None and isinstance(data_b, list):
            rows_b = data_b
        assert rows_b is not None
        assert not any(str(r.get("id")) == conn_id for r in rows_b)

        renamed = client.patch(
            f"/v1/rbac/sso-connections/{conn_id}",
            headers=admin_a,
            json={"display_name": "Acme Okta Renamed"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["display_name"] == "Acme Okta Renamed"
        assert renamed.json()["status"] == "pending_setup"

        patched = client.patch(
            f"/v1/rbac/sso-connections/{conn_id}",
            headers=admin_a,
            json={"status": "active"},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["status"] == "active"

        deleted = client.delete(
            f"/v1/rbac/sso-connections/{conn_id}",
            headers=admin_a,
        )
        assert deleted.status_code in (200, 204), deleted.text

        with db.connect(tenant_id=tenant_b_id) as conn:
            with conn.cursor() as cur:
                cur.execute("select id from tenant_sso_connections")
                assert cur.fetchall() == []
    finally:
        for tid in (tenant_a_id, tenant_b_id):
            if tid is not None:
                _delete_test_tenant(tid)


def test_rbac_invitations_cross_tenant_rls(
    platform_signup_snapshot,
) -> None:
    client = _client()
    staff = _staff_bo()
    tenant_a_id: UUID | None = None
    tenant_b_id: UUID | None = None
    invitation_a_id = uuid7()
    try:
        tenant_a_id, slug_a, _ = _create_ea_tenant(client, staff)
        tenant_b_id, slug_b, _ = _create_ea_tenant(client, staff)
        admin_b = _admin_headers(slug_b)

        with db.connect(admin=True) as admin:
            with admin.cursor() as cur:
                cur.execute(
                    """
                    insert into tenant_invitations (
                      id, tenant_id, email, invited_by, status, expires_at
                    ) values (%s, %s, %s, %s, 'pending', now() + interval '7 days')
                    """,
                    (
                        invitation_a_id,
                        tenant_a_id,
                        f"hidden-{slug_a}@example.test",
                        STAFF_EMAIL,
                    ),
                )
            admin.commit()

        listed_b = client.get("/v1/rbac/invitations", headers=admin_b)
        assert listed_b.status_code == 200, listed_b.text
        data_b = listed_b.json()
        inv_rows = (
            data_b["invitations"]
            if "invitations" in data_b
            else data_b.get("invitations")
        )
        if inv_rows is None:
            inv_rows = []
        assert not any(str(row.get("id")) == str(invitation_a_id) for row in inv_rows)

        with db.connect(tenant_id=tenant_b_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "select id from tenant_invitations where id = %s",
                    (invitation_a_id,),
                )
                assert cur.fetchone() is None
    finally:
        for tid in (tenant_a_id, tenant_b_id):
            if tid is not None:
                _delete_test_tenant(tid)