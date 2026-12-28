"""Auth0 Management API v2 client with deterministic local stubs."""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import httpx

from aiorg.jwt_verify import normalize_domain

logger = logging.getLogger(__name__)

_TOKEN_CACHE: dict[str, Any] = {}
_TOKEN_LOCK = threading.Lock()
_DB_CONNECTION_NAME = "Username-Password-Authentication"
_SSO_PROFILE_NAME = "aiorg-sso-self-service"


class Auth0ManagementError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _auth0_domain() -> str:
    return normalize_domain(os.environ.get("AUTH0_DOMAIN", ""))


def _mgmt_client_id() -> str:
    return os.environ.get("AUTH0_MGMT_CLIENT_ID", "").strip()


def _mgmt_client_secret() -> str:
    return os.environ.get("AUTH0_MGMT_CLIENT_SECRET", "").strip()


def _customer_client_id() -> str:
    return os.environ.get("AUTH0_CLIENT_ID", "").strip()


def _public_ui_base() -> str:
    return os.environ.get("PUBLIC_UI_BASE_URL", "http://localhost:3000").rstrip("/")


def is_live_mgmt_configured() -> bool:
    values = (_auth0_domain(), _mgmt_client_id(), _mgmt_client_secret())
    return all(v and not v.startswith("dl://") for v in values)


def clear_token_cache() -> None:
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _build_http_client() -> httpx.Client:
    return httpx.Client(timeout=20.0)


def _is_local_id(value: str | None) -> bool:
    if not value:
        return False
    return value.startswith(("org_local_", "inv_local_", "con_local_"))


