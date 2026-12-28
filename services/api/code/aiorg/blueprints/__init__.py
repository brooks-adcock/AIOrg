"""Declarative starter org graph blueprints and materializer."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from aiorg import commit, crm, db
from aiorg.uuid7 import uuid7

DEFAULT_BLUEPRINT_SLUG = "b2b_saas_default"
_BLUEPRINT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def list_blueprints() -> list[dict[str, str]]:
    root = Path(__file__).resolve().parent
    out: list[dict[str, str]] = []
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out.append(
            {
                "slug": str(data["slug"]),
                "name": str(data["name"]),
                "description": str(data.get("description", "")),
            }
        )
    return sorted(out, key=lambda row: row["slug"])


def load_blueprint(blueprint_slug: str = DEFAULT_BLUEPRINT_SLUG) -> dict[str, Any]:
    if not _BLUEPRINT_SLUG_RE.match(blueprint_slug):
        raise ValueError(f"invalid blueprint slug: {blueprint_slug}")
    path = Path(__file__).resolve().parent / f"{blueprint_slug}.json"
    if not path.is_file():
        raise ValueError(f"unknown blueprint: {blueprint_slug}")
    return json.loads(path.read_text(encoding="utf-8"))


def _inbound_sdr_variant_config() -> dict[str, Any]:
    from aiorg import seed

    return {
        "max_duration_sec": 900,
        "variants": {
            "A": {
                "label": "SPICED consultative",
                "weight": 50,
                "prompt": seed.VARIANT_A_PROMPT,
                "replica_id": seed.DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": (
                    "Hi! Thanks for checking out AIOrg — I'm the inbound SDR. "
                    "What brought you here today?"
                ),
            },
            "B": {
                "label": "BANT direct",
                "weight": 50,
                "prompt": seed.VARIANT_B_PROMPT,
                "replica_id": seed.DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": (
                    "Hey there — quick chat to see if AIOrg is a fit. "
                    "What's the main problem you're trying to solve?"
                ),
            },
        },
    }


def _in_app_support_variant_config() -> dict[str, Any]:
    from aiorg import seed

    return {
        "max_duration_sec": 600,
        "variants": {
            "A": {
                "label": "Doc-grounded concise",
                "weight": 50,
                "prompt": seed.IN_APP_VARIANT_A_PROMPT,
                "replica_id": seed.DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": "Hi! I'm your AIOrg product guide. What can I help you with today?",
            },
            "B": {
                "label": "Step-by-step guided",
                "weight": 50,
                "prompt": seed.IN_APP_VARIANT_B_PROMPT,
                "replica_id": seed.DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.10,
                "greeting": (
                    "Welcome! I can walk you through any AIOrg feature step by step — "
                    "where should we start?"
                ),
            },
        },
    }


def _agent_version_config(spec: dict[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = {"canvas_subtitle": spec.get("subtitle", "")}
    slug = spec["slug"]
    if slug == "inbound-sdr":
        config.update(_inbound_sdr_variant_config())
    elif slug == "in-app-ai-support":
        config.update(_in_app_support_variant_config())
    elif spec.get("executor_kind") == "python_connector":
        connector_type = spec.get("connector_type")
        if connector_type:
            config["connector_type"] = connector_type
    return config


def _handler_ref_for_blueprint_agent(spec: dict[str, Any]) -> str | None:
    executor_kind = spec["executor_kind"]
    if executor_kind == "llm":
        return None
    if spec.get("handler_ref"):
        return str(spec["handler_ref"])
    if executor_kind == "python_connector":
        connector_type = spec.get("connector_type")
        if connector_type:
            return f"connector.{connector_type}"
    return None


def _source_slot_name(path: str) -> str:
    if path == "sales/sdr-enablement":
        return "enablement_context"
    if path == "raw/prospect-calls":
        return "conversations"
    return path.replace("/", "-")


def _output_slot_name(path: str) -> str:
    if path == "raw/prospect-calls":
        return "conversations"
    return path.replace("/", "-")


def _ensure_blueprint_context(
    conn,
    *,
    tenant_id: UUID,
    spec: dict[str, Any],
) -> UUID:
    path = str(spec["path"])
    node_kind = str(spec["node_kind"])
    title = str(spec["title"])
    subtitle = str(spec.get("subtitle", ""))
    department = str(spec["department"])
    collection_mode = spec.get("collection_mode")
    if node_kind == "collection" and not collection_mode:
        collection_mode = "keyed"
    metadata = db.jsonb({"canvas_subtitle": subtitle})
    current_version_id = None
    with conn.cursor() as cur:
        cur.execute(
            "select id, current_version_id from contexts where tenant_id = %s and path = %s",
            (tenant_id, path),
        )
        row = cur.fetchone()
        if row:
            context_id = row["id"]
            current_version_id = row["current_version_id"]
            cur.execute(
                """
                update contexts
                set node_kind = %s,
                    title = %s,
                    description = %s,
                    collection_mode = %s,
                    department = %s,
                    metadata = metadata || %s::jsonb,
                    updated_at = now()
                where id = %s
                """,
                (
                    node_kind,
                    title,
                    subtitle,
                    collection_mode,
                    department,
                    metadata,
                    context_id,
                ),
            )
        else:
            context_id = uuid7()
            cur.execute(
                """
                insert into contexts (
                  id, tenant_id, node_kind, path, title, description, collection_mode,
                  index_for_retrieval, metadata, department
                ) values (%s, %s, %s, %s, %s, %s, %s, false, %s, %s)
                """,
                (
                    context_id,
                    tenant_id,
                    node_kind,
                    path,
                    title,
                    subtitle,
                    collection_mode,
                    metadata,
                    department,
                ),
            )

    markdown = spec.get("markdown")
    if markdown and node_kind in {"guidance", "document"} and current_version_id is None:
        commit.commit_document(
            conn,
            tenant_id=tenant_id,
            context_id=context_id,
            markdown=str(markdown),
            actor_type="human",
            actor_id="seed",
            change_summary=f"Initial {title} context",
        )
    return context_id


def _resolve_context_id(path_to_id: dict[str, UUID], path: str) -> UUID:
    if path not in path_to_id:
        raise ValueError(f"unknown context path in blueprint wiring: {path}")
    return path_to_id[path]


def _ensure_blueprint_agent(
    conn,
    *,
    tenant_id: UUID,
    spec: dict[str, Any],
    path_to_id: dict[str, UUID],
) -> UUID:
    from aiorg import seed

    slug = str(spec["slug"])
    is_enabled = bool(spec.get("is_enabled", False))
    executor_kind = str(spec["executor_kind"])
    handler_ref = _handler_ref_for_blueprint_agent(spec)
    config = _agent_version_config(spec)
    source_paths = [str(p) for p in spec.get("source_paths") or []]
    output_paths = [str(p) for p in spec.get("output_context_paths") or []]
    is_supervisor = slug == "agent-supervisor"

    if is_supervisor:
        trigger_mode = "reactive"
        debounce_seconds = 2
    elif executor_kind == "llm":
        trigger_mode = "reactive"
        debounce_seconds = 2
    elif executor_kind == "specialist" and slug == "inbound-sdr":
        trigger_mode = "webhook"
        debounce_seconds = 0
    else:
        trigger_mode = "manual"
        debounce_seconds = 0

    with conn.cursor() as cur:
        cur.execute(
            "select id, active_version_id from agents where tenant_id = %s and slug = %s",
            (tenant_id, slug),
        )
        row = cur.fetchone()
        agent_id = row["id"] if row else uuid7()
        if row:
            cur.execute(
                """
                update agents
                set name = %s,
                    description = %s,
                    department = %s,
                    is_enabled = %s,
                    updated_at = now()
                where id = %s
                """,
                (
                    spec["name"],
                    spec.get("subtitle", ""),
                    spec["department"],
                    is_enabled,
                    agent_id,
                ),
            )
            if row["active_version_id"]:
                version_id = row["active_version_id"]
                if executor_kind == "llm":
                    cur.execute(
                        """
                        update agent_versions
                        set executor_kind = 'llm',
                            prompt = %s,
                            model = %s,
                            allow_internet_access = %s,
                            handler_ref = null,
                            connection_id = null,
                            trigger_mode = 'reactive',
                            debounce_seconds = 2,
                            config = %s::jsonb
                        where id = %s
                        """,
                        (
                            spec.get(
                                "prompt",
                                f"You are {spec['name']}. {spec.get('subtitle', '')}.",
                            ),
                            spec.get("model", "claude-sonnet-4-6"),
                            bool(spec.get("allow_internet_access", False)),
                            db.jsonb(config),
                            version_id,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        update agent_versions
                        set executor_kind = %s,
                            handler_ref = %s,
                            connection_id = null,
                            prompt = null,
                            model = null,
                            allow_internet_access = false,
                            template_ref = null,
                            trigger_mode = %s,
                            debounce_seconds = %s,
                            config = %s::jsonb
                        where id = %s
                        """,
                        (
                            executor_kind,
                            handler_ref,
                            trigger_mode,
                            debounce_seconds,
                            db.jsonb(config),
                            version_id,
                        ),
                    )
                if is_supervisor:
                    cur.execute(
                        """
                        delete from agent_version_sources
                        where tenant_id = %s and agent_version_id = %s
                        """,
                        (tenant_id, version_id),
                    )
                    cur.execute(
                        """
                        delete from agent_version_outputs
                        where tenant_id = %s and agent_version_id = %s
                        """,
                        (tenant_id, version_id),
                    )
                else:
                    cur.execute(
                        """
                        delete from agent_version_sources
                        where tenant_id = %s and agent_version_id = %s
                        """,
                        (tenant_id, version_id),
                    )
                    for source_path in source_paths:
                        cur.execute(
                            """
                            insert into agent_version_sources (
                              id, tenant_id, agent_version_id, source_context_id, slot_name,
                              read_mode, triggers_run
                            ) values (%s, %s, %s, %s, %s, 'full_doc', %s)
                            """,
                            (
                                uuid7(),
                                tenant_id,
                                version_id,
                                _resolve_context_id(path_to_id, source_path),
                                _source_slot_name(source_path),
                                executor_kind == "llm",
                            ),
                        )
                    seed._sync_version_context_outputs(
                        conn,
                        tenant_id=tenant_id,
                        version_id=version_id,
                        target_contexts=[
                            (_resolve_context_id(path_to_id, out_path), _output_slot_name(out_path))
                            for out_path in output_paths
                        ],
                    )
                return agent_id

        if not row:
            cur.execute(
                """
                insert into agents (
                  id, tenant_id, slug, name, description, department, is_enabled
                ) values (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    agent_id,
                    tenant_id,
                    slug,
                    spec["name"],
                    spec.get("subtitle", ""),
                    spec["department"],
                    is_enabled,
                ),
            )

        version_id = uuid7()
        if executor_kind == "llm":
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, prompt, model,
                  allow_internet_access, config, trigger_mode, debounce_seconds, created_by
                ) values (%s, %s, %s, 1, 'llm', %s, %s, %s, %s, 'reactive', 2, 'seed')
                """,
                (
                    version_id,
                    tenant_id,
                    agent_id,
                    spec.get(
                        "prompt",
                        f"You are {spec['name']}. {spec.get('subtitle', '')}.",
                    ),
                    spec.get("model", "claude-sonnet-4-6"),
                    bool(spec.get("allow_internet_access", False)),
                    db.jsonb(config),
                ),
            )
        else:
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, handler_ref,
                  connection_id, config, trigger_mode, debounce_seconds, created_by
                ) values (%s, %s, %s, 1, %s, %s, null, %s, %s, %s, 'seed')
                """,
                (
                    version_id,
                    tenant_id,
                    agent_id,
                    executor_kind,
                    handler_ref,
                    db.jsonb(config),
                    trigger_mode,
                    debounce_seconds,
                ),
            )

        if not is_supervisor:
            for source_path in source_paths:
                cur.execute(
                    """
                    insert into agent_version_sources (
                      id, tenant_id, agent_version_id, source_context_id, slot_name,
                      read_mode, triggers_run
                    ) values (%s, %s, %s, %s, %s, 'full_doc', %s)
                    """,
                    (
                        uuid7(),
                        tenant_id,
                        version_id,
                        _resolve_context_id(path_to_id, source_path),
                        _source_slot_name(source_path),
                        executor_kind == "llm",
                    ),
                )
            for out_path in output_paths:
                seed._ensure_version_output(
                    conn,
                    tenant_id=tenant_id,
                    version_id=version_id,
                    target_context_id=_resolve_context_id(path_to_id, out_path),
                    slot_name=_output_slot_name(out_path),
                )

        cur.execute(
            "update agents set active_version_id = %s where id = %s",
            (version_id, agent_id),
        )
        return agent_id


def _wipe_bootstrap_telemetry(conn, *, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            update context_versions
            set run_id = null
            where tenant_id = %s and run_id is not null
            """,
            (tenant_id,),
        )
        cur.execute("delete from agent_runs where tenant_id = %s", (tenant_id,))
        cur.execute(
            "delete from billing_ledger_entries where tenant_id = %s",
            (tenant_id,),
        )
        cur.execute("delete from usage_events where tenant_id = %s", (tenant_id,))


