"""Scripted external MCP OAuth + PAT REST clients (TestClient mirror of scripts/test_mcp_and_api_client.py)."""

from __future__ import annotations

import secrets
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import db
from aiorg.seed import seed_dogfood
from app import create_app
from tests.test_mcp_and_api_auth import (
    REDIRECT_URI,
    _admin_headers,
    _bearer,
    _full_oauth_tokens,
    _isolated_tenant,
    _oauth_consent_and_code,
    _patch_policies,
    _pkce_pair,
    _product_manager_agent_id,
    _refresh_token_post,
    _register_oauth_client,
    _token_exchange,
    _user_headers,
)
from tests.test_mcp_tools_and_server import (
    _ALL_TOOL_NAMES,
    _ensure_restricted_group,
    _mcp_jsonrpc,
    _mcp_structured,
    _mcp_tool,
)


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def test_scripted_external_mcp_and_api_clients() -> None:
    seed_dogfood()
    client = _client()
    admin = _admin_headers()

    policies_resp = client.get("/v1/access/policies", headers=admin)
    assert policies_resp.status_code == 200
    original_mcp = policies_resp.json()["mcp_policy"]
    original_api = policies_resp.json()["api_policy"]

    unauth = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert unauth.status_code == 401
    www = unauth.headers.get("WWW-Authenticate", "")
    assert "oauth-protected-resource" in www or "resource_metadata" in www

    assert client.get("/.well-known/oauth-protected-resource").status_code == 200
    assert client.get("/.well-known/oauth-authorization-server").status_code == 200

    client_id = _register_oauth_client(client)
    verifier, challenge = _pkce_pair()
    state = f"scripted-{secrets.token_hex(4)}"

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
    assert redirect.status_code == 302
    assert "oauth_authorize=1" in redirect.headers["location"]

    consent = _oauth_consent_and_code(
        client,
        session_headers=admin,
        client_id=client_id,
        code_challenge=challenge,
        scope="read_write",
        state=state,
        approved=True,
    )
    assert consent.status_code == 200
    code = consent.json()["code"]

    token_resp = _token_exchange(
        client,
        client_id=client_id,
        code=code,
        code_verifier=verifier,
        as_json=False,
    )
    assert token_resp.status_code == 200
    tokens = token_resp.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]
    grant_id = tokens["grant_id"]
    assert access_token.startswith("aiorg_mcp_")
    assert refresh_token.startswith("aiorg_mcpr_")

    init = _mcp_jsonrpc(client, _bearer(access_token), method="initialize")
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "aiorg-mcp"

    assert _mcp_jsonrpc(client, _bearer(access_token), method="ping", req_id=2).json()["result"] == {}

    tools_list = _mcp_jsonrpc(client, _bearer(access_token), method="tools/list", req_id=3)
    names = {t["name"] for t in tools_list.json()["result"]["tools"]}
    assert names == set(_ALL_TOOL_NAMES)

    assert _mcp_structured(_mcp_tool(client, access_token, "get_org_graph", {}))
    assert _mcp_structured(
        _mcp_tool(client, access_token, "search_contexts", {"query": "product", "limit": 5})
    )
    crm = _mcp_structured(
        _mcp_tool(client, access_token, "query_crm", {"entity": "accounts", "limit": 5})
    )
    assert crm["entity"] == "accounts"
    report = _mcp_structured(
        _mcp_tool(client, access_token, "get_report", {"report_slug": "pipeline-forecast"})
    )
    assert report["report_slug"] == "pipeline-forecast"

    append_draft = _mcp_structured(
        _mcp_tool(
            client,
            access_token,
            "mutate_context",
            {
                "action": "create",
                "department": "sales",
                "node_kind": "collection",
                "collection_mode": "append_only",
                "path": f"sales/scripted-append-{secrets.token_hex(4)}",
                "title": "Customer Accounts",
            },
        )
    )
    assert append_draft["applied"] is False
    assert append_draft["force_required"] is True
    assert append_draft["assessment"] == "worried"

    append_force = _mcp_structured(
        _mcp_tool(
            client,
            access_token,
            "mutate_context",
            {**append_draft["draft"]["arguments"], "force": True},
        )
    )
    assert append_force["applied"] is True
    context_id = append_force["result"]["id"]
    cleanup = _mcp_structured(
        _mcp_tool(
            client,
            access_token,
            "mutate_context",
            {"action": "delete", "context_id": context_id},
        )
    )
    assert cleanup["applied"] is True

    refresh_resp = _refresh_token_post(
        client,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
        as_json=False,
    )
    assert refresh_resp.status_code == 200
    refreshed = refresh_resp.json()
    new_access = refreshed["access_token"]
    new_refresh = refreshed["refresh_token"]
    assert new_access != access_token
    assert client.get("/v1/rbac/me", headers=_bearer(new_access)).status_code == 200
    assert client.get("/v1/rbac/me", headers=_bearer(access_token)).status_code == 401
    access_token = new_access

    try:
        assert _patch_policies(client, admin, mcp_policy="read_only").status_code == 200
        assert _mcp_tool(client, access_token, "get_org_graph", {}).status_code == 200
        blocked = _mcp_tool(client, access_token, "manage_flags", {"action": "list"})
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == -32003
    finally:
        _patch_policies(client, admin, mcp_policy=original_mcp)

    assert client.delete(f"/v1/access/mcp/grants/{grant_id}", headers=admin).status_code == 200
    assert client.get("/v1/rbac/me", headers=_bearer(access_token)).status_code == 401

    pm_id = _product_manager_agent_id(client, admin)

    ro = client.post(
        "/v1/access/api-keys",
        headers=admin,
        json={"name": f"scripted-ro-{secrets.token_hex(4)}", "scope": "read_only"},
    )
    assert ro.status_code == 201
    ro_pat = ro.json()["token"]
    ro_id = ro.json()["id"]
    assert ro_pat.startswith("aiorg_pat_")
    assert client.get("/v1/graph", headers=_bearer(ro_pat)).status_code == 200
    assert _mcp_tool(client, ro_pat, "get_org_graph", {}).status_code == 200
    assert (
        client.post(
            "/v1/flags",
            headers=_bearer(ro_pat),
            json={"agent_id": pm_id, "concern": "scripted read_only"},
        ).status_code
        == 403
    )
    assert (
        _mcp_tool(
            client,
            ro_pat,
            "mutate_context",
            {"action": "create", "department": "product", "node_kind": "document"},
        ).status_code
        == 403
    )

    rw = client.post(
        "/v1/access/api-keys",
        headers=admin,
        json={"name": f"scripted-rw-{secrets.token_hex(4)}", "scope": "read_write"},
    )
    assert rw.status_code == 201
    rw_pat = rw.json()["token"]
    rw_id = rw.json()["id"]
    assert client.get("/v1/graph", headers=_bearer(rw_pat)).status_code == 200
    rw_tools = _mcp_jsonrpc(client, _bearer(rw_pat), method="tools/list")
    rw_names = {t["name"] for t in rw_tools.json()["result"]["tools"]}
    assert rw_names == set(_ALL_TOOL_NAMES)

    try:
        assert _patch_policies(client, admin, api_policy="disabled").status_code == 200
        assert client.get("/v1/graph", headers=_bearer(rw_pat)).status_code == 403
    finally:
        _patch_policies(client, admin, api_policy=original_api)

    assert client.delete(f"/v1/access/api-keys/{ro_id}", headers=admin).status_code == 200
    assert client.delete(f"/v1/access/api-keys/{rw_id}", headers=admin).status_code == 200
    assert client.get("/v1/graph", headers=_bearer(ro_pat)).status_code == 401
    assert client.get("/v1/graph", headers=_bearer(rw_pat)).status_code == 401