def get_mgmt_access_token(*, client: httpx.Client | None = None) -> str:
    if not is_live_mgmt_configured():
        raise Auth0ManagementError("Auth0 Management API credentials are not configured")

    domain = _auth0_domain()
    client_id = _mgmt_client_id()
    key = f"{domain}:{client_id}"
    now = time.time()
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and float(cached.get("expires_at", 0)) - 60 > now:
            token = cached.get("access_token")
            if isinstance(token, str) and token:
                return token

    owns_client = client is None
    http = client or _build_http_client()
    try:
        response = http.post(
            f"https://{domain}/oauth/token",
            json={
                "grant_type": "client_credentials",
                "client_id": client_id,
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

    try:
        expires_at = now + float(payload.get("expires_in", 3600))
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
    url = f"https://{_auth0_domain()}/api/v2{path}"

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


class _LocalStubAuth0Client:
    """Deterministic offline responses when live Auth0 Management creds or orgs are absent."""

    def ensure_organization(self, *, slug: str, display_name: str) -> dict[str, Any]:
        return {
            "id": f"org_local_{slug}",
            "name": slug,
            "display_name": display_name,
            "mode": "local_stub",
        }

    def delete_organization(self, auth0_org_id: str) -> None:
        del auth0_org_id

    def add_organization_members(self, *, auth0_org_id: str, user_ids: list[str]) -> None:
        del auth0_org_id, user_ids

    def sync_self_signup_policy(self, *, allow_self_signup: bool) -> dict[str, Any]:
        return {
            "allow_self_signup": allow_self_signup,
            "disable_signup": not allow_self_signup,
            "organization_usage": "allow" if allow_self_signup else "require",
            "mode": "local_stub",
        }

    def create_organization_invitation(
        self,
        *,
        auth0_org_id: str,
        inviter_name: str,
        invitee_email: str,
        client_id: str | None = None,
        roles: list[str] | None = None,
    ) -> dict[str, Any]:
        del inviter_name, invitee_email, client_id, roles
        inv_id = f"inv_local_{uuid4().hex[:12]}"
        expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        return {
            "id": inv_id,
            "invitation_url": f"{_public_ui_base()}/?invitation={inv_id}&organization={auth0_org_id}",
            "expires_at": expires_at,
            "mode": "local_stub",
        }

    def revoke_organization_invitation(
        self, *, auth0_org_id: str, auth0_invitation_id: str
    ) -> None:
        del auth0_org_id, auth0_invitation_id

    def remove_organization_member(self, *, auth0_org_id: str, user_id: str) -> None:
        del auth0_org_id, user_id

    def create_enterprise_sso_connection(
        self,
        *,
        auth0_org_id: str,
        tenant_slug: str,
        name: str,
        display_name: str,
        strategy: str,
        domains: list[str],
        show_as_button: bool,
        assign_membership_on_login: bool,
        options: dict[str, Any] | None,
    ) -> dict[str, Any]:
        del auth0_org_id, name, display_name, domains, show_as_button, assign_membership_on_login
        has_direct_opts = bool(options)
        con_id = f"con_local_{uuid4().hex[:12]}"
        expires_at = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        return {
            "auth0_connection_id": con_id,
            "status": "active" if has_direct_opts else "pending_setup",
            "ticket_url": None if has_direct_opts else f"{_public_ui_base()}/sso-setup/{con_id}",
            "ticket_expires_at": None if has_direct_opts else expires_at,
            "metadata": {
                "mode": "local_stub",
                "tenant_slug": tenant_slug,
                "strategy": strategy,
            },
        }

    def update_enterprise_sso_connection(
        self,
        *,
        auth0_org_id: str,
        auth0_connection_id: str,
        display_name: str | None,
        domains: list[str] | None,
        show_as_button: bool | None,
        assign_membership_on_login: bool | None,
        status: str | None,
    ) -> dict[str, Any]:
        del auth0_org_id, display_name, domains, show_as_button, assign_membership_on_login
        return {
            "auth0_connection_id": auth0_connection_id,
            "status": status,
            "mode": "local_stub",
        }

    def delete_enterprise_sso_connection(
        self, *, auth0_org_id: str, auth0_connection_id: str
    ) -> None:
        del auth0_org_id, auth0_connection_id


class _LiveAuth0Client:
    """Live Auth0 Management API v2 operations."""

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def _username_password_connection(self) -> dict[str, Any]:
        connections = _mgmt_request(
            "GET",
            "/connections",
            params={"name": _DB_CONNECTION_NAME},
            client=self._client,
        )
        if not isinstance(connections, list) or not connections:
            raise Auth0ManagementError(f"{_DB_CONNECTION_NAME} connection was not found")
        conn = connections[0]
        if not isinstance(conn, dict) or not isinstance(conn.get("id"), str) or not conn["id"]:
            raise Auth0ManagementError(f"{_DB_CONNECTION_NAME} connection is missing an id")
        return conn

    def _enable_org_connection(
        self,
        *,
        auth0_org_id: str,
        connection_id: str,
        assign_membership_on_login: bool,
        show_as_button: bool | None = None,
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
                client=self._client,
            )
        except Auth0ManagementError as exc:
            if exc.status_code != 409:
                raise

    def ensure_organization(self, *, slug: str, display_name: str) -> dict[str, Any]:
        try:
            org = _mgmt_request("GET", f"/organizations/name/{slug}", client=self._client)
        except Auth0ManagementError as exc:
            if exc.status_code != 404:
                raise
            org = _mgmt_request(
                "POST",
                "/organizations",
                json_body={"name": slug, "display_name": display_name},
                client=self._client,
            )

        if not isinstance(org, dict) or not isinstance(org.get("id"), str) or not org["id"]:
            raise Auth0ManagementError("Auth0 organization response is missing id")

        db_conn = self._username_password_connection()
        self._enable_org_connection(
            auth0_org_id=org["id"],
            connection_id=db_conn["id"],
            assign_membership_on_login=False,
        )
        return {
            "id": org["id"],
            "name": org.get("name", slug),
            "display_name": org.get("display_name", display_name),
            "mode": "live",
        }

    def delete_organization(self, auth0_org_id: str) -> None:
        _mgmt_request_ignore_404("DELETE", f"/organizations/{auth0_org_id}", client=self._client)

    def add_organization_members(self, *, auth0_org_id: str, user_ids: list[str]) -> None:
        if not user_ids:
            return
        _mgmt_request(
            "POST",
            f"/organizations/{auth0_org_id}/members",
            json_body={"members": user_ids},
            client=self._client,
        )

    def sync_self_signup_policy(self, *, allow_self_signup: bool) -> dict[str, Any]:
        disable_signup = not allow_self_signup
        organization_usage = "allow" if allow_self_signup else "require"

        db_conn = self._username_password_connection()
        existing_options = db_conn.get("options") if isinstance(db_conn.get("options"), dict) else {}
        _mgmt_request(
            "PATCH",
            f"/connections/{db_conn['id']}",
            json_body={"options": {**existing_options, "disable_signup": disable_signup}},
            client=self._client,
        )

        customer_client_id = _customer_client_id()
        if customer_client_id:
            _mgmt_request(
                "PATCH",
                f"/clients/{customer_client_id}",
                json_body={"organization_usage": organization_usage},
                client=self._client,
            )

        return {
            "allow_self_signup": allow_self_signup,
            "disable_signup": disable_signup,
            "organization_usage": organization_usage,
            "mode": "live",
        }

    def create_organization_invitation(
        self,
        *,
        auth0_org_id: str,
        inviter_name: str,
        invitee_email: str,
        client_id: str | None = None,
        roles: list[str] | None = None,
    ) -> dict[str, Any]:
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
            client=self._client,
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
        self, *, auth0_org_id: str, auth0_invitation_id: str
    ) -> None:
        _mgmt_request_ignore_404(
            "DELETE",
            f"/organizations/{auth0_org_id}/invitations/{auth0_invitation_id}",
            client=self._client,
        )

    def remove_organization_member(self, *, auth0_org_id: str, user_id: str) -> None:
        _mgmt_request_ignore_404(
            "DELETE",
            f"/organizations/{auth0_org_id}/members",
            json_body={"members": [user_id]},
            client=self._client,
        )

    def _ensure_self_service_profile(self, *, display_name: str) -> str | None:
        profiles = _mgmt_request("GET", "/self-service-profiles", client=self._client)
        if isinstance(profiles, list):
            for profile in profiles:
                if (
                    isinstance(profile, dict)
                    and profile.get("name") == _SSO_PROFILE_NAME
                    and isinstance(profile.get("id"), str)
                ):
                    return profile["id"]
        created = _mgmt_request(
            "POST",
            "/self-service-profiles",
            json_body={"name": _SSO_PROFILE_NAME, "description": display_name},
            client=self._client,
        )
        if isinstance(created, dict) and isinstance(created.get("id"), str):
            return created["id"]
        return None

    def _try_create_sso_self_service_ticket(
        self,
        *,
        auth0_connection_id: str,
        display_name: str,
    ) -> tuple[str | None, str | None]:
        try:
            profile_id = self._ensure_self_service_profile(display_name=display_name)
            if not profile_id:
                return None, None
            ticket_body: dict[str, Any] = {"connection_id": auth0_connection_id}
            customer_client_id = _customer_client_id()
            if customer_client_id:
                ticket_body["enabled_clients"] = [customer_client_id]
            resp = _mgmt_request(
                "POST",
                f"/self-service-profiles/{profile_id}/sso-ticket",
                json_body=ticket_body,
                client=self._client,
            )
        except Auth0ManagementError as exc:
            if exc.status_code in (403, 404):
                logger.warning(
                    "Auth0 self-service SSO ticket unavailable (HTTP %s) for connection %s",
                    exc.status_code,
                    auth0_connection_id,
                )
                return None, None
            raise

        if not isinstance(resp, dict):
            return None, None
        ticket_url = resp.get("ticket") or resp.get("ticket_url") or resp.get("url")
        expires = resp.get("expires_at") or resp.get("ticket_expires_at")
        return (
            ticket_url if isinstance(ticket_url, str) else None,
            expires if isinstance(expires, str) else None,
        )

    def create_enterprise_sso_connection(
        self,
        *,
        auth0_org_id: str,
        tenant_slug: str,
        name: str,
        display_name: str,
        strategy: str,
        domains: list[str],
        show_as_button: bool,
        assign_membership_on_login: bool,
        options: dict[str, Any] | None,
    ) -> dict[str, Any]:
        has_direct_opts = bool(options)
        created = _mgmt_request(
            "POST",
            "/connections",
            json_body={
                "name": f"{tenant_slug}-{name}",
                "display_name": display_name,
                "strategy": strategy,
                "options": {**(options or {}), "domain_aliases": domains},
            },
            client=self._client,
        )
        if not isinstance(created, dict) or not isinstance(created.get("id"), str) or not created["id"]:
            raise Auth0ManagementError("Auth0 connection response is missing id")

        con_id = created["id"]
        self._enable_org_connection(
            auth0_org_id=auth0_org_id,
            connection_id=con_id,
            assign_membership_on_login=assign_membership_on_login,
            show_as_button=show_as_button,
        )

        ticket_url: str | None = None
        ticket_expires_at: str | None = None
        if not has_direct_opts:
            ticket_url, ticket_expires_at = self._try_create_sso_self_service_ticket(
                auth0_connection_id=con_id,
                display_name=display_name,
            )
            if ticket_url is None:
                ticket_expires_at = (
                    datetime.now(timezone.utc) + timedelta(days=5)
                ).isoformat()

        return {
            "auth0_connection_id": con_id,
            "status": "active" if has_direct_opts else "pending_setup",
            "ticket_url": ticket_url,
            "ticket_expires_at": ticket_expires_at,
            "metadata": {"mode": "live"},
        }

    def update_enterprise_sso_connection(
        self,
        *,
        auth0_org_id: str,
        auth0_connection_id: str,
        display_name: str | None,
        domains: list[str] | None,
        show_as_button: bool | None,
        assign_membership_on_login: bool | None,
        status: str | None,
    ) -> dict[str, Any]:
        if display_name is not None or domains is not None:
            patch_body: dict[str, Any] = {}
            if display_name is not None:
                patch_body["display_name"] = display_name
            if domains is not None:
                existing = _mgmt_request(
                    "GET",
                    f"/connections/{auth0_connection_id}",
                    client=self._client,
                )
                existing_options = (
                    dict(existing["options"])
                    if isinstance(existing, dict) and isinstance(existing.get("options"), dict)
                    else {}
                )
                existing_options["domain_aliases"] = domains
                patch_body["options"] = existing_options
            _mgmt_request(
                "PATCH",
                f"/connections/{auth0_connection_id}",
                json_body=patch_body,
                client=self._client,
            )

        if status == "disabled":
            _mgmt_request_ignore_404(
                "DELETE",
                f"/organizations/{auth0_org_id}/enabled_connections/{auth0_connection_id}",
                client=self._client,
            )
        elif status == "active":
            self._enable_org_connection(
                auth0_org_id=auth0_org_id,
                connection_id=auth0_connection_id,
                assign_membership_on_login=(
                    assign_membership_on_login
                    if assign_membership_on_login is not None
                    else True
                ),
                show_as_button=show_as_button,
            )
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
                client=self._client,
            )

        return {
            "auth0_connection_id": auth0_connection_id,
            "status": status,
            "mode": "live",
        }

    def delete_enterprise_sso_connection(
        self, *, auth0_org_id: str, auth0_connection_id: str
    ) -> None:
        _mgmt_request_ignore_404(
            "DELETE",
            f"/organizations/{auth0_org_id}/enabled_connections/{auth0_connection_id}",
            client=self._client,
        )
        _mgmt_request_ignore_404(
            "DELETE",
            f"/connections/{auth0_connection_id}",
            client=self._client,
        )