def materialize_starter_graph(
    conn,
    *,
    tenant_id: UUID,
    tenant_slug: str,
    blueprint_slug: str = DEFAULT_BLUEPRINT_SLUG,
    initial_admin_user_id: str | None = None,
) -> dict[str, Any]:
    from aiorg import seed
    from aiorg.nodes import recompute_agent_dependencies

    blueprint = load_blueprint(blueprint_slug)
    seed._ensure_node_templates(conn)

    path_to_id: dict[str, UUID] = {}
    for ctx_spec in blueprint.get("contexts") or []:
        path_to_id[str(ctx_spec["path"])] = _ensure_blueprint_context(
            conn, tenant_id=tenant_id, spec=ctx_spec
        )

    crm_collections = crm.ensure_crm_collections(conn, tenant_id)
    path_to_id["crm/accounts"] = crm_collections["accounts"]
    path_to_id["crm/opportunities"] = crm_collections["opportunities"]
    path_to_id["crm/contacts"] = crm_collections["contacts"]
    seed._ensure_crm_collection_canvas_metadata(
        conn, tenant_id=tenant_id, contexts=crm_collections
    )

    agents_by_slug: dict[str, UUID] = {}
    for agent_spec in blueprint.get("agents") or []:
        agents_by_slug[str(agent_spec["slug"])] = _ensure_blueprint_agent(
            conn,
            tenant_id=tenant_id,
            spec=agent_spec,
            path_to_id=path_to_id,
        )

    recompute_agent_dependencies(conn, tenant_id=tenant_id)

    inbound_sdr_id = agents_by_slug.get("inbound-sdr")
    if inbound_sdr_id:
        seed._ensure_surface(
            conn,
            tenant_id=tenant_id,
            agent_id=inbound_sdr_id,
            public_key=f"pk_{tenant_slug}_inbound_sdr",
        )
    in_app_support_id = agents_by_slug.get("in-app-ai-support")
    if in_app_support_id:
        seed._ensure_in_app_support_surface(
            conn,
            tenant_id=tenant_id,
            agent_id=in_app_support_id,
            public_key=f"pk_{tenant_slug}_in_app_support",
        )

    admins_group_id: UUID | None = None
    for group_spec in blueprint.get("rbac_groups") or []:
        group_id = seed._ensure_rbac_group(
            conn,
            tenant_id=tenant_id,
            slug=str(group_spec["slug"]),
            name=str(group_spec["name"]),
            description=str(group_spec.get("description", "")),
            is_tenant_admin=bool(group_spec.get("is_tenant_admin", False)),
            can_manage_secrets=bool(group_spec.get("can_manage_secrets", False)),
        )
        if group_spec["slug"] == "admins":
            admins_group_id = group_id
        permissions = {
            str(dept): str(level)
            for dept, level in (group_spec.get("swimlane_permissions") or {}).items()
        }
        seed._ensure_swimlane_permissions(
            conn, tenant_id=tenant_id, group_id=group_id, permissions=permissions
        )

    if initial_admin_user_id and str(initial_admin_user_id).strip() and admins_group_id:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                values (%s, %s, %s)
                on conflict (tenant_id, group_id, user_id) do nothing
                """,
                (tenant_id, admins_group_id, str(initial_admin_user_id).strip()),
            )

    _wipe_bootstrap_telemetry(conn, tenant_id=tenant_id)

    return {
        "tenant_id": str(tenant_id),
        "tenant_slug": tenant_slug,
        "blueprint_slug": blueprint_slug,
        "contexts_count": len(path_to_id),
        "agents_count": len(agents_by_slug),
        "admins_group_id": str(admins_group_id) if admins_group_id else None,
    }