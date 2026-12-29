"""ACID context commit + glitch-free wave marking."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import blobs, db
from aiorg.metering import UsageEvent, usage_meter
from aiorg.uuid7 import uuid7

PROPERTIES_PREFIX = "<!-- aiorg-properties: "
PROPERTIES_SUFFIX = " -->\n"

APPEND_ONLY_IMMUTABLE_MSG = "append_only collection items cannot be modified after creation"


def serialize_properties_markdown(properties: dict[str, Any] | None, markdown: str) -> str:
    if properties is not None:
        return (
            f"{PROPERTIES_PREFIX}"
            f"{json.dumps(properties, sort_keys=True, default=str)}"
            f"{PROPERTIES_SUFFIX}{markdown}"
        )
    return markdown


def parse_properties_markdown(
    raw: str | None,
    fallback_metadata: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    if raw is None:
        return (dict(fallback_metadata or {}), "")
    if raw.startswith(PROPERTIES_PREFIX) and PROPERTIES_SUFFIX in raw:
        head, body = raw.split(PROPERTIES_SUFFIX, 1)
        props_json = head[len(PROPERTIES_PREFIX) :]
        props = json.loads(props_json)
        return (dict(props), body)
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return (dict(fallback_metadata or {}), raw)
        if isinstance(parsed, dict) and (
            "schema_ref" in parsed or "commercial" in parsed
        ):
            props: dict[str, Any] = {}
            props.update(dict(parsed.get("commercial") or {}))
            props.update(dict(parsed.get("operational") or {}))
            return (props, str(parsed.get("narrative") or ""))
    return (dict(fallback_metadata or {}), raw)


def commit_document(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    markdown: str,
    actor_type: str,
    actor_id: str,
    change_summary: str = "",
    agent_version_id: UUID | None = None,
    run_id: UUID | None = None,
    source_version_ids: list[UUID] | None = None,
    content_type: str = "text/markdown",
    metadata_patch: dict[str, Any] | None = None,
    reverted_to_version_id: UUID | None = None,
    properties: dict[str, Any] | None = None,
    replace_metadata: bool = False,
) -> UUID:
    """Create a new context_version for an existing document context and mark the wave."""
    blob_text = serialize_properties_markdown(properties, markdown)
    stored = blobs.put_blob(
        conn,
        tenant_id=tenant_id,
        payload=blob_text.encode("utf-8"),
        content_type=content_type,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, parent_context_id, current_version_id, metadata, node_kind
            from contexts
            where tenant_id = %s and id = %s
            for update
            """,
            (tenant_id, context_id),
        )
        ctx = cur.fetchone()
        if not ctx:
            raise ValueError(f"context not found: {context_id}")
        if ctx["node_kind"] not in ("document", "guidance"):
            raise ValueError("commit_document requires a document context")
        if ctx["node_kind"] == "guidance" and actor_type != "human":
            raise ValueError("guidance contexts are edited by humans")

        parent_version_id = ctx["current_version_id"]
        if parent_version_id and ctx["parent_context_id"]:
            cur.execute(
                """
                select collection_mode
                from contexts
                where tenant_id = %s and id = %s
                """,
                (tenant_id, ctx["parent_context_id"]),
            )
            parent_collection = cur.fetchone()
            if (
                parent_collection
                and parent_collection["collection_mode"] == "append_only"
            ):
                raise ValueError(APPEND_ONLY_IMMUTABLE_MSG)

        version_num = 1
        if parent_version_id:
            cur.execute(
                "select version_num from context_versions where id = %s",
                (parent_version_id,),
            )
            parent = cur.fetchone()
            version_num = int(parent["version_num"]) + 1

        version_id = uuid7()
        cur.execute(
            """
            insert into context_versions (
              id, tenant_id, context_id, version_num, parent_version_id, blob_sha256,
              actor_type, actor_id, agent_version_id, run_id, change_summary,
              reverted_to_version_id
            ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                version_id,
                tenant_id,
                context_id,
                version_num,
                parent_version_id,
                stored.sha256,
                actor_type,
                actor_id,
                agent_version_id,
                run_id,
                change_summary,
                reverted_to_version_id,
            ),
        )

        wave_metadata = dict(ctx["metadata"] or {})
        metadata_changed = False
        if properties is not None:
            if replace_metadata:
                wave_metadata = dict(properties)
            else:
                wave_metadata.update(properties)
            metadata_changed = True
        if metadata_patch:
            wave_metadata.update(metadata_patch)
            metadata_changed = True

        if metadata_changed:
            cur.execute(
                """
                update contexts
                set current_version_id = %s,
                    metadata = %s::jsonb,
                    updated_at = now()
                where tenant_id = %s and id = %s
                  and current_version_id is not distinct from %s
                """,
                (
                    version_id,
                    db.jsonb(wave_metadata),
                    tenant_id,
                    context_id,
                    parent_version_id,
                ),
            )
        else:
            cur.execute(
                """
                update contexts
                set current_version_id = %s, updated_at = now()
                where tenant_id = %s and id = %s
                  and current_version_id is not distinct from %s
                """,
                (version_id, tenant_id, context_id, parent_version_id),
            )
        if cur.rowcount != 1:
            raise RuntimeError("optimistic concurrency failure updating context head")

        for source_version_id in source_version_ids or []:
            cur.execute(
                """
                insert into version_sources (tenant_id, context_version_id, source_version_id)
                values (%s, %s, %s)
                on conflict do nothing
                """,
                (tenant_id, version_id, source_version_id),
            )

        _mark_wave(
            cur,
            tenant_id=tenant_id,
            context_id=context_id,
            parent_context_id=ctx["parent_context_id"],
            metadata=wave_metadata,
        )

    blob_sha256 = (
        stored["sha256"]
        if isinstance(stored, dict)
        else getattr(stored, "sha256", "")
    )
    if isinstance(stored, dict):
        byte_size = stored.get("raw_byte_size") or stored.get("stored_byte_size")
    else:
        byte_size = getattr(stored, "raw_byte_size", None) or getattr(
            stored, "stored_byte_size", None
        )
    if byte_size is None:
        byte_size = len(blob_text.encode("utf-8"))
    kb = max(
        Decimal("0.01"),
        (Decimal(byte_size) / Decimal("1024")).quantize(Decimal("0.01")),
    )
    commit_metadata = {
        "context_id": str(context_id),
        "actor_type": actor_type,
        "blob_sha256": blob_sha256,
    }
    usage_meter.record(
        conn,
        UsageEvent(
            tenant_id=tenant_id,
            provider="aws",
            meter_kind="document_commit",
            meter_key="aws:document_commit",
            quantity=1,
            unit="commit",
            source_type="document_commit",
            source_id=version_id,
            agent_version_id=agent_version_id,
            metadata=commit_metadata,
        ),
    )
    usage_meter.record(
        conn,
        UsageEvent(
            tenant_id=tenant_id,
            provider="aws",
            meter_kind="document_kilobytes",
            meter_key="aws:document_kilobytes",
            quantity=kb,
            unit="kilobyte",
            source_type="document_commit",
            source_id=version_id,
            agent_version_id=agent_version_id,
            metadata={"context_id": str(context_id), "bytes": int(byte_size)},
        ),
    )

    return version_id


def create_collection_child_document(
    conn,
    *,
    tenant_id: UUID,
    parent_collection_id: UUID,
    path: str,
    title: str,
    markdown: str,
    actor_type: str,
    actor_id: str,
    change_summary: str = "",
    agent_version_id: UUID | None = None,
    source_version_ids: list[UUID] | None = None,
    metadata: dict[str, Any] | None = None,
    description: str = "",
    properties: dict[str, Any] | None = None,
    index_for_retrieval: bool = True,
    schema_ref: str | None = None,
    content_type: str = "text/markdown",
) -> tuple[UUID, UUID]:
    """Insert a new document under a collection and commit its first version."""
    item_properties = properties if properties is not None else (metadata or {})
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, node_kind, department from contexts
            where tenant_id = %s and id = %s
            for update
            """,
            (tenant_id, parent_collection_id),
        )
        parent = cur.fetchone()
        if not parent or parent["node_kind"] != "collection":
            raise ValueError("parent must be a collection context")

        context_id = uuid7()
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, parent_context_id, node_kind, path, title, description,
              index_for_retrieval, metadata, schema_ref, department
            ) values (%s, %s, %s, 'document', %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                context_id,
                tenant_id,
                parent_collection_id,
                path,
                title,
                description,
                index_for_retrieval,
                db.jsonb(item_properties),
                schema_ref,
                parent["department"] or "unassigned",
            ),
        )

    version_id = commit_document(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        markdown=markdown,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        agent_version_id=agent_version_id,
        source_version_ids=source_version_ids,
        content_type=content_type,
        properties=properties,
        replace_metadata=(properties is not None),
    )
    return context_id, version_id


