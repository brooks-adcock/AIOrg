"""Database schema, SECURITY DEFINER RPC, and RLS tests for Auth0 multi-tenancy."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from aiorg import db
from aiorg.uuid7 import uuid7

STAFF_EMAIL = "brooks@ceptionlabs.ai"


def _unique_slug() -> str:
    return f"test-auth0-{uuid4().hex[:8]}"


def _snapshot_platform_signup_settings(conn) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select default_starter_tokens, allow_self_signup
            from platform_billing_settings
            where id = true
            """
        )
        row = cur.fetchone()
    assert row is not None
    return {
        "default_starter_tokens": Decimal(str(row["default_starter_tokens"])),
        "allow_self_signup": bool(row["allow_self_signup"]),
    }


def _restore_platform_signup_settings(conn, snapshot: dict[str, Any]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            update platform_billing_settings
            set default_starter_tokens = %s,
                allow_self_signup = %s
            where id = true
            """,
            (snapshot["default_starter_tokens"], snapshot["allow_self_signup"]),
        )
    conn.commit()


@pytest.fixture
def platform_signup_snapshot():
    with db.connect(admin=True) as conn:
        snapshot = _snapshot_platform_signup_settings(conn)
    try:
        yield snapshot
    finally:
        with db.connect(admin=True) as conn:
            _restore_platform_signup_settings(conn, snapshot)


def _purge_tenant(admin_conn, tenant_id: UUID) -> None:
    with admin_conn.cursor() as cur:
        cur.execute("select backoffice_mark_tenant_purged(%s)", (tenant_id,))
    admin_conn.commit()
    with admin_conn.cursor() as cur:
        cur.execute("delete from tenants where id = %s", (tenant_id,))
    admin_conn.commit()


def _create_tenant_via_rpc(
    conn,
    *,
    tenant_id: UUID | None = None,
    slug: str | None = None,
    name: str = "Auth0 Test Tenant",
    auth0_org_id: str | None = None,
) -> dict[str, Any]:
    tenant_id = tenant_id or uuid7()
    slug = slug or _unique_slug()
    auth0_org_id = auth0_org_id or f"org_local_{slug}"
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from backoffice_create_tenant(%s, %s, %s, %s)
            """,
            (tenant_id, slug, name, auth0_org_id),
        )
        row = cur.fetchone()
    conn.commit()
    assert row is not None
    return dict(row)


@pytest.fixture
def disposable_tenant():
    tenant_id: UUID | None = None
    with db.connect() as conn:
        row = _create_tenant_via_rpc(conn)
        tenant_id = row["id"]
    try:
        yield row
    finally:
        if tenant_id is not None:
            with db.connect(admin=True) as admin:
                _purge_tenant(admin, tenant_id)


