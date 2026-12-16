from __future__ import annotations

import base64
import hashlib
import secrets
from contextlib import contextmanager
from urllib.parse import parse_qs, urlencode, urlparse
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import db
from aiorg.seed import TENANT_SLUG, seed_dogfood
from aiorg.uuid7 import uuid7
from app import create_app

REDIRECT_URI = "http://localhost:3000/oauth/callback"


def _admin_headers(tenant_slug: str = TENANT_SLUG) -> dict[str, str]:
    return {"X-Tenant-Slug": tenant_slug, "X-Dev-User-Id": "dev-admin"}


def _user_headers(
    user_id: str,
    group_slug: str,
    *,
    tenant_slug: str = TENANT_SLUG,
) -> dict[str, str]:
    return {
        "X-Tenant-Slug": tenant_slug,
        "X-Dev-User-Id": user_id,
        "X-Dev-Group-Slug": group_slug,
    }


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(43)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _register_oauth_client(client: TestClient, *, name: str | None = None) -> str:
    resp = client.post(
        "/v1/oauth/register",
        json={
            "client_name": name or f"pytest-mcp-{secrets.token_hex(4)}",
            "redirect_uris": [REDIRECT_URI],
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body.get("client_id", "").startswith("mcp_client_")
    return body["client_id"]


def _oauth_consent_and_code(
    client: TestClient,
    *,
    session_headers: dict[str, str],
    client_id: str,
    code_challenge: str,
    scope: str = "read_write",
    state: str = "pytest-state",
    approved: bool = True,
) -> dict:
    return client.post(
        "/v1/oauth/authorize",
        headers=session_headers,
        json={
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "scope": scope,
            "state": state,
            "approved": approved,
        },
    )


def _token_exchange(
    client: TestClient,
    *,
    client_id: str,
    code: str,
    code_verifier: str,
    as_json: bool = True,
):
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "code_verifier": code_verifier,
    }
    if as_json:
        return client.post("/v1/oauth/token", json=payload)
    return client.post(
        "/v1/oauth/token",
        content=urlencode(payload).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def _refresh_token_post(client: TestClient, payload: dict[str, str], *, as_json: bool = True):
    if as_json:
        return client.post("/v1/oauth/token", json=payload)
    payload = dict(payload)
    payload.setdefault("grant_type", "refresh_token")
    return client.post(
        "/v1/oauth/token",
        content=urlencode(payload).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

def _full_oauth_tokens(
    client: TestClient,
    session_headers: dict[str, str],
    *,
    scope: str = "read_write",
    state: str = "pytest-oauth-state",
) -> dict[str, str]:
    client_id = _register_oauth_client(client)
    verifier, challenge = _pkce_pair()
    consent = _oauth_consent_and_code(
        client,
        session_headers=session_headers,
        client_id=client_id,
        code_challenge=challenge,
        scope=scope,
        state=state,
        approved=True,
    )
    assert consent.status_code == 200, consent.text
    code = consent.json()["code"]
    token_resp = _token_exchange(
        client,
        client_id=client_id,
        code=code,
        code_verifier=verifier,
    )
    assert token_resp.status_code == 200, token_resp.text
    tokens = token_resp.json()
    tokens["client_id"] = client_id
    tokens["code_verifier"] = verifier
    tokens["code_challenge"] = challenge
    return tokens


def _patch_policies(
    client: TestClient,
    headers: dict[str, str],
    *,
    mcp_policy: str | None = None,
    api_policy: str | None = None,
) -> dict:
    body: dict[str, str] = {}
    if mcp_policy is not None:
        body["mcp_policy"] = mcp_policy
    if api_policy is not None:
        body["api_policy"] = api_policy
    resp = client.patch("/v1/access/policies", headers=headers, json=body)
    return resp


def _product_manager_agent_id(client: TestClient, headers: dict[str, str]) -> str:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = 'product-manager'",
                (tenant_id,),
            )
            row = cur.fetchone()
    assert row is not None
    return str(row["id"])


@contextmanager
def _isolated_tenant():
    tenant_id = uuid7()
    slug = f"mcp-auth-test-{str(tenant_id)[:8]}"
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into tenants (id, slug, name) values (%s, %s, %s)",
                (tenant_id, slug, "MCP Auth Isolation Tenant"),
            )
    try:
        yield tenant_id, slug
    finally:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute("delete from tenants where id = %s", (tenant_id,))


def test_oauth_discovery_and_cors_headers() -> None:
    client = TestClient(create_app())

    pr = client.get("/.well-known/oauth-protected-resource")
    assert pr.status_code == 200, pr.text
    pr_body = pr.json()
    assert pr_body["resource"].endswith("/mcp")
    assert pr_body["authorization_servers"]
    assert set(pr_body["scopes_supported"]) >= {"read_only", "read_write"}
    assert "header" in pr_body["bearer_methods_supported"]

    as_meta = client.get("/.well-known/oauth-authorization-server")
    assert as_meta.status_code == 200, as_meta.text
    as_body = as_meta.json()
    assert as_body["authorization_endpoint"].endswith("/v1/oauth/authorize")
    assert as_body["token_endpoint"].endswith("/v1/oauth/token")
    assert as_body["registration_endpoint"].endswith("/v1/oauth/register")
    assert "authorization_code" in as_body["grant_types_supported"]
    assert "refresh_token" in as_body["grant_types_supported"]
    assert "S256" in as_body["code_challenge_methods_supported"]

    cors = client.options(
        "/.well-known/oauth-protected-resource",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert cors.status_code == 200
    assert cors.headers.get("access-control-allow-origin") == "http://localhost:3000"

    origin_get = client.get(
        "/.well-known/oauth-protected-resource",
        headers={"Origin": "http://localhost:3000"},
    )
    assert origin_get.status_code == 200
    exposed_get = origin_get.headers.get("access-control-expose-headers", "").lower()
    assert "www-authenticate" in exposed_get
    assert "mcp-session-id" in exposed_get


def test_oauth_pkce_full_flow_and_refresh_token() -> None:
    seed_dogfood()
    client = TestClient(create_app())
    admin = _admin_headers()
    client_id = _register_oauth_client(client)
    verifier, challenge = _pkce_pair()
    state = "pkce-flow-state-1"

    redirect = client.get(
        "/v1/oauth/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "read_write",
            "state": state,
        },
        follow_redirects=False,
    )
    assert redirect.status_code == 302, redirect.text
    location = redirect.headers["location"]
    assert location.startswith("http://localhost:3000/?")
    assert "oauth_authorize=1" in location
    parsed = parse_qs(urlparse(location).query)
    assert parsed["client_id"][0] == client_id
    assert parsed["redirect_uri"][0] == REDIRECT_URI
    assert parsed["code_challenge"][0] == challenge
    assert parsed["code_challenge_method"][0] == "S256"
    assert parsed["scope"][0] == "read_write"
    assert parsed["state"][0] == state

    info = client.get(
        "/v1/oauth/authorize-info",
        params={"client_id": client_id, "redirect_uri": REDIRECT_URI},
        headers=admin,
    )
    assert info.status_code == 200, info.text
    info_body = info.json()
    assert info_body["client_id"] == client_id
    assert info_body["client_name"]
    assert REDIRECT_URI in info_body["redirect_uris"]
    assert info_body["mcp_policy"] in {"disabled", "read_only", "read_write"}
    assert "read_only" in info_body["allowed_scopes"] or info_body["mcp_policy"] == "disabled"

    deny = _oauth_consent_and_code(
        client,
        session_headers=admin,
        client_id=client_id,
        code_challenge=challenge,
        state=state,
        approved=False,
    )
    assert deny.status_code == 200, deny.text
    deny_body = deny.json()
    assert deny_body["approved"] is False
    assert "error=access_denied" in deny_body["redirect_url"]
    assert f"state={state}" in deny_body["redirect_url"]

    consent = _oauth_consent_and_code(
        client,
        session_headers=admin,
        client_id=client_id,
        code_challenge=challenge,
        state=state,
        approved=True,
    )
    assert consent.status_code == 200, consent.text
    consent_body = consent.json()
    assert consent_body["approved"] is True
    assert consent_body["code"]
    assert f"code={consent_body['code']}" in consent_body["redirect_url"]
    assert f"state={state}" in consent_body["redirect_url"]

    bad_pkce = _token_exchange(
        client,
        client_id=client_id,
        code=consent_body["code"],
        code_verifier=secrets.token_urlsafe(32),
    )
    assert bad_pkce.status_code == 400, bad_pkce.text
    assert bad_pkce.json().get("error") == "invalid_grant"

    token_form = _token_exchange(
        client,
        client_id=client_id,
        code=consent_body["code"],
        code_verifier=verifier,
        as_json=False,
    )
    assert token_form.status_code == 200, token_form.text
    tokens_form = token_form.json()
    assert tokens_form["access_token"].startswith("aiorg_mcp_")
    assert tokens_form["refresh_token"].startswith("aiorg_mcpr_")
    assert tokens_form["token_type"] == "Bearer"
    assert tokens_form["scope"] in {"read_only", "read_write"}

    # Fresh code for JSON exchange path
    verifier2, challenge2 = _pkce_pair()
    consent2 = _oauth_consent_and_code(
        client,
        session_headers=admin,
        client_id=client_id,
        code_challenge=challenge2,
        approved=True,
    )
    code2 = consent2.json()["code"]
    token_json = _token_exchange(
        client,
        client_id=client_id,
        code=code2,
        code_verifier=verifier2,
        as_json=True,
    )
    assert token_json.status_code == 200, token_json.text
    tokens = token_json.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]
    grant_id = tokens["grant_id"]

    reuse = _token_exchange(
        client,
        client_id=client_id,
        code=code2,
        code_verifier=verifier2,
    )
    assert reuse.status_code == 400

    me = client.get("/v1/rbac/me", headers=_bearer(access_token))
    assert me.status_code == 200, me.text

    refresh_resp = _refresh_token_post(
        client,
        {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id},
    )
    assert refresh_resp.status_code == 200, refresh_resp.text
    refreshed = refresh_resp.json()
    new_access = refreshed["access_token"]
    new_refresh = refreshed["refresh_token"]
    assert new_access.startswith("aiorg_mcp_")
    assert new_refresh.startswith("aiorg_mcpr_")
    assert new_access != access_token
    assert new_refresh != refresh_token

    assert client.get("/v1/rbac/me", headers=_bearer(access_token)).status_code == 401
    old_refresh = _refresh_token_post(
        client,
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
    )
    assert old_refresh.status_code == 400

    assert client.get("/v1/rbac/me", headers=_bearer(new_access)).status_code == 200

    revoke = client.delete(f"/v1/access/mcp/grants/{grant_id}", headers=admin)
    assert revoke.status_code == 200, revoke.text

    assert client.get("/v1/rbac/me", headers=_bearer(new_access)).status_code == 401
    post_revoke_refresh = _refresh_token_post(
        client,
        {"grant_type": "refresh_token", "refresh_token": new_refresh},
    )
    assert post_revoke_refresh.status_code == 400


