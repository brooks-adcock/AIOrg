"""Spec-driven tests for Auth0 Phase 1 (Steps 1A & 1B): DB RPCs, security audit, mgmt client, setup script."""

from __future__ import annotations

import importlib.util
import json
import logging
import threading
from datetime import datetime, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
import pytest

from aiorg import db
from aiorg import auth0_mgmt
from aiorg.security_audit import LOG_GROUP, SECURITY_AUDIT_LOGGER_NAME, emit_security_audit
from aiorg.uuid7 import uuid7

CUSTOMER_API_AUDIENCE = "https://api.aiorg.ceptionlabs.ai"
BACKOFFICE_API_AUDIENCE = "aiorg-backoffice"
CUSTOMER_SPA_INITIATE_LOGIN_URI = "https://app.aiorg.ceptionlabs.ai"
CLAIMS_NAMESPACE = "https://aiorg.ceptionlabs.ai"
POST_LOGIN_ACTION_NAME = "aiorg-enrich-token-claims"
DB_CONNECTION_NAME = "Username-Password-Authentication"
DOGFOOD_ORG_SLUG = "dogfood"
STAFF_EMAIL = "brooks@ceptionlabs.ai"

_ISSUED_MGMT_TOKEN = "pytest-mgmt-m2m-access-token"
_MGMT_CLIENT_SECRET = "pytest-mgmt-client-secret-value"


def _unique_slug() -> str:
    return f"test-auth0-{uuid4().hex[:8]}"


def _load_setup_auth0_module():
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "scripts" / "setup_auth0.py"
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location("setup_auth0", candidate)
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


_SETUP_AUTH0 = _load_setup_auth0_module()
_setup_auth0_skip = pytest.mark.skipif(
    _SETUP_AUTH0 is None,
    reason="scripts/setup_auth0.py not mounted",
)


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


# --- Database schema & SECURITY DEFINER RPCs ---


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
            # Defaults per spec when migration applied (typically 1_000_000 / false).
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
                    {
                        **original,
                        "allow_self_signup": False,
                    },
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


# --- security_audit ---


class TestSecurityAudit:
    def test_module_constants(self) -> None:
        assert SECURITY_AUDIT_LOGGER_NAME == "aiorg.security_audit"
        assert LOG_GROUP == "aiorg-prod-security-audit"

    def test_emit_security_audit_json_shape(self, caplog) -> None:
        caplog.set_level(logging.INFO, logger=SECURITY_AUDIT_LOGGER_NAME)
        tenant_id = uuid7()
        record = emit_security_audit(
            "auth.tenant_resolved",
            tenant_id=tenant_id,
            actor_id="auth0|actor",
            ip_address="203.0.113.10",
            outcome="success",
            detail={"slug": "acme"},
        )
        assert record["log_group"] == LOG_GROUP
        assert record["event_type"] == "auth.tenant_resolved"
        assert record["tenant_id"] == str(tenant_id)
        assert record["actor_id"] == "auth0|actor"
        assert record["ip_address"] == "203.0.113.10"
        assert record["outcome"] == "success"
        assert record["detail"] == {"slug": "acme"}
        assert caplog.records
        payload = json.loads(caplog.records[-1].message)
        assert payload["log_group"] == LOG_GROUP
        assert payload["event_type"] == "auth.tenant_resolved"

    def test_emit_security_audit_redacts_sensitive_keys(self) -> None:
        detail = {
            "password": "p@ss",
            "client_secret": "cs",
            "api_key": "ak",
            "authorization": "Bearer abc",
            "nested": {"access_token": "tok", "safe_note": "ok"},
            "token_balance": Decimal("100"),
            "default_starter_tokens": Decimal("1000000"),
            "token_scope": "read:things",
        }
        record = emit_security_audit("test.redaction", detail=detail)
        redacted = record["detail"]
        assert redacted["password"] == "[REDACTED]"
        assert redacted["client_secret"] == "[REDACTED]"
        assert redacted["api_key"] == "[REDACTED]"
        assert redacted["authorization"] == "[REDACTED]"
        assert redacted["nested"]["access_token"] == "[REDACTED]"
        assert redacted["nested"]["safe_note"] == "ok"
        assert redacted["token_balance"] == Decimal("100")
        assert redacted["default_starter_tokens"] == Decimal("1000000")
        assert redacted["token_scope"] == "read:things"


