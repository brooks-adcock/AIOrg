"""Unit and mock-HTTP tests for aiorg.auth0_mgmt."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest

from aiorg import auth0_mgmt

_ISSUED_MGMT_TOKEN = "pytest-mgmt-m2m-access-token"
_MGMT_CLIENT_SECRET = "pytest-mgmt-client-secret-value"


def _unique_slug() -> str:
    return f"test-auth0-{uuid4().hex[:8]}"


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
        "self_service_profiles": [],
        "sso_tickets": [],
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
    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(
            {
                "method": request.method,
                "url": str(request.url),
                "json": json.loads(request.content) if request.content else None,
            }
        )
        path = request.url.path
        if path == "/oauth/token" or path.endswith("/oauth/token"):
            state["token_posts"] += 1
            return httpx.Response(
                200,
                json={"access_token": _ISSUED_MGMT_TOKEN, "expires_in": 3600},
            )
        if not path.startswith("/api/v2"):
            return httpx.Response(404, json={"message": "not found"})
        api_path = path[len("/api/v2") :]

        if api_path == "/self-service-profiles" and request.method == "GET":
            return httpx.Response(200, json=state["self_service_profiles"])

        if api_path == "/self-service-profiles" and request.method == "POST":
            body = json.loads(request.content or b"{}")
            profile = {"id": f"ssp_{len(state['self_service_profiles']) + 1}", **body}
            state["self_service_profiles"].append(profile)
            return httpx.Response(201, json=profile)

        if api_path.startswith("/self-service-profiles/") and api_path.endswith("/sso-ticket"):
            body = json.loads(request.content or b"{}")
            ticket = {
                "ticket": f"https://pytest.auth0.local/sso-setup/{uuid4().hex[:8]}",
                "expires_at": datetime.now(timezone.utc).isoformat(),
            }
            state["sso_tickets"].append({"path": api_path, "body": body, "ticket": ticket})
            return httpx.Response(201, json=ticket)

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

    def test_offline_stub_ids_and_status_preservation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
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

        updated = auth0_mgmt.update_enterprise_sso_connection(
            auth0_org_id=org["id"],
            auth0_connection_id=conn["auth0_connection_id"],
            display_name="Renamed SSO",
            status=None,
        )
        assert updated["status"] is None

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

    def test_enterprise_sso_connection_crud_and_two_step_ticket_live(
        self, live_mgmt_env
    ) -> None:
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
        assert created["ticket_url"] and created["ticket_url"].startswith(
            "https://pytest.auth0.local/sso-setup/"
        )
        assert len(state["self_service_profiles"]) == 1
        assert len(state["sso_tickets"]) == 1

        updated = auth0_mgmt.update_enterprise_sso_connection(
            auth0_org_id=org_id,
            auth0_connection_id=con_id,
            display_name="Ent SSO Updated",
            domains=["corp.example.com", "alt.example.com"],
            client=client,
        )
        assert updated["status"] is None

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
