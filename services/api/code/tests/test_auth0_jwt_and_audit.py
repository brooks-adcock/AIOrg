"""Spec-driven tests for Auth0 Phase 2: JWT verification, audit logs, IdP sync, PAT/MCP."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import aiorg.auth as customer_auth
import aiorg.backoffice_auth as backoffice_auth_module
from aiorg import db
from aiorg.security_audit import LOG_GROUP, SECURITY_AUDIT_LOGGER_NAME
from aiorg.uuid7 import uuid7
from app import create_app
from tests.test_auth0_db_rpcs_and_rls import (
    STAFF_EMAIL,
    _create_tenant_via_rpc,
    _purge_tenant,
    platform_signup_snapshot,
)
from tests.test_mcp_and_api_auth import _admin_headers, _bearer, _full_oauth_tokens

CUSTOMER_API_AUDIENCE = "https://api.aiorg.ceptionlabs.ai"
BACKOFFICE_API_AUDIENCE = "aiorg-backoffice"
AUTH0_DOMAIN = "test-tenant.us.auth0.com"
AUTH0_ISSUER = f"https://{AUTH0_DOMAIN}/"
CLAIMS_NAMESPACE = "https://aiorg.ceptionlabs.ai"
JWKS_KID = "test-key-1"
BACKOFFICE_ORIGIN = "http://localhost:3002"


def _unique_jwt_tenant_slug() -> str:
    return f"test-jwt-{uuid4().hex[:8]}"


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _security_audit_logging(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=SECURITY_AUDIT_LOGGER_NAME)


@pytest.fixture
def auth0_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_MODE", "auth0")
    monkeypatch.setenv("AUTH0_DOMAIN", AUTH0_DOMAIN)
    monkeypatch.setenv("AUTH0_AUDIENCE", CUSTOMER_API_AUDIENCE)
    monkeypatch.setenv("BACKOFFICE_AUTH_MODE", "auth0")
    monkeypatch.setenv("BACKOFFICE_AUTH0_AUDIENCE", BACKOFFICE_API_AUDIENCE)
    monkeypatch.setenv("BACKOFFICE_AUTH0_DOMAIN", AUTH0_DOMAIN)


class _RsaJwksFixture:
    def __init__(self) -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.wrong_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_key = self.private_key.public_key()
        pub_numbers = self.public_key.public_numbers()
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.public_key, as_dict=True)
        jwk["kid"] = JWKS_KID
        jwk["use"] = "sig"
        jwk["alg"] = "RS256"
        self.jwk = jwk
        _ = pub_numbers  # exported for debugging if needed

    def jwks_client(self, _issuer: str | None = None) -> SimpleNamespace:
        return SimpleNamespace(
            get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=self.public_key),
        )


@pytest.fixture
def rsa_jwks(monkeypatch: pytest.MonkeyPatch) -> _RsaJwksFixture:
    fixture = _RsaJwksFixture()
    monkeypatch.setattr(customer_auth, "_get_jwks_client", fixture.jwks_client)
    monkeypatch.setattr(backoffice_auth_module, "_auth0_jwks_client", fixture.jwks_client)
    try:
        yield fixture
    finally:
        customer_auth.clear_jwks_cache()
        backoffice_auth_module.clear_jwks_cache()


def _encode_rs256(
    private_key: Any,
    *,
    audience: str = CUSTOMER_API_AUDIENCE,
    issuer: str = AUTH0_ISSUER,
    sub: str = "auth0|user-1",
    email: str = "user@acme.test",
    name: str = "Test User",
    org_id: str | None = None,
    groups: list[str] | None = None,
    exp_delta: timedelta | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    exp = now + (exp_delta if exp_delta is not None else timedelta(hours=1))
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "exp": int(exp.timestamp()),
        "iat": int(now.timestamp()),
        "sub": sub,
        f"{CLAIMS_NAMESPACE}/email": email,
        f"{CLAIMS_NAMESPACE}/name": name,
    }
    if org_id is not None:
        claims["org_id"] = org_id
    if groups is not None:
        claims[f"{CLAIMS_NAMESPACE}/groups"] = groups
    if extra_claims:
        claims.update(extra_claims)
    return jwt.encode(
        claims,
        private_key,
        algorithm="RS256",
        headers={"kid": JWKS_KID},
    )


def _customer_bearer(
    rsa_jwks: _RsaJwksFixture,
    tenant: dict[str, Any],
    **kwargs: Any,
) -> dict[str, str]:
    token = _encode_rs256(
        rsa_jwks.private_key,
        org_id=tenant["auth0_org_id"],
        **kwargs,
    )
    return _bearer(token)


def _backoffice_bearer(
    rsa_jwks: _RsaJwksFixture,
    *,
    email: str = STAFF_EMAIL,
) -> dict[str, str]:
    token = _encode_rs256(
        rsa_jwks.private_key,
        audience=BACKOFFICE_API_AUDIENCE,
        sub=f"auth0|staff-{uuid4().hex[:6]}",
        email=email,
        name="Staff User",
        org_id=None,
    )
    return _bearer(token)


def _security_audit_payloads(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for record in caplog.records:
        if record.name != SECURITY_AUDIT_LOGGER_NAME:
            continue
        try:
            out.append(json.loads(record.message))
        except json.JSONDecodeError:
            continue
    return out


def _assert_denied_security_audit(
    caplog: pytest.LogCaptureFixture,
    *,
    event_type: str | None = None,
) -> dict[str, Any]:
    payloads = _security_audit_payloads(caplog)
    matches = [
        p
        for p in payloads
        if p.get("log_group") == LOG_GROUP and p.get("outcome") == "denied"
        and (event_type is None or p.get("event_type") == event_type)
    ]
    assert matches, f"expected denied audit {event_type or ''}; got {payloads}"
    return matches[-1]


def _assert_security_audit_event(
    caplog: pytest.LogCaptureFixture,
    event_type: str,
    *,
    outcome: str,
) -> dict[str, Any]:
    payloads = _security_audit_payloads(caplog)
    matches = [
        p
        for p in payloads
        if p.get("log_group") == LOG_GROUP
        and p.get("event_type") == event_type
        and p.get("outcome") == outcome
    ]
    assert matches, f"expected {event_type} outcome={outcome}; got {payloads}"
    return matches[-1]


@pytest.fixture
def disposable_jwt_tenant(platform_signup_snapshot):  # noqa: ARG001
    tenant_id: UUID | None = None
    with db.connect() as conn:
        row = _create_tenant_via_rpc(
            conn,
            slug=_unique_jwt_tenant_slug(),
            name="JWT Test Tenant",
            auth0_org_id=f"org_jwt_{uuid4().hex[:10]}",
        )
        tenant_id = row["id"]
    try:
        yield row
    finally:
        if tenant_id is not None:
            with db.connect(admin=True) as admin:
                _purge_tenant(admin, tenant_id)


def _fetch_tenant_user(tenant_id: UUID, user_id: str) -> dict[str, Any] | None:
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select user_id, email, display_name, status, last_seen_at
                from tenant_users
                where tenant_id = %s and user_id = %s
                """,
                (tenant_id, user_id),
            )
            row = cur.fetchone()
    return dict(row) if row else None


