"""Stateless Streamable HTTP MCP JSON-RPC 2.0 endpoint."""

from __future__ import annotations

import dataclasses
import json
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from aiorg import access_tokens, db, mcp_tools
from aiorg.auth import AuthContext, _resolve_aiorg_bearer

router = APIRouter(tags=["mcp"])


def _api_base() -> str:
    return (os.environ.get("PUBLIC_API_BASE_URL") or "http://localhost:8888").rstrip("/")


def _www_authenticate_header() -> str:
    api_base = _api_base()
    return f'Bearer resource_metadata="{api_base}/.well-known/oauth-protected-resource"'


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"error": "unauthorized", "detail": detail},
        headers={"WWW-Authenticate": _www_authenticate_header()},
    )


def _jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    *,
    status_code: int = 200,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        },
    )


def _jsonrpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


async def _authenticate_mcp(request: Request) -> AuthContext | JSONResponse:
    authorization = request.headers.get("authorization")
    if not authorization or not authorization.startswith("Bearer "):
        return _unauthorized("Bearer token required for /mcp")

    try:
        auth_ctx = _resolve_aiorg_bearer(authorization)
    except HTTPException as exc:
        if exc.status_code == 401:
            return _unauthorized(str(exc.detail))
        if exc.status_code == 403:
            return JSONResponse(
                status_code=403,
                content={"error": "forbidden", "detail": exc.detail},
            )
        raise

    if auth_ctx is None:
        return _unauthorized("Invalid or unrecognized bearer token")

    with db.connect(tenant_id=auth_ctx.tenant_id) as conn:
        policies = access_tokens.get_access_policies(conn, tenant_id=auth_ctx.tenant_id)

    if policies["mcp_policy"] == "disabled":
        return JSONResponse(
            status_code=403,
            content={
                "error": "forbidden",
                "detail": "MCP access is disabled by tenant policy",
            },
        )

    if policies["mcp_policy"] == "read_only" and auth_ctx.token_scope != "read_only":
        return dataclasses.replace(auth_ctx, token_scope="read_only")

    return auth_ctx


@router.get("/mcp")
def mcp_get() -> Response:
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp")
def mcp_delete() -> Response:
    return Response(status_code=204)


@router.post("/mcp", response_model=None)
async def mcp_post(request: Request) -> Response | dict[str, Any]:
    auth_result = await _authenticate_mcp(request)
    if isinstance(auth_result, JSONResponse):
        return auth_result
    auth_ctx = auth_result

    raw = await request.body()
    try:
        payload = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return _jsonrpc_error(None, -32700, "Parse error", status_code=400)

    if not isinstance(payload, dict):
        return _jsonrpc_error(None, -32700, "Parse error", status_code=400)

    req_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    if method == "initialize":
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "aiorg-mcp", "version": "0.1.0"},
            },
        )

    if method == "notifications/initialized":
        if req_id is None:
            return Response(status_code=202)
        return _jsonrpc_result(req_id, {})

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        tools = mcp_tools.list_mcp_tools(auth_ctx)
        return _jsonrpc_result(req_id, {"tools": tools})

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _jsonrpc_error(
                req_id,
                -32602,
                "Invalid params: 'name' must be a non-empty string",
                status_code=400,
            )
        if not isinstance(arguments, dict):
            return _jsonrpc_error(
                req_id,
                -32602,
                "Invalid params: 'arguments' must be an object",
                status_code=400,
            )

        try:
            with db.connect(tenant_id=auth_ctx.tenant_id) as conn:
                res = mcp_tools.call_mcp_tool(
                    conn,
                    auth=auth_ctx,
                    name=tool_name,
                    arguments=arguments,
                    record_usage=True,
                )
        except PermissionError as exc:
            with db.connect(tenant_id=auth_ctx.tenant_id) as conn:
                mcp_tools.record_mcp_tool_usage(
                    conn,
                    auth=auth_ctx,
                    tool_name=tool_name,
                    ok=False,
                )
            return JSONResponse(
                status_code=403,
                content={
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32003, "message": str(exc)},
                },
            )
        except LookupError as exc:
            msg = str(exc)
            if msg.startswith("unknown MCP tool:"):
                return _jsonrpc_error(req_id, -32601, msg)
            err_payload = {"error": msg}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(err_payload)}],
                    "structuredContent": err_payload,
                    "isError": True,
                },
            )
        except ValueError as exc:
            err_payload = {"error": str(exc)}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(err_payload)}],
                    "structuredContent": err_payload,
                    "isError": True,
                },
            )

        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": json.dumps(res)}],
                "structuredContent": res,
                "isError": False,
            },
        )

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")