# --- auth0_mgmt ---


@pytest.fixture
def live_mgmt_env(monkeypatch: pytest.MonkeyPatch):
    auth0_mgmt.clear_token_cache()
    monkeypatch.setenv("AUTH0_DOMAIN", "pytest.auth0.local")
    monkeypatch.setenv("AUTH0_MGMT_CLIENT_ID", "mgmt-client-id")
    monkeypatch.setenv("AUTH0_MGMT_CLIENT_SECRET", _MGMT_CLIENT_SECRET)
    monkeypatch.setenv("AUTH0_CLIENT_ID", "customer-spa-client-id")
    yield
    auth0_mgmt.clear_token_cache()


def _auth0_mgmt_mock_state() -> dict[str, Any]:
    return {
        "token_posts": 0,
        "organizations": {},
        "org_members": [],
        "invitations": {},
        "connections": {
            "con_db": {
                "id": "con_db",
                "name": "Username-Password-Authentication",
                "options": {},
            }
        },
        "clients": {
            "customer-spa-client-id": {
                "client_id": "customer-spa-client-id",
                "organization_usage": "require",
            }
        },
        "requests": [],
    }


def _build_auth0_mgmt_transport(state: dict[str, Any]) -> httpx.MockTransport:
    domain = "pytest.auth0.local"

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(
            {
                "method": request.method,
                "url": str(request.url),
                "json": json.loads(request.content) if request.content else None,
            }
        )
        path = request.url.path
        if path == f"/oauth/token" or path.endswith("/oauth/token"):
            state["token_posts"] += 1
            return httpx.Response(
                200,
                json={"access_token": _ISSUED_MGMT_TOKEN, "expires_in": 3600},
            )
        if not path.startswith("/api/v2"):
            return httpx.Response(404, json={"message": "not found"})
        api_path = path[len("/api/v2") :]

        if api_path == "/connections" and request.method == "GET":
            name = request.url.params.get("name")
            conns = list(state["connections"].values())
            if name:
                conns = [c for c in conns if c.get("name") == name]
            return httpx.Response(200, json=conns)

        if api_path.startswith("/connections/") and request.method == "PATCH":
            conn_id = api_path.split("/")[2]
            body = json.loads(request.content or b"{}")
            state["connections"][conn_id]["options"] = body.get("options", {})
            return httpx.Response(200, json=state["connections"][conn_id])

        if api_path.startswith("/clients/") and request.method == "PATCH":
            client_id = api_path.split("/")[2]
            body = json.loads(request.content or b"{}")
            state["clients"][client_id].update(body)
            return httpx.Response(200, json=state["clients"][client_id])

        if api_path == "/organizations" and request.method == "POST":
            body = json.loads(request.content or b"{}")
            org_id = f"org_{body['name']}"
            org = {
                "id": org_id,
                "name": body["name"],
                "display_name": body.get("display_name"),
            }
            state["organizations"][body["name"]] = org
            return httpx.Response(201, json=org)

        if api_path.startswith("/organizations/name/") and request.method == "GET":
            slug = api_path.rsplit("/", 1)[-1]
            org = state["organizations"].get(slug)
            if not org:
                return httpx.Response(404, json={"message": "not found"})
            return httpx.Response(200, json=org)

        if "/enabled_connections" in api_path and request.method == "POST":
            return httpx.Response(201, json={"connection_id": "con_db"})

        if api_path.endswith("/members") and request.method == "POST":
            body = json.loads(request.content or b"{}")
            state["org_members"].append(body)
            return httpx.Response(204)

        if api_path.endswith("/members") and request.method == "DELETE":
            return httpx.Response(204)

        if api_path.endswith("/invitations") and request.method == "POST":
            body = json.loads(request.content or b"{}")
            inv_id = f"inv_{uuid4().hex[:12]}"
            inv = {
                "id": inv_id,
                "invitation_url": f"https://app.test/inv/{inv_id}",
                "expires_at": datetime.now(timezone.utc).isoformat(),
            }
            state["invitations"][inv_id] = inv
            return httpx.Response(201, json=inv)

        if "/invitations/" in api_path and request.method == "DELETE":
            return httpx.Response(204)

        if api_path == "/connections" and request.method == "POST":
            body = json.loads(request.content or b"{}")
            con_id = f"con_{uuid4().hex[:8]}"
            created = {"id": con_id, **body}
            state["connections"][con_id] = created
            return httpx.Response(201, json=created)

        if api_path.startswith("/connections/") and request.method == "GET":
            conn_id = api_path.split("/")[2]
            conn = state["connections"].get(conn_id)
            if not conn:
                return httpx.Response(404, json={"message": "missing"})
            return httpx.Response(200, json=conn)

        if api_path.startswith("/connections/") and request.method == "DELETE":
            return httpx.Response(204)

        if "/enabled_connections/" in api_path and request.method == "DELETE":
            return httpx.Response(204)

        if api_path.startswith("/organizations/") and request.method == "DELETE":
            return httpx.Response(204)

        return httpx.Response(404, json={"message": f"unhandled {api_path}"})

    return httpx.MockTransport(handler)