def test_personal_api_keys_rest_write_blocking_and_policies() -> None:
    seed_dogfood()
    client = TestClient(create_app())
    admin = _admin_headers()

    policies_resp = client.get("/v1/access/policies", headers=admin)
    assert policies_resp.status_code == 200
    original_mcp = policies_resp.json()["mcp_policy"]
    original_api = policies_resp.json()["api_policy"]

    try:
        ro_create = client.post(
            "/v1/access/api-keys",
            headers=admin,
            json={"name": f"pytest-ro-{secrets.token_hex(4)}", "scope": "read_only"},
        )
        assert ro_create.status_code == 201, ro_create.text
        ro_body = ro_create.json()
        ro_pat = ro_body["token"]
        assert ro_pat.startswith("aiorg_pat_")
        assert ro_body["masked_hint"]
        assert ro_body["scope"] == "read_only"
        listed = client.get("/v1/access/api-keys", headers=admin).json()["api_keys"]
        listed_match = next(k for k in listed if k["id"] == ro_body["id"])
        assert "token" not in listed_match
        assert listed_match["masked_hint"] == ro_body["masked_hint"]

        assert client.get("/v1/graph", headers=_bearer(ro_pat)).status_code == 200

        pm_id = _product_manager_agent_id(client, admin)
        flag_blocked = client.post(
            "/v1/flags",
            headers=_bearer(ro_pat),
            json={"agent_id": pm_id, "concern": "read_only should not write"},
        )
        assert flag_blocked.status_code == 403

        policy_patch_blocked = client.patch(
            "/v1/access/policies",
            headers=_bearer(ro_pat),
            json={"api_policy": "read_only"},
        )
        assert policy_patch_blocked.status_code == 403

        rw_create = client.post(
            "/v1/access/api-keys",
            headers=admin,
            json={"name": f"pytest-rw-{secrets.token_hex(4)}", "scope": "read_write"},
        )
        assert rw_create.status_code == 201, rw_create.text
        rw_pat = rw_create.json()["token"]
        assert rw_pat.startswith("aiorg_pat_")

        rw_flag = client.post(
            "/v1/flags",
            headers=_bearer(rw_pat),
            json={"agent_id": pm_id, "concern": "read_write PAT flag"},
        )
        assert rw_flag.status_code == 201, rw_flag.text

        clamp_api = _patch_policies(client, admin, api_policy="read_only")
        assert clamp_api.status_code == 200
        assert client.get("/v1/graph", headers=_bearer(rw_pat)).status_code == 200
        assert (
            client.post(
                "/v1/flags",
                headers=_bearer(rw_pat),
                json={"agent_id": pm_id, "concern": "clamped rw pat"},
            ).status_code
            == 403
        )

        disable_api = _patch_policies(client, admin, api_policy="disabled")
        assert disable_api.status_code == 200
        assert client.get("/v1/graph", headers=_bearer(rw_pat)).status_code == 403
        assert (
            client.post(
                "/v1/access/api-keys",
                headers=admin,
                json={"name": "should-fail-disabled", "scope": "read_only"},
            ).status_code
            == 403
        )

        _patch_policies(client, admin, api_policy="read_write", mcp_policy="read_write")

        oauth = _full_oauth_tokens(client, admin, scope="read_write")
        oauth_pat_access = oauth["access_token"]
        assert client.get("/v1/graph", headers=_bearer(oauth_pat_access)).status_code == 200
        assert (
            client.post(
                "/v1/flags",
                headers=_bearer(oauth_pat_access),
                json={"agent_id": pm_id, "concern": "oauth rw"},
            ).status_code
            == 201
        )

        _patch_policies(client, admin, mcp_policy="read_only")
        assert client.get("/v1/graph", headers=_bearer(oauth_pat_access)).status_code == 200
        assert (
            client.post(
                "/v1/flags",
                headers=_bearer(oauth_pat_access),
                json={"agent_id": pm_id, "concern": "oauth clamped"},
            ).status_code
            == 403
        )

        _patch_policies(client, admin, mcp_policy="disabled")
        assert client.get("/v1/graph", headers=_bearer(oauth_pat_access)).status_code == 403
        disabled_refresh = _refresh_token_post(
            client,
            {"grant_type": "refresh_token", "refresh_token": oauth["refresh_token"]},
        )
        assert disabled_refresh.status_code == 403

        disabled_authorize = _oauth_consent_and_code(
            client,
            session_headers=admin,
            client_id=oauth["client_id"],
            code_challenge=oauth["code_challenge"],
            approved=True,
        )
        assert disabled_authorize.status_code == 403
    finally:
        _patch_policies(
            client,
            admin,
            mcp_policy=original_mcp,
            api_policy=original_api,
        )