def test_scripted_isolated_tenant_token_binding() -> None:
    seed = seed_dogfood()
    tenant_a_id = UUID(seed["tenant_id"])
    client = _client()

    with _isolated_tenant() as (tenant_b_id, tenant_b_slug):
        admin_b = _admin_headers(tenant_b_slug)

        oauth_b = _full_oauth_tokens(client, admin_b, scope="read_write")
        me_b = client.get("/v1/rbac/me", headers=_bearer(oauth_b["access_token"]))
        assert me_b.status_code == 200
        assert me_b.json()["tenant_slug"] == tenant_b_slug

        pat_b = client.post(
            "/v1/access/api-keys",
            headers=admin_b,
            json={"name": f"isolated-{secrets.token_hex(4)}", "scope": "read_only"},
        )
        assert pat_b.status_code == 201
        pat_token = pat_b.json()["token"]
        me_pat = client.get("/v1/rbac/me", headers=_bearer(pat_token))
        assert me_pat.status_code == 200
        assert me_pat.json()["tenant_slug"] == tenant_b_slug
        assert UUID(me_pat.json()["tenant_id"]) == tenant_b_id
        assert tenant_b_id != tenant_a_id

        client.delete(f"/v1/access/mcp/grants/{oauth_b['grant_id']}", headers=admin_b)
        client.delete(f"/v1/access/api-keys/{pat_b.json()['id']}", headers=admin_b)


def test_scripted_restricted_user_rbac_via_pat_and_mcp() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    admin = _admin_headers()
    restricted = _user_headers("restricted-user", "restricted-group")

    _ensure_restricted_group(client, admin, tenant_id)

    key = client.post(
        "/v1/access/api-keys",
        headers=restricted,
        json={"name": f"restricted-scripted-{secrets.token_hex(4)}", "scope": "read_write"},
    )
    assert key.status_code == 201
    token = key.json()["token"]
    key_id = key.json()["id"]

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id from contexts
                where tenant_id = %s and path = 'raw/prospect-calls' and not is_archived
                """,
                (tenant_id,),
            )
            prospect_id = str(cur.fetchone()["id"])

    assert _mcp_tool(client, token, "get_context", {"context_id": prospect_id}).status_code == 403
    assert (
        _mcp_tool(client, token, "query_crm", {"entity": "accounts", "limit": 3}).status_code == 403
    )
    assert (
        _mcp_tool(
            client,
            token,
            "get_report",
            {"report_slug": "pipeline-forecast"},
        ).status_code
        == 403
    )

    assert client.get("/v1/crm/accounts", headers=_bearer(token)).status_code == 403
    assert client.get("/v1/reports/pipeline-forecast", headers=_bearer(token)).status_code == 403

    admin_key = client.post(
        "/v1/access/api-keys",
        headers=admin,
        json={"name": f"admin-rbac-{secrets.token_hex(4)}", "scope": "read_only"},
    )
    assert admin_key.status_code == 201
    admin_key_id = admin_key.json()["id"]
    assert client.delete(f"/v1/access/api-keys/{admin_key_id}", headers=restricted).status_code == 403

    assert client.delete(f"/v1/access/api-keys/{key_id}", headers=restricted).status_code == 200
    assert client.delete(f"/v1/access/api-keys/{admin_key_id}", headers=admin).status_code == 200