def _backend(
    *ids: str | None,
    client: httpx.Client | None = None,
) -> _LocalStubAuth0Client | _LiveAuth0Client:
    if not is_live_mgmt_configured() or any(_is_local_id(i) for i in ids):
        return _LocalStubAuth0Client()
    return _LiveAuth0Client(client=client)


def ensure_organization(
    *,
    slug: str,
    display_name: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    return _backend(client=client).ensure_organization(slug=slug, display_name=display_name)


def delete_organization(auth0_org_id: str, *, client: httpx.Client | None = None) -> None:
    _backend(auth0_org_id, client=client).delete_organization(auth0_org_id)


def add_organization_members(
    *,
    auth0_org_id: str,
    user_ids: list[str],
    client: httpx.Client | None = None,
) -> None:
    _backend(auth0_org_id, client=client).add_organization_members(
        auth0_org_id=auth0_org_id,
        user_ids=user_ids,
    )


def sync_self_signup_policy(
    *,
    allow_self_signup: bool,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    return _backend(client=client).sync_self_signup_policy(allow_self_signup=allow_self_signup)


def create_organization_invitation(
    *,
    auth0_org_id: str,
    inviter_name: str,
    invitee_email: str,
    client_id: str | None = None,
    roles: list[str] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    return _backend(auth0_org_id, client=client).create_organization_invitation(
        auth0_org_id=auth0_org_id,
        inviter_name=inviter_name,
        invitee_email=invitee_email,
        client_id=client_id,
        roles=roles,
    )


def revoke_organization_invitation(
    *,
    auth0_org_id: str,
    auth0_invitation_id: str,
    client: httpx.Client | None = None,
) -> None:
    _backend(auth0_org_id, auth0_invitation_id, client=client).revoke_organization_invitation(
        auth0_org_id=auth0_org_id,
        auth0_invitation_id=auth0_invitation_id,
    )


def remove_organization_member(
    *,
    auth0_org_id: str,
    user_id: str,
    client: httpx.Client | None = None,
) -> None:
    _backend(auth0_org_id, client=client).remove_organization_member(
        auth0_org_id=auth0_org_id,
        user_id=user_id,
    )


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
    return _backend(auth0_org_id, client=client).create_enterprise_sso_connection(
        auth0_org_id=auth0_org_id,
        tenant_slug=tenant_slug,
        name=name,
        display_name=display_name,
        strategy=strategy,
        domains=domains,
        show_as_button=show_as_button,
        assign_membership_on_login=assign_membership_on_login,
        options=options,
    )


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
    return _backend(auth0_org_id, auth0_connection_id, client=client).update_enterprise_sso_connection(
        auth0_org_id=auth0_org_id,
        auth0_connection_id=auth0_connection_id,
        display_name=display_name,
        domains=domains,
        show_as_button=show_as_button,
        assign_membership_on_login=assign_membership_on_login,
        status=status,
    )


def delete_enterprise_sso_connection(
    *,
    auth0_org_id: str,
    auth0_connection_id: str,
    client: httpx.Client | None = None,
) -> None:
    _backend(auth0_org_id, auth0_connection_id, client=client).delete_enterprise_sso_connection(
        auth0_org_id=auth0_org_id,
        auth0_connection_id=auth0_connection_id,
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
