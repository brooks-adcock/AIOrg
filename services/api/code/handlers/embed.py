from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import anyio
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from aiorg import db
from aiorg.metering import AllowanceExceededError
from aiorg.auth import AuthContext, app_env, get_auth_context
from aiorg.nodes import has_min_permission, resolve_node_permission
from aiorg.jsonutil import jsonable
from aiorg.ratelimit import embed_session_limiter
from aiorg.security_audit import emit_security_audit
from aiorg.seed import seed_dogfood
from aiorg.uuid7 import uuid7
from specialist_agents.registry import get_handler
from specialist_agents.tavus_sdr import verify_tavus_signature

router = APIRouter(tags=["embed"])


class EmbedSessionRequest(BaseModel):
    embed_key: str
    variant: str | None = None


class SdrVariantConfig(BaseModel):
    label: str = ""
    weight: int = Field(ge=0, default=0)
    prompt: str
    replica_id: str = ""
    greeting: str = ""
    tts_speed: float = Field(default=1.15, ge=0.7, le=1.2)

    @field_validator("prompt")
    @classmethod
    def prompt_nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("prompt must be non-empty")
        return value


class SdrAgentConfig(BaseModel):
    max_duration_sec: int = Field(default=300, ge=30, le=3600)
    variants: dict[str, SdrVariantConfig]

    @model_validator(mode="after")
    def require_positive_weight(self) -> SdrAgentConfig:
        if not any(v.weight > 0 for v in self.variants.values()):
            raise ValueError("at least one variant must have weight > 0")
        return self


class AgentConfigUpdate(BaseModel):
    config: dict[str, Any]
    created_by: str = "ui"


def _set_embed_cors(response: Response, origin: str | None, allowed: list[str] | None) -> None:
    if origin and allowed and (origin in allowed or "*" in allowed):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.options("/v1/embed/sessions")
@router.options("/v1/embed/sessions/{session_id}/complete")
async def embed_options(
    request: Request,
    response: Response,
    origin: str | None = Header(default=None, alias="Origin"),
) -> Response:
    # Soft preflight: actual origin enforcement happens on POST using surface config.
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.status_code = 204
    return response


def _tavus_callback_url() -> str | None:
    """Return a webhook URL only when Tavus can reach it (not loopback)."""
    callback_base = (
        os.environ.get("PUBLIC_API_BASE_URL")
        or os.environ.get("VITE_API_BASE_URL")
        or ""
    ).rstrip("/")
    if not callback_base:
        return None
    parsed = urlparse(callback_base)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https"):
        return None
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return None
    return f"{callback_base}/v1/webhooks/tavus"


@router.post("/v1/embed/sessions")
async def create_embed_session(
    body: EmbedSessionRequest,
    request: Request,
    response: Response,
    origin: str | None = Header(default=None, alias="Origin"),
) -> dict[str, Any]:
    callback_url = _tavus_callback_url()
    ip_address = _client_ip(request)

    try:
        tenant_id = await anyio.to_thread.run_sync(_resolve_surface_tenant, body.embed_key)
        if not tenant_id:
            emit_security_audit(
                "embed.invalid_key",
                ip_address=ip_address,
                outcome="denied",
                detail={"embed_key": body.embed_key},
            )
            raise HTTPException(status_code=400, detail="unknown embed_key")

        def _load() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
            with db.connect(tenant_id=tenant_id) as conn:
                return _resolve_surface(conn, body.embed_key)

        surface, agent, version = await anyio.to_thread.run_sync(_load)
        allowed = list(surface.get("allowed_origins") or [])
        if allowed:
            if not origin or (origin not in allowed and "*" not in allowed):
                emit_security_audit(
                    "embed.origin_denied",
                    tenant_id=tenant_id,
                    ip_address=ip_address,
                    outcome="denied",
                    detail={"origin": origin, "surface_id": str(surface["id"])},
                )
                raise HTTPException(status_code=403, detail="origin not allowed")
        _set_embed_cors(response, origin, allowed)

        rate_cfg = surface.get("rate_limit_config") or {}
        rate = float(rate_cfg.get("requests_per_minute", 5))
        burst = float(rate_cfg.get("burst", rate))
        key = f"{surface['id']}:{ip_address}"
        if not embed_session_limiter.allow(key, rate_per_minute=rate, burst=burst):
            emit_security_audit(
                "embed.rate_limited",
                tenant_id=tenant_id,
                ip_address=ip_address,
                outcome="denied",
                detail={"surface_id": str(surface["id"])},
            )
            raise HTTPException(status_code=429, detail="rate limit exceeded")

        handler = get_handler(version["handler_ref"])
        return await handler.start_session(
            tenant_id=surface["tenant_id"],
            agent=agent,
            version=version,
            surface=surface,
            variant_override=body.variant,
            callback_url=callback_url,
        )
    except HTTPException:
        raise
    except (AllowanceExceededError, PermissionError) as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/v1/embed/sessions/{session_id}/complete")
async def complete_embed_session(
    session_id: UUID,
    response: Response,
    origin: str | None = Header(default=None, alias="Origin"),
) -> dict[str, Any]:
    try:
        tenant_id = await anyio.to_thread.run_sync(_resolve_session_tenant, session_id)
        if not tenant_id:
            raise HTTPException(status_code=404, detail="session not found")

        def _surface_origins() -> list[str]:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select s.allowed_origins
                        from agent_sessions sess
                        join agent_surfaces s on s.id = sess.surface_id
                        where sess.id = %s
                        """,
                        (session_id,),
                    )
                    row = cur.fetchone()
                    return list((row or {}).get("allowed_origins") or [])

        allowed = await anyio.to_thread.run_sync(_surface_origins)
        if allowed and origin and (origin in allowed or "*" in allowed):
            _set_embed_cors(response, origin, allowed)

        def _version_ref() -> str:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select av.handler_ref
                        from agent_sessions sess
                        join agent_versions av on av.id = sess.agent_version_id
                        where sess.id = %s
                        """,
                        (session_id,),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise ValueError("session version missing")
                    return row["handler_ref"]

        handler_ref = await anyio.to_thread.run_sync(_version_ref)
        handler = get_handler(handler_ref)
        return await handler.complete_session(
            tenant_id=tenant_id,
            session_id=session_id,
            poll_if_needed=True,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/v1/webhooks/tavus")
async def tavus_webhook(
    request: Request,
    x_tavus_signature: str | None = Header(default=None, alias="X-Tavus-Signature"),
) -> dict[str, Any]:
    body = await request.body()
    if not verify_tavus_signature(body, x_tavus_signature):
        emit_security_audit(
            "webhook.tavus_invalid_signature",
            ip_address=_client_ip(request),
            outcome="denied",
            detail={"has_signature": bool(x_tavus_signature)},
        )
        raise HTTPException(status_code=401, detail="invalid signature")

    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="invalid json") from exc

    event_type = payload.get("event_type")
    conversation_id = payload.get("conversation_id")
    if event_type != "application.transcription_ready" or not conversation_id:
        return {"ok": True, "ignored": True, "event_type": event_type}

    try:
        tenant_id = await anyio.to_thread.run_sync(
            _resolve_external_session_tenant, conversation_id
        )
        if not tenant_id:
            raise HTTPException(status_code=404, detail="session not found for conversation")

        def _load_session_id() -> tuple[UUID, str]:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select sess.id, av.handler_ref
                        from agent_sessions sess
                        join agent_versions av on av.id = sess.agent_version_id
                        where sess.external_session_id = %s
                        order by sess.created_at desc
                        limit 1
                        """,
                        (conversation_id,),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise ValueError("session missing")
                    return row["id"], row["handler_ref"]

        session_id, handler_ref = await anyio.to_thread.run_sync(_load_session_id)
        handler = get_handler(handler_ref)
        return await handler.complete_session(
            tenant_id=tenant_id,
            session_id=session_id,
            transcript_payload=payload,
            poll_if_needed=False,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/v1/agents/{agent_id}/config")
def get_agent_config(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.id, a.tenant_id, a.slug, a.name, a.department,
                       av.id as agent_version_id, av.version_num, av.executor_kind,
                       av.handler_ref, av.config
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s and a.id = %s
                """,
                (auth.tenant_id, agent_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="agent not found")
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=row["department"],
                agent_id=agent_id,
            )
            if not has_min_permission(effective, "view"):
                raise HTTPException(status_code=403, detail="insufficient permission")
    return jsonable(row)


@router.put("/v1/agents/{agent_id}/config")
def put_agent_config(
    agent_id: UUID,
    body: AgentConfigUpdate,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.*, av.version_num, av.executor_kind, av.handler_ref,
                       av.connection_id, av.trigger_mode, av.debounce_seconds,
                       av.prompt, av.model, av.allow_internet_access, av.template_ref
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s and a.id = %s
                for update of a
                """,
                (auth.tenant_id, agent_id),
            )
            agent = cur.fetchone()
            if not agent:
                raise HTTPException(status_code=404, detail="agent not found")
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=agent["department"],
                agent_id=agent_id,
            )
            if not has_min_permission(effective, "edit"):
                raise HTTPException(status_code=403, detail="insufficient permission")

            config = body.config
            if agent["handler_ref"] == "specialist.tavus_sdr":
                try:
                    config = SdrAgentConfig.model_validate(config).model_dump()
                except Exception as exc:  # noqa: BLE001
                    raise HTTPException(status_code=400, detail=str(exc)) from exc

            new_version_num = int(agent["version_num"]) + 1
            new_version_id = uuid7()
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, handler_ref,
                  connection_id, config, trigger_mode, debounce_seconds, created_by,
                  prompt, model, allow_internet_access, template_ref
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    new_version_id,
                    agent["tenant_id"],
                    agent["id"],
                    new_version_num,
                    agent["executor_kind"],
                    agent["handler_ref"],
                    agent["connection_id"],
                    db.jsonb(config),
                    agent["trigger_mode"],
                    agent["debounce_seconds"],
                    body.created_by or auth.actor_id,
                    agent.get("prompt"),
                    agent.get("model"),
                    bool(agent.get("allow_internet_access", False)),
                    agent.get("template_ref"),
                ),
            )
            cur.execute(
                """
                select source_context_id, slot_name, metadata_filter, read_mode, triggers_run
                from agent_version_sources
                where agent_version_id = %s
                """,
                (agent["active_version_id"],),
            )
            sources = cur.fetchall()
            for source in sources:
                cur.execute(
                    """
                    insert into agent_version_sources (
                      id, tenant_id, agent_version_id, source_context_id, slot_name,
                      metadata_filter, read_mode, triggers_run
                    ) values (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        uuid7(),
                        auth.tenant_id,
                        new_version_id,
                        source["source_context_id"],
                        source["slot_name"],
                        db.jsonb(source["metadata_filter"] or {}),
                        source["read_mode"],
                        source["triggers_run"],
                    ),
                )
            cur.execute(
                """
                select target_context_id, target_agent_id, slot_name
                from agent_version_outputs
                where agent_version_id = %s
                """,
                (agent["active_version_id"],),
            )
            outputs = cur.fetchall()
            for output in outputs:
                cur.execute(
                    """
                    insert into agent_version_outputs (
                      id, tenant_id, agent_version_id, target_context_id,
                      target_agent_id, slot_name
                    ) values (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        uuid7(),
                        auth.tenant_id,
                        new_version_id,
                        output["target_context_id"],
                        output["target_agent_id"],
                        output["slot_name"],
                    ),
                )
            cur.execute(
                "update agents set active_version_id = %s, updated_at = now() where id = %s",
                (new_version_id, agent["id"]),
            )
    return {
        "agent_id": str(agent_id),
        "agent_version_id": str(new_version_id),
        "version_num": new_version_num,
    }


@router.get("/v1/agents/{agent_id}/sessions")
def list_agent_sessions(
    agent_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, department
                from agents
                where tenant_id = %s and id = %s
                """,
                (auth.tenant_id, agent_id),
            )
            agent = cur.fetchone()
            if not agent:
                raise HTTPException(status_code=404, detail="agent not found")
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=agent["department"],
                agent_id=agent_id,
            )
            if not has_min_permission(effective, "view"):
                raise HTTPException(status_code=403, detail="insufficient permission")
            cur.execute(
                """
                select id, variant_key, external_session_id, status, duration_sec,
                       metadata, created_at, ended_at
                from agent_sessions
                where tenant_id = %s and agent_id = %s
                order by created_at desc
                limit 50
                """,
                (auth.tenant_id, agent_id),
            )
            rows = cur.fetchall()
    return {"sessions": [jsonable(r) for r in rows]}


@router.get("/v1/usage/summary")
def usage_summary(
    tenant: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    slug = tenant or auth.tenant_slug
    if slug != auth.tenant_slug and auth.mode != "dev_bypass":
        raise HTTPException(status_code=403, detail="tenant mismatch")
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select provider, meter_kind,
                       coalesce(metadata->>'variant_key', '') as variant_key,
                       sum(quantity) as quantity,
                       sum(cost_usd) as cost_usd
                from usage_events
                where tenant_id = %s
                group by provider, meter_kind, coalesce(metadata->>'variant_key', '')
                order by provider, meter_kind, variant_key
                """,
                (auth.tenant_id,),
            )
            rows = cur.fetchall()
    return {"tenant": slug, "usage": [jsonable(r) for r in rows]}


@router.post("/v1/seed/dogfood")
def seed(
    body: dict[str, Any] | None = Body(default=None),
    x_tenant_slug: str | None = Header(default=None, alias="X-Tenant-Slug"),
) -> dict[str, Any]:
    if app_env() in {"prod", "production"}:
        raise HTTPException(status_code=403, detail="seed disabled in production")
    if x_tenant_slug is not None and x_tenant_slug.strip() != "dogfood":
        raise HTTPException(
            status_code=403,
            detail="dogfood seed is only allowed for the dogfood tenant",
        )
    return seed_dogfood(reset=bool((body or {}).get("reset", False)))


def _resolve_surface_tenant(embed_key: str) -> UUID | None:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("select resolve_surface_tenant(%s) as tenant_id", (embed_key,))
            row = cur.fetchone()
            return row["tenant_id"] if row else None


def _resolve_session_tenant(session_id: UUID) -> UUID | None:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute("select resolve_session_tenant(%s) as tenant_id", (session_id,))
            row = cur.fetchone()
            return row["tenant_id"] if row else None


def _resolve_external_session_tenant(external_session_id: str) -> UUID | None:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select resolve_external_session_tenant(%s) as tenant_id",
                (external_session_id,),
            )
            row = cur.fetchone()
            return row["tenant_id"] if row else None


def _resolve_surface(conn, embed_key: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select s.*
            from agent_surfaces s
            where s.public_key = %s and s.is_enabled = true
            """,
            (embed_key,),
        )
        surface = cur.fetchone()
        if not surface:
            raise ValueError("unknown embed_key")
        cur.execute(
            "select * from agents where id = %s and is_enabled = true",
            (surface["agent_id"],),
        )
        agent = cur.fetchone()
        if not agent:
            raise ValueError("agent disabled or missing")
        cur.execute("select * from agent_versions where id = %s", (agent["active_version_id"],))
        version = cur.fetchone()
        if not version or version["executor_kind"] != "specialist":
            raise ValueError("active version is not a specialist agent")
        return surface, agent, version
