"""Tests for scripts/setup_auth0.py idempotent Auth0 tenant provisioning."""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

CUSTOMER_API_AUDIENCE = "https://api.aiorg.ceptionlabs.ai"
BACKOFFICE_API_AUDIENCE = "aiorg-backoffice"
CUSTOMER_SPA_INITIATE_LOGIN_URI = "https://app.aiorg.ceptionlabs.ai"
CLAIMS_NAMESPACE = "https://aiorg.ceptionlabs.ai"
POST_LOGIN_ACTION_NAME = "aiorg-enrich-token-claims"
DB_CONNECTION_NAME = "Username-Password-Authentication"
DOGFOOD_ORG_SLUG = "dogfood"

_ISSUED_MGMT_TOKEN = "pytest-mgmt-m2m-access-token"
_MGMT_CLIENT_SECRET = "pytest-mgmt-client-secret-value"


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
            body = b"" if status == 204 else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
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
                    **body,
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
                            [{"status": "deployed"}]
                            if a["id"] in state.deployed_actions
                            else []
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
            if parsed.path.startswith("/api/v2/connections/") and parsed.path.endswith(
                "/clients"
            ):
                body = self._read_json()
                conn_id = parsed.path.split("/")[-2]
                for conn in state.connections:
                    if conn.get("id") == conn_id:
                        enabled = set(conn.get("enabled_clients") or [])
                        if isinstance(body, list):
                            for entry in body:
                                if isinstance(entry, dict) and entry.get("client_id"):
                                    if entry.get("status"):
                                        enabled.add(str(entry["client_id"]))
                                    else:
                                        enabled.discard(str(entry["client_id"]))
                        conn["enabled_clients"] = sorted(enabled)
                        self._send_json(204, None)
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
                c
                for c in state.clients
                if c.get("initiate_login_uri") == CUSTOMER_SPA_INITIATE_LOGIN_URI
            ]
            assert customer_spas
            assert customer_spas[0].get("organization_usage") == "require"
            assert (
                customer_spas[0].get("organization_require_behavior")
                == "pre_login_prompt"
            )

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
