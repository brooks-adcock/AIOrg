#!/usr/bin/env python3
"""One-time Auth0 tenant setup for AIOrg (APIs, SPAs, post-login action, dogfood org).

Requires AUTH0_DOMAIN, AUTH0_MGMT_CLIENT_ID, and AUTH0_MGMT_CLIENT_SECRET in the
environment. Resolve secrets from the local dev environment before running:

    eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py

Stdout is a single JSON object; credentials and tokens are never printed.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

CUSTOMER_API_NAME = "AIOrg Customer API"
CUSTOMER_API_AUDIENCE = "https://api.aiorg.ceptionlabs.ai"
BACKOFFICE_API_NAME = "AIOrg Backoffice API"
BACKOFFICE_API_AUDIENCE = "aiorg-backoffice"
CUSTOMER_SPA_NAME = "AIOrg Customer Web"
CUSTOMER_SPA_ORIGINS = [
    "https://app.aiorg.ceptionlabs.ai",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
CUSTOMER_SPA_INITIATE_LOGIN_URI = "https://app.aiorg.ceptionlabs.ai"
BACKOFFICE_SPA_NAME = "AIOrg Backoffice Web"
BACKOFFICE_SPA_ORIGINS = [
    "https://backoffice.aiorg.ceptionlabs.ai",
    "http://localhost:3002",
    "http://127.0.0.1:3002",
]
BACKOFFICE_SPA_INITIATE_LOGIN_URI = "https://backoffice.aiorg.ceptionlabs.ai"
POST_LOGIN_ACTION_NAME = "aiorg-enrich-token-claims"
CLAIMS_NAMESPACE = "https://aiorg.ceptionlabs.ai"
DB_CONNECTION_NAME = "Username-Password-Authentication"
DOGFOOD_ORG_SLUG = "dogfood"
DOGFOOD_ORG_DISPLAY_NAME = "AIOrg Dogfood"

POST_LOGIN_ACTION_CODE = f"""exports.onExecutePostLogin = async (event, api) => {{
  const ns = '{CLAIMS_NAMESPACE}';
  if (event.user.email) {{
    api.accessToken.setCustomClaim(`${{ns}}/email`, event.user.email);
    api.accessToken.setCustomClaim(`${{ns}}/email_verified`, Boolean(event.user.email_verified));
  }}
  if (event.user.name) {{
    api.accessToken.setCustomClaim(`${{ns}}/name`, event.user.name);
  }}
  const groups = event.user.groups || (event.user.app_metadata && event.user.app_metadata.groups) || [];
  if (Array.isArray(groups) && groups.length > 0) {{
    api.accessToken.setCustomClaim(`${{ns}}/groups`, groups);
  }}
}};
"""

_RESOLVE_HINT = (
    'Run: eval "$(devops/resolve_secrets.sh local)" && ./scripts/setup_auth0.py'
)


def _fail(message: str, *, code: int = 1) -> int:
    print(message, file=sys.stderr)
    return code


def _normalize_domain(raw: str) -> str:
    domain = raw.strip()
    for prefix in ("https://", "http://"):
        if domain.lower().startswith(prefix):
            domain = domain[len(prefix) :]
    return domain.rstrip("/")


def _is_unresolved_secret(value: str) -> bool:
    stripped = value.strip()
    return not stripped or stripped.startswith("dl://")


def validate_env(env: dict[str, str] | None = None) -> tuple[str, str, str]:
    """Return (domain, mgmt_client_id, mgmt_client_secret) from env."""
    source = env if env is not None else os.environ
    domain_raw = source.get("AUTH0_DOMAIN") or ""
    client_id = (source.get("AUTH0_MGMT_CLIENT_ID") or "").strip()
    client_secret = (source.get("AUTH0_MGMT_CLIENT_SECRET") or "").strip()

    missing: list[str] = []
    if _is_unresolved_secret(domain_raw):
        missing.append("AUTH0_DOMAIN")
    if _is_unresolved_secret(client_id):
        missing.append("AUTH0_MGMT_CLIENT_ID")
    if _is_unresolved_secret(client_secret):
        missing.append("AUTH0_MGMT_CLIENT_SECRET")

    if missing:
        vars_list = ", ".join(missing)
        raise ValueError(
            f"{vars_list} must be set to resolved values (not empty or dl:// references). "
            f"Add them to devops/local/.env and resolve secrets: {_RESOLVE_HINT}"
        )

    return _normalize_domain(domain_raw), client_id, client_secret


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | list[Any] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = 60,
) -> tuple[int, dict[str, Any] | list[Any] | None]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)

    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    open_fn = opener.open if opener is not None else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read().decode("utf-8")
            if not raw:
                return int(status), None
            parsed = json.loads(raw)
            return int(status), parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail: Any = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            detail = raw or None
        return int(exc.code), detail
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Auth0 API request failed: {exc.reason}") from exc


class Auth0APIError(RuntimeError):
    def __init__(
        self,
        status: int,
        method: str,
        url: str,
        detail: Any,
    ) -> None:
        self.status = status
        self.method = method
        self.url = url
        self.detail = detail
        message = f"Auth0 API {method} {url} failed ({status})"
        if isinstance(detail, dict):
            msg = detail.get("message") or detail.get("error_description") or detail.get("error")
            if msg:
                message = f"{message}: {msg}"
        elif detail:
            message = f"{message}: {detail}"
        super().__init__(message)


class Auth0SetupClient:
    def __init__(
        self,
        domain: str,
        client_id: str,
        client_secret: str,
        *,
        opener: urllib.request.OpenerDirector | None = None,
        base_url: str | None = None,
        request_fn: Callable[..., tuple[int, dict[str, Any] | list[Any] | None]] | None = None,
    ) -> None:
        self.domain = domain
        self.client_id = client_id
        self.client_secret = client_secret
        self.opener = opener
        self.base_url = (base_url or f"https://{domain}").rstrip("/")
        self._request_fn = request_fn
        self._token: str | None = None

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | list[Any] | None = None,
        query: dict[str, str] | None = None,
        bearer: str | None = None,
    ) -> tuple[int, dict[str, Any] | list[Any] | None]:
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        headers: dict[str, str] = {}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if self._request_fn is not None:
            return self._request_fn(method, url, headers=headers, body=body)
        return _http_json(method, url, headers=headers, body=body, opener=self.opener)

    def obtain_token(self) -> str:
        status, payload = self._request(
            "POST",
            "/oauth/token",
            body={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "audience": f"https://{self.domain}/api/v2/",
            },
        )
        if status >= 400 or not isinstance(payload, dict) or not payload.get("access_token"):
            raise RuntimeError("Failed to obtain Auth0 Management API token.")
        self._token = str(payload["access_token"])
        return self._token

    def _mgmt(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | list[Any] | None = None,
        query: dict[str, str] | None = None,
    ) -> dict[str, Any] | list[Any] | None:
        if not self._token:
            self.obtain_token()
        assert self._token is not None
        for attempt in range(8):
            status, payload = self._request(
                method, path, body=body, query=query, bearer=self._token
            )
            if status < 400:
                return payload
            if status == 429 and attempt < 7:
                time.sleep(min(90.0, 5.0 * (2**attempt)))
                continue
            url = f"{self.base_url}{path}"
            if query:
                url = f"{url}?{urllib.parse.urlencode(query)}"
            raise Auth0APIError(status, method, url, payload)
        raise RuntimeError("Auth0 Management API request exhausted retries")

    def ensure_resource_server(self, name: str, identifier: str) -> tuple[dict[str, Any], bool]:
        servers = self._mgmt("GET", "/api/v2/resource-servers")
        if not isinstance(servers, list):
            raise RuntimeError("Unexpected response listing resource servers.")
        for item in servers:
            if isinstance(item, dict) and item.get("identifier") == identifier:
                patched = self._mgmt(
                    "PATCH",
                    f"/api/v2/resource-servers/{item['id']}",
                    body={
                        "name": name,
                        "signing_alg": "RS256",
                        "allow_offline_access": True,
                    },
                )
                return (patched if isinstance(patched, dict) else item), False

        created = self._mgmt(
            "POST",
            "/api/v2/resource-servers",
            body={
                "name": name,
                "identifier": identifier,
                "signing_alg": "RS256",
                "allow_offline_access": True,
                "token_dialect": "access_token",
            },
        )
        if not isinstance(created, dict):
            raise RuntimeError(f"Failed to create resource server {identifier!r}.")
        return created, True

    def _spa_payload(
        self,
        name: str,
        origins: list[str],
        initiate_login_uri: str,
        organization_usage: str | None,
        organization_require_behavior: str | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": name,
            "app_type": "spa",
            "token_endpoint_auth_method": "none",
            "oidc_conformant": True,
            "initiate_login_uri": initiate_login_uri,
            "callbacks": origins,
            "allowed_logout_urls": origins,
            "web_origins": origins,
            "allowed_origins": origins,
            "grant_types": ["authorization_code", "refresh_token"],
        }
        if organization_usage is not None:
            payload["organization_usage"] = organization_usage
        if organization_require_behavior is not None:
            payload["organization_require_behavior"] = organization_require_behavior
        return payload

    def ensure_spa_client(
        self,
        name: str,
        origins: list[str],
        initiate_login_uri: str,
        organization_usage: str | None = None,
        organization_require_behavior: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        clients = self._mgmt("GET", "/api/v2/clients")
        if not isinstance(clients, list):
            raise RuntimeError("Unexpected response listing clients.")
        payload = self._spa_payload(
            name, origins, initiate_login_uri, organization_usage, organization_require_behavior
        )
        for item in clients:
            if isinstance(item, dict) and item.get("name") == name:
                client_id = item.get("client_id") or item.get("id")
                updated = self._mgmt(
                    "PATCH",
                    f"/api/v2/clients/{client_id}",
                    body=payload,
                )
                return (updated if isinstance(updated, dict) else item), False

        created = self._mgmt("POST", "/api/v2/clients", body=payload)
        if not isinstance(created, dict):
            raise RuntimeError(f"Failed to create SPA client {name!r}.")
        return created, True

    def ensure_post_login_action(self) -> tuple[str, bool]:
        actions = self._mgmt(
            "GET",
            "/api/v2/actions/actions",
            query={"triggerId": "post-login"},
        )
        created = False
        action_id: str | None = None
        if isinstance(actions, dict):
            actions_list = actions.get("actions") or []
        elif isinstance(actions, list):
            actions_list = actions
        else:
            actions_list = []

        for item in actions_list:
            if isinstance(item, dict) and item.get("name") == POST_LOGIN_ACTION_NAME:
                action_id = str(item["id"])
                break

        if action_id is None:
            created_resp = self._mgmt(
                "POST",
                "/api/v2/actions/actions",
                body={
                    "name": POST_LOGIN_ACTION_NAME,
                    "supported_triggers": [{"id": "post-login", "version": "v3"}],
                    "code": POST_LOGIN_ACTION_CODE,
                    "runtime": "node22",
                },
            )
            if not isinstance(created_resp, dict) or not created_resp.get("id"):
                raise RuntimeError("Failed to create post-login action.")
            action_id = str(created_resp["id"])
            created = True
        else:
            self._mgmt(
                "PATCH",
                f"/api/v2/actions/actions/{action_id}",
                body={"code": POST_LOGIN_ACTION_CODE, "runtime": "node22"},
            )

        self._mgmt("POST", f"/api/v2/actions/actions/{action_id}/deploy", body={})

        bindings_resp = self._mgmt("GET", "/api/v2/actions/triggers/post-login/bindings")
        bindings: list[dict[str, Any]] = []
        if isinstance(bindings_resp, dict):
            raw = bindings_resp.get("bindings") or []
            if isinstance(raw, list):
                bindings = [b for b in raw if isinstance(b, dict)]
        elif isinstance(bindings_resp, list):
            bindings = [b for b in bindings_resp if isinstance(b, dict)]

        def _binding_action_id(binding: dict[str, Any]) -> str | None:
            ref = binding.get("ref")
            if isinstance(ref, dict) and ref.get("type") == "action_id" and ref.get("value"):
                return str(ref["value"])
            action_obj = binding.get("action")
            if isinstance(action_obj, dict) and action_obj.get("id"):
                return str(action_obj["id"])
            return None

        already_bound = any(_binding_action_id(b) == action_id for b in bindings)
        if not already_bound:
            patch_bindings: list[dict[str, Any]] = []
            for b in bindings:
                bid = _binding_action_id(b)
                if not bid:
                    continue
                entry: dict[str, Any] = {"ref": {"type": "action_id", "value": bid}}
                if b.get("display_name"):
                    entry["display_name"] = str(b["display_name"])
                patch_bindings.append(entry)
            patch_bindings.append(
                {
                    "ref": {"type": "action_id", "value": action_id},
                    "display_name": POST_LOGIN_ACTION_NAME,
                }
            )
            self._mgmt(
                "PATCH",
                "/api/v2/actions/triggers/post-login/bindings",
                body={"bindings": patch_bindings},
            )

        return action_id, created

    def configure_ea_db_connection(self, enabled_client_ids: list[str]) -> str | None:
        connections = self._mgmt(
            "GET",
            "/api/v2/connections",
            query={"name": DB_CONNECTION_NAME},
        )
        if not isinstance(connections, list) or not connections:
            return None
        conn = connections[0]
        if not isinstance(conn, dict) or not conn.get("id"):
            return None
        connection_id = str(conn["id"])
        options = conn.get("options") if isinstance(conn.get("options"), dict) else {}
        merged_options = {**options, "disable_signup": True}
        self._mgmt(
            "PATCH",
            f"/api/v2/connections/{connection_id}",
            body={"options": merged_options},
        )
        if enabled_client_ids:
            self._mgmt(
                "PATCH",
                f"/api/v2/connections/{connection_id}/clients",
                body=[
                    {"client_id": cid, "status": True}
                    for cid in dict.fromkeys(enabled_client_ids)
                ],
            )
        return connection_id

    def ensure_dogfood_organization(
        self, db_connection_id: str | None
    ) -> tuple[dict[str, Any], bool]:
        created = False
        try:
            org = self._mgmt("GET", f"/api/v2/organizations/name/{DOGFOOD_ORG_SLUG}")
        except Auth0APIError as exc:
            if exc.status != 404:
                raise
            org = self._mgmt(
                "POST",
                "/api/v2/organizations",
                body={"name": DOGFOOD_ORG_SLUG, "display_name": DOGFOOD_ORG_DISPLAY_NAME},
            )
            created = True

        if not isinstance(org, dict) or not org.get("id"):
            raise RuntimeError("Failed to resolve dogfood organization.")
        org_id = str(org["id"])

        if db_connection_id:
            try:
                self._mgmt(
                    "POST",
                    f"/api/v2/organizations/{org_id}/enabled_connections",
                    body={
                        "connection_id": db_connection_id,
                        "assign_membership_on_login": False,
                    },
                )
            except Auth0APIError as exc:
                if exc.status != 409:
                    raise

        return org, created


def sync_dogfood_org_id_to_db(auth0_org_id: str, env: dict[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    database_url = (source.get("ADMIN_DATABASE_URL") or source.get("DATABASE_URL") or "").strip()
    cluster_arn = (source.get("DB_CLUSTER_ARN") or "").strip()
    secret_arn = (source.get("DB_SECRET_ARN") or source.get("ADMIN_DB_SECRET_ARN") or "").strip()
    if cluster_arn and secret_arn:
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        api_code = os.path.join(repo_root, "services", "api", "code")
        if api_code not in sys.path:
            sys.path.insert(0, api_code)
        try:
            from aiorg import db  # type: ignore[import-not-found]

            merged = dict(os.environ)
            merged.update(source)
            for key, value in merged.items():
                if value is not None and str(value).strip():
                    os.environ[key] = str(value)
            os.environ.setdefault("DB_BACKEND", "rds_data_api")
            if db.use_rds_data_api():
                with db.connect(admin=True) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "update tenants set auth0_org_id = %s where slug = %s",
                            (auth0_org_id, DOGFOOD_ORG_SLUG),
                        )
                return True
        except Exception:
            return False
    if not database_url or database_url.startswith("dl://"):
        return False
    try:
        import psycopg  # type: ignore[import-not-found]
    except ImportError:
        return False
    try:
        with psycopg.connect(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tenants SET auth0_org_id = %s WHERE slug = %s",
                    (auth0_org_id, DOGFOOD_ORG_SLUG),
                )
            conn.commit()
        return True
    except Exception:
        return False


def run_setup(
    env: dict[str, str] | None = None,
    *,
    base_url: str | None = None,
    sync_db: bool = True,
    client: Auth0SetupClient | None = None,
) -> dict[str, Any]:
    domain, mgmt_client_id, mgmt_client_secret = validate_env(env)
    setup_client = client or Auth0SetupClient(
        domain, mgmt_client_id, mgmt_client_secret, base_url=base_url
    )
    setup_client.obtain_token()

    customer_api, customer_api_created = setup_client.ensure_resource_server(
        CUSTOMER_API_NAME, CUSTOMER_API_AUDIENCE
    )
    backoffice_api, backoffice_api_created = setup_client.ensure_resource_server(
        BACKOFFICE_API_NAME, BACKOFFICE_API_AUDIENCE
    )
    customer_spa, customer_spa_created = setup_client.ensure_spa_client(
        CUSTOMER_SPA_NAME,
        CUSTOMER_SPA_ORIGINS,
        CUSTOMER_SPA_INITIATE_LOGIN_URI,
        organization_usage="require",
        organization_require_behavior="pre_login_prompt",
    )
    backoffice_spa, backoffice_spa_created = setup_client.ensure_spa_client(
        BACKOFFICE_SPA_NAME,
        BACKOFFICE_SPA_ORIGINS,
        BACKOFFICE_SPA_INITIATE_LOGIN_URI,
    )

    customer_client_id = str(customer_spa.get("client_id") or "")
    backoffice_client_id = str(backoffice_spa.get("client_id") or "")
    enabled_ids = [cid for cid in (customer_client_id, backoffice_client_id) if cid]

    action_id, action_created = setup_client.ensure_post_login_action()
    db_connection_id = setup_client.configure_ea_db_connection(enabled_ids)
    dogfood_org, dogfood_org_created = setup_client.ensure_dogfood_organization(db_connection_id)
    dogfood_org_id = str(dogfood_org.get("id") or "")

    dogfood_db_synced = False
    if sync_db and dogfood_org_id:
        dogfood_db_synced = sync_dogfood_org_id_to_db(dogfood_org_id, env)

    return {
        "auth0_domain": domain,
        "customer_api_audience": CUSTOMER_API_AUDIENCE,
        "backoffice_api_audience": BACKOFFICE_API_AUDIENCE,
        "customer_spa_client_id": customer_client_id,
        "backoffice_spa_client_id": backoffice_client_id,
        "dogfood_auth0_org_id": dogfood_org_id,
        "action_id": action_id,
        "db_connection_id": db_connection_id or "",
        "ea_disable_signup": db_connection_id is not None,
        "dogfood_db_synced": dogfood_db_synced,
        "resources": {
            "customer_api_created": customer_api_created,
            "backoffice_api_created": backoffice_api_created,
            "customer_spa_created": customer_spa_created,
            "backoffice_spa_created": backoffice_spa_created,
            "action_created": action_created,
            "dogfood_org_created": dogfood_org_created,
        },
    }


def main(argv: list[str] | None = None) -> int:
    _ = argv
    try:
        summary = run_setup()
    except ValueError as exc:
        return _fail(str(exc))
    except (RuntimeError, Auth0APIError) as exc:
        return _fail(str(exc))

    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())