def _insert_rbac_group(
    conn,
    *,
    tenant_id: UUID,
    slug: str,
    name: str,
    idp_group_name: str | None,
) -> UUID:
    group_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into rbac_groups (
              id, tenant_id, slug, name, description,
              is_tenant_admin, can_manage_secrets, idp_group_name
            ) values (%s, %s, %s, %s, %s, false, false, %s)
            """,
            (group_id, tenant_id, slug, name, f"{slug} group", idp_group_name),
        )
    conn.commit()
    return group_id


def _add_group_member(tenant_id: UUID, group_id: UUID, user_id: str) -> None:
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                values (%s, %s, %s)
                on conflict do nothing
                """,
                (tenant_id, group_id, user_id),
            )
        conn.commit()


def _member_group_ids(tenant_id: UUID, user_id: str) -> set[UUID]:
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select group_id
                from rbac_group_members
                where tenant_id = %s and user_id = %s
                """,
                (tenant_id, user_id),
            )
            rows = cur.fetchall()
    return {row["group_id"] for row in rows}


class TestRsaJwksHarness:
    def test_jwk_export_has_required_fields(self, rsa_jwks: _RsaJwksFixture) -> None:
        assert rsa_jwks.jwk["kid"] == JWKS_KID
        assert rsa_jwks.jwk["use"] == "sig"
        assert rsa_jwks.jwk["alg"] == "RS256"
        assert rsa_jwks.jwk.get("n")
        assert rsa_jwks.jwk.get("e")

    def test_wrong_private_key_produces_invalid_signature(
        self, rsa_jwks: _RsaJwksFixture
    ) -> None:
        token = _encode_rs256(rsa_jwks.wrong_private_key)
        with pytest.raises(jwt.InvalidSignatureError):
            jwt.decode(
                token,
                rsa_jwks.public_key,
                algorithms=["RS256"],
                audience=CUSTOMER_API_AUDIENCE,
                issuer=AUTH0_ISSUER,
            )


class TestValidCustomerJwt:
    def test_auth_me_and_rbac_me_upsert_tenant_user(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        disposable_jwt_tenant: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        tenant = disposable_jwt_tenant
        actor_id = "auth0|user-1"
        email = "customer@acme.test"
        display_name = "Customer User"
        headers = _customer_bearer(
            rsa_jwks,
            tenant,
            sub=actor_id,
            email=email,
            name=display_name,
        )

        rbac_resp = client.get("/v1/rbac/me", headers=headers)
        assert rbac_resp.status_code == 200, rbac_resp.text
        rbac_body = rbac_resp.json()
        assert rbac_body["actor_id"] == actor_id
        assert rbac_body["email"] == email
        assert rbac_body["tenant_slug"] == tenant["slug"]
        assert rbac_body.get("auth_mode") == "auth0"

        me_resp = client.get("/v1/auth/me", headers=headers)
        assert me_resp.status_code == 200, me_resp.text
        me_body = me_resp.json()
        assert me_body["actor_id"] == actor_id
        assert me_body["email"] == email
        assert me_body["tenant_slug"] == tenant["slug"]
        assert me_body.get("auth_mode") == "auth0"
        assert me_body.get("needs_onboarding") is False

        row = _fetch_tenant_user(tenant["id"], actor_id)
        assert row is not None
        assert row["email"] == email
        assert row["display_name"] == display_name
        assert row["last_seen_at"] is not None


class TestInvalidJwtRejections:
    @pytest.mark.parametrize(
        "label,token_builder",
        [
            (
                "expired",
                lambda rsa: _encode_rs256(
                    rsa.private_key,
                    exp_delta=timedelta(hours=-1),
                    org_id="org_expired",
                ),
            ),
            (
                "wrong_audience",
                lambda rsa: _encode_rs256(
                    rsa.private_key,
                    audience="wrong-audience",
                    org_id="org_wrong_aud",
                ),
            ),
            (
                "wrong_issuer",
                lambda rsa: _encode_rs256(
                    rsa.private_key,
                    issuer="https://evil.auth0.com/",
                    org_id="org_wrong_iss",
                ),
            ),
            (
                "tampered_signature",
                lambda rsa: _encode_rs256(
                    rsa.wrong_private_key,
                    org_id="org_tampered",
                ),
            ),
        ],
    )
    def test_rejects_invalid_customer_jwt_with_denied_audit(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        caplog: pytest.LogCaptureFixture,
        label: str,
        token_builder,
    ) -> None:
        caplog.clear()
        client = _client()
        token = token_builder(rsa_jwks)
        resp = client.get("/v1/rbac/me", headers=_bearer(token))
        assert resp.status_code == 401, f"{label}: {resp.text}"
        _assert_denied_security_audit(caplog, event_type="auth.jwt_invalid")

    def test_missing_authorization_returns_401_and_denied_audit(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,  # noqa: ARG002
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        resp = client.get("/v1/rbac/me")
        assert resp.status_code == 401, resp.text
        _assert_denied_security_audit(caplog)


class TestOrgIdAndSuspendedTenant:
    def test_missing_org_id_forbidden_on_tenant_scoped_route(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        token = _encode_rs256(rsa_jwks.private_key, org_id=None)
        for path in ("/v1/rbac/me", "/v1/graph"):
            caplog.clear()
            resp = client.get(path, headers=_bearer(token))
            assert resp.status_code == 403, f"{path}: {resp.text}"
            _assert_denied_security_audit(caplog, event_type="auth.tenant_unresolved")

    def test_missing_org_id_auth_me_needs_onboarding(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
    ) -> None:
        client = _client()
        token = _encode_rs256(rsa_jwks.private_key, org_id=None)
        resp = client.get("/v1/auth/me", headers=_bearer(token))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body.get("tenant_id") is None
        assert body.get("needs_onboarding") is True

    def test_unknown_org_id_returns_403_and_denied_audit(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        token = _encode_rs256(
            rsa_jwks.private_key,
            org_id=f"org_unknown_{uuid4().hex}",
        )
        resp = client.get("/v1/rbac/me", headers=_bearer(token))
        assert resp.status_code == 403, resp.text
        _assert_denied_security_audit(caplog, event_type="auth.tenant_unresolved")

    def test_flagged_for_deletion_tenant_returns_403_suspended(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        disposable_jwt_tenant: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        tenant = disposable_jwt_tenant
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "update tenants set status = %s where id = %s",
                    ("flagged_for_deletion", tenant["id"]),
                )
            conn.commit()
        client = _client()
        headers = _customer_bearer(rsa_jwks, tenant)
        resp = client.get("/v1/rbac/me", headers=headers)
        assert resp.status_code == 403, resp.text
        assert "suspended" in resp.text.lower()
        _assert_denied_security_audit(caplog, event_type="auth.tenant_suspended")


class TestDisjointAudiences:
    def test_backoffice_jwt_rejected_on_customer_route(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        disposable_jwt_tenant: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        token = _encode_rs256(
            rsa_jwks.private_key,
            audience=BACKOFFICE_API_AUDIENCE,
            org_id=disposable_jwt_tenant["auth0_org_id"],
        )
        resp = client.get("/v1/rbac/me", headers=_bearer(token))
        assert resp.status_code == 401, resp.text
        _assert_denied_security_audit(caplog, event_type="auth.jwt_invalid")

    def test_customer_jwt_rejected_on_backoffice_overview(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        disposable_jwt_tenant: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        headers = {
            **_customer_bearer(rsa_jwks, disposable_jwt_tenant),
            "Origin": BACKOFFICE_ORIGIN,
        }
        resp = client.get("/v1/backoffice/overview", headers=headers)
        assert resp.status_code in (401, 403), resp.text
        _assert_denied_security_audit(caplog, event_type="backoffice.auth.denied")

    def test_valid_backoffice_jwt_allows_overview(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        client = _client()
        headers = {
            **_backoffice_bearer(rsa_jwks),
            "Origin": BACKOFFICE_ORIGIN,
        }
        resp = client.get("/v1/backoffice/overview", headers=headers)
        assert resp.status_code == 200, resp.text
        _assert_security_audit_event(
            caplog, "backoffice.auth.success", outcome="success"
        )


class TestInvitationAutoClaim:
    def test_pending_invitation_claimed_on_first_auth_me(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        disposable_jwt_tenant: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.clear()
        tenant = disposable_jwt_tenant
        tenant_id = tenant["id"]
        invited_email = "invited@acme.test"
        actor_id = "auth0|invited-1"
        invitation_id = uuid7()

        with db.connect(admin=True) as conn:
            sales_group_id = _insert_rbac_group(
                conn,
                tenant_id=tenant_id,
                slug="sales",
                name="Sales",
                idp_group_name=None,
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into tenant_invitations (
                      id, tenant_id, email, invited_by, status, expires_at, group_ids
                    ) values (%s, %s, %s, %s, 'pending', now() + interval '7 days', %s)
                    """,
                    (
                        invitation_id,
                        tenant_id,
                        invited_email,
                        STAFF_EMAIL,
                        [sales_group_id],
                    ),
                )
            conn.commit()

        client = _client()
        headers = _customer_bearer(
            rsa_jwks,
            tenant,
            sub=actor_id,
            email=invited_email,
            name="Invited User",
        )
        resp = client.get("/v1/auth/me", headers=headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "sales" in body.get("group_slugs", [])

        members = _member_group_ids(tenant_id, actor_id)
        assert sales_group_id in members

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select status, accepted_by_user_id
                    from tenant_invitations
                    where id = %s
                    """,
                    (invitation_id,),
                )
                inv = cur.fetchone()
        assert inv is not None
        assert inv["status"] == "accepted"
        assert inv["accepted_by_user_id"] == actor_id

        _assert_security_audit_event(
            caplog, "rbac.invitation.accepted", outcome="success"
        )


class TestIdpGroupReconciliation:
    def test_idp_groups_sync_preserves_manual_memberships(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,
        disposable_jwt_tenant: dict[str, Any],
    ) -> None:
        tenant = disposable_jwt_tenant
        tenant_id = tenant["id"]
        user_id = "auth0|idp-sync-user"

        with db.connect(admin=True) as conn:
            manual_id = _insert_rbac_group(
                conn,
                tenant_id=tenant_id,
                slug="manual-group",
                name="Manual",
                idp_group_name=None,
            )
            empty_id = _insert_rbac_group(
                conn,
                tenant_id=tenant_id,
                slug="empty-str-group",
                name="Empty IdP",
                idp_group_name="",
            )
            idp_sales_id = _insert_rbac_group(
                conn,
                tenant_id=tenant_id,
                slug="idp-sales",
                name="IdP Sales",
                idp_group_name="okta-sales",
            )
            idp_eng_id = _insert_rbac_group(
                conn,
                tenant_id=tenant_id,
                slug="idp-eng",
                name="IdP Eng",
                idp_group_name="okta-eng",
            )

        _add_group_member(tenant_id, manual_id, user_id)
        _add_group_member(tenant_id, empty_id, user_id)

        client = _client()
        login1 = _customer_bearer(
            rsa_jwks,
            tenant,
            sub=user_id,
            email="idp-sync@acme.test",
            groups=["okta-sales"],
        )
        r1 = client.get("/v1/rbac/me", headers=login1)
        assert r1.status_code == 200, r1.text
        m1 = _member_group_ids(tenant_id, user_id)
        assert manual_id in m1
        assert empty_id in m1
        assert idp_sales_id in m1
        assert idp_eng_id not in m1

        login2 = _customer_bearer(
            rsa_jwks,
            tenant,
            sub=user_id,
            email="idp-sync@acme.test",
            groups=["okta-eng"],
        )
        r2 = client.get("/v1/rbac/me", headers=login2)
        assert r2.status_code == 200, r2.text
        m2 = _member_group_ids(tenant_id, user_id)
        assert manual_id in m2
        assert empty_id in m2
        assert idp_eng_id in m2
        assert idp_sales_id not in m2


class TestPatAndMcpUnderAuth0:
    def test_pat_authenticates_under_auth0_mode(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rsa_jwks: _RsaJwksFixture,
        platform_signup_snapshot,  # noqa: ARG001
    ) -> None:
        tenant_id: UUID | None = None
        slug = _unique_jwt_tenant_slug()
        user_id = f"pat-user-{uuid4().hex[:6]}"
        try:
            with db.connect() as conn:
                row = _create_tenant_via_rpc(
                    conn,
                    slug=slug,
                    auth0_org_id=f"org_pat_{uuid4().hex[:8]}",
                )
                tenant_id = row["id"]
            monkeypatch.setenv("AUTH_MODE", "dev_bypass")
            dev_client = _client()
            admin_headers = {
                "X-Tenant-Slug": slug,
                "X-Dev-User-Id": user_id,
                "X-Dev-Group-Slug": "admins",
            }
            pat_resp = dev_client.post(
                "/v1/access/api-keys",
                headers=admin_headers,
                json={"name": f"pytest-auth0-pat-{uuid4().hex[:6]}", "scope": "read_write"},
            )
            assert pat_resp.status_code == 201, pat_resp.text
            pat = pat_resp.json()["token"]
            assert pat.startswith("aiorg_pat_")

            monkeypatch.setenv("AUTH_MODE", "auth0")
            monkeypatch.setenv("AUTH0_DOMAIN", AUTH0_DOMAIN)
            monkeypatch.setenv("AUTH0_AUDIENCE", CUSTOMER_API_AUDIENCE)
            monkeypatch.setattr(customer_auth, "_get_jwks_client", rsa_jwks.jwks_client)
            auth0_client = _client()
            ok = auth0_client.get("/v1/rbac/me", headers=_bearer(pat))
            assert ok.status_code == 200, ok.text

            with db.connect(admin=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        update tenant_users
                        set status = 'suspended'
                        where tenant_id = %s and user_id = %s
                        """,
                        (tenant_id, user_id),
                    )
                conn.commit()

            blocked = auth0_client.get("/v1/rbac/me", headers=_bearer(pat))
            assert blocked.status_code == 403, blocked.text
        finally:
            customer_auth.clear_jwks_cache()
            if tenant_id is not None:
                with db.connect(admin=True) as admin:
                    _purge_tenant(admin, tenant_id)

    def test_mcp_oauth_token_authenticates_under_auth0_mode(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rsa_jwks: _RsaJwksFixture,
        platform_signup_snapshot,  # noqa: ARG001
    ) -> None:
        from aiorg.seed import TENANT_SLUG, seed_dogfood

        seed_dogfood()
        monkeypatch.setenv("AUTH_MODE", "dev_bypass")
        dev_client = _client()
        admin = _admin_headers()
        tokens = _full_oauth_tokens(dev_client, admin, scope="read_write")
        access_token = tokens["access_token"]
        assert access_token.startswith("aiorg_mcp_")

        monkeypatch.setenv("AUTH_MODE", "auth0")
        monkeypatch.setenv("AUTH0_DOMAIN", AUTH0_DOMAIN)
        monkeypatch.setenv("AUTH0_AUDIENCE", CUSTOMER_API_AUDIENCE)
        monkeypatch.setattr(customer_auth, "_get_jwks_client", rsa_jwks.jwks_client)
        auth0_client = _client()
        try:
            resp = auth0_client.get(
                "/v1/rbac/me",
                headers=_bearer(access_token),
            )
            assert resp.status_code == 200, resp.text
            assert resp.json().get("tenant_slug") == TENANT_SLUG
        finally:
            customer_auth.clear_jwks_cache()


class TestAuthPublicEndpoints:
    def test_auth_config_unauthenticated(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,  # noqa: ARG002
        platform_signup_snapshot: dict[str, Any],
    ) -> None:
        client = _client()
        resp = client.get("/v1/auth/config")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["auth_mode"] == "auth0"
        assert body["auth0_domain"] == AUTH0_DOMAIN
        assert body["auth0_audience"] == CUSTOMER_API_AUDIENCE
        assert "allow_self_signup" in body
        assert body["allow_self_signup"] == platform_signup_snapshot["allow_self_signup"]
        assert "default_starter_tokens" in body

    def test_dev_personas_404_when_auth0(
        self,
        auth0_env: None,
        rsa_jwks: _RsaJwksFixture,  # noqa: ARG002
    ) -> None:
        client = _client()
        resp = client.get("/v1/auth/dev-personas")
        assert resp.status_code == 404, resp.text

    def test_dev_personas_200_when_dev_bypass(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AUTH_MODE", "dev_bypass")
        client = _client()
        resp = client.get("/v1/auth/dev-personas")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "tenants" in body
        assert "personas" in body
        assert isinstance(body["tenants"], list)
        assert isinstance(body["personas"], list)