class TestAuth0DatabaseRpcs:
    def test_platform_billing_settings_defaults(self, platform_signup_snapshot) -> None:
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select default_starter_tokens, allow_self_signup
                    from platform_billing_settings
                    where id = true
                    """
                )
                row = cur.fetchone()
            assert row is not None
            assert Decimal(str(row["default_starter_tokens"])) >= 0
            assert row["allow_self_signup"] in (True, False)

    def test_tenants_auth0_org_id_unique_when_non_null(self, platform_signup_snapshot) -> None:
        slug_a = _unique_slug()
        slug_b = _unique_slug()
        org_id = f"org_dup_{uuid4().hex[:10]}"
        id_a = uuid7()
        id_b = uuid7()
        try:
            with db.connect() as conn:
                _create_tenant_via_rpc(
                    conn, tenant_id=id_a, slug=slug_a, auth0_org_id=org_id
                )
            with db.connect() as conn:
                with conn.cursor() as cur:
                    with pytest.raises(Exception):
                        cur.execute(
                            """
                            select *
                            from backoffice_create_tenant(%s, %s, %s, %s)
                            """,
                            (id_b, slug_b, "Dup Org", org_id),
                        )
                        conn.commit()
                conn.rollback()
        finally:
            with db.connect(admin=True) as admin:
                for tid in (id_a, id_b):
                    with admin.cursor() as cur:
                        cur.execute("select id from tenants where id = %s", (tid,))
                        if cur.fetchone():
                            _purge_tenant(admin, tid)

    def test_resolve_and_set_tenant_auth0_org_id(self, platform_signup_snapshot) -> None:
        slug = _unique_slug()
        tenant_id = uuid7()
        org_initial = f"org_initial_{uuid4().hex[:8]}"
        org_updated = f"org_updated_{uuid4().hex[:8]}"
        try:
            with db.connect() as conn:
                created = _create_tenant_via_rpc(
                    conn, tenant_id=tenant_id, slug=slug, auth0_org_id=org_initial
                )
                assert created["auth0_org_id"] == org_initial
            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "select * from resolve_tenant_by_auth0_org_id(%s)",
                        (org_initial,),
                    )
                    resolved = cur.fetchone()
                assert resolved is not None
                assert resolved["id"] == tenant_id
                assert resolved["slug"] == slug
                with conn.cursor() as cur:
                    cur.execute(
                        "select set_tenant_auth0_org_id(%s, %s)",
                        (tenant_id, org_updated),
                    )
                conn.commit()
                with conn.cursor() as cur:
                    cur.execute(
                        "select * from resolve_tenant_by_auth0_org_id(%s)",
                        (org_updated,),
                    )
                    resolved2 = cur.fetchone()
                assert resolved2 is not None
                assert resolved2["id"] == tenant_id
        finally:
            with db.connect(admin=True) as admin:
                _purge_tenant(admin, tenant_id)

    def test_public_and_backoffice_signup_settings_round_trip(
        self, platform_signup_snapshot
    ) -> None:
        original = platform_signup_snapshot
        new_tokens = Decimal("2500000.50")
        try:
            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("select * from get_public_signup_settings()")
                    public_row = cur.fetchone()
                    cur.execute("select * from backoffice_get_signup_settings()")
                    backoffice_row = cur.fetchone()
                assert public_row is not None
                assert backoffice_row is not None
                assert public_row["allow_self_signup"] == backoffice_row[
                    "allow_self_signup"
                ]
                assert Decimal(str(public_row["default_starter_tokens"])) == Decimal(
                    str(backoffice_row["default_starter_tokens"])
                )
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select *
                        from backoffice_update_signup_settings(%s, %s, %s)
                        """,
                        (new_tokens, True, STAFF_EMAIL),
                    )
                    updated = cur.fetchone()
                conn.commit()
                assert updated is not None
                assert Decimal(str(updated["default_starter_tokens"])) == new_tokens
                assert updated["allow_self_signup"] is True
                assert updated["updated_by"] == STAFF_EMAIL
                with conn.cursor() as cur:
                    cur.execute("select * from get_public_signup_settings()")
                    public_after = cur.fetchone()
                assert public_after is not None
                assert public_after["allow_self_signup"] is True
                assert Decimal(str(public_after["default_starter_tokens"])) == new_tokens
        finally:
            with db.connect(admin=True) as conn:
                _restore_platform_signup_settings(conn, original)

    def test_backoffice_create_tenant_shape(self, platform_signup_snapshot) -> None:
        tenant_id = uuid7()
        slug = _unique_slug()
        org_id = f"org_bo_{uuid4().hex[:8]}"
        try:
            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select *
                        from backoffice_create_tenant(%s, %s, %s, %s)
                        """,
                        (tenant_id, slug, "Backoffice Created", org_id),
                    )
                    row = cur.fetchone()
                conn.commit()
            assert row is not None
            assert row["id"] == tenant_id
            assert row["slug"] == slug
            assert row["status"] == "active"
            assert row["auth0_org_id"] == org_id
            assert Decimal(str(row["token_balance"])) == Decimal("0")
            assert row["created_at"] is not None
        finally:
            with db.connect(admin=True) as admin:
                _purge_tenant(admin, tenant_id)

    def test_create_self_serve_tenant_respects_allow_self_signup(
        self, platform_signup_snapshot
    ) -> None:
        original = platform_signup_snapshot
        tenant_disabled = uuid7()
        tenant_enabled = uuid7()
        slug_disabled = _unique_slug()
        slug_enabled = _unique_slug()
        try:
            with db.connect(admin=True) as conn:
                _restore_platform_signup_settings(
                    conn,
                    {**original, "allow_self_signup": False},
                )
            with db.connect() as conn:
                with conn.cursor() as cur:
                    with pytest.raises(Exception) as exc_info:
                        cur.execute(
                            """
                            select *
                            from create_self_serve_tenant(%s, %s, %s, %s)
                            """,
                            (
                                tenant_disabled,
                                slug_disabled,
                                "Self Serve Off",
                                f"org_ss_off_{uuid4().hex[:6]}",
                            ),
                        )
                    conn.rollback()
                assert "self_signup_disabled" in str(exc_info.value).lower()

            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select *
                        from backoffice_update_signup_settings(%s, %s, %s)
                        """,
                        (original["default_starter_tokens"], True, STAFF_EMAIL),
                    )
                conn.commit()
            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select *
                        from create_self_serve_tenant(%s, %s, %s, %s)
                        """,
                        (
                            tenant_enabled,
                            slug_enabled,
                            "Self Serve On",
                            f"org_ss_on_{uuid4().hex[:6]}",
                        ),
                    )
                    row = cur.fetchone()
                conn.commit()
            assert row is not None
            assert row["slug"] == slug_enabled
            assert row["status"] == "active"
        finally:
            with db.connect(admin=True) as admin:
                _restore_platform_signup_settings(admin, original)
                for tid in (tenant_disabled, tenant_enabled):
                    with admin.cursor() as cur:
                        cur.execute("select id from tenants where id = %s", (tid,))
                        if cur.fetchone():
                            _purge_tenant(admin, tid)

    def test_grant_tenant_starter_tokens_and_idempotency(
        self, disposable_tenant, platform_signup_snapshot
    ) -> None:
        tenant_id = disposable_tenant["id"]
        ledger_id = uuid7()
        amount = Decimal("1500000.25")
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select *
                    from grant_tenant_starter_tokens(%s, %s, %s, %s, %s)
                    """,
                    (
                        tenant_id,
                        amount,
                        ledger_id,
                        "pytest-actor",
                        "starter grant test",
                    ),
                )
                first = cur.fetchone()
            conn.commit()
        assert first is not None
        assert Decimal(str(first["token_balance"])) == amount
        assert first["ledger_entry_id"] == ledger_id

        with db.connect(admin=True) as admin:
            with admin.cursor() as cur:
                cur.execute(
                    """
                    select count(*)::int as n
                    from billing_ledger_entries
                    where id = %s and entry_type = 'seed_grant'
                    """,
                    (ledger_id,),
                )
                seed_count = cur.fetchone()["n"]
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select *
                    from grant_tenant_starter_tokens(%s, %s, %s, %s, %s)
                    """,
                    (
                        tenant_id,
                        amount,
                        ledger_id,
                        "pytest-actor",
                        "starter grant retry",
                    ),
                )
                second = cur.fetchone()
            conn.commit()
        assert seed_count == 1
        assert second is not None
        assert Decimal(str(second["token_balance"])) == amount

    def test_backoffice_list_and_detail_include_auth0_org_id(
        self, disposable_tenant, platform_signup_snapshot
    ) -> None:
        tenant_id = disposable_tenant["id"]
        expected_org = disposable_tenant["auth0_org_id"]
        with db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute("select backoffice_list_tenants() as tenants")
                list_row = cur.fetchone()
                cur.execute(
                    "select backoffice_get_tenant_detail(%s) as detail",
                    (tenant_id,),
                )
                detail_row = cur.fetchone()
        tenants_json = list_row["tenants"] if list_row else []
        detail = detail_row["detail"] if detail_row else None
        match = next(
            (t for t in tenants_json if t.get("tenant_id") == str(tenant_id)),
            None,
        )
        assert match is not None
        assert match.get("auth0_org_id") == expected_org
        assert detail is not None
        assert detail.get("auth0_org_id") == expected_org

    def test_backoffice_mark_tenant_purged(self, platform_signup_snapshot) -> None:
        tenant_id = uuid7()
        slug = _unique_slug()
        user_id = f"auth0|{uuid4().hex}"
        invitation_id = uuid7()
        sso_id = uuid7()
        try:
            with db.connect() as conn:
                _create_tenant_via_rpc(
                    conn,
                    tenant_id=tenant_id,
                    slug=slug,
                    auth0_org_id=f"org_purge_{uuid4().hex[:8]}",
                )
            with db.connect(admin=True) as admin:
                with admin.cursor() as cur:
                    cur.execute(
                        """
                        insert into tenant_users (
                          tenant_id, user_id, email, display_name, status
                        ) values (%s, %s, %s, %s, 'active')
                        """,
                        (tenant_id, user_id, f"{slug}@example.com", "Purge User"),
                    )
                    cur.execute(
                        """
                        insert into tenant_invitations (
                          id, tenant_id, email, invited_by, status, expires_at
                        ) values (%s, %s, %s, %s, 'pending', now() + interval '7 days')
                        """,
                        (
                            invitation_id,
                            tenant_id,
                            f"invite-{slug}@example.com",
                            STAFF_EMAIL,
                        ),
                    )
                    cur.execute(
                        """
                        insert into tenant_sso_connections (
                          id, tenant_id, name, display_name, strategy, status, domains, created_by
                        ) values (%s, %s, %s, %s, 'okta', 'pending_setup', %s, %s)
                        """,
                        (
                            sso_id,
                            tenant_id,
                            f"sso-{slug}",
                            "SSO Purge Test",
                            ["example.com"],
                            STAFF_EMAIL,
                        ),
                    )
                admin.commit()
            with db.connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "select backoffice_mark_tenant_purged(%s)", (tenant_id,)
                    )
                conn.commit()
            with db.connect(admin=True) as admin:
                with admin.cursor() as cur:
                    for table in (
                        "tenant_users",
                        "tenant_invitations",
                        "tenant_sso_connections",
                    ):
                        cur.execute(
                            f"select count(*)::int as n from {table} where tenant_id = %s",
                            (tenant_id,),
                        )
                        assert cur.fetchone()["n"] == 0
                    cur.execute(
                        "select auth0_org_id, status from tenants where id = %s",
                        (tenant_id,),
                    )
                    tenant_row = cur.fetchone()
                assert tenant_row is not None
                assert tenant_row["auth0_org_id"] is None
                assert tenant_row["status"] == "purged"
                _purge_tenant(admin, tenant_id)
        except Exception:
            with db.connect(admin=True) as admin:
                with admin.cursor() as cur:
                    cur.execute("select id from tenants where id = %s", (tenant_id,))
                    if cur.fetchone():
                        _purge_tenant(admin, tenant_id)
            raise


class TestAuth0RowLevelSecurity:
    def _two_tenants(self) -> tuple[UUID, UUID, str, str]:
        id_a = uuid7()
        id_b = uuid7()
        slug_a = _unique_slug()
        slug_b = _unique_slug()
        with db.connect() as conn:
            _create_tenant_via_rpc(conn, tenant_id=id_a, slug=slug_a)
            _create_tenant_via_rpc(conn, tenant_id=id_b, slug=slug_b)
        return id_a, id_b, slug_a, slug_b

    def test_rls_tenant_users_isolation(self, platform_signup_snapshot) -> None:
        id_a, id_b, slug_a, slug_b = self._two_tenants()
        user_a = f"auth0|a-{uuid4().hex[:6]}"
        user_b = f"auth0|b-{uuid4().hex[:6]}"
        try:
            with db.connect(admin=True) as admin:
                with admin.cursor() as cur:
                    cur.execute(
                        """
                        insert into tenant_users (
                          tenant_id, user_id, email, display_name, status
                        ) values
                          (%s, %s, %s, %s, 'active'),
                          (%s, %s, %s, %s, 'active')
                        """,
                        (
                            id_a,
                            user_a,
                            f"{slug_a}@example.com",
                            "User A",
                            id_b,
                            user_b,
                            f"{slug_b}@example.com",
                            "User B",
                        ),
                    )
                admin.commit()
            with db.connect(tenant_id=id_a) as conn:
                with conn.cursor() as cur:
                    cur.execute("select user_id, tenant_id from tenant_users")
                    rows = cur.fetchall()
            assert len(rows) == 1
            assert rows[0]["user_id"] == user_a
            assert rows[0]["tenant_id"] == id_a
        finally:
            with db.connect(admin=True) as admin:
                for tid in (id_a, id_b):
                    _purge_tenant(admin, tid)

    def test_rls_tenant_invitations_isolation(self, platform_signup_snapshot) -> None:
        id_a, id_b, slug_a, slug_b = self._two_tenants()
        inv_a = uuid7()
        inv_b = uuid7()
        try:
            with db.connect(admin=True) as admin:
                with admin.cursor() as cur:
                    cur.execute(
                        """
                        insert into tenant_invitations (
                          id, tenant_id, email, invited_by, status, expires_at
                        ) values
                          (%s, %s, %s, %s, 'pending', now() + interval '1 day'),
                          (%s, %s, %s, %s, 'pending', now() + interval '1 day')
                        """,
                        (
                            inv_a,
                            id_a,
                            f"inv-a-{slug_a}@example.com",
                            STAFF_EMAIL,
                            inv_b,
                            id_b,
                            f"inv-b-{slug_b}@example.com",
                            STAFF_EMAIL,
                        ),
                    )
                admin.commit()
            with db.connect(tenant_id=id_a) as conn:
                with conn.cursor() as cur:
                    cur.execute("select id, tenant_id from tenant_invitations")
                    rows = cur.fetchall()
                    cur.execute(
                        "select id from tenant_invitations where id = %s",
                        (inv_b,),
                    )
                    cross = cur.fetchone()
            assert len(rows) == 1
            assert rows[0]["id"] == inv_a
            assert cross is None
        finally:
            with db.connect(admin=True) as admin:
                for tid in (id_a, id_b):
                    _purge_tenant(admin, tid)

    def test_rls_tenant_sso_connections_isolation(
        self, platform_signup_snapshot
    ) -> None:
        id_a, id_b, slug_a, slug_b = self._two_tenants()
        sso_a = uuid7()
        sso_b = uuid7()
        try:
            with db.connect(admin=True) as admin:
                with admin.cursor() as cur:
                    cur.execute(
                        """
                        insert into tenant_sso_connections (
                          id, tenant_id, name, display_name, strategy, status, domains, created_by
                        ) values
                          (%s, %s, %s, %s, 'okta', 'active', %s, %s),
                          (%s, %s, %s, %s, 'okta', 'active', %s, %s)
                        """,
                        (
                            sso_a,
                            id_a,
                            f"sso-a-{slug_a}",
                            "SSO A",
                            ["a.example.com"],
                            STAFF_EMAIL,
                            sso_b,
                            id_b,
                            f"sso-b-{slug_b}",
                            "SSO B",
                            ["b.example.com"],
                            STAFF_EMAIL,
                        ),
                    )
                admin.commit()
            with db.connect(tenant_id=id_a) as conn:
                with conn.cursor() as cur:
                    cur.execute("select id, tenant_id from tenant_sso_connections")
                    rows = cur.fetchall()
            assert len(rows) == 1
            assert rows[0]["id"] == sso_a
        finally:
            with db.connect(admin=True) as admin:
                for tid in (id_a, id_b):
                    _purge_tenant(admin, tid)
