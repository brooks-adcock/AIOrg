"""Auth0 Management API v2 client with local deterministic stubs."""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import httpx

_TOKEN_CACHE: dict[str, Any] = {}
_TOKEN_LOCK = threading.Lock()


class Auth0ManagementError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _auth0_domain() -> str:
    return (
        os.environ.get("AUTH0_DOMAIN", "")
        .strip()
        .removeprefix("https://")
        .removeprefix("http://")
        .rstrip("/")
    )


def _mgmt_client_id() -> str:
    return os.environ.get("AUTH0_MGMT_CLIENT_ID", "").strip()


def _mgmt_client_secret() -> str:
    return os.environ.get("AUTH0_MGMT_CLIENT_SECRET", "").strip()


def _customer_client_id() -> str:
    return os.environ.get("AUTH0_CLIENT_ID", "").strip()


def is_live_mgmt_configured() -> bool:
    domain = _auth0_domain()
    client_id = _mgmt_client_id()
    client_secret = _mgmt_client_secret()
    if not domain or not client_id or not client_secret:
        return False
    return not (
        domain.startswith("dl://")
        or client_id.startswith("dl://")
        or client_secret.startswith("dl://")
    )


def clear_token_cache() -> None:
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _build_http_client() -> httpx.Client:
    return httpx.Client(timeout=20.0)


def _cache_key() -> str:
    return f"{_auth0_domain()}:{_mgmt_client_id()}"