def test_role_scoping_and_cross_tenant_rls_isolation() -> None:
    seed = seed_dogfood()
    tenant_a_id = UUID(seed["tenant_id"])
    client = TestClient(create_app())
    admin = _admin_headers()
    alice = _user_headers("alice", "sales")

    assert client.patch("/v1/access/policies", headers=alice, json={"api_policy": "read_only"}).status_code == 403
    assert (
        client.get("/v1/access/api-keys", params={"scope": "all"}, headers=alice).status_code == 403
    )
    assert (
        client.get("/v1/access/mcp/grants", params={"scope": "all"}, headers=alice).status_code == 403
    )

    alice_key = client.post(
        "/v1/access/api-keys",
        headers=alice,
        json={"name": f"alice-key-{secrets.token_hex(4)}", "scope": "read_only"},
    )
    assert alice_key.status_code == 201, alice_key.text
    alice_key_id = alice_key.json()["id"]

    alice_list = client.get("/v1/access/api-keys", headers=alice)
    assert alice_list.status_code == 200
    assert any(k["id"] == alice_key_id for k in alice_list.json()["api_keys"])

    admin_key = client.post(
        "/v1/access/api-keys",
        headers=admin,
        json={"name": f"admin-key-{secrets.token_hex(4)}", "scope": "read_only"},
    )
    assert admin_key.status_code == 201, admin_key.text
    admin_key_id = admin_key.json()["id"]

    assert client.delete(f"/v1/access/api-keys/{admin_key_id}", headers=alice).status_code == 403
    assert client.delete(f"/v1/access/api-keys/{admin_key_id}", headers=admin).status_code == 200

    admin_oauth = _full_oauth_tokens(client, admin)
    admin_grant_id = admin_oauth["grant_id"]
    assert client.delete(f"/v1/access/mcp/grants/{admin_grant_id}", headers=alice).status_code == 403

    all_keys = client.get("/v1/access/api-keys", params={"scope": "all"}, headers=admin)
    assert all_keys.status_code == 200
    key_ids = {k["id"] for k in all_keys.json()["api_keys"]}
    assert alice_key_id in key_ids

    all_grants = client.get("/v1/access/mcp/grants", params={"scope": "all"}, headers=admin)
    assert all_grants.status_code == 200

    tenant_a_pat = client.post(
        "/v1/access/api-keys",
        headers=admin,
        json={"name": f"tenant-a-{secrets.token_hex(4)}", "scope": "read_only"},
    ).json()["token"]

    tenant_a_oauth = _full_oauth_tokens(client, admin)
    tenant_a_grant_id = tenant_a_oauth["grant_id"]

    me_a = client.get("/v1/rbac/me", headers=_bearer(tenant_a_pat))
    assert me_a.status_code == 200
    assert me_a.json()["tenant_slug"] == TENANT_SLUG

    with _isolated_tenant() as (tenant_b_id, tenant_b_slug):
        assert tenant_b_id != tenant_a_id
        admin_b = _admin_headers(tenant_b_slug)

        keys_b = client.get("/v1/access/api-keys", params={"scope": "all"}, headers=admin_b)
        assert keys_b.status_code == 200
        b_key_ids = {k["id"] for k in keys_b.json()["api_keys"]}
        assert alice_key_id not in b_key_ids
        assert admin_key_id not in b_key_ids

        grants_b = client.get("/v1/access/mcp/grants", params={"scope": "all"}, headers=admin_b)
        assert grants_b.status_code == 200
        b_grant_ids = {g["id"] for g in grants_b.json()["grants"]}
        assert tenant_a_grant_id not in b_grant_ids

        assert (
            client.delete(f"/v1/access/api-keys/{alice_key_id}", headers=admin_b).status_code == 404
        )
        assert (
            client.delete(f"/v1/access/mcp/grants/{tenant_a_grant_id}", headers=admin_b).status_code
            == 404
        )

        me_cross = client.get("/v1/rbac/me", headers=_bearer(tenant_a_pat))
        assert me_cross.status_code == 200
        assert me_cross.json()["tenant_slug"] == TENANT_SLUG