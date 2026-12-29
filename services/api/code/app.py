"""FastAPI application factory."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from specialist_agents.registry import load_builtin_handlers
from handlers import (
    access_tokens,
    auth,
    backoffice,
    billing,
    chat,
    crm,
    directory,
    embed,
    graph,
    health,
    mcp,
    nodes,
    reports,
    secrets,
)


class EmbedCorsPassThroughMiddleware(BaseHTTPMiddleware):
    """Keep admin CORSMiddleware scoped; do not let it 400 embed preflights."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path.startswith("/v1/embed") and request.method == "OPTIONS":
            origin = request.headers.get("origin")
            response = Response(status_code=204)
            if origin:
                # Soft preflight; POST handlers enforce agent_surfaces.allowed_origins.
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
            return response
        return await call_next(request)


def create_app() -> FastAPI:
    load_builtin_handlers()

    app = FastAPI(title="AIOrg API", version="0.1.0")
    app_env = os.environ.get("APP_ENV", "local").strip().lower()
    cors_origins = [
        "https://backoffice.aiorg.ceptionlabs.ai",
        "https://app.aiorg.ceptionlabs.ai",
        "https://aiorg.ceptionlabs.ai",
    ]
    if app_env not in {"prod", "production"}:
        cors_origins.extend(
            [
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://localhost:3001",
                "http://127.0.0.1:3001",
                "http://localhost:3002",
                "http://127.0.0.1:3002",
            ]
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["WWW-Authenticate", "Mcp-Session-Id"],
    )
    # Outer middleware: short-circuit embed OPTIONS before CORSMiddleware.
    app.add_middleware(EmbedCorsPassThroughMiddleware)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(directory.router)
    app.include_router(chat.router)
    app.include_router(embed.router)
    app.include_router(graph.router)
    app.include_router(nodes.router)
    app.include_router(crm.router)
    app.include_router(reports.router)
    app.include_router(secrets.router)
    app.include_router(billing.router)
    app.include_router(backoffice.router)
    app.include_router(access_tokens.router)
    app.include_router(mcp.router)

    embed_dir = Path(__file__).resolve().parent / "static" / "embed"
    embed_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/embed", StaticFiles(directory=str(embed_dir)), name="embed")

    return app


app = create_app()
