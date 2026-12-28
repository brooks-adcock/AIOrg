from __future__ import annotations

import json
import secrets
from uuid import UUID

from fastapi.testclient import TestClient

from aiorg import crm, db
from aiorg.seed import TENANT_SLUG, seed_dogfood
from app import create_app
from tests.test_mcp_and_api_auth import (
    _admin_headers,
    _bearer,
    _full_oauth_tokens,
    _patch_policies,
    _user_headers,
)

_READ_TOOL_NAMES = frozenset(
    {
        "get_org_graph",
        "search_contexts",
        "get_context",
        "get_agent",
        "query_crm",
        "get_report",
    }
)
_WRITE_TOOL_NAMES = frozenset(
    {
        "mutate_context",
        "mutate_agent",
        "mutate_crm",
        "manage_flags",
        "manage_access",
        "manage_secrets",
    }
)
_ALL_TOOL_NAMES = _READ_TOOL_NAMES | _WRITE_TOOL_NAMES

_REPORT_SLUGS = (
    "pipeline-forecast",
    "upcoming-renewals",
    "revenue-impact",
    "account-health",
    "pricing-insights",
)


def _client() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


def _mcp_jsonrpc(
    client: TestClient,
    headers: dict[str, str] | None,
    *,
    method: str,
    params: dict | None = None,
    req_id: int | str = 1,
):
    hdrs = dict(headers or {})
    hdrs.setdefault("Content-Type", "application/json")
    return client.post(
        "/mcp",
        headers=hdrs,
        json={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
    )


def _mcp_tool(
    client: TestClient,
    token: str,
    name: str,
    arguments: dict | None = None,
    *,
    req_id: int | str = 1,
):
    return _mcp_jsonrpc(
        client,
        _bearer(token),
        method="tools/call",
        params={"name": name, "arguments": arguments or {}},
        req_id=req_id,
    )


def _mcp_structured(resp) -> dict:
    body = resp.json()
    assert "result" in body, body
    assert body["result"].get("isError") is False, body
    return body["result"]["structuredContent"]


def _mcp_usage_count(conn, tenant_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from usage_events
            where tenant_id = %s and source_type = 'mcp_tool'
            """,
            (tenant_id,),
        )
        return int(cur.fetchone()["n"])


def _context_id_by_path(conn, tenant_id: UUID, path: str) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "select id from contexts where tenant_id = %s and path = %s",
            (tenant_id, path),
        )
        row = cur.fetchone()
    assert row is not None, f"missing context path {path}"
    return str(row["id"])


def _agent_id_by_slug(conn, tenant_id: UUID, slug: str) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "select id from agents where tenant_id = %s and slug = %s",
            (tenant_id, slug),
        )
        row = cur.fetchone()
    assert row is not None, f"missing agent slug {slug}"
    return str(row["id"])


def _count_contexts_title(conn, tenant_id: UUID, title: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from contexts
            where tenant_id = %s and title = %s and not is_archived
            """,
            (tenant_id, title),
        )
        return int(cur.fetchone()["n"])


def _ensure_restricted_group(client: TestClient, admin: dict[str, str], tenant_id: UUID) -> str:
    groups = client.get("/v1/rbac/groups", headers=admin).json()["groups"]
    existing = next((g for g in groups if g["slug"] == "restricted-group"), None)
    swimlanes = {
        "sales": "minimum",
        "product": "view",
        "marketing": "minimum",
        "engineering": "minimum",
        "cx": "minimum",
        "operations": "minimum",
    }
    if existing:
        client.patch(
            f"/v1/rbac/groups/{existing['id']}",
            headers=admin,
            json={
                "swimlane_permissions": swimlanes,
                "members": ["restricted-user"],
            },
        )
        return existing["id"]

    created = client.post(
        "/v1/rbac/groups",
        headers=admin,
        json={
            "slug": "restricted-group",
            "name": "Restricted Group",
            "description": "Pytest RBAC isolation",
            "swimlane_permissions": swimlanes,
            "members": ["restricted-user"],
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def test_mcp_streamable_http_protocol_and_auth_scopes() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    admin = _admin_headers()

    policies = client.get("/v1/access/policies", headers=admin).json()
    original_mcp = policies["mcp_policy"]

    unauth = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert unauth.status_code == 401, unauth.text
    www = unauth.headers.get("WWW-Authenticate", "")
    assert "oauth-protected-resource" in www or "resource_metadata" in www

    assert client.get("/mcp").status_code == 405
    assert client.delete("/mcp").status_code == 204

    try:
        rw_pat_resp = client.post(
            "/v1/access/api-keys",
            headers=admin,
            json={"name": f"mcp-rw-{secrets.token_hex(4)}", "scope": "read_write"},
        )
        assert rw_pat_resp.status_code == 201, rw_pat_resp.text
        rw_pat = rw_pat_resp.json()["token"]

        ro_pat_resp = client.post(
            "/v1/access/api-keys",
            headers=admin,
            json={"name": f"mcp-ro-{secrets.token_hex(4)}", "scope": "read_only"},
        )
        assert ro_pat_resp.status_code == 201, ro_pat_resp.text
        ro_pat = ro_pat_resp.json()["token"]

        oauth_rw = _full_oauth_tokens(client, admin, scope="read_write")
        oauth_ro = _full_oauth_tokens(client, admin, scope="read_only")

        for label, token in (
            ("oauth_rw", oauth_rw["access_token"]),
            ("pat_rw", rw_pat),
        ):
            init = _mcp_jsonrpc(client, _bearer(token), method="initialize")
            assert init.status_code == 200, (label, init.text)
            init_body = init.json()["result"]
            assert init_body["protocolVersion"]
            assert init_body["serverInfo"]["name"] == "aiorg-mcp"
            assert init_body["capabilities"]["tools"]

            ping = _mcp_jsonrpc(client, _bearer(token), method="ping", req_id=2)
            assert ping.status_code == 200
            assert ping.json()["result"] == {}

            tools_list = _mcp_jsonrpc(client, _bearer(token), method="tools/list", req_id=3)
            names = {t["name"] for t in tools_list.json()["result"]["tools"]}
            assert names == set(_ALL_TOOL_NAMES), (label, names)

        ro_tools = _mcp_jsonrpc(client, _bearer(ro_pat), method="tools/list", req_id=4)
        ro_names = {t["name"] for t in ro_tools.json()["result"]["tools"]}
        assert ro_names == set(_READ_TOOL_NAMES)

        ok_read = _mcp_tool(client, ro_pat, "get_org_graph", {})
        assert ok_read.status_code == 200
        assert ok_read.json()["result"]["isError"] is False

        for write_tool in ("mutate_context", "manage_flags"):
            blocked = _mcp_tool(
                client,
                ro_pat,
                write_tool,
                {"action": "list" if write_tool == "manage_flags" else "create"},
            )
            assert blocked.status_code == 403, blocked.text
            err = blocked.json()["error"]
            assert err["code"] == -32003

        with db.connect(tenant_id=tenant_id) as conn:
            before = _mcp_usage_count(conn, tenant_id)

        graph_call = _mcp_tool(client, oauth_rw["access_token"], "get_org_graph", {})
        assert graph_call.status_code == 200

        with db.connect(tenant_id=tenant_id) as conn:
            after = _mcp_usage_count(conn, tenant_id)
            assert after > before
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select metadata
                    from usage_events
                    where tenant_id = %s and source_type = 'mcp_tool'
                    order by created_at desc
                    limit 1
                    """,
                    (tenant_id,),
                )
                meta = cur.fetchone()["metadata"]
                if isinstance(meta, str):
                    meta = json.loads(meta)
                assert meta.get("tool") == "get_org_graph"

        clamp = _patch_policies(client, admin, mcp_policy="read_write")
        assert clamp.status_code == 200
        _patch_policies(client, admin, mcp_policy="read_only")

        still_read = _mcp_tool(client, oauth_rw["access_token"], "get_org_graph", {})
        assert still_read.status_code == 200
        assert still_read.json()["result"]["isError"] is False

        clamped_write = _mcp_tool(
            client,
            oauth_rw["access_token"],
            "manage_flags",
            {"action": "list"},
        )
        assert clamped_write.status_code == 403
        assert clamped_write.json()["error"]["code"] == -32003
    finally:
        _patch_policies(client, admin, mcp_policy=original_mcp)


def test_mcp_read_tools_and_rbac_enforcement() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    admin = _admin_headers()
    sales = _user_headers("sales-viewer", "sales")
    restricted = _user_headers("restricted-user", "restricted-group")

    _ensure_restricted_group(client, admin, tenant_id)

    with db.connect(tenant_id=tenant_id) as conn:
        prospect_calls_id = _context_id_by_path(conn, tenant_id, "raw/prospect-calls")
        positioning_id = _context_id_by_path(conn, tenant_id, "product/positioning-tone")
        product_docs_id = _context_id_by_path(conn, tenant_id, "product/documentation")
        product_manager_id = _agent_id_by_slug(conn, tenant_id, "product-manager")
        inbound_sdr_id = _agent_id_by_slug(conn, tenant_id, "inbound-sdr")

        rw_key = client.post(
            "/v1/access/api-keys",
            headers=restricted,
            json={"name": f"restricted-rw-{secrets.token_hex(4)}", "scope": "read_write"},
        )
        assert rw_key.status_code == 201, rw_key.text
        restricted_token = rw_key.json()["token"]

        sales_rw = client.post(
            "/v1/access/api-keys",
            headers=sales,
            json={"name": f"sales-rw-{secrets.token_hex(4)}", "scope": "read_write"},
        )
        assert sales_rw.status_code == 201, sales_rw.text
        sales_token = sales_rw.json()["token"]

    graph = _mcp_structured(_mcp_tool(client, restricted_token, "get_org_graph", {}))
    min_nodes = [n for n in graph["nodes"] if n.get("effective_permission") == "minimum"]
    assert min_nodes, "expected minimum-permission nodes for restricted-group"
    sample = next(n for n in min_nodes if n.get("node_type") == "context")
    assert "subtitle" not in sample
    assert "path" not in sample

    product_only = _mcp_structured(
        _mcp_tool(
            client,
            restricted_token,
            "get_org_graph",
            {"department": "product", "node_type": "context"},
        )
    )
    assert all(n.get("department") == "product" for n in product_only["nodes"])
    assert all(n.get("node_type") == "context" for n in product_only["nodes"])

    search_sensitive = _mcp_structured(
        _mcp_tool(
            client,
            restricted_token,
            "search_contexts",
            {"query": "Pricing", "limit": 50},
        )
    )
    paths = {item["path"] for item in search_sensitive["items"]}
    assert "sales/pricing-packaging" not in paths
    assert all(item.get("effective_permission") != "minimum" for item in search_sensitive["items"])

    search_prospect = _mcp_structured(
        _mcp_tool(
            client,
            restricted_token,
            "search_contexts",
            {"query": "Prospect", "limit": 50},
        )
    )
    assert not any("prospect" in (i.get("path") or "").lower() for i in search_prospect["items"])

    forbidden_ctx = _mcp_tool(
        client,
        restricted_token,
        "get_context",
        {"context_id": prospect_calls_id},
    )
    assert forbidden_ctx.status_code == 403

    for include_slice in (["versions"], ["entity_links"]):
        slice_resp = _mcp_structured(
            _mcp_tool(
                client,
                sales_token,
                "get_context",
                {"context_id": product_docs_id, "include": include_slice},
            )
        )
        assert include_slice[0] in slice_resp["context"]

    lineage_resp = _mcp_tool(
        client,
        sales_token,
        "get_context",
        {"context_id": product_docs_id, "include": ["lineage"]},
    )
    assert lineage_resp.status_code == 200, lineage_resp.text
    assert "lineage" in lineage_resp.json()["result"]["structuredContent"]["context"]

    children_resp = _mcp_structured(
        _mcp_tool(
            client,
            sales_token,
            "get_context",
            {"context_id": prospect_calls_id, "include": ["children"]},
        )
    )
    assert "children" in children_resp["context"]

    restricted_batch = _mcp_structured(
        _mcp_tool(
            client,
            restricted_token,
            "get_context",
            {
                "context_ids": [product_docs_id, prospect_calls_id],
                "include": ["versions"],
            },
        )
    )
    assert len(restricted_batch["contexts"]) == 2
    blocked = next(c for c in restricted_batch["contexts"] if c.get("id") == prospect_calls_id)
    assert blocked.get("error") == "forbidden"

    by_path = _mcp_structured(
        _mcp_tool(
            client,
            restricted_token,
            "get_context",
            {"path": "product/documentation", "include": ["versions"]},
        )
    )
    assert by_path["context"]["path"] == "product/documentation"

    agent_slug = _mcp_structured(
        _mcp_tool(
            client,
            sales_token,
            "get_agent",
            {
                "slug": "product-manager",
                "include": ["versions", "runs", "connections", "flags"],
            },
        )
    )
    agent = agent_slug["agent"]
    assert agent["slug"] == "product-manager"
    for key in ("versions", "connections", "flags"):
        assert key in agent

    agent_blocked = _mcp_tool(
        client,
        restricted_token,
        "get_agent",
        {"agent_id": inbound_sdr_id},
    )
    assert agent_blocked.status_code == 403

    accounts = _mcp_structured(
        _mcp_tool(client, sales_token, "query_crm", {"entity": "accounts", "limit": 5})
    )
    assert accounts["entity"] == "accounts"
    assert accounts.get("accounts")

    opps = _mcp_structured(
        _mcp_tool(client, sales_token, "query_crm", {"entity": "opportunities", "limit": 5})
    )
    assert opps["items"]

    contacts = _mcp_structured(
        _mcp_tool(client, sales_token, "query_crm", {"entity": "contacts", "limit": 5})
    )
    assert "items" in contacts

    revenue = _mcp_structured(
        _mcp_tool(client, sales_token, "query_crm", {"entity": "revenue_impact", "limit": 10})
    )
    assert revenue["entity"] == "revenue_impact"

    if opps["items"]:
        opp_id = opps["items"][0]["context_id"]
        rest_opp = client.get(
            f"/v1/crm/opportunities/{opp_id}",
            headers=_bearer(sales_token),
        )
        assert rest_opp.status_code == 200, rest_opp.text

    crm_blocked = _mcp_tool(
        client,
        restricted_token,
        "query_crm",
        {"entity": "accounts"},
    )
    assert crm_blocked.status_code == 403

    rest_crm_blocked = client.get("/v1/crm/accounts", headers=_bearer(restricted_token))
    assert rest_crm_blocked.status_code == 403

    for slug in _REPORT_SLUGS:
        report = _mcp_structured(
            _mcp_tool(client, sales_token, "get_report", {"report_slug": slug})
        )
        assert report["report_slug"] == slug
        assert "data" in report

        rest_path = f"/v1/reports/{slug}"
        rest_report = client.get(rest_path, headers=_bearer(sales_token))
        assert rest_report.status_code == 200, (slug, rest_report.text)

    report_blocked = _mcp_tool(
        client,
        restricted_token,
        "get_report",
        {"report_slug": "pipeline-forecast"},
    )
    assert report_blocked.status_code == 403

    rest_report_blocked = client.get(
        "/v1/reports/pipeline-forecast",
        headers=_bearer(restricted_token),
    )
    assert rest_report_blocked.status_code == 403


def test_mcp_write_tools_sme_gate_and_invariants() -> None:
    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])
    client = _client()
    admin = _admin_headers()
    marketing = _user_headers("mcp-marketing", "marketing")
    sales = _user_headers("mcp-sales", "sales")

    rw_resp = client.post(
        "/v1/access/api-keys",
        headers=admin,
        json={"name": f"mcp-write-{secrets.token_hex(4)}", "scope": "read_write"},
    )
    assert rw_resp.status_code == 201, rw_resp.text
    admin_rw = rw_resp.json()["token"]

    marketing_rw_resp = client.post(
        "/v1/access/api-keys",
        headers=marketing,
        json={"name": f"mkt-rw-{secrets.token_hex(4)}", "scope": "read_write"},
    )
    assert marketing_rw_resp.status_code == 201
    marketing_rw = marketing_rw_resp.json()["token"]

    sales_rw_resp = client.post(
        "/v1/access/api-keys",
        headers=sales,
        json={"name": f"sales-crud-{secrets.token_hex(4)}", "scope": "read_write"},
    )
    assert sales_rw_resp.status_code == 201
    sales_rw = sales_rw_resp.json()["token"]

    with db.connect(tenant_id=tenant_id) as conn:
        conversations_id = _context_id_by_path(conn, tenant_id, "raw/prospect-calls")
        positioning_id = _context_id_by_path(conn, tenant_id, "product/positioning-tone")
        pm_id = _agent_id_by_slug(conn, tenant_id, "product-manager")

    cleanup_agent_ids: list[str] = []
    cleanup_context_ids: list[str] = []
    cleanup_crm_context_ids: list[str] = []

    try:
        doc_suffix = secrets.token_hex(4)
        normal_doc = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_context",
                {
                "action": "create",
                "department": "product",
                "node_kind": "document",
                "path": f"product/mcp-doc-{doc_suffix}",
                "title": f"MCP Doc {doc_suffix}",
                "markdown": "# MCP test document\n",
                },
                )
        )
        assert normal_doc["applied"] is True
        assert normal_doc["assessment"] in {"solid", "good", "neutral"}
        assert normal_doc["advice"]
        cleanup_context_ids.append(str(normal_doc["result"]["id"]))

        keyed_suffix = secrets.token_hex(4)
        keyed_col = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_context",
                {
                "action": "create",
                "department": "product",
                "node_kind": "collection",
                "collection_mode": "keyed",
                "path": f"product/mcp-keyed-{keyed_suffix}",
                "title": f"MCP Keyed {keyed_suffix}",
                },
                )
        )
        assert keyed_col["applied"] is True
        assert keyed_col["assessment"] in {"solid", "good", "neutral"}
        cleanup_context_ids.append(str(keyed_col["result"]["id"]))

        accounts_title = "Customer Accounts"
        with db.connect(tenant_id=tenant_id) as conn:
                before_accounts = _count_contexts_title(conn, tenant_id, accounts_title)

        append_draft = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_context",
                {
                "action": "create",
                "department": "sales",
                "node_kind": "collection",
                "collection_mode": "append_only",
                "path": f"sales/mcp-append-accounts-{secrets.token_hex(4)}",
                "title": accounts_title,
                },
                )
        )
        assert append_draft["applied"] is False
        assert append_draft["force_required"] is True
        assert append_draft["assessment"] == "worried"
        assert append_draft["advice"]
        assert append_draft["draft"]["tool"] == "mutate_context"

        with db.connect(tenant_id=tenant_id) as conn:
                after_draft = _count_contexts_title(conn, tenant_id, accounts_title)
        assert after_draft == before_accounts

        append_force = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_context",
                {
                **append_draft["draft"]["arguments"],
                "force": True,
                },
                )
        )
        assert append_force["applied"] is True
        assert append_force.get("forced") is True
        cleanup_context_ids.append(str(append_force["result"]["id"]))

        base_slug = f"mcp-base-agent-{secrets.token_hex(4)}"
        base_agent = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_agent",
                {
                "action": "create",
                "department": "sales",
                "slug": base_slug,
                "name": "Pipeline Rollup Helper",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Roll up weekly pipeline themes for sales leadership.",
                },
                )
        )
        assert base_agent["applied"] is True
        base_agent_id = base_agent["result"]["id"]
        cleanup_agent_ids.append(str(base_agent_id))

        worried_wire = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_agent",
                {
                "action": "set_connections",
                "agent_id": base_agent_id,
                "input_context_ids": [conversations_id],
                },
                )
        )
        assert worried_wire["applied"] is False
        assert worried_wire["force_required"] is True
        assert worried_wire["assessment"] == "worried"
        assert "ear" in worried_wire["advice"].lower() or "call notes" in worried_wire["advice"].lower()

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                """
                select count(*)::int as n
                from agent_version_sources avs
                join agent_versions av on av.id = avs.agent_version_id
                join agents a on a.id = av.agent_id
                where a.tenant_id = %s and a.id = %s and avs.source_context_id = %s
                """,
                (tenant_id, UUID(base_agent_id), UUID(conversations_id)),
                )
                assert cur.fetchone()["n"] == 0

        forced_wire = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_agent",
                {
                **worried_wire["draft"]["arguments"],
                "force": True,
                },
                )
        )
        assert forced_wire["applied"] is True
        assert forced_wire.get("forced") is True
        forced_result = forced_wire["result"]
        assert forced_result.get("agent_id") == base_agent_id or forced_result.get("id") == base_agent_id

        guidance_commit = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_context",
                {
                "action": "commit_version",
                "context_id": positioning_id,
                "markdown": "# Positioning & Tone\n\nHuman guidance edit via MCP.\n",
                "change_summary": "MCP guidance commit",
                },
                )
        )
        assert guidance_commit["applied"] is True
        assert guidance_commit["assessment"] in {"solid", "good", "neutral", "worried", "terrified"}

        synth_slug = f"mcp-synth-{secrets.token_hex(4)}"
        wire_guidance = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_agent",
                {
                "action": "create",
                "department": "product",
                "slug": synth_slug,
                "name": "MCP Synth Agent",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Synthesize product insights from upstream contexts.",
                "output_context_ids": [positioning_id],
                },
                )
        )
        assert wire_guidance["applied"] is False
        assert wire_guidance["assessment"] == "terrified"
        assert wire_guidance["force_required"] is True

        force_guidance = _mcp_tool(
        client,
        admin_rw,
        "mutate_agent",
        {
                **wire_guidance["draft"]["arguments"],
                "force": True,
        },
                )
        assert force_guidance.status_code == 200, force_guidance.text
        force_body = force_guidance.json()["result"]
        assert force_body["isError"] is True
        assert "guidance" in force_body["structuredContent"]["error"].lower()

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                """
                select max(version_num)::int as max_v
                from agent_versions av
                join agents a on a.id = av.agent_id
                where a.tenant_id = %s and a.id = %s
                """,
                (tenant_id, UUID(pm_id)),
                )
                before_v = int(cur.fetchone()["max_v"])

        version_bump = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_agent",
                {
                "action": "update_version",
                "agent_id": pm_id,
                "prompt": "You are the product manager. Updated via MCP mutate_agent.\n",
                "model": "claude-sonnet-4-6",
                "change_summary": "MCP version bump",
                },
                )
        )
        assert version_bump["applied"] is True
        new_v = version_bump["result"]["version_num"]
        assert int(new_v) == before_v + 1

        secret_draft = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "mutate_agent",
                {
                "action": "create",
                "department": "engineering",
                "slug": f"mcp-secret-{secrets.token_hex(4)}",
                "name": "Secret Leak Agent",
                "executor_kind": "llm",
                "model": "claude-sonnet-4-6",
                "prompt": "Use this key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789",
                },
                )
        )
        assert secret_draft["applied"] is False
        assert secret_draft["assessment"] == "terrified"
        assert secret_draft["draft"]

        account_create = _mcp_structured(
            _mcp_tool(
                client,
                sales_rw,
                "mutate_crm",
                {
                "entity": "account",
                "action": "create",
                "commercial": {"name": f"MCP Account {secrets.token_hex(3)}"},
                },
                )
        )
        account_ctx = account_create["context_id"]

        opp_create = _mcp_structured(
            _mcp_tool(
                client,
                sales_rw,
                "mutate_crm",
                {
                "entity": "opportunity",
                "action": "create",
                "commercial": {
                "name": f"MCP Opp {secrets.token_hex(3)}",
                "account_context_id": account_ctx,
                "amount_cents": 10_000_00,
                "probability_pct": 20,
                },
                },
                )
        )
        opp_ctx = opp_create["context_id"]

        contact_create = _mcp_structured(
            _mcp_tool(
                client,
                sales_rw,
                "mutate_crm",
                {
                "entity": "contact",
                "action": "create",
                "commercial": {
                "account_context_id": account_ctx,
                "full_name": "MCP Contact",
                "email": f"mcp-{secrets.token_hex(4)}@example.com",
                },
                },
                )
        )
        contact_ctx = contact_create["context_id"]

        _mcp_structured(
            _mcp_tool(
                client,
                sales_rw,
                "mutate_crm",
                {
                "entity": "account",
                "action": "patch",
                "context_id": account_ctx,
                "operational": {"next_step": "MCP patch"},
                },
                )
        )

        with db.connect(tenant_id=tenant_id) as conn:
            gap_id = _context_id_by_path(conn, tenant_id, "research/product-gaps")
        _mcp_structured(
            _mcp_tool(
                client,
                sales_rw,
                "mutate_crm",
                {
                    "entity": "link",
                    "action": "create",
                    "source_context_id": gap_id,
                    "entity_context_id": account_ctx,
                    "entity_kind": "account",
                    "link_kind": "related",
                },
            )
        )

        view_only_block = _mcp_tool(
            client,
            marketing_rw,
            "mutate_crm",
            {
                "entity": "account",
                "action": "create",
                "commercial": {"name": "Should Fail"},
            },
        )
        assert view_only_block.status_code == 403

        with db.connect(tenant_id=tenant_id) as conn:
            sf_sync = crm.sync_salesforce_batch(
                conn,
                tenant_id=tenant_id,
                accounts=[
                    {
                        "external_id": f"MCP-SF-{secrets.token_hex(4)}",
                        "name": "SF MCP Managed",
                        "arr_cents": 99_00,
                    }
                ],
            )
        sf_id = str(sf_sync["account_ids"][0])
        cleanup_crm_context_ids.extend([contact_ctx, opp_ctx, account_ctx, sf_id])

        sf_lock = _mcp_tool(
            client,
            sales_rw,
            "mutate_crm",
            {
                "entity": "account",
                "action": "patch",
                "context_id": sf_id,
                "commercial": {"arr_cents": 1},
            },
        )
        assert sf_lock.status_code == 200
        assert sf_lock.json()["result"]["isError"] is True

        flag_create = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "manage_flags",
                {
                    "action": "create",
                    "agent_id": pm_id,
                    "summary": "MCP flag for RBAC test",
                },
            )
        )
        flag_id = flag_create["flag"]["id"]

        listed = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "manage_flags",
                {"action": "list", "agent_id": pm_id, "addressed": False},
            )
        )
        assert any(f["id"] == flag_id for f in listed["flags"])

        addressed = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "manage_flags",
                {"action": "address", "flag_id": flag_id},
            )
        )
        assert addressed["flag"]["addressed"] is True

        reopened = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "manage_flags",
                {"action": "reopen", "flag_id": flag_id},
            )
        )
        assert reopened["flag"]["addressed"] is False

        policies = _mcp_structured(
            _mcp_tool(
                client,
                admin_rw,
                "manage_access",
                {"action": "get_policies"},
            )
        )
        assert "policies" in policies

        groups = _mcp_structured(
            _mcp_tool(client, admin_rw, "manage_access", {"action": "list_groups"})
        )
        assert groups["groups"]

        non_admin_policy = _mcp_tool(
            client,
            marketing_rw,
            "manage_access",
            {"action": "update_policies", "mcp_policy": "read_write"},
        )
        assert non_admin_policy.status_code == 403

        sec_headers = _user_headers("sec-mcp", "security-it")
        sec_rw = client.post(
            "/v1/access/api-keys",
            headers=sec_headers,
            json={"name": f"sec-{secrets.token_hex(4)}", "scope": "read_write"},
        )
        assert sec_rw.status_code == 201
        sec_token = sec_rw.json()["token"]

        secret_name = f"MCP Zendesk {secrets.token_hex(3)}"
        raw_secret = "zd_mcp_secret_abcd1234efgh"
        created_secret = _mcp_structured(
            _mcp_tool(
                client,
                sec_token,
                "manage_secrets",
                {
                    "action": "create",
                    "name": secret_name,
                    "connector_type": "zendesk",
                    "secret_value": raw_secret,
                    "description": "pytest mcp",
                },
            )
        )
        secret_row = created_secret["secret"]
        secret_id = secret_row["id"]
        assert "secret_value" not in secret_row
        assert secret_row.get("masked_hint")
        assert raw_secret not in json.dumps(created_secret)

        listed_secrets = _mcp_structured(
            _mcp_tool(client, sec_token, "manage_secrets", {"action": "list"})
        )
        match = next(s for s in listed_secrets["secrets"] if s["id"] == secret_id)
        assert "secret_value" not in match

        updated = _mcp_structured(
            _mcp_tool(
                client,
                sec_token,
                "manage_secrets",
                {
                    "action": "update",
                    "secret_id": secret_id,
                    "name": f"{secret_name} Rotated",
                },
            )
        )
        assert updated["secret"]["name"].startswith(secret_name)

        _mcp_structured(
            _mcp_tool(
                client,
                sec_token,
                "manage_secrets",
                {"action": "delete", "secret_id": secret_id},
            )
        )

        sales_secret_block = _mcp_tool(
            client,
            sales_rw,
            "manage_secrets",
            {"action": "list"},
        )
        if sales_secret_block.status_code == 200:
            list_body = sales_secret_block.json()["result"]["structuredContent"]
            for item in list_body.get("secrets", []):
                assert "secret_value" not in item

        sales_secret_mutate = _mcp_tool(
            client,
            sales_rw,
            "manage_secrets",
            {
                "action": "create",
                "name": "blocked",
                "connector_type": "zendesk",
                "secret_value": "nope",
            },
        )
        assert sales_secret_mutate.status_code == 403
    finally:
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                for context_id in cleanup_crm_context_ids:
                    cur.execute(
                        "delete from contexts where tenant_id = %s and id = %s",
                        (tenant_id, UUID(context_id)),
                    )
                for context_id in cleanup_context_ids:
                    cur.execute(
                        "delete from contexts where tenant_id = %s and id = %s",
                        (tenant_id, UUID(context_id)),
                    )
                for agent_id in cleanup_agent_ids:
                    cur.execute(
                        "delete from agents where tenant_id = %s and id = %s",
                        (tenant_id, UUID(agent_id)),
                    )
