"""Canonical node_flags serialization and Tier-A synchronous supervisor hooks."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from aiorg.supervisor.policy import SUPERVISOR_SLUG, is_supervisor_agent
from aiorg.uuid7 import uuid7

_BRACKET_TAG_RE = re.compile(r"^(\[[^\]\n]{2,48}\])")


def _as_uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def serialize_flag(
    row: dict[str, Any],
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": str(row["id"]),
        "agent_id": str(row["agent_id"]) if row.get("agent_id") else None,
        "context_id": str(row["context_id"]) if row.get("context_id") else None,
        "concern": row["concern"],
        "suggested_template_ref": row.get("suggested_template_ref"),
        "author_type": row["author_type"],
        "author_id": row["author_id"],
        "addressed": bool(row["addressed"]),
        "addressed_by": row.get("addressed_by"),
        "addressed_at": _iso(row.get("addressed_at")),
        "created_at": _iso(row["created_at"]),
    }
    if extra:
        payload.update(extra)
    return payload


def _extract_bracket_tag(concern: str) -> str | None:
    match = _BRACKET_TAG_RE.match(concern)
    return match.group(1) if match else None


def _normalize_template_ref(conn, suggested_template_ref: str | None) -> str | None:
    if not suggested_template_ref:
        return None
    slug = str(suggested_template_ref).strip()
    if not slug:
        return None
    with conn.cursor() as cur:
        cur.execute("select 1 from node_templates where slug = %s", (slug,))
        if cur.fetchone():
            return slug
    return None


def upsert_supervisor_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    concern: str,
    suggested_template_ref: str | None = None,
    prefix_tag: str | None = None,
) -> dict[str, Any]:
    if agent_id is None and context_id is None:
        raise ValueError("upsert_supervisor_flag requires agent_id or context_id")

    validated_template = _normalize_template_ref(conn, suggested_template_ref)
    concern_text = concern.strip()
    effective_prefix = prefix_tag if prefix_tag is not None else _extract_bracket_tag(concern_text)
    prefix_pattern = f"{effective_prefix}%" if effective_prefix else None

    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from node_flags
            where tenant_id = %s
              and addressed = false
              and author_type = 'agent'
              and author_id = %s
              and agent_id is not distinct from %s::uuid
              and context_id is not distinct from %s::uuid
              and (
                lower(concern) = lower(%s)
                or (%s::text is not null and lower(concern) like lower(%s))
              )
            order by created_at desc
            limit 1
            """,
            (
                tenant_id,
                SUPERVISOR_SLUG,
                agent_id,
                context_id,
                concern_text,
                effective_prefix,
                prefix_pattern,
            ),
        )
        existing = cur.fetchone()
        if existing:
            cur.execute(
                """
                update node_flags
                set concern = %s,
                    suggested_template_ref = %s
                where tenant_id = %s and id = %s
                returning *
                """,
                (concern_text, validated_template, tenant_id, existing["id"]),
            )
            return serialize_flag(cur.fetchone())

        flag_id = uuid7()
        cur.execute(
            """
            insert into node_flags (
              id, tenant_id, agent_id, context_id, concern, suggested_template_ref,
              author_type, author_id
            ) values (%s, %s, %s, %s, %s, %s, 'agent', %s)
            returning *
            """,
            (
                flag_id,
                tenant_id,
                agent_id,
                context_id,
                concern_text,
                validated_template,
                SUPERVISOR_SLUG,
            ),
        )
        return serialize_flag(cur.fetchone())


def auto_address_supervisor_flags(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    prefix_tag: str | None = None,
    flag_ids: list[UUID] | None = None,
) -> int:
    clauses = [
        "tenant_id = %s",
        "addressed = false",
        "author_type = 'agent'",
        "author_id = %s",
    ]
    params: list[Any] = [tenant_id, SUPERVISOR_SLUG]

    if agent_id is not None:
        clauses.append("agent_id = %s")
        params.append(agent_id)
    if context_id is not None:
        clauses.append("context_id = %s")
        params.append(context_id)
    if prefix_tag:
        clauses.append("concern like %s")
        params.append(f"{prefix_tag}%")
    if flag_ids:
        clauses.append("id = any(%s)")
        params.append([_as_uuid(fid) for fid in flag_ids])

    with conn.cursor() as cur:
        cur.execute(
            f"""
            update node_flags
            set addressed = true,
                addressed_by = %s,
                addressed_at = now()
            where {' and '.join(clauses)}
            """,
            (SUPERVISOR_SLUG, *params),
        )
        return int(cur.rowcount)


def record_sme_assessment_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
    assessment: str,
    advice: str,
    matched_templates: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    level = assessment.strip().lower()
    if level in ("worried", "terrified") and advice.strip():
        template_slug: str | None = None
        if matched_templates:
            first = matched_templates[0] or {}
            template_slug = first.get("template_ref") or first.get("slug")
        return upsert_supervisor_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            context_id=context_id,
            concern=f"[SME {level.upper()}] {advice.strip()}",
            suggested_template_ref=str(template_slug) if template_slug else None,
            prefix_tag="[SME ",
        )
    if level in ("solid", "good", "neutral"):
        auto_address_supervisor_flags(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            context_id=context_id,
            prefix_tag="[SME ",
        )
    return None


def record_run_health_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    status: str,
    error_message: str | None = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select slug from agents where tenant_id = %s and id = %s",
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
    if not row or is_supervisor_agent(str(row.get("slug") or "")):
        return

    normalized = status.strip().lower()
    if normalized == "failed":
        upsert_supervisor_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            concern=(
                f"[Runtime] Agent run failed after maximum attempts: "
                f"{error_message or 'unknown error'}"
            ),
            prefix_tag="[Runtime]",
        )
    elif normalized == "blocked_upstream":
        upsert_supervisor_flag(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            concern="[Runtime] Agent run is blocked by a failed upstream dependency.",
            prefix_tag="[Runtime]",
        )
    elif normalized == "succeeded":
        auto_address_supervisor_flags(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            prefix_tag="[Runtime]",
        )