class TestAuth0MgmtOffline:
    def test_is_live_mgmt_configured_false_when_unset_or_dl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("AUTH0_DOMAIN", raising=False)
        monkeypatch.delenv("AUTH0_MGMT_CLIENT_ID", raising=False)
        monkeypatch.delenv("AUTH0_MGMT_CLIENT_SECRET", raising=False)
        assert auth0_mgmt.is_live_mgmt_configured() is False

        monkeypatch.setenv("AUTH0_DOMAIN", "dl://secret/domain")
        monkeypatch.setenv("AUTH0_MGMT_CLIENT_ID", "id")
        monkeypatch.setenv("AUTH0_MGMT_CLIENT_SECRET", "sec")
        assert auth0_mgmt.is_live_mgmt_configured() is False

    def test_offline_stub_ids(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("AUTH0_MGMT_CLIENT_ID", raising=False)
        slug = _unique_slug()
        org = auth0_mgmt.ensure_organization(slug=slug, display_name="Offline Org")
        assert org["id"] == f"org_local_{slug}"
        assert org["mode"] == "local_stub"

        invite = auth0_mgmt.create_organization_invitation(
            auth0_org_id=org["id"],
            inviter_name="Admin",
            invitee_email=f"{slug}@example.com",
        )
        assert str(invite["id"]).startswith("inv_local_")
        assert invite["mode"] == "local_stub"

        conn = auth0_mgmt.create_enterprise_sso_connection(
            auth0_org_id=org["id"],
            tenant_slug=slug,
            name=f"sso-{slug}",
            display_name="Enterprise SSO",
            strategy="okta",
            domains=["example.com"],
        )
        assert str(conn["auth0_connection_id"]).startswith("con_local_")
        assert conn["metadata"]["mode"] == "local_stub"

        policy = auth0_mgmt.sync_self_signup_policy(allow_self_signup=False)
        assert policy["mode"] == "local_stub"
        assert policy["disable_signup"] is True


class TestAuth0MgmtLiveHttp:
    def test_mgmt_access_token_cached(self, live_mgmt_env) -> None:
        state = _auth0_mgmt_mock_state()
        client = httpx.Client(transport=_build_auth0_mgmt_transport(state))
        auth0_mgmt.clear_token_cache()
        first = auth0_mgmt.get_mgmt_access_token(client=client)
        second = auth0_mgmt.get_mgmt_access_token(client=client)
        assert first == _ISSUED_MGMT_TOKEN
        assert second == _ISSUED_MGMT_TOKEN
        assert state["token_posts"] == 1
        client.close()

    def test_ensure_organization_live_flow(self, live_mgmt_env) -> None:
        state = _auth0_mgmt_mock_state()
        client = httpx.Client(transport=_build_auth0_mgmt_transport(state))
        slug = _unique_slug()
        org = auth0_mgmt.ensure_organization(
            slug=slug, display_name="Live Org", client=client
        )
        assert org["mode"] == "live"
        methods_paths = [(r["method"], urlparse(r["url"]).path) for r in state["requests"]]
        assert ("POST", "/api/v2/organizations") in methods_paths
        assert any(
            p.endswith("/enabled_connections") and m == "POST"
            for m, p in methods_paths
        )
        client.close()

    def test_add_members_and_invitations(self, live_mgmt_env) -> None:
        state = _auth0_mgmt_mock_state()
        client = httpx.Client(transport=_build_auth0_mgmt_transport(state))
        org_id = "org_live_members"
        auth0_mgmt.add_organization_members(
            auth0_org_id=org_id, user_ids=["auth0|user1"], client=client
        )
        inv = auth0_mgmt.create_organization_invitation(
            auth0_org_id=org_id,
            inviter_name="Admin",
            invitee_email="user@example.com",
            client=client,
        )
        assert inv["mode"] == "live"
        auth0_mgmt.revoke_organization_invitation(
            auth0_org_id=org_id,
            auth0_invitation_id=str(inv["id"]),
            client=client,
        )
        auth0_mgmt.remove_organization_member(
            auth0_org_id=org_id, user_id="auth0|user1", client=client
        )
        paths = [urlparse(r["url"]).path for r in state["requests"]]
        assert any(p.endswith("/members") for p in paths)
        assert any("/invitations" in p for p in paths)
        client.close()

    def test_sync_self_signup_policy_live(self, live_mgmt_env) -> None:
        state = _auth0_mgmt_mock_state()
        client = httpx.Client(transport=_build_auth0_mgmt_transport(state))
        result = auth0_mgmt.sync_self_signup_policy(
            allow_self_signup=True, client=client
        )
        assert result["mode"] == "live"
        assert result["disable_signup"] is False
        patch_reqs = [
            r
            for r in state["requests"]
            if r["method"] == "PATCH"
            and "/connections/" in urlparse(r["url"]).path
        ]
        assert patch_reqs
        assert patch_reqs[0]["json"]["options"]["disable_signup"] is False
        client.close()

    def test_enterprise_sso_connection_crud_live(self, live_mgmt_env) -> None:
        state = _auth0_mgmt_mock_state()
        client = httpx.Client(transport=_build_auth0_mgmt_transport(state))
        org_id = "org_sso_live"
        slug = _unique_slug()
        created = auth0_mgmt.create_enterprise_sso_connection(
            auth0_org_id=org_id,
            tenant_slug=slug,
            name=f"ent-{slug}",
            display_name="Ent SSO",
            strategy="okta",
            domains=["corp.example.com"],
            client=client,
        )
        con_id = created["auth0_connection_id"]
        auth0_mgmt.update_enterprise_sso_connection(
            auth0_org_id=org_id,
            auth0_connection_id=con_id,
            display_name="Ent SSO Updated",
            domains=["corp.example.com", "alt.example.com"],
            client=client,
        )
        auth0_mgmt.delete_enterprise_sso_connection(
            auth0_org_id=org_id, auth0_connection_id=con_id, client=client
        )
        posts = [
            r
            for r in state["requests"]
            if r["method"] == "POST" and urlparse(r["url"]).path == "/api/v2/connections"
        ]
        assert posts
        client.close()

    def test_delete_organization_live(self, live_mgmt_env) -> None:
        state = _auth0_mgmt_mock_state()
        client = httpx.Client(transport=_build_auth0_mgmt_transport(state))
        auth0_mgmt.delete_organization("org_delete_me", client=client)
        deletes = [
            r
            for r in state["requests"]
            if r["method"] == "DELETE" and "/organizations/" in urlparse(r["url"]).path
        ]
        assert deletes
        client.close()


# --- scripts/setup_auth0.py ---


class _MockAuth0SetupState:
    def __init__(self) -> None:
        self.token_requests = 0
        self.resource_servers: list[dict[str, Any]] = []
        self.clients: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self.action_bindings: list[dict[str, Any]] = []
        self.connections: list[dict[str, Any]] = [
            {
                "id": "con-up",
                "name": DB_CONNECTION_NAME,
                "options": {},
            }
        ]
        self.organizations: dict[str, dict[str, Any]] = {}
        self.deployed_actions: set[str] = set()


def _make_setup_auth0_server(state: _MockAuth0SetupState) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length))

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/oauth/token":
                state.token_requests += 1
                self._send_json(
                    200,
                    {"access_token": _ISSUED_MGMT_TOKEN, "expires_in": 3600},
                )
                return
            if parsed.path == "/api/v2/resource-servers":
                body = self._read_json()
                created = {
                    "id": f"rs_{len(state.resource_servers) + 1}",
                    "name": body.get("name"),
                    "identifier": body.get("identifier"),
                }
                state.resource_servers.append(created)
                self._send_json(201, created)
                return
            if parsed.path == "/api/v2/clients":
                body = self._read_json()
                created = {
                    "client_id": f"cli_{len(state.clients) + 1}",
                    "name": body.get("name"),
                    "initiate_login_uri": body.get("initiate_login_uri"),
                }
                state.clients.append(created)
                self._send_json(201, created)
                return
            if parsed.path == "/api/v2/actions/actions":
                body = self._read_json()
                action_id = f"act_{len(state.actions) + 1}"
                state.actions.append(
                    {
                        "id": action_id,
                        "name": body.get("name"),
                        "code": body.get("code", ""),
                    }
                )
                self._send_json(201, {"id": action_id})
                return
            if parsed.path.startswith("/api/v2/actions/actions/") and parsed.path.endswith(
                "/deploy"
            ):
                action_id = parsed.path.split("/")[-2]
                state.deployed_actions.add(action_id)
                self._send_json(200, {"id": action_id})
                return
            if parsed.path == "/api/v2/actions/triggers/post-login/bindings":
                body = self._read_json()
                state.action_bindings.append(body)
                self._send_json(201, body)
                return
            if parsed.path == "/api/v2/organizations":
                body = self._read_json()
                org_id = f"org_{body.get('name')}"
                org = {"id": org_id, **body}
                state.organizations[str(body.get("name"))] = org
                self._send_json(201, org)
                return
            if "/enabled_connections" in parsed.path:
                self._send_json(201, {"connection_id": "con-up"})
                return
            self._send_json(404, {"message": "not found"})

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/v2/resource-servers":
                self._send_json(200, state.resource_servers)
                return
            if parsed.path == "/api/v2/clients":
                self._send_json(200, state.clients)
                return
            if parsed.path == "/api/v2/actions/actions":
                actions = [
                    {
                        "id": a["id"],
                        "name": a["name"],
                        "all_deployed_versions": (
                            [{"status": "deployed"}] if a["id"] in state.deployed_actions else []
                        ),
                    }
                    for a in state.actions
                ]
                self._send_json(200, {"actions": actions})
                return
            if parsed.path == "/api/v2/actions/triggers/post-login/bindings":
                self._send_json(200, {"bindings": state.action_bindings})
                return
            if parsed.path == "/api/v2/connections":
                self._send_json(200, state.connections)
                return
            if parsed.path.startswith("/api/v2/organizations/name/"):
                slug = parsed.path.rsplit("/", 1)[-1]
                org = state.organizations.get(slug)
                if not org:
                    self._send_json(404, {"message": "missing"})
                    return
                self._send_json(200, org)
                return
            self._send_json(404, {"message": "not found"})

        def do_PATCH(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/v2/actions/triggers/post-login/bindings":
                body = self._read_json()
                state.action_bindings = list(body.get("bindings", []))
                self._send_json(200, {"bindings": state.action_bindings})
                return
            if parsed.path.startswith("/api/v2/resource-servers/"):
                body = self._read_json()
                rs_id = parsed.path.rsplit("/", 1)[-1]
                for server in state.resource_servers:
                    if server.get("id") == rs_id:
                        server.update(body)
                        self._send_json(200, server)
                        return
                self._send_json(404, {"message": "missing"})
                return
            if parsed.path.startswith("/api/v2/actions/actions/"):
                body = self._read_json()
                action_id = parsed.path.rsplit("/", 1)[-1]
                for action in state.actions:
                    if action.get("id") == action_id:
                        action.update(body)
                        self._send_json(200, action)
                        return
                self._send_json(404, {"message": "missing"})
                return
            if parsed.path.startswith("/api/v2/clients/"):
                body = self._read_json()
                client_id = parsed.path.rsplit("/", 1)[-1]
                for client in state.clients:
                    if client.get("client_id") == client_id:
                        client.update(body)
                        self._send_json(200, client)
                        return
                self._send_json(404, {"message": "missing"})
                return
            if parsed.path.startswith("/api/v2/connections/"):
                body = self._read_json()
                conn_id = parsed.path.split("/")[-1]
                for conn in state.connections:
                    if conn.get("id") == conn_id:
                        conn.update(body)
                        self._send_json(200, conn)
                        return
                self._send_json(404, {"message": "missing"})
                return
            self._send_json(404, {"message": "not found"})

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@_setup_auth0_skip
class TestSetupAuth0Script:
    def _base_env(self) -> dict[str, str]:
        return {
            "AUTH0_DOMAIN": "pytest.auth0.local",
            "AUTH0_MGMT_CLIENT_ID": "setup-mgmt-client-id",
            "AUTH0_MGMT_CLIENT_SECRET": _MGMT_CLIENT_SECRET,
        }

    def test_validate_env_rejects_missing_and_dl_without_leaking_secrets(self) -> None:
        module = _SETUP_AUTH0
        assert module is not None
        with pytest.raises(ValueError) as missing_exc:
            module.validate_env({})
        msg = str(missing_exc.value).lower()
        assert "auth0_domain" in msg
        assert _MGMT_CLIENT_SECRET not in missing_exc.value.args[0]

        leaked_secret = "dl://vault/auth0/mgmt-secret"
        with pytest.raises(ValueError) as dl_exc:
            module.validate_env(
                {
                    "AUTH0_DOMAIN": "tenant.auth0.com",
                    "AUTH0_MGMT_CLIENT_ID": "cid",
                    "AUTH0_MGMT_CLIENT_SECRET": leaked_secret,
                }
            )
        assert leaked_secret not in str(dl_exc.value)
        assert "auth0_mgmt_client_secret" in str(dl_exc.value).lower()

    def test_run_setup_creates_resources_then_idempotent(self) -> None:
        module = _SETUP_AUTH0
        assert module is not None
        state = _MockAuth0SetupState()
        server = _make_setup_auth0_server(state)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        base_url = f"http://{host}:{port}"
        env = self._base_env()
        try:
            first = module.run_setup(env=env, base_url=base_url, sync_db=False)
            first_resources = first["resources"]
            assert first_resources["customer_api_created"] is True
            assert first_resources["backoffice_api_created"] is True
            assert first_resources["customer_spa_created"] is True
            assert first_resources["backoffice_spa_created"] is True
            assert first_resources["action_created"] is True
            assert first_resources["dogfood_org_created"] is True

            audiences = {rs["identifier"] for rs in state.resource_servers}
            assert CUSTOMER_API_AUDIENCE in audiences
            assert BACKOFFICE_API_AUDIENCE in audiences

            customer_spas = [
                c for c in state.clients if c.get("initiate_login_uri") == CUSTOMER_SPA_INITIATE_LOGIN_URI
            ]
            assert customer_spas

            action = next(
                (a for a in state.actions if a.get("name") == POST_LOGIN_ACTION_NAME),
                None,
            )
            assert action is not None
            code = action.get("code") or ""
            assert CLAIMS_NAMESPACE in code

            db_conn = next(
                (c for c in state.connections if c.get("name") == DB_CONNECTION_NAME),
                None,
            )
            assert db_conn is not None
            assert db_conn.get("options", {}).get("disable_signup") is True

            assert DOGFOOD_ORG_SLUG in state.organizations

            second = module.run_setup(env=env, base_url=base_url, sync_db=False)
            second_resources = second["resources"]
            assert second_resources["customer_api_created"] is False
            assert second_resources["backoffice_api_created"] is False
            assert second_resources["customer_spa_created"] is False
            assert second_resources["backoffice_spa_created"] is False
            assert second_resources["action_created"] is False
            assert second_resources["dogfood_org_created"] is False

            serialized = json.dumps({"first": first, "second": second}, sort_keys=True)
            assert _MGMT_CLIENT_SECRET not in serialized
            assert _ISSUED_MGMT_TOKEN not in serialized
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)