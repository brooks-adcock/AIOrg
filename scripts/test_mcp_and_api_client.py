#!/usr/bin/env python3
"""Host-side dogfood harness: external MCP OAuth 2.1 + PKCE and PAT REST clients (stdlib only)."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REDIRECT_URI = "http://localhost:3000/oauth/callback"

ALL_TOOL_NAMES = frozenset(
    {
        "get_org_graph",
        "search_contexts",
        "get_context",
        "get_agent",
        "query_crm",
        "get_report",
        "mutate_context",
        "mutate_agent",
        "mutate_crm",
        "manage_flags",
        "manage_access",
        "manage_secrets",
    }
)


class HttpClient:
    def __init__(self, base_url: str) -> None:
        self.base = base_url.rstrip("/")

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict | None = None,
        form_body: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"{self.base}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"

        data: bytes | None = None
        hdrs = dict(headers or {})
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif form_body is not None:
            data = urllib.parse.urlencode(form_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")

        req = urllib.request.Request(url, data=data, method=method.upper(), headers=hdrs)
        opener = urllib.request.build_opener() if allow_redirects else self._build_no_redirect_opener()
        try:
            with opener.open(req, timeout=120) as resp:
                status = resp.status
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                body = resp.read()
                return status, resp_headers, body
        except urllib.error.HTTPError as exc:
            body = exc.read()
            resp_headers = {k.lower(): v for k, v in exc.headers.items()}
            return exc.code, resp_headers, body

    def _build_no_redirect_opener(self) -> urllib.request.OpenerDirector:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
                return None

        return urllib.request.build_opener(NoRedirect)

    def json(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict | None = None,
        form_body: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> tuple[int, dict[str, str], Any]:
        status, hdrs, raw = self.request(
            method,
            path,
            headers=headers,
            json_body=json_body,
            form_body=form_body,
            query=query,
            allow_redirects=allow_redirects,
        )
        if not raw:
            return status, hdrs, None
        try:
            return status, hdrs, json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return status, hdrs, raw.decode("utf-8", errors="replace")


class Harness:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.passes = 0

    def ok(self, label: str) -> None:
        self.passes += 1
        print(f"PASS  {label}")

    def fail(self, label: str, detail: str = "") -> None:
        msg = f"{label}" + (f": {detail}" if detail else "")
        self.failures.append(msg)
        print(f"FAIL  {msg}")

    def check(self, label: str, condition: bool, detail: str = "") -> bool:
        if condition:
            self.ok(label)
            return True
        self.fail(label, detail)
        return False

    def exit_code(self) -> int:
        print(f"\n{self.passes} passed, {len(self.failures)} failed")
        return 0 if not self.failures else 1


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(43)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _session_headers(tenant: str, user: str) -> dict[str, str]:
    return {"X-Tenant-Slug": tenant, "X-Dev-User-Id": user}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mcp_jsonrpc(
    http: HttpClient,
    token: str | None,
    *,
    method: str,
    params: dict | None = None,
    req_id: int | str = 1,
) -> tuple[int, dict[str, str], Any]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers.update(_bearer(token))
    return http.json(
        "POST",
        "/mcp",
        headers=headers,
        json_body={"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}},
    )


def _mcp_tool(
    http: HttpClient,
    token: str,
    name: str,
    arguments: dict | None = None,
    *,
    req_id: int | str = 1,
) -> tuple[int, dict[str, str], Any]:
    return _mcp_jsonrpc(
        http,
        token,
        method="tools/call",
        params={"name": name, "arguments": arguments or {}},
        req_id=req_id,
    )


def _structured_mcp(body: Any) -> dict | None:
    if not isinstance(body, dict) or "result" not in body:
        return None
    result = body["result"]
    if isinstance(result, dict) and result.get("isError") is False:
        return result.get("structuredContent")
    return None


def _patch_policies(
    http: HttpClient,
    session: dict[str, str],
    *,
    mcp_policy: str | None = None,
    api_policy: str | None = None,
) -> tuple[int, Any]:
    body: dict[str, str] = {}
    if mcp_policy is not None:
        body["mcp_policy"] = mcp_policy
    if api_policy is not None:
        body["api_policy"] = api_policy
    status, _, payload = http.json(
        "PATCH",
        "/v1/access/policies",
        headers={**session, "Content-Type": "application/json"},
        json_body=body,
    )
    return status, payload


def _product_manager_id_session(http: HttpClient, session: dict[str, str]) -> str | None:
    status, _, graph = http.json("GET", "/v1/graph", headers=session)
    if status != 200 or not isinstance(graph, dict):
        return None
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if node.get("node_type") == "agent" and node.get("slug") == "product-manager":
            return node.get("id")
    return None


def run_mcp_oauth_flow(
    http: HttpClient,
    h: Harness,
    session: dict[str, str],
) -> dict[str, str] | None:
    status, hdrs, _ = http.request("POST", "/mcp", json_body={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    www = hdrs.get("www-authenticate", "")
    h.check(
        "MCP unauthenticated POST /mcp returns 401",
        status == 401,
        f"status={status}",
    )
    h.check(
        "WWW-Authenticate points to oauth-protected-resource",
        "oauth-protected-resource" in www or "resource_metadata" in www,
        www,
    )

    pr_status, _, pr = http.json("GET", "/.well-known/oauth-protected-resource")
    h.check("oauth-protected-resource metadata", pr_status == 200 and isinstance(pr, dict))
    if isinstance(pr, dict):
        h.check("resource ends with /mcp", str(pr.get("resource", "")).endswith("/mcp"))

    as_status, _, as_meta = http.json("GET", "/.well-known/oauth-authorization-server")
    h.check("oauth-authorization-server metadata", as_status == 200 and isinstance(as_meta, dict))

    reg_status, _, reg = http.json(
        "POST",
        "/v1/oauth/register",
        headers={"Content-Type": "application/json"},
        json_body={
            "client_name": f"dogfood-mcp-{secrets.token_hex(4)}",
            "redirect_uris": [REDIRECT_URI],
        },
    )
    if not h.check("dynamic OAuth client registration", reg_status == 201 and isinstance(reg, dict)):
        return None
    client_id = reg.get("client_id", "")
    h.check("client_id prefix", client_id.startswith("mcp_client_"), client_id)

    verifier, challenge = _pkce_pair()
    state = f"dogfood-{secrets.token_hex(4)}"
    redir_status, redir_hdrs, _ = http.request(
        "GET",
        "/v1/oauth/authorize",
        query={
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "read_write",
            "state": state,
        },
        allow_redirects=False,
    )
    location = redir_hdrs.get("location", "")
    h.check("GET /v1/oauth/authorize redirects 302", redir_status == 302, f"status={redir_status}")
    h.check("redirect includes oauth_authorize=1", "oauth_authorize=1" in location, location)

    consent_status, _, consent = http.json(
        "POST",
        "/v1/oauth/authorize",
        headers={**session, "Content-Type": "application/json"},
        json_body={
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "read_write",
            "state": state,
            "approved": True,
        },
    )
    if not h.check("OAuth consent approved", consent_status == 200 and isinstance(consent, dict)):
        return None
    code = consent.get("code")
    h.check("authorization code issued", bool(code), str(consent))

    tok_status, _, tokens = http.json(
        "POST",
        "/v1/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        form_body={
            "grant_type": "authorization_code",
            "code": str(code),
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": verifier,
        },
    )
    if not h.check("token exchange (form)", tok_status == 200 and isinstance(tokens, dict)):
        return None
    access = tokens.get("access_token", "")
    refresh = tokens.get("refresh_token", "")
    grant_id = tokens.get("grant_id", "")
    h.check("access_token aiorg_mcp_", access.startswith("aiorg_mcp_"), access[:20])
    h.check("refresh_token aiorg_mcpr_", refresh.startswith("aiorg_mcpr_"), refresh[:20])
    h.check("grant_id present", bool(grant_id), str(tokens))

    return {
        "access_token": access,
        "refresh_token": refresh,
        "grant_id": grant_id,
        "client_id": client_id,
    }


def run_mcp_tools(
    http: HttpClient,
    h: Harness,
    access_token: str,
) -> str | None:
    init_status, _, init_body = _mcp_jsonrpc(http, access_token, method="initialize")
    h.check("MCP initialize", init_status == 200)
    if isinstance(init_body, dict):
        result = init_body.get("result") or {}
        h.check(
            "initialize serverInfo",
            result.get("serverInfo", {}).get("name") == "aiorg-mcp",
            str(result),
        )

    ping_status, _, ping_body = _mcp_jsonrpc(http, access_token, method="ping", req_id=2)
    h.check("MCP ping", ping_status == 200 and isinstance(ping_body, dict) and ping_body.get("result") == {})

    tl_status, _, tl_body = _mcp_jsonrpc(http, access_token, method="tools/list", req_id=3)
    names: set[str] = set()
    if isinstance(tl_body, dict):
        tools = (tl_body.get("result") or {}).get("tools") or []
        names = {t.get("name") for t in tools if isinstance(t, dict)}
    h.check("tools/list has 12 tools", names == set(ALL_TOOL_NAMES), f"missing={ALL_TOOL_NAMES - names}")

    graph = _structured_mcp(_mcp_tool(http, access_token, "get_org_graph", {}, req_id=10)[2])
    h.check("get_org_graph", isinstance(graph, dict) and "nodes" in graph)

    search = _structured_mcp(
        _mcp_tool(http, access_token, "search_contexts", {"query": "product", "limit": 5}, req_id=11)[2]
    )
    h.check("search_contexts", isinstance(search, dict) and "items" in search)

    crm = _structured_mcp(
        _mcp_tool(http, access_token, "query_crm", {"entity": "accounts", "limit": 5}, req_id=12)[2]
    )
    h.check(
        "query_crm accounts",
        isinstance(crm, dict) and crm.get("entity") == "accounts",
        str(crm)[:200] if crm else "no body",
    )

    report = _structured_mcp(
        _mcp_tool(
            http,
            access_token,
            "get_report",
            {"report_slug": "pipeline-forecast"},
            req_id=13,
        )[2]
    )
    h.check(
        "get_report pipeline-forecast",
        isinstance(report, dict) and report.get("report_slug") == "pipeline-forecast",
        str(report)[:200] if report else "no body",
    )

    append_path = f"sales/mcp-dogfood-append-{secrets.token_hex(4)}"
    draft = _structured_mcp(
        _mcp_tool(
            http,
            access_token,
            "mutate_context",
            {
                "action": "create",
                "department": "sales",
                "node_kind": "collection",
                "collection_mode": "append_only",
                "path": append_path,
                "title": "Customer Accounts",
            },
            req_id=14,
        )[2]
    )
    if not isinstance(draft, dict):
        h.fail("mutate_context SME draft", "no structured body")
        return None
    h.check("SME draft applied false", draft.get("applied") is False)
    h.check("SME force_required", draft.get("force_required") is True)
    h.check("SME assessment worried", draft.get("assessment") == "worried")

    forced = _structured_mcp(
        _mcp_tool(
            http,
            access_token,
            "mutate_context",
            {**(draft.get("draft") or {}).get("arguments", {}), "force": True},
            req_id=15,
        )[2]
    )
    h.check("SME force applied true", isinstance(forced, dict) and forced.get("applied") is True)
    context_id = None
    if isinstance(forced, dict):
        result = forced.get("result") or {}
        context_id = result.get("id") or result.get("context_id")

    if context_id:
        deleted = _structured_mcp(
            _mcp_tool(
                http,
                access_token,
                "mutate_context",
                {"action": "delete", "context_id": context_id},
                req_id=16,
            )[2]
        )
        h.check("cleanup delete test context", isinstance(deleted, dict) and deleted.get("applied") is True)
    else:
        h.fail("cleanup context_id", "missing from force result")

    return context_id


def run_refresh_rotation(
    http: HttpClient,
    h: Harness,
    oauth: dict[str, str],
) -> dict[str, str]:
    old_access = oauth["access_token"]
    old_refresh = oauth["refresh_token"]
    client_id = oauth["client_id"]

    ref_status, _, refreshed = http.json(
        "POST",
        "/v1/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        form_body={
            "grant_type": "refresh_token",
            "refresh_token": old_refresh,
            "client_id": client_id,
        },
    )
    if not h.check("refresh_token rotation", ref_status == 200 and isinstance(refreshed, dict)):
        return oauth
    new_access = refreshed.get("access_token", "")
    new_refresh = refreshed.get("refresh_token", "")
    h.check("new access token differs", new_access != old_access and new_access.startswith("aiorg_mcp_"))

    me_new, _, _ = http.json("GET", "/v1/rbac/me", headers=_bearer(new_access))
    h.check("new access token works", me_new == 200)

    me_old, _, _ = http.json("GET", "/v1/rbac/me", headers=_bearer(old_access))
    h.check("old access token rejected 401", me_old == 401)

    oauth["access_token"] = new_access
    oauth["refresh_token"] = new_refresh
    if refreshed.get("grant_id"):
        oauth["grant_id"] = refreshed["grant_id"]
    return oauth


def run_mcp_policy_toggle(
    http: HttpClient,
    h: Harness,
    session: dict[str, str],
    access_token: str,
) -> None:
    pol_status, _, policies = http.json("GET", "/v1/access/policies", headers=session)
    original_mcp = "read_write"
    if pol_status == 200 and isinstance(policies, dict):
        original_mcp = policies.get("mcp_policy", original_mcp)

    try:
        patch_status, _ = _patch_policies(http, session, mcp_policy="read_only")
        h.check("mcp_policy read_only patch", patch_status == 200, f"status={patch_status}")

        read_status, _, _ = _mcp_tool(http, access_token, "get_org_graph", {}, req_id=20)
        h.check("read tool succeeds under read_only policy", read_status == 200)

        write_status, _, write_body = _mcp_tool(
            http,
            access_token,
            "manage_flags",
            {"action": "list"},
            req_id=21,
        )
        h.check("write tool 403 under read_only policy", write_status == 403, str(write_body)[:200])
    finally:
        restore_status, _ = _patch_policies(http, session, mcp_policy=original_mcp)
        h.check("mcp_policy restored", restore_status == 200, f"status={restore_status}")


def run_pat_flow(http: HttpClient, h: Harness, session: dict[str, str]) -> None:
    ro_status, _, ro = http.json(
        "POST",
        "/v1/access/api-keys",
        headers={**session, "Content-Type": "application/json"},
        json_body={"name": f"dogfood-ro-{secrets.token_hex(4)}", "scope": "read_only"},
    )
    if not h.check("create read_only PAT", ro_status == 201 and isinstance(ro, dict)):
        return
    ro_pat = ro.get("token", "")
    ro_id = ro.get("id", "")
    h.check("read_only PAT prefix", ro_pat.startswith("aiorg_pat_"), ro_pat[:16])

    h.check("PAT GET /v1/graph", http.json("GET", "/v1/graph", headers=_bearer(ro_pat))[0] == 200)

    mcp_ro_status, _, mcp_ro = _mcp_tool(http, ro_pat, "get_org_graph", {}, req_id=30)
    h.check("PAT POST /mcp get_org_graph", mcp_ro_status == 200)

    pm_id = _product_manager_id_session(http, session)
    if pm_id:
        flag_status, _, _ = http.json(
            "POST",
            "/v1/flags",
            headers={**_bearer(ro_pat), "Content-Type": "application/json"},
            json_body={"agent_id": pm_id, "concern": "dogfood read_only block"},
        )
        h.check("read_only PAT REST write blocked 403", flag_status == 403)
    else:
        h.fail("resolve product-manager id")

    write_mcp_status, _, _ = _mcp_tool(
        http,
        ro_pat,
        "mutate_context",
        {"action": "create", "department": "product", "node_kind": "document"},
        req_id=31,
    )
    h.check("read_only PAT MCP write blocked 403", write_mcp_status == 403)

    rw_status, _, rw = http.json(
        "POST",
        "/v1/access/api-keys",
        headers={**session, "Content-Type": "application/json"},
        json_body={"name": f"dogfood-rw-{secrets.token_hex(4)}", "scope": "read_write"},
    )
    if not h.check("create read_write PAT", rw_status == 201 and isinstance(rw, dict)):
        return
    rw_pat = rw.get("token", "")
    rw_id = rw.get("id", "")

    h.check("read_write PAT GET /v1/graph", http.json("GET", "/v1/graph", headers=_bearer(rw_pat))[0] == 200)

    tl_status, _, tl_body = _mcp_jsonrpc(http, rw_pat, method="tools/list", req_id=32)
    names: set[str] = set()
    if isinstance(tl_body, dict):
        tools = (tl_body.get("result") or {}).get("tools") or []
        names = {t.get("name") for t in tools if isinstance(t, dict)}
    h.check("read_write PAT tools/list 12 tools", names == set(ALL_TOOL_NAMES))

    pol_status, _, policies = http.json("GET", "/v1/access/policies", headers=session)
    original_api = "read_write"
    if pol_status == 200 and isinstance(policies, dict):
        original_api = policies.get("api_policy", original_api)

    try:
        dis_status, _ = _patch_policies(http, session, api_policy="disabled")
        h.check("api_policy disabled patch", dis_status == 200)
        disabled_graph = http.json("GET", "/v1/graph", headers=_bearer(rw_pat))[0]
        h.check("PAT blocked when api_policy disabled 403", disabled_graph == 403)
    finally:
        restore_status, _ = _patch_policies(http, session, api_policy=original_api)
        h.check("api_policy restored", restore_status == 200)

    if ro_id:
        h.check(
            "revoke read_only PAT",
            http.request("DELETE", f"/v1/access/api-keys/{ro_id}", headers=session)[0] == 200,
        )
        h.check(
            "revoked read_only PAT 401",
            http.json("GET", "/v1/graph", headers=_bearer(ro_pat))[0] == 401,
        )
    if rw_id:
        h.check(
            "revoke read_write PAT",
            http.request("DELETE", f"/v1/access/api-keys/{rw_id}", headers=session)[0] == 200,
        )
        h.check(
            "revoked read_write PAT 401",
            http.json("GET", "/v1/graph", headers=_bearer(rw_pat))[0] == 401,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dogfood external MCP OAuth + PAT REST harness")
    parser.add_argument("--base-url", default="http://localhost:8888")
    parser.add_argument("--tenant", default="dogfood")
    parser.add_argument("--user", default="dev-admin")
    args = parser.parse_args(argv)

    http = HttpClient(args.base_url)
    h = Harness()
    session = _session_headers(args.tenant, args.user)

    oauth = run_mcp_oauth_flow(http, h, session)
    if oauth:
        access_token = oauth["access_token"]
        run_mcp_tools(http, h, access_token)
        oauth = run_refresh_rotation(http, h, oauth)
        access_token = oauth["access_token"]
        run_mcp_policy_toggle(http, h, session, access_token)

        grant_id = oauth.get("grant_id")
        if grant_id:
            revoke_status, _, _ = http.request(
                "DELETE",
                f"/v1/access/mcp/grants/{grant_id}",
                headers=session,
            )
            h.check("revoke OAuth grant", revoke_status == 200)
            h.check(
                "revoked MCP token 401",
                http.json("GET", "/v1/rbac/me", headers=_bearer(access_token))[0] == 401,
            )

        run_pat_flow(http, h, session)

    return h.exit_code()


if __name__ == "__main__":
    sys.exit(main())