"""OAuth 2.1 + PKCE, tenant access policies, and Personal API Keys REST API."""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from aiorg import access_tokens
from aiorg import db
from aiorg.auth import AuthContext, get_auth_context

router = APIRouter(tags=["access"])


def _api_base() -> str:
    return (os.environ.get("PUBLIC_API_BASE_URL") or "http://localhost:8888").rstrip("/")


def _ui_base() -> str:
    return (os.environ.get("PUBLIC_UI_BASE_URL") or "http://localhost:3000").rstrip("/")


def _append_query(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    existing = parse_qsl(parsed.query, keep_blank_values=True)
    merged = list(existing) + [(k, v) for k, v in params.items()]
    new_query = urlencode(merged)
    return urlunparse(parsed._replace(query=new_query))


def _allowed_scopes(mcp_policy: str) -> list[str]:
    if mcp_policy == "disabled":
        return []
    if mcp_policy == "read_only":
        return ["read_only"]
    return ["read_only", "read_write"]


class OAuthRegisterBody(BaseModel):
    client_name: str
    redirect_uris: list[str]


class OAuthAuthorizeBody(BaseModel):
    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str = "S256"
    scope: str = "read_write"
    state: str | None = None
    approved: bool = True


class AccessPoliciesPatchBody(BaseModel):
    mcp_policy: str | None = None
    api_policy: str | None = None


class ApiKeyCreateBody(BaseModel):
    name: str = Field(min_length=1)
    scope: str = "read_only"
    expires_in_days: int | None = None


@router.get("/.well-known/oauth-protected-resource")
def oauth_protected_resource() -> dict[str, Any]:
    base = _api_base()
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        "scopes_supported": ["read_only", "read_write"],
        "bearer_methods_supported": ["header"],
    }


@router.get("/.well-known/oauth-authorization-server")
def oauth_authorization_server() -> dict[str, Any]:
    base = _api_base()
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/v1/oauth/authorize",
        "token_endpoint": f"{base}/v1/oauth/token",
        "registration_endpoint": f"{base}/v1/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["read_only", "read_write"],
        "token_endpoint_auth_methods_supported": ["none"],
    }