def _mark_wave(
    cur,
    *,
    tenant_id: UUID,
    context_id: UUID,
    parent_context_id: UUID | None,
    metadata: dict[str, Any],
) -> None:
    cur.execute(
        """
        with recursive direct_agents as (
          select distinct a.id as agent_id
          from agents a
          join agent_versions av on av.id = a.active_version_id
          join agent_version_sources avs on avs.agent_version_id = av.id
          where a.tenant_id = %s
            and a.is_enabled = true
            and av.trigger_mode = 'reactive'
            and avs.triggers_run = true
            and avs.source_context_id in (%s, coalesce(%s, %s))
            and %s::jsonb @> avs.metadata_filter
        ),
        wave as (
          select agent_id, true as is_direct from direct_agents
          union
          select d.downstream_agent_id, false as is_direct
          from wave w
          join agent_dependencies d
            on d.tenant_id = %s and d.upstream_agent_id = w.agent_id
        ),
        deduped_wave as (
          select agent_id, bool_or(is_direct) as is_direct
          from wave
          group by agent_id
        )
        select
          a.id as agent_id,
          a.active_version_id,
          dw.is_direct,
          av.debounce_seconds,
          av.max_wait_seconds
        from deduped_wave dw
        join agents a on a.id = dw.agent_id and a.is_enabled = true
        join agent_versions av on av.id = a.active_version_id
        where av.trigger_mode = 'reactive'
        """,
        (
            tenant_id,
            context_id,
            parent_context_id,
            context_id,
            db.jsonb(metadata),
            tenant_id,
        ),
    )
    rows = cur.fetchall()
    for row in rows:
        cur.execute(
            """
            insert into agent_runs (
              id, tenant_id, agent_id, agent_version_id, status, trigger_reason,
              has_direct_change, run_after, first_marked_at
            ) values (
              %s, %s, %s, %s, 'pending',
              case when %s then 'commit' else 'upstream_wave' end,
              %s,
              now() + make_interval(secs => %s::double precision),
              now()
            )
            on conflict (tenant_id, agent_id) where (status = 'pending')
            do update set
              has_direct_change = agent_runs.has_direct_change or excluded.has_direct_change,
              run_after = least(
                greatest(agent_runs.run_after, excluded.run_after),
                agent_runs.first_marked_at + make_interval(secs => %s::double precision)
              )
            """,
            (
                uuid7(),
                tenant_id,
                row["agent_id"],
                row["active_version_id"],
                row["is_direct"],
                row["is_direct"],
                int(row["debounce_seconds"]),
                int(row["max_wait_seconds"]),
            ),
        )
    from aiorg import supervisor

    supervisor.enqueue_supervisor_for_commit_if_idle(
        cur,
        tenant_id=tenant_id,
        context_id=context_id,
        parent_context_id=parent_context_id,
        has_downstream_wave=bool(rows),
    )