def get_mgmt_access_token(*, client: httpx.Client | None = None) -> str:
    if not is_live_mgmt_configured():
        raise Auth0ManagementError("Auth0 Management API credentials are not configured")

    key = _cache_key()
    now = time.time()
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and float(cached.get("expires_at", 0)) - 60 > now:
            token = cached.get("access_token")
            if isinstance(token, str) and token:
                return token

    owns_client = client is None
    http = client or _build_http_client()
    domain = _auth0_domain()
    try:
        response = http.post(
            f"https://{domain}/oauth/token",
            json={
                "grant_type": "client_credentials",
                "client_id": _mgmt_client_id(),
                "client_secret": _mgmt_client_secret(),
                "audience": f"https://{domain}/api/v2/",
            },
        )
    finally:
        if owns_client:
            http.close()

    if response.status_code < 200 or response.status_code >= 300:
        raise Auth0ManagementError(
            f"Auth0 token request failed with HTTP {response.status_code}",
            status_code=response.status_code,
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise Auth0ManagementError("Auth0 token response was not valid JSON") from exc

    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise Auth0ManagementError("Auth0 token response did not include access_token")

    expires_in = payload.get("expires_in", 3600)
    try:
        expires_at = now + float(expires_in)
    except (TypeError, ValueError):
        expires_at = now + 3600.0

    with _TOKEN_LOCK:
        _TOKEN_CACHE[key] = {"access_token": access_token, "expires_at": expires_at}
    return access_token


def _auth0_error_message(response: httpx.Response, *, method: str, path: str) -> str:
    message = f"Auth0 Management API {method} {path} failed with HTTP {response.status_code}"
    try:
        body = response.json()
    except ValueError:
        return message
    if isinstance(body, dict):
        detail = body.get("message") or body.get("error_description") or body.get("error")
        if detail and isinstance(detail, str):
            return f"{message}: {detail}"
    return message


def _mgmt_request(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> Any:
    if not path.startswith("/"):
        path = f"/{path}"

    owns_client = client is None
    http = client or _build_http_client()
    domain = _auth0_domain()
    url = f"https://{domain}/api/v2{path}"

    try:
        token = get_mgmt_access_token(client=http)
        response = http.request(
            method.upper(),
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=json_body,
            params=params,
        )
        if response.status_code < 200 or response.status_code >= 300:
            raise Auth0ManagementError(
                _auth0_error_message(response, method=method.upper(), path=path),
                status_code=response.status_code,
            )
        if response.status_code == 204 or not response.content:
            return None
        return response.json()
    finally:
        if owns_client:
            http.close()


def _mgmt_request_ignore_404(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> Any:
    try:
        return _mgmt_request(
            method,
            path,
            json_body=json_body,
            params=params,
            client=client,
        )
    except Auth0ManagementError as exc:
        if exc.status_code == 404:
            return None
        raise


def _is_local_org_id(auth0_org_id: str) -> bool:
    return auth0_org_id.startswith("org_local_")


def _is_local_invitation_id(auth0_invitation_id: str) -> bool:
    return auth0_invitation_id.startswith("inv_local_")


def _is_local_connection_id(auth0_connection_id: str) -> bool:
    return auth0_connection_id.startswith("con_local_")


def _public_ui_base() -> str:
    return os.environ.get("PUBLIC_UI_BASE_URL", "http://localhost:3000").rstrip("/")


def _username_password_connection_id(*, client: httpx.Client | None = None) -> str:
    connections = _mgmt_request(
        "GET",
        "/connections",
        params={"name": "Username-Password-Authentication"},
        client=client,
    )
    if not isinstance(connections, list) or not connections:
        raise Auth0ManagementError(
            "Username-Password-Authentication connection was not found"
        )
    conn_id = connections[0].get("id")
    if not isinstance(conn_id, str) or not conn_id:
        raise Auth0ManagementError(
            "Username-Password-Authentication connection is missing an id"
        )
    return conn_id


def _enable_org_connection(
    *,
    auth0_org_id: str,
    connection_id: str,
    assign_membership_on_login: bool,
    show_as_button: bool | None = None,
    client: httpx.Client | None = None,
) -> None:
    body: dict[str, Any] = {
        "connection_id": connection_id,
        "assign_membership_on_login": assign_membership_on_login,
    }
    if show_as_button is not None:
        body["show_as_button"] = show_as_button
    try:
        _mgmt_request(
            "POST",
            f"/organizations/{auth0_org_id}/enabled_connections",
            json_body=body,
            client=client,
        )
    except Auth0ManagementError as exc:
        if exc.status_code != 409:
            raise


def ensure_organization(
    *,
    slug: str,
    display_name: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    if not is_live_mgmt_configured():
        return {
            "id": f"org_local_{slug}",
            "name": slug,
            "display_name": display_name,
            "mode": "local_stub",
        }

    try:
        org = _mgmt_request("GET", f"/organizations/name/{slug}", client=client)
    except Auth0ManagementError as exc:
        if exc.status_code != 404:
            raise
        org = _mgmt_request(
            "POST",
            "/organizations",
            json_body={"name": slug, "display_name": display_name},
            client=client,
        )

    if not isinstance(org, dict):
        raise Auth0ManagementError("Unexpected Auth0 organization response")

    org_id = org.get("id")
    if not isinstance(org_id, str) or not org_id:
        raise Auth0ManagementError("Auth0 organization response is missing id")

    conn_id = _username_password_connection_id(client=client)
    _enable_org_connection(
        auth0_org_id=org_id,
        connection_id=conn_id,
        assign_membership_on_login=False,
        client=client,
    )

    return {
        "id": org_id,
        "name": org.get("name", slug),
        "display_name": org.get("display_name", display_name),
        "mode": "live",
    }


def delete_organization(auth0_org_id: str, *, client: httpx.Client | None = None) -> None:
    if not is_live_mgmt_configured() or _is_local_org_id(auth0_org_id):
        return
    _mgmt_request_ignore_404(
        "DELETE",
        f"/organizations/{auth0_org_id}",
        client=client,
    )


def add_organization_members(
    *,
    auth0_org_id: str,
    user_ids: list[str],
    client: httpx.Client | None = None,
) -> None:
    if (
        not is_live_mgmt_configured()
        or not user_ids
        or _is_local_org_id(auth0_org_id)
    ):
        return
    _mgmt_request(
        "POST",
        f"/organizations/{auth0_org_id}/members",
        json_body={"members": user_ids},
        client=client,
    )


def sync_self_signup_policy(
    *,
    allow_self_signup: bool,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    disable_signup = not allow_self_signup
    organization_usage = "allow" if allow_self_signup else "require"

    if not is_live_mgmt_configured():
        return {
            "allow_self_signup": allow_self_signup,
            "disable_signup": disable_signup,
            "organization_usage": organization_usage,
            "mode": "local_stub",
        }

    connections = _mgmt_request(
        "GET",
        "/connections",
        params={"name": "Username-Password-Authentication"},
        client=client,
    )
    if not isinstance(connections, list) or not connections:
        raise Auth0ManagementError(
            "Username-Password-Authentication connection was not found"
        )
    conn = connections[0]
    conn_id = conn.get("id")
    if not isinstance(conn_id, str) or not conn_id:
        raise Auth0ManagementError(
            "Username-Password-Authentication connection is missing an id"
        )

    existing_options = conn.get("options")
    if not isinstance(existing_options, dict):
        existing_options = {}
    merged_options = {**existing_options, "disable_signup": disable_signup}
    _mgmt_request(
        "PATCH",
        f"/connections/{conn_id}",
        json_body={"options": merged_options},
        client=client,
    )

    customer_client_id = _customer_client_id()
    if customer_client_id:
        _mgmt_request(
            "PATCH",
            f"/clients/{customer_client_id}",
            json_body={"organization_usage": organization_usage},
            client=client,
        )

    return {
        "allow_self_signup": allow_self_signup,
        "disable_signup": disable_signup,
        "organization_usage": organization_usage,
        "mode": "live",
    }


def create_organization_invitation(
    *,
    auth0_org_id: str,
    inviter_name: str,
    invitee_email: str,
    client_id: str | None = None,
    roles: list[str] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    if not is_live_mgmt_configured() or _is_local_org_id(auth0_org_id):
        inv_id = f"inv_local_{uuid4().hex[:12]}"
        expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        public_ui = _public_ui_base()
        return {
            "id": inv_id,
            "invitation_url": (
                f"{public_ui}/?invitation={inv_id}&organization={auth0_org_id}"
            ),
            "expires_at": expires_at,
            "mode": "local_stub",
        }

    body: dict[str, Any] = {
        "inviter": {"name": inviter_name},
        "invitee": {"email": invitee_email},
        "client_id": client_id or _customer_client_id(),
        "send_invitation_email": True,
    }
    if roles:
        body["roles"] = roles

    resp = _mgmt_request(
        "POST",
        f"/organizations/{auth0_org_id}/invitations",
        json_body=body,
        client=client,
    )
    if not isinstance(resp, dict):
        raise Auth0ManagementError("Unexpected Auth0 invitation response")

    return {
        "id": resp.get("id"),
        "invitation_url": resp.get("invitation_url"),
        "expires_at": resp.get("expires_at"),
        "mode": "live",
    }


def revoke_organization_invitation(
    *,
    auth0_org_id: str,
    auth0_invitation_id: str,
    client: httpx.Client | None = None,
) -> None:
    if (
        not is_live_mgmt_configured()
        or _is_local_org_id(auth0_org_id)
        or _is_local_invitation_id(auth0_invitation_id)
    ):
        return
    _mgmt_request_ignore_404(
        "DELETE",
        f"/organizations/{auth0_org_id}/invitations/{auth0_invitation_id}",
        client=client,
    )


def remove_organization_member(
    *,
    auth0_org_id: str,
    user_id: str,
    client: httpx.Client | None = None,
) -> None:
    if not is_live_mgmt_configured() or _is_local_org_id(auth0_org_id):
        return

    owns_client = client is None
    http = client or _build_http_client()
    domain = _auth0_domain()
    url = f"https://{domain}/api/v2/organizations/{auth0_org_id}/members"
    try:
        token = get_mgmt_access_token(client=http)
        response = http.request(
            "DELETE",
            url,
            headers={"Authorization": f"Bearer {token}"},
            json={"members": [user_id]},
        )
        if response.status_code == 404:
            return
        if response.status_code < 200 or response.status_code >= 300:
            raise Auth0ManagementError(
                _auth0_error_message(
                    response,
                    method="DELETE",
                    path=f"/organizations/{auth0_org_id}/members",
                ),
                status_code=response.status_code,
            )
    finally:
        if owns_client:
            http.close()


def _try_create_sso_self_service_ticket(
    *,
    auth0_connection_id: str,
    tenant_slug: str,
    display_name: str,
    client: httpx.Client | None = None,
) -> tuple[str | None, str | None]:
    customer_client_id = _customer_client_id()
    body: dict[str, Any] = {
        "name": f"{tenant_slug}-sso-self-service",
        "description": display_name,
    }
    if customer_client_id:
        body["enabled_clients"] = [customer_client_id]
        body["connection_id"] = auth0_connection_id

    try:
        resp = _mgmt_request(
            "POST",
            "/self-service-profiles",
            json_body=body,
            client=client,
        )
    except Auth0ManagementError:
        return None, None

    if not isinstance(resp, dict):
        return None, None

    ticket_url = resp.get("ticket_url") or resp.get("url")
    expires = resp.get("expires_at") or resp.get("ticket_expires_at")
    if isinstance(ticket_url, str):
        return ticket_url, expires if isinstance(expires, str) else None
    return None, None


def create_enterprise_sso_connection(
    *,
    auth0_org_id: str,
    tenant_slug: str,
    name: str,
    display_name: str,
    strategy: str,
    domains: list[str],
    show_as_button: bool = True,
    assign_membership_on_login: bool = True,
    options: dict[str, Any] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    has_direct_opts = bool(options)

    if not is_live_mgmt_configured() or _is_local_org_id(auth0_org_id):
        con_id = f"con_local_{uuid4().hex[:12]}"
        expires_at = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        public_ui = _public_ui_base()
        return {
            "auth0_connection_id": con_id,
            "status": "active" if has_direct_opts else "pending_setup",
            "ticket_url": None
            if has_direct_opts
            else f"{public_ui}/sso-setup/{con_id}",
            "ticket_expires_at": None if has_direct_opts else expires_at,
            "metadata": {
                "mode": "local_stub",
                "tenant_slug": tenant_slug,
                "strategy": strategy,
            },
        }

    merged_options: dict[str, Any] = {**(options or {}), "domain_aliases": domains}
    created = _mgmt_request(
        "POST",
        "/connections",
        json_body={
            "name": f"{tenant_slug}-{name}",
            "display_name": display_name,
            "strategy": strategy,
            "options": merged_options,
        },
        client=client,
    )
    if not isinstance(created, dict):
        raise Auth0ManagementError("Unexpected Auth0 connection response")

    con_id = created.get("id")
    if not isinstance(con_id, str) or not con_id:
        raise Auth0ManagementError("Auth0 connection response is missing id")

    _enable_org_connection(
        auth0_org_id=auth0_org_id,
        connection_id=con_id,
        assign_membership_on_login=assign_membership_on_login,
        show_as_button=show_as_button,
        client=client,
    )

    status = "active" if has_direct_opts else "pending_setup"
    ticket_url: str | None = None
    ticket_expires_at: str | None = None
    if not has_direct_opts:
        ticket_url, ticket_expires_at = _try_create_sso_self_service_ticket(
            auth0_connection_id=con_id,
            tenant_slug=tenant_slug,
            display_name=display_name,
            client=client,
        )
        if ticket_url is None:
            ticket_expires_at = (
                datetime.now(timezone.utc) + timedelta(days=5)
            ).isoformat()

    return {
        "auth0_connection_id": con_id,
        "status": status,
        "ticket_url": ticket_url,
        "ticket_expires_at": ticket_expires_at,
        "metadata": {"mode": "live"},
    }


def update_enterprise_sso_connection(
    *,
    auth0_org_id: str,
    auth0_connection_id: str,
    display_name: str | None = None,
    domains: list[str] | None = None,
    show_as_button: bool | None = None,
    assign_membership_on_login: bool | None = None,
    status: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    resolved_status = status or "active"

    if (
        not is_live_mgmt_configured()
        or _is_local_org_id(auth0_org_id)
        or _is_local_connection_id(auth0_connection_id)
    ):
        return {
            "auth0_connection_id": auth0_connection_id,
            "status": resolved_status,
            "mode": "local_stub",
        }

    if display_name is not None or domains is not None:
        patch_body: dict[str, Any] = {}
        if display_name is not None:
            patch_body["display_name"] = display_name
        if domains is not None:
            existing = _mgmt_request(
                "GET",
                f"/connections/{auth0_connection_id}",
                client=client,
            )
            existing_options: dict[str, Any] = {}
            if isinstance(existing, dict) and isinstance(existing.get("options"), dict):
                existing_options = dict(existing["options"])
            existing_options["domain_aliases"] = domains
            patch_body["options"] = existing_options
        _mgmt_request(
            "PATCH",
            f"/connections/{auth0_connection_id}",
            json_body=patch_body,
            client=client,
        )

    if status == "disabled":
        _mgmt_request_ignore_404(
            "DELETE",
            f"/organizations/{auth0_org_id}/enabled_connections/{auth0_connection_id}",
            client=client,
        )
        resolved_status = "disabled"
    elif status == "active":
        _enable_org_connection(
            auth0_org_id=auth0_org_id,
            connection_id=auth0_connection_id,
            assign_membership_on_login=(
                assign_membership_on_login
                if assign_membership_on_login is not None
                else True
            ),
            show_as_button=show_as_button,
            client=client,
        )
        resolved_status = "active"
    elif show_as_button is not None or assign_membership_on_login is not None:
        org_patch: dict[str, Any] = {}
        if show_as_button is not None:
            org_patch["show_as_button"] = show_as_button
        if assign_membership_on_login is not None:
            org_patch["assign_membership_on_login"] = assign_membership_on_login
        _mgmt_request(
            "PATCH",
            f"/organizations/{auth0_org_id}/enabled_connections/{auth0_connection_id}",
            json_body=org_patch,
            client=client,
        )

    return {
        "auth0_connection_id": auth0_connection_id,
        "status": resolved_status,
        "mode": "live",
    }


def delete_enterprise_sso_connection(
    *,
    auth0_org_id: str,
    auth0_connection_id: str,
    client: httpx.Client | None = None,
) -> None:
    if (
        not is_live_mgmt_configured()
        or _is_local_org_id(auth0_org_id)
        or _is_local_connection_id(auth0_connection_id)
    ):
        return

    _mgmt_request_ignore_404(
        "DELETE",
        f"/organizations/{auth0_org_id}/enabled_connections/{auth0_connection_id}",
        client=client,
    )
    _mgmt_request_ignore_404(
        "DELETE",
        f"/connections/{auth0_connection_id}",
        client=client,
    )


__all__ = [
    "Auth0ManagementError",
    "add_organization_members",
    "clear_token_cache",
    "create_enterprise_sso_connection",
    "create_organization_invitation",
    "delete_enterprise_sso_connection",
    "delete_organization",
    "ensure_organization",
    "get_mgmt_access_token",
    "is_live_mgmt_configured",
    "remove_organization_member",
    "revoke_organization_invitation",
    "sync_self_signup_policy",
    "update_enterprise_sso_connection",
]