@router.post("/v1/oauth/register", status_code=201)
def register_oauth_client_route(body: OAuthRegisterBody) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            return access_tokens.register_oauth_client(
                conn,
                client_name=body.client_name,
                redirect_uris=body.redirect_uris,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/v1/oauth/authorize")
def oauth_authorize_redirect(
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    code_challenge: str = "",
    code_challenge_method: str = "S256",
    scope: str = "read_write",
    state: str = "",
) -> RedirectResponse:
    params = {
        "oauth_authorize": "1",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": response_type,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "scope": scope,
        "state": state,
    }
    query = urlencode(params)
    return RedirectResponse(url=f"{_ui_base()}/?{query}", status_code=302)


@router.get("/v1/oauth/authorize-info")
def oauth_authorize_info(
    client_id: str,
    redirect_uri: str | None = None,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect() as conn:
        client = access_tokens.get_oauth_client(conn, client_id=client_id)
    if not client:
        raise HTTPException(status_code=404, detail=f"unknown client_id: {client_id}")
    if redirect_uri is not None and redirect_uri not in client["redirect_uris"]:
        raise HTTPException(status_code=400, detail="redirect_uri does not match client registration")

    with db.connect(tenant_id=auth.tenant_id) as conn:
        policies = access_tokens.get_access_policies(conn, tenant_id=auth.tenant_id)
    mcp_policy = policies["mcp_policy"]

    return {
        "client_id": client["client_id"],
        "client_name": client["client_name"],
        "redirect_uris": client["redirect_uris"],
        "mcp_policy": mcp_policy,
        "actor_id": auth.actor_id,
        "tenant_slug": auth.tenant_slug,
        "is_admin": auth.is_admin,
        "allowed_scopes": _allowed_scopes(mcp_policy),
    }


@router.post("/v1/oauth/authorize")
def oauth_authorize_consent(
    body: OAuthAuthorizeBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    if not body.approved:
        deny_params: dict[str, str] = {"error": "access_denied"}
        if body.state is not None:
            deny_params["state"] = body.state
        return {
            "approved": False,
            "redirect_url": _append_query(body.redirect_uri, deny_params),
        }

    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            res = access_tokens.issue_authorization_code(
                conn,
                auth=auth,
                client_id=body.client_id,
                redirect_uri=body.redirect_uri,
                code_challenge=body.code_challenge,
                code_challenge_method=body.code_challenge_method,
                scope=body.scope,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    success_params: dict[str, str] = {"code": res["code"]}
    if body.state is not None:
        success_params["state"] = body.state
    redirect_url = _append_query(body.redirect_uri, success_params)

    return {
        "approved": True,
        "code": res["code"],
        "scope": res["scope"],
        "redirect_url": redirect_url,
        "expires_in": res["expires_in"],
    }


async def _token_request_data(request: Request) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").lower()
    if "application/json" in content_type:
        raw = await request.json()
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        return {str(k): str(v) for k, v in raw.items() if v is not None}
    body_bytes = await request.body()
    parsed = parse_qsl(body_bytes.decode("utf-8"), keep_blank_values=True)
    return {k: v for k, v in parsed}


def _oauth_error(
    status_code: int,
    *,
    error: str,
    detail: str | None = None,
    error_description: str | None = None,
) -> JSONResponse:
    payload: dict[str, str] = {"error": error}
    if detail is not None:
        payload["detail"] = detail
    if error_description is not None:
        payload["error_description"] = error_description
    return JSONResponse(status_code=status_code, content=payload)


@router.post("/v1/oauth/token", response_model=None)
async def oauth_token(request: Request) -> JSONResponse | dict[str, Any]:
    try:
        data = await _token_request_data(request)
    except HTTPException as exc:
        return _oauth_error(exc.status_code, error="invalid_request", detail=str(exc.detail))

    grant_type = data.get("grant_type", "").strip()
    if not grant_type:
        return _oauth_error(400, error="invalid_request", detail="grant_type is required")

    if grant_type == "authorization_code":
        for field in ("code", "client_id", "redirect_uri", "code_verifier"):
            if not data.get(field, "").strip():
                return _oauth_error(
                    400,
                    error="invalid_request",
                    detail=f"{field} is required",
                )
        try:
            return access_tokens.exchange_authorization_code(
                code=data["code"],
                client_id=data["client_id"],
                redirect_uri=data["redirect_uri"],
                code_verifier=data["code_verifier"],
            )
        except ValueError as exc:
            return _oauth_error(400, error="invalid_grant", detail=str(exc))
        except PermissionError as exc:
            return _oauth_error(403, error="access_denied", detail=str(exc))

    if grant_type == "refresh_token":
        refresh_token = data.get("refresh_token", "").strip()
        if not refresh_token:
            return _oauth_error(400, error="invalid_request", detail="refresh_token is required")
        client_id = data.get("client_id")
        client_id_opt = client_id.strip() if client_id else None
        try:
            return access_tokens.refresh_oauth_grant(
                refresh_token=refresh_token,
                client_id=client_id_opt,
            )
        except ValueError as exc:
            return _oauth_error(400, error="invalid_grant", detail=str(exc))
        except PermissionError as exc:
            return _oauth_error(403, error="access_denied", detail=str(exc))

    return _oauth_error(
        400,
        error="unsupported_grant_type",
        error_description=f"grant_type {grant_type!r} is not supported",
    )


@router.get("/v1/access/policies")
def get_access_policies_route(
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        policies = access_tokens.get_access_policies(conn, tenant_id=auth.tenant_id)
    return {
        "mcp_policy": policies["mcp_policy"],
        "api_policy": policies["api_policy"],
        "is_admin": auth.is_admin,
    }


@router.patch("/v1/access/policies")
def patch_access_policies_route(
    body: AccessPoliciesPatchBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return access_tokens.update_access_policies(
                conn,
                auth=auth,
                mcp_policy=body.mcp_policy,
                api_policy=body.api_policy,
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/v1/access/mcp/grants")
def list_mcp_grants_route(
    scope: str = Query(default="mine"),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    if scope not in {"mine", "all"}:
        raise HTTPException(status_code=400, detail="scope must be 'mine' or 'all'")
    if scope == "all" and not auth.is_admin:
        raise HTTPException(status_code=403, detail="tenant admin required")

    with db.connect(tenant_id=auth.tenant_id) as conn:
        policies = access_tokens.get_access_policies(conn, tenant_id=auth.tenant_id)
        grants = access_tokens.list_oauth_grants(
            conn,
            auth=auth,
            include_all=(scope == "all"),
        )
    return {"grants": grants, "mcp_policy": policies["mcp_policy"]}


@router.delete("/v1/access/mcp/grants/{grant_id}")
def revoke_mcp_grant_route(
    grant_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return access_tokens.revoke_oauth_grant(conn, auth=auth, grant_id=grant_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/v1/access/api-keys")
def list_api_keys_route(
    scope: str = Query(default="mine"),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    if scope not in {"mine", "all"}:
        raise HTTPException(status_code=400, detail="scope must be 'mine' or 'all'")
    if scope == "all" and not auth.is_admin:
        raise HTTPException(status_code=403, detail="tenant admin required")

    with db.connect(tenant_id=auth.tenant_id) as conn:
        policies = access_tokens.get_access_policies(conn, tenant_id=auth.tenant_id)
        keys = access_tokens.list_api_keys(
            conn,
            auth=auth,
            include_all=(scope == "all"),
        )
    return {"api_keys": keys, "api_policy": policies["api_policy"]}


@router.post("/v1/access/api-keys", status_code=201)
def create_api_key_route(
    body: ApiKeyCreateBody,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return access_tokens.create_api_key(
                conn,
                auth=auth,
                name=body.name,
                scope=body.scope,
                expires_in_days=body.expires_in_days,
            )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/v1/access/api-keys/{key_id}")
def revoke_api_key_route(
    key_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    try:
        with db.connect(tenant_id=auth.tenant_id) as conn:
            return access_tokens.revoke_api_key(conn, auth=auth, key_id=key_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc