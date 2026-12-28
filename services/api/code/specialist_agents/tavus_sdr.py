"""Tavus Inbound SDR specialist agent (A/B variants)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import random
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import httpx

from aiorg import blobs, commit, db
from aiorg.metering import UsageEvent, usage_meter
from aiorg.uuid7 import uuid7
from specialist_agents.registry import register_handler

log = logging.getLogger(__name__)

TAVUS_API_BASE = os.environ.get("TAVUS_API_BASE", "https://tavusapi.com/v2")
DEFAULT_FACE_ID = os.environ.get("TAVUS_DEFAULT_FACE_ID", "r4b03c679d42")


class TavusSdrHandler:
    handler_ref = "specialist.tavus_sdr"

    async def start_session(
        self,
        *,
        tenant_id: UUID,
        agent: dict[str, Any],
        version: dict[str, Any],
        surface: dict[str, Any],
        variant_override: str | None = None,
        callback_url: str | None = None,
    ) -> dict[str, Any]:
        with db.connect(tenant_id=tenant_id) as conn:
            usage_meter.require_allowance(
                conn, tenant_id=tenant_id, agent_id=agent["id"]
            )

            config = version.get("config") or {}
            variant_key, variant = _select_variant(config, variant_override)
            enablement = _load_enablement_source(conn, tenant_id=tenant_id, version_id=version["id"])
            if not enablement["current_version_id"]:
                raise RuntimeError("enablement context has no current version")

            enablement_md = (
                blobs.read_context_markdown(
                    conn, tenant_id=tenant_id, context_id=enablement["source_context_id"]
                )
                or ""
            )
            connection_id = version.get("connection_id")
            cached_pal = _read_cached_pal(
                conn,
                tenant_id=tenant_id,
                connection_id=connection_id,
                version_id=version["id"],
                variant_key=variant_key,
            )

        face_id = (variant.get("replica_id") or "").strip() or DEFAULT_FACE_ID
        tts_speed = _clamp_tts_speed(variant.get("tts_speed"))
        if cached_pal:
            pal_id = cached_pal
        else:
            pal_body: dict[str, Any] = {
                "pal_name": f"AIOrg SDR {variant_key} {str(version['id'])[:8]}",
                "system_prompt": variant.get("prompt") or "You are an inbound SDR.",
                "default_face_id": face_id,
                "layers": {
                    "tts": {
                        "voice_settings": {
                            "speed": tts_speed,
                        }
                    }
                },
            }
            created = await _tavus_request(
                "POST",
                "/pals",
                json=pal_body,
            )
            pal_id = created.get("pal_id") or created.get("persona_id")
            if not pal_id:
                raise RuntimeError(f"Tavus PAL create missing id: {created}")
            with db.connect(tenant_id=tenant_id) as conn:
                _cache_pal(
                    conn,
                    tenant_id=tenant_id,
                    connection_id=connection_id,
                    version_id=version["id"],
                    variant_key=variant_key,
                    pal_id=pal_id,
                )

        conversation = await _create_conversation(
            pal_id=pal_id,
            face_id=face_id,
            conversation_name=f"Inbound SDR {variant_key}",
            conversational_context=enablement_md,
            custom_greeting=variant.get("greeting") or None,
            max_duration_sec=int(config.get("max_duration_sec") or 300),
            callback_url=callback_url,
        )

        session_id = uuid7()
        pinned = [str(enablement["current_version_id"])]
        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into agent_sessions (
                      id, tenant_id, agent_id, agent_version_id, surface_id, variant_key,
                      external_session_id, pinned_source_version_ids, status, metadata
                    ) values (
                      %s, %s, %s, %s, %s, %s,
                      %s, %s, 'active', %s
                    )
                    """,
                    (
                        session_id,
                        tenant_id,
                        agent["id"],
                        version["id"],
                        surface["id"],
                        variant_key,
                        conversation["conversation_id"],
                        db.jsonb(pinned),
                        db.jsonb(
                            {
                                "pal_id": pal_id,
                                "room_url": conversation.get("room_url"),
                                "conversation_url": conversation.get("conversation_url"),
                                "max_duration_sec": int(config.get("max_duration_sec") or 300),
                            }
                        ),
                    ),
                )

        return {
            "session_id": str(session_id),
            "variant": variant_key,
            "conversation_id": conversation["conversation_id"],
            "conversation_url": conversation.get("conversation_url"),
            "room_url": conversation.get("room_url"),
        }

    async def complete_session(
        self,
        *,
        tenant_id: UUID,
        session_id: UUID,
        transcript_payload: dict[str, Any] | None = None,
        poll_if_needed: bool = True,
    ) -> dict[str, Any]:
        payload = transcript_payload
        if payload is None and poll_if_needed:
            with db.connect(tenant_id=tenant_id) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        select external_session_id from agent_sessions
                        where tenant_id = %s and id = %s
                        """,
                        (tenant_id, session_id),
                    )
                    row = cur.fetchone()
            if not row or not row["external_session_id"]:
                raise RuntimeError("session missing external_session_id")
            payload = await _get_conversation_verbose(row["external_session_id"])

        with db.connect(tenant_id=tenant_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select * from agent_sessions
                    where tenant_id = %s and id = %s
                    for update
                    """,
                    (tenant_id, session_id),
                )
                session = cur.fetchone()
                if not session:
                    raise RuntimeError("session not found")

                if session["status"] == "completed" and (session.get("metadata") or {}).get(
                    "context_id"
                ):
                    return {
                        "session_id": str(session["id"]),
                        "status": "completed",
                        "context_id": session["metadata"]["context_id"],
                        "deduped": True,
                    }

                conversation_id = session.get("external_session_id")
                if not conversation_id:
                    raise RuntimeError("session missing external_session_id")

                existing = _find_external_link(
                    conn, tenant_id=tenant_id, conversation_id=conversation_id
                )
                if existing:
                    return {
                        "session_id": str(session["id"]),
                        "status": "completed",
                        "context_id": str(existing["context_id"]),
                        "deduped": True,
                    }

                transcript_rows = _extract_transcript(payload or {})
                if not transcript_rows:
                    return {
                        "session_id": str(session["id"]),
                        "status": "pending_transcript",
                        "deduped": False,
                    }

                max_duration = int((session.get("metadata") or {}).get("max_duration_sec") or 300)
                duration_sec = _extract_duration_sec(
                    payload or {},
                    session,
                    transcript_rows=transcript_rows,
                    max_duration_sec=max_duration,
                )
                markdown = _format_transcript_markdown(
                    variant_key=session.get("variant_key") or "A",
                    conversation_id=conversation_id,
                    duration_sec=duration_sec,
                    rows=transcript_rows,
                )

                pinned_raw = session.get("pinned_source_version_ids") or []
                source_version_ids = [UUID(str(x)) for x in pinned_raw]
                agent_id = session["agent_id"]
                version_id = session["agent_version_id"]
                collection_id = _agent_output_context(conn, tenant_id=tenant_id, agent_id=agent_id)
                path = f"raw/prospect-calls/{conversation_id}"
                title = f"Prospect call {conversation_id}"

                context_id, version_out_id = commit.create_collection_child_document(
                    conn,
                    tenant_id=tenant_id,
                    parent_collection_id=collection_id,
                    path=path,
                    title=title,
                    markdown=markdown,
                    actor_type="agent",
                    actor_id=str(agent_id),
                    change_summary=f"Tavus SDR transcript ({session.get('variant_key')})",
                    agent_version_id=version_id,
                    source_version_ids=source_version_ids,
                    metadata={
                        "call_type": "prospect",
                        "source": "tavus",
                        "variant": session.get("variant_key"),
                        "conversation_id": conversation_id,
                        "duration_sec": duration_sec,
                    },
                    index_for_retrieval=True,
                )

                connection_id = _agent_connection_id(
                    conn, tenant_id=tenant_id, version_id=version_id
                )
                cur.execute(
                    """
                    insert into external_object_links (
                      id, tenant_id, connection_id, context_id, external_system, external_type,
                      external_id, direction, last_synced_version_id, last_synced_at
                    ) values (%s, %s, %s, %s, 'tavus', 'conversation', %s, 'inbound', %s, now())
                    on conflict (tenant_id, connection_id, external_type, external_id)
                    do update set
                      context_id = excluded.context_id,
                      last_synced_version_id = excluded.last_synced_version_id,
                      last_synced_at = now()
                    """,
                    (
                        uuid7(),
                        tenant_id,
                        connection_id,
                        context_id,
                        conversation_id,
                        version_out_id,
                    ),
                )
                meta = dict(session.get("metadata") or {})
                meta["context_id"] = str(context_id)
                meta["context_version_id"] = str(version_out_id)
                cur.execute(
                    """
                    update agent_sessions
                    set status = 'completed',
                        duration_sec = %s,
                        ended_at = now(),
                        metadata = %s
                    where id = %s
                    """,
                    (duration_sec, db.jsonb(meta), session["id"]),
                )

                usage_meter.record(
                    conn,
                    UsageEvent(
                        tenant_id=tenant_id,
                        provider="tavus",
                        meter_kind="video_seconds",
                        meter_key="tavus:video_seconds",
                        quantity=duration_sec or 0,
                        unit="second",
                        source_type="agent_session",
                        source_id=session["id"],
                        agent_id=agent_id,
                        agent_version_id=version_id,
                        metadata={"variant_key": session.get("variant_key")},
                    ),
                )

                return {
                    "session_id": str(session["id"]),
                    "status": "completed",
                    "context_id": str(context_id),
                    "context_version_id": str(version_out_id),
                    "deduped": False,
                }


def verify_tavus_signature(body: bytes, signature: str | None) -> bool:
    app_env_val = os.environ.get("APP_ENV", "local").strip().lower()
    secret = os.environ.get("TAVUS_WEBHOOK_SECRET") or ""
    allow_unsigned = os.environ.get("ALLOW_UNSIGNED_WEBHOOKS", "0").strip() == "1"
    if app_env_val in {"prod", "production"}:
        if allow_unsigned:
            raise RuntimeError("ALLOW_UNSIGNED_WEBHOOKS=1 is forbidden when APP_ENV=prod")
        if not secret or secret.startswith("dl://"):
            return False
    if not secret:
        return allow_unsigned
    if not signature:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, signature.lower())


def _clamp_tts_speed(raw: Any) -> float:
    try:
        speed = float(raw if raw is not None else 1.15)
    except (TypeError, ValueError):
        speed = 1.15
    return max(0.7, min(1.2, speed))


def _select_variant(config: dict[str, Any], override: str | None) -> tuple[str, dict[str, Any]]:
    variants = config.get("variants") or {}
    if override:
        key = override.upper()
        if key not in variants:
            raise ValueError(f"unknown variant: {override}")
        return key, variants[key]

    weighted: list[tuple[str, int]] = []
    for key, variant in variants.items():
        weight = int(variant.get("weight") or 0)
        if weight > 0:
            weighted.append((key, weight))
    if not weighted:
        raise ValueError("no weighted variants configured")
    keys, weights = zip(*weighted)
    choice = random.choices(list(keys), weights=list(weights), k=1)[0]
    return choice, variants[choice]


def _load_enablement_source(conn, *, tenant_id: UUID, version_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select avs.source_context_id, c.current_version_id
            from agent_version_sources avs
            join contexts c on c.id = avs.source_context_id
            where avs.tenant_id = %s
              and avs.agent_version_id = %s
              and avs.slot_name = 'enablement_context'
            """,
            (tenant_id, version_id),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("missing enablement_context source")
        return row


def _read_cached_pal(
    conn,
    *,
    tenant_id: UUID,
    connection_id: UUID | None,
    version_id: UUID,
    variant_key: str,
) -> str | None:
    if not connection_id:
        return None
    cache_key = f"pal:{version_id}:{variant_key}"
    with conn.cursor() as cur:
        cur.execute(
            "select metadata from connector_connections where tenant_id = %s and id = %s",
            (tenant_id, connection_id),
        )
        row = cur.fetchone()
    pals = ((row or {}).get("metadata") or {}).get("pals") or {}
    return pals.get(cache_key)


def _cache_pal(
    conn,
    *,
    tenant_id: UUID,
    connection_id: UUID | None,
    version_id: UUID,
    variant_key: str,
    pal_id: str,
) -> None:
    if not connection_id:
        return
    cache_key = f"pal:{version_id}:{variant_key}"
    with conn.cursor() as cur:
        cur.execute(
            """
            update connector_connections
            set metadata = jsonb_set(
              coalesce(metadata, '{}'::jsonb),
              array['pals', %s],
              to_jsonb(%s::text),
              true
            ),
            updated_at = now()
            where tenant_id = %s and id = %s
            """,
            (cache_key, pal_id, tenant_id, connection_id),
        )


async def _create_conversation(
    *,
    pal_id: str,
    face_id: str,
    conversation_name: str,
    conversational_context: str,
    custom_greeting: str | None,
    max_duration_sec: int,
    callback_url: str | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "pal_id": pal_id,
        "face_id": face_id,
        "conversation_name": conversation_name,
        "conversational_context": conversational_context,
        "properties": {"max_call_duration": max_duration_sec},
    }
    if custom_greeting:
        body["custom_greeting"] = custom_greeting
    if callback_url:
        body["callback_url"] = callback_url
        secret = os.environ.get("TAVUS_WEBHOOK_SECRET")
        if secret:
            body["callback_secret"] = secret
    return await _tavus_request("POST", "/conversations", json=body)


async def _get_conversation_verbose(conversation_id: str) -> dict[str, Any]:
    return await _tavus_request(
        "GET",
        f"/conversations/{conversation_id}",
        params={"verbose": "true"},
    )


async def _tavus_request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    api_key = os.environ.get("TAVUS_API_KEY")
    if not api_key:
        raise RuntimeError("TAVUS_API_KEY is not set")
    url = f"{TAVUS_API_BASE.rstrip('/')}{path}"
    headers = {"x-api-key": api_key, "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.request(method, url, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(
                f"Tavus {method} {path} failed: {response.status_code} {response.text}"
            )
        if not response.content:
            return {}
        return response.json()


def _extract_transcript(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if "properties" in payload and isinstance(payload["properties"], dict):
        rows = payload["properties"].get("transcript")
        if isinstance(rows, list):
            return rows
    events = payload.get("events") or []
    for event in events:
        if event.get("event_type") == "application.transcription_ready":
            rows = (event.get("properties") or {}).get("transcript")
            if isinstance(rows, list):
                return rows
    if payload.get("event_type") == "application.transcription_ready":
        rows = (payload.get("properties") or {}).get("transcript")
        if isinstance(rows, list):
            return rows
    return []


def _extract_duration_sec(
    payload: dict[str, Any],
    session: dict[str, Any],
    *,
    transcript_rows: list[dict[str, Any]],
    max_duration_sec: int,
) -> int:
    for key in ("duration", "duration_sec"):
        if isinstance(payload.get(key), (int, float)):
            return min(int(payload[key]), max_duration_sec)
    props = payload.get("properties") or {}
    if isinstance(props.get("duration"), (int, float)):
        return min(int(props["duration"]), max_duration_sec)

    turn_ends: list[float] = []
    for row in transcript_rows:
        start = row.get("seconds_from_start")
        dur = row.get("duration")
        if isinstance(start, (int, float)):
            end = float(start) + (float(dur) if isinstance(dur, (int, float)) else 0.0)
            turn_ends.append(end)
    if turn_ends:
        return min(int(max(turn_ends)), max_duration_sec)

    created = session.get("created_at")
    if created:
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        elapsed = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
        return min(elapsed, max_duration_sec)
    return 0


def _format_transcript_markdown(
    *,
    variant_key: str,
    conversation_id: str,
    duration_sec: int,
    rows: list[dict[str, Any]],
) -> str:
    lines = [
        "# Prospect call transcript",
        "",
        f"- conversation_id: `{conversation_id}`",
        f"- variant: `{variant_key}`",
        f"- duration_sec: `{duration_sec}`",
        "",
        "## Transcript",
        "",
    ]
    for row in rows:
        role = row.get("role") or "unknown"
        content = (row.get("content") or "").strip()
        if content:
            lines.append(f"**{role}:** {content}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _find_external_link(conn, *, tenant_id: UUID, conversation_id: str) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select context_id from external_object_links
            where tenant_id = %s and external_system = 'tavus'
              and external_type = 'conversation' and external_id = %s
            """,
            (tenant_id, conversation_id),
        )
        return cur.fetchone()


def _agent_output_context(conn, *, tenant_id: UUID, agent_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select avo.target_context_id
            from agents a
            join agent_version_outputs avo
              on avo.tenant_id = a.tenant_id
             and avo.agent_version_id = a.active_version_id
             and avo.target_context_id is not null
            where a.tenant_id = %s and a.id = %s
            order by avo.created_at asc
            limit 1
            """,
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
        if not row or not row["target_context_id"]:
            raise RuntimeError("agent missing output target_context_id")
        return row["target_context_id"]


def _agent_connection_id(conn, *, tenant_id: UUID, version_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select connection_id from agent_versions where tenant_id = %s and id = %s",
            (tenant_id, version_id),
        )
        row = cur.fetchone()
        if not row or not row["connection_id"]:
            raise RuntimeError("agent version missing connection_id")
        return row["connection_id"]


register_handler(TavusSdrHandler())