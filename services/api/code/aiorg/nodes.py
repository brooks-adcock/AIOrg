"""Canvas node domain logic: RBAC, agents, flags, templates, and DAG dependencies."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from psycopg.errors import CheckViolation, UniqueViolation

from aiorg import auth0_mgmt, blobs, commit, db, sme, supervisor
from aiorg.blueprints import DEFAULT_BLUEPRINT_SLUG, load_blueprint, materialize_starter_graph
from aiorg.metering import usage_meter
from aiorg.auth import AuthContext, OnboardingPrincipal, auth_mode
from aiorg.security_audit import emit_security_audit
from aiorg.llm import get_llm_runtime
from aiorg.secrets import SUPPORTED_CONNECTOR_TYPES
from aiorg.uuid7 import uuid7
from specialist_agents.tavus_sdr import DEFAULT_FACE_ID

SWIMLANE_DEPARTMENTS = ("sales", "marketing", "product", "engineering", "cx", "operations")

PERMISSION_RANK = {"minimum": 0, "view": 1, "edit": 2, "admin": 3}

_TENANT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")

VALID_SSO_STRATEGIES = ("oidc", "samlp", "waad", "google-apps", "okta")
VALID_SSO_STATUSES = ("pending_setup", "active", "disabled")


class NodeNotFoundError(LookupError):
    """Target node or related resource does not exist."""


class NodePermissionError(PermissionError):
    """Caller lacks required RBAC permission."""


class NodeConflictError(ValueError):
    """Conflict with graph invariants or unique constraints."""


class NodeValidationError(ValueError):
    """Invalid wiring, cycles, or payload."""


def has_min_permission(effective: str, required: str) -> bool:
    return PERMISSION_RANK.get(effective, -1) >= PERMISSION_RANK[required]


def require_permission(effective: str, required: str) -> None:
    if not has_min_permission(effective, required):
        raise NodePermissionError(
            f"requires {required} permission (current: {effective})",
        )


def _highest_permission(levels: list[str]) -> str:
    if not levels:
        return "minimum"
    return max(levels, key=lambda level: PERMISSION_RANK.get(level, -1))


def _iso(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _kind_for_agent(executor_kind: str) -> str:
    if executor_kind == "python_connector":
        return "connector"
    if executor_kind == "specialist":
        return "agent-specialist"
    return "agent-llm"


_AGENT_RUN_STATUS_UI_MAP = {
    "skipped_noop": "skipped",
    "blocked_upstream": "blocked",
}


def map_agent_run_status_to_ui(db_status: str) -> str:
    return _AGENT_RUN_STATUS_UI_MAP.get(db_status, db_status)


def _canvas_status_fallback(canvas_status: Any) -> str | None:
    if not canvas_status:
        return None
    if canvas_status == "running":
        return "succeeded"
    return str(canvas_status)


def resolve_agent_display_status(
    *,
    is_enabled: bool,
    has_running_run: bool,
    latest_run_db_status: str | None,
    canvas_status: Any,
) -> str | None:
    if not is_enabled:
        return "off"
    if has_running_run:
        return "running"
    if latest_run_db_status is not None:
        return map_agent_run_status_to_ui(latest_run_db_status)
    return _canvas_status_fallback(canvas_status)


def _group_swimlane_level(
    *,
    group_id: UUID,
    department: str,
    swimlane_by_group_dept: dict[tuple[UUID, str], str],
    is_tenant_admin: bool,
) -> str:
    if (group_id, department) in swimlane_by_group_dept:
        return swimlane_by_group_dept[(group_id, department)]
    if (group_id, "*") in swimlane_by_group_dept:
        return swimlane_by_group_dept[(group_id, "*")]
    return "admin" if is_tenant_admin else "minimum"


def _load_group_meta(
    conn,
    *,
    tenant_id: UUID,
    group_ids: tuple[UUID, ...],
) -> dict[UUID, dict[str, Any]]:
    if not group_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, name, is_tenant_admin, can_manage_secrets
            from rbac_groups
            where tenant_id = %s and id = any(%s)
            """,
            (tenant_id, list(group_ids)),
        )
        rows = cur.fetchall()
    return {row["id"]: row for row in rows}


def _load_swimlane_rows(
    conn,
    *,
    tenant_id: UUID,
    group_ids: tuple[UUID, ...],
) -> dict[tuple[UUID, str], str]:
    if not group_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select group_id, department, permission_level
            from rbac_swimlane_permissions
            where tenant_id = %s and group_id = any(%s)
            """,
            (tenant_id, list(group_ids)),
        )
        rows = cur.fetchall()
    return {(row["group_id"], row["department"]): row["permission_level"] for row in rows}


def resolve_swimlane_permissions(conn, *, auth: AuthContext) -> dict[str, str]:
    if not auth.group_ids:
        default = "admin" if auth.is_admin else "minimum"
        return dict.fromkeys(SWIMLANE_DEPARTMENTS, default)

    group_meta = _load_group_meta(conn, tenant_id=auth.tenant_id, group_ids=auth.group_ids)
    swimlanes = _load_swimlane_rows(
        conn, tenant_id=auth.tenant_id, group_ids=auth.group_ids
    )
    resolved: dict[str, str] = {}
    for department in SWIMLANE_DEPARTMENTS:
        per_group: list[str] = []
        for gid in auth.group_ids:
            meta = group_meta.get(gid)
            if not meta:
                continue
            per_group.append(
                _group_swimlane_level(
                    group_id=gid,
                    department=department,
                    swimlane_by_group_dept=swimlanes,
                    is_tenant_admin=bool(meta["is_tenant_admin"]),
                )
            )
        resolved[department] = _highest_permission(per_group)
    return resolved


def resolve_node_permission(
    conn,
    *,
    auth: AuthContext,
    department: str,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
) -> str:
    if not auth.group_ids:
        return "admin" if auth.is_admin else "minimum"

    group_meta = _load_group_meta(conn, tenant_id=auth.tenant_id, group_ids=auth.group_ids)
    swimlanes = _load_swimlane_rows(
        conn, tenant_id=auth.tenant_id, group_ids=auth.group_ids
    )

    node_by_group: dict[UUID, str] = {}
    with conn.cursor() as cur:
        if agent_id is not None:
            cur.execute(
                """
                select group_id, permission_level
                from rbac_node_permissions
                where tenant_id = %s and agent_id = %s and group_id = any(%s)
                """,
                (auth.tenant_id, agent_id, list(auth.group_ids)),
            )
        else:
            cur.execute(
                """
                select group_id, permission_level
                from rbac_node_permissions
                where tenant_id = %s and context_id = %s and group_id = any(%s)
                """,
                (auth.tenant_id, context_id, list(auth.group_ids)),
            )
        for row in cur.fetchall():
            node_by_group[row["group_id"]] = row["permission_level"]

    per_group: list[str] = []
    for gid in auth.group_ids:
        meta = group_meta.get(gid)
        if not meta:
            continue
        if gid in node_by_group:
            per_group.append(node_by_group[gid])
        else:
            per_group.append(
                _group_swimlane_level(
                    group_id=gid,
                    department=department,
                    swimlane_by_group_dept=swimlanes,
                    is_tenant_admin=bool(meta["is_tenant_admin"]),
                )
            )
    return _highest_permission(per_group)


def resolve_all_node_permissions(
    conn,
    *,
    auth: AuthContext,
    contexts: list[dict[str, Any]],
    agents: list[dict[str, Any]],
) -> tuple[dict[UUID, str], dict[UUID, str]]:
    if not auth.group_ids:
        default = "admin" if auth.is_admin else "minimum"
        return (
            {row["id"]: default for row in contexts},
            {row["id"]: default for row in agents},
        )

    group_meta = _load_group_meta(conn, tenant_id=auth.tenant_id, group_ids=auth.group_ids)
    swimlanes = _load_swimlane_rows(
        conn, tenant_id=auth.tenant_id, group_ids=auth.group_ids
    )

    agent_ids = [row["id"] for row in agents]
    context_ids = [row["id"] for row in contexts]

    node_rules: dict[tuple[UUID, UUID], str] = {}
    with conn.cursor() as cur:
        if agent_ids:
            cur.execute(
                """
                select group_id, agent_id, permission_level
                from rbac_node_permissions
                where tenant_id = %s and agent_id = any(%s) and group_id = any(%s)
                """,
                (auth.tenant_id, agent_ids, list(auth.group_ids)),
            )
            for row in cur.fetchall():
                node_rules[(row["group_id"], row["agent_id"])] = row["permission_level"]
        if context_ids:
            cur.execute(
                """
                select group_id, context_id, permission_level
                from rbac_node_permissions
                where tenant_id = %s and context_id = any(%s) and group_id = any(%s)
                """,
                (auth.tenant_id, context_ids, list(auth.group_ids)),
            )
            for row in cur.fetchall():
                node_rules[(row["group_id"], row["context_id"])] = row["permission_level"]

    def resolve_node(*, node_id: UUID, department: str) -> str:
        per_group: list[str] = []
        for gid in auth.group_ids:
            meta = group_meta.get(gid)
            if not meta:
                continue
            key = (gid, node_id)
            if key in node_rules:
                per_group.append(node_rules[key])
            else:
                per_group.append(
                    _group_swimlane_level(
                        group_id=gid,
                        department=department,
                        swimlane_by_group_dept=swimlanes,
                        is_tenant_admin=bool(meta["is_tenant_admin"]),
                    )
                )
        return _highest_permission(per_group)

    context_perms = {
        row["id"]: resolve_node(node_id=row["id"], department=row["department"])
        for row in contexts
    }
    agent_perms = {
        row["id"]: resolve_node(node_id=row["id"], department=row["department"])
        for row in agents
    }
    return context_perms, agent_perms


def get_org_graph(conn, *, auth: AuthContext) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select c.id, c.node_kind, c.title, c.path, c.metadata, c.schema_ref,
                   c.department, c.description, c.is_enabled, c.collection_mode,
                   p.x, p.y
            from contexts c
            left join graph_node_positions p
              on p.tenant_id = c.tenant_id
             and p.layout_name = 'default'
             and p.node_type = 'context'
             and p.node_id = c.id
            where c.tenant_id = %s
              and c.parent_context_id is null
              and not c.is_archived
              and coalesce((c.metadata->>'canvas_hidden')::boolean, false) = false
            order by c.path
            """,
            (auth.tenant_id,),
        )
        contexts = cur.fetchall()

        cur.execute(
            """
            select a.id, a.slug, a.name, a.department, a.is_enabled, a.description,
                   av.executor_kind, av.handler_ref, av.connection_id, av.config,
                   p.x, p.y
            from agents a
            join agent_versions av on av.id = a.active_version_id
            left join graph_node_positions p
              on p.tenant_id = a.tenant_id
             and p.layout_name = 'default'
             and p.node_type = 'agent'
             and p.node_id = a.id
            where a.tenant_id = %s
            order by a.slug
            """,
            (auth.tenant_id,),
        )
        agents = cur.fetchall()

        cur.execute(
            """
            select a.id as agent_id, avs.source_context_id
            from agents a
            join agent_version_sources avs on avs.agent_version_id = a.active_version_id
            where a.tenant_id = %s
            """,
            (auth.tenant_id,),
        )
        sources = cur.fetchall()

        cur.execute(
            """
            select a.id as agent_id, avo.target_context_id, avo.target_agent_id
            from agents a
            join agent_version_outputs avo on avo.agent_version_id = a.active_version_id
            where a.tenant_id = %s
            """,
            (auth.tenant_id,),
        )
        outputs = cur.fetchall()

        cur.execute(
            """
            select source_node_id, target_node_id, points
            from graph_edge_routes
            where tenant_id = %s and layout_name = 'default'
            """,
            (auth.tenant_id,),
        )
        routes = {
            (str(row["source_node_id"]), str(row["target_node_id"])): row["points"] or []
            for row in cur.fetchall()
        }

        cur.execute(
            """
            select context_id, count(*)::int as n
            from node_flags
            where tenant_id = %s and context_id is not null and not addressed
            group by context_id
            """,
            (auth.tenant_id,),
        )
        context_flag_counts = {row["context_id"]: row["n"] for row in cur.fetchall()}

        cur.execute(
            """
            select agent_id, count(*)::int as n
            from node_flags
            where tenant_id = %s and agent_id is not null and not addressed
            group by agent_id
            """,
            (auth.tenant_id,),
        )
        agent_flag_counts = {row["agent_id"]: row["n"] for row in cur.fetchall()}

        cur.execute(
            """
            select distinct agent_id
            from agent_runs
            where tenant_id = %s and status = 'running'
            """,
            (auth.tenant_id,),
        )
        running_agent_ids = {row["agent_id"] for row in cur.fetchall()}

        cur.execute(
            """
            select distinct on (agent_id) agent_id, status
            from agent_runs
            where tenant_id = %s
            order by agent_id, created_at desc, id desc
            """,
            (auth.tenant_id,),
        )
        latest_run_status = {row["agent_id"]: row["status"] for row in cur.fetchall()}

    context_perms, agent_perms = resolve_all_node_permissions(
        conn,
        auth=auth,
        contexts=contexts,
        agents=agents,
    )

    nodes: list[dict[str, Any]] = []
    for row in contexts:
        context_id = str(row["id"])
        effective = context_perms[row["id"]]
        metadata = row["metadata"] or {}
        description = row["description"] or metadata.get("canvas_subtitle") or row["path"]
        if effective == "minimum":
            nodes.append(
                {
                    "id": context_id,
                    "node_type": "context",
                    "kind": row["node_kind"],
                    "title": row["title"],
                    "department": row["department"],
                    "is_enabled": bool(row["is_enabled"]),
                    "effective_permission": "minimum",
                    "x": float(row["x"] if row["x"] is not None else 0),
                    "y": float(row["y"] if row["y"] is not None else 0),
                }
            )
            continue
        node_dict: dict[str, Any] = {
            "id": context_id,
            "node_type": "context",
            "kind": row["node_kind"],
            "title": row["title"],
            "subtitle": description,
            "description": description,
            "department": row["department"],
            "path": row["path"],
            "is_enabled": bool(row["is_enabled"]),
            "open_flag_count": int(context_flag_counts.get(row["id"], 0)),
            "effective_permission": effective,
            "x": float(row["x"] if row["x"] is not None else 0),
            "y": float(row["y"] if row["y"] is not None else 0),
        }
        if row["node_kind"] == "collection":
            node_dict["collection_mode"] = row["collection_mode"]
        if row["schema_ref"]:
            node_dict["schema_ref"] = row["schema_ref"]
        nodes.append(node_dict)

    for row in agents:
        agent_id = str(row["id"])
        effective = agent_perms[row["id"]]
        kind = _kind_for_agent(row["executor_kind"])
        config = row["config"] or {}
        description = (
            row["description"]
            or config.get("canvas_subtitle")
            or row["handler_ref"]
            or row["slug"]
        )
        if effective == "minimum":
            nodes.append(
                {
                    "id": agent_id,
                    "node_type": "agent",
                    "kind": kind,
                    "slug": row["slug"],
                    "title": row["name"],
                    "department": row["department"],
                    "is_enabled": bool(row["is_enabled"]),
                    "effective_permission": "minimum",
                    "x": float(row["x"] if row["x"] is not None else 0),
                    "y": float(row["y"] if row["y"] is not None else 0),
                }
            )
            continue
        node: dict[str, Any] = {
            "id": agent_id,
            "node_type": "agent",
            "kind": kind,
            "slug": row["slug"],
            "title": row["name"],
            "subtitle": description,
            "description": description,
            "department": row["department"],
            "is_enabled": bool(row["is_enabled"]),
            "open_flag_count": int(agent_flag_counts.get(row["id"], 0)),
            "effective_permission": effective,
            "x": float(row["x"] if row["x"] is not None else 0),
            "y": float(row["y"] if row["y"] is not None else 0),
        }
        if row["handler_ref"]:
            node["handler_ref"] = row["handler_ref"]
        if row["executor_kind"] == "python_connector":
            connector_type = resolve_connector_type_for_version(
                conn,
                tenant_id=auth.tenant_id,
                version={
                    "connection_id": row.get("connection_id"),
                    "config": config,
                    "handler_ref": row.get("handler_ref"),
                },
            )
            if connector_type:
                node["connector_type"] = connector_type
        status = resolve_agent_display_status(
            is_enabled=bool(row["is_enabled"]),
            has_running_run=row["id"] in running_agent_ids,
            latest_run_db_status=latest_run_status.get(row["id"]),
            canvas_status=config.get("canvas_status"),
        )
        if status is not None:
            node["status"] = status
        nodes.append(node)

    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add_edge(source: str, target: str) -> None:
        key = (source, target)
        if key in seen or source == target:
            return
        seen.add(key)
        edges.append(
            {
                "id": f"e-{source}-{target}",
                "source": source,
                "target": target,
                "animated": True,
                "points": routes.get((source, target), []),
            }
        )

    for row in sources:
        add_edge(str(row["source_context_id"]), str(row["agent_id"]))

    for row in outputs:
        agent_id = str(row["agent_id"])
        if row["target_context_id"] is not None:
            add_edge(agent_id, str(row["target_context_id"]))
        elif row["target_agent_id"] is not None:
            add_edge(agent_id, str(row["target_agent_id"]))

    return {"nodes": nodes, "edges": edges}


def get_node_access_payload(
    conn,
    *,
    auth: AuthContext,
    department: str,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
) -> dict[str, Any]:
    caller_effective = resolve_node_permission(
        conn,
        auth=auth,
        department=department,
        agent_id=agent_id,
        context_id=context_id,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, name, is_tenant_admin
            from rbac_groups
            where tenant_id = %s
            order by slug
            """,
            (auth.tenant_id,),
        )
        groups = cur.fetchall()

        cur.execute(
            """
            select group_id, permission_level
            from rbac_swimlane_permissions
            where tenant_id = %s and department = %s
            """,
            (auth.tenant_id, department),
        )
        swimlane_for_dept = {row["group_id"]: row["permission_level"] for row in cur.fetchall()}

        cur.execute(
            """
            select group_id, permission_level
            from rbac_swimlane_permissions
            where tenant_id = %s and department = '*'
            """,
            (auth.tenant_id,),
        )
        swimlane_wildcard = {row["group_id"]: row["permission_level"] for row in cur.fetchall()}

        if agent_id is not None:
            cur.execute(
                """
                select group_id, permission_level
                from rbac_node_permissions
                where tenant_id = %s and agent_id = %s
                """,
                (auth.tenant_id, agent_id),
            )
        else:
            cur.execute(
                """
                select group_id, permission_level
                from rbac_node_permissions
                where tenant_id = %s and context_id = %s
                """,
                (auth.tenant_id, context_id),
            )
        node_overrides = {row["group_id"]: row["permission_level"] for row in cur.fetchall()}

    rules: list[dict[str, Any]] = []
    for group in groups:
        gid = group["id"]
        swimlane = swimlane_for_dept.get(gid) or swimlane_wildcard.get(gid)
        if swimlane is None:
            swimlane = "admin" if group["is_tenant_admin"] else "minimum"
        node_permission = node_overrides.get(gid)
        rules.append(
            {
                "group_id": str(gid),
                "group_slug": group["slug"],
                "group_name": group["name"],
                "swimlane_permission": swimlane,
                "node_permission": node_permission,
                "effective_permission": node_permission or swimlane,
            }
        )

    payload: dict[str, Any] = {
        "effective_permission": caller_effective,
        "department": department,
        "rules": rules,
    }
    if agent_id is not None:
        payload["agent_id"] = str(agent_id)
    else:
        payload["context_id"] = str(context_id)
    return payload


def put_node_access_overrides(
    conn,
    *,
    auth: AuthContext,
    overrides: list[dict[str, Any]],
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
) -> dict[str, Any]:
    department = _node_department(
        conn, tenant_id=auth.tenant_id, agent_id=agent_id, context_id=context_id
    )
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=department,
        agent_id=agent_id,
        context_id=context_id,
    )
    require_permission(effective, "admin")

    with conn.cursor() as cur:
        for item in overrides:
            group_id = UUID(str(item["group_id"]))
            permission_level = item.get("permission_level")
            if permission_level is None:
                if agent_id is not None:
                    cur.execute(
                        """
                        delete from rbac_node_permissions
                        where tenant_id = %s and group_id = %s and agent_id = %s
                        """,
                        (auth.tenant_id, group_id, agent_id),
                    )
                else:
                    cur.execute(
                        """
                        delete from rbac_node_permissions
                        where tenant_id = %s and group_id = %s and context_id = %s
                        """,
                        (auth.tenant_id, group_id, context_id),
                    )
                continue
            if permission_level not in PERMISSION_RANK:
                raise NodeValidationError(f"invalid permission_level: {permission_level}")
            if agent_id is not None:
                cur.execute(
                    """
                    insert into rbac_node_permissions (
                      id, tenant_id, group_id, agent_id, permission_level
                    ) values (%s, %s, %s, %s, %s)
                    on conflict (tenant_id, group_id, agent_id)
                    where agent_id is not null
                    do update set permission_level = excluded.permission_level, updated_at = now()
                    """,
                    (uuid7(), auth.tenant_id, group_id, agent_id, permission_level),
                )
            else:
                cur.execute(
                    """
                    insert into rbac_node_permissions (
                      id, tenant_id, group_id, context_id, permission_level
                    ) values (%s, %s, %s, %s, %s)
                    on conflict (tenant_id, group_id, context_id)
                    where context_id is not null
                    do update set permission_level = excluded.permission_level, updated_at = now()
                    """,
                    (uuid7(), auth.tenant_id, group_id, context_id, permission_level),
                )

    return get_node_access_payload(
        conn,
        auth=auth,
        department=department,
        agent_id=agent_id,
        context_id=context_id,
    )


def _node_department(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID | None,
    context_id: UUID | None,
) -> str:
    with conn.cursor() as cur:
        if agent_id is not None:
            cur.execute(
                "select department from agents where tenant_id = %s and id = %s",
                (tenant_id, agent_id),
            )
            row = cur.fetchone()
            if not row:
                raise NodeNotFoundError(f"agent not found: {agent_id}")
            return row["department"]
        cur.execute(
            "select department from contexts where tenant_id = %s and id = %s",
            (tenant_id, context_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"context not found: {context_id}")
        return row["department"]


def _membership_groups(conn, *, tenant_id: UUID, user_id: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select g.id, g.slug, g.name, g.is_tenant_admin, g.can_manage_secrets
            from rbac_group_members m
            join rbac_groups g on g.id = m.group_id and g.tenant_id = m.tenant_id
            where m.tenant_id = %s and m.user_id = %s
            order by g.slug
            """,
            (tenant_id, user_id),
        )
        return cur.fetchall()


def _normalize_idp_group_name(raw: Any) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip()
    return cleaned or None


def _assert_tenant_has_admin_after(
    conn,
    *,
    tenant_id: UUID,
    exclude_user_id: str | None = None,
    replaced_group_id: UUID | None = None,
    replaced_group_is_admin: bool | None = None,
    replaced_group_members: list[str] | None = None,
    deleted_group_id: UUID | None = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id as group_id, is_tenant_admin
            from rbac_groups
            where tenant_id = %s
            """,
            (tenant_id,),
        )
        admin_by_group = {
            row["group_id"]: bool(row["is_tenant_admin"]) for row in cur.fetchall()
        }
        cur.execute(
            """
            select group_id, user_id
            from rbac_group_members
            where tenant_id = %s
            """,
            (tenant_id,),
        )
        members_by_group: dict[UUID, list[str]] = {}
        for row in cur.fetchall():
            members_by_group.setdefault(row["group_id"], []).append(row["user_id"])

    if deleted_group_id is not None:
        admin_by_group.pop(deleted_group_id, None)
        members_by_group.pop(deleted_group_id, None)

    if replaced_group_id is not None:
        if replaced_group_is_admin is not None:
            admin_by_group[replaced_group_id] = bool(replaced_group_is_admin)
        if replaced_group_members is not None:
            members_by_group[replaced_group_id] = [str(user_id) for user_id in replaced_group_members]

    admin_user_ids: set[str] = set()
    for group_id, is_admin in admin_by_group.items():
        if not is_admin:
            continue
        for user_id in members_by_group.get(group_id, []):
            if exclude_user_id is not None and user_id == exclude_user_id:
                continue
            admin_user_ids.add(user_id)

    if not admin_user_ids:
        raise NodeValidationError("Cannot remove the last tenant administrator")


def _tenant_auth0_org_id(conn, tenant_id: UUID) -> str | None:
    with conn.cursor() as cur:
        cur.execute(
            "select auth0_org_id from tenants where id = %s",
            (tenant_id,),
        )
        row = cur.fetchone()
    if not row:
        return None
    return row["auth0_org_id"]


def get_rbac_me(conn, *, auth: AuthContext) -> dict[str, Any]:
    if auth.group_ids:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, slug, name, is_tenant_admin, can_manage_secrets
                from rbac_groups
                where tenant_id = %s and id = any(%s)
                order by slug
                """,
                (auth.tenant_id, list(auth.group_ids)),
            )
            group_rows = cur.fetchall()
    else:
        group_rows = _membership_groups(conn, tenant_id=auth.tenant_id, user_id=auth.actor_id)

    swimlane_perms = resolve_swimlane_permissions(conn, auth=auth)
    return {
        "actor_id": auth.actor_id,
        "tenant_id": str(auth.tenant_id),
        "tenant_slug": auth.tenant_slug,
        "is_admin": auth.is_admin,
        "can_manage_secrets": auth.can_manage_secrets,
        "groups": [
            {
                "id": str(row["id"]),
                "slug": row["slug"],
                "name": row["name"],
                "is_tenant_admin": bool(row["is_tenant_admin"]),
                "can_manage_secrets": bool(row["can_manage_secrets"]),
            }
            for row in group_rows
        ],
        "swimlane_permissions": swimlane_perms,
        "user_id": auth.actor_id,
        "email": auth.email,
        "display_name": auth.display_name,
        "is_tenant_admin": auth.is_admin,
        "group_slugs": list(auth.group_slugs),
        "department_permissions": swimlane_perms,
        "auth_mode": auth_mode(),
    }


def list_rbac_groups(conn, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, name, description, idp_group_name,
                   is_tenant_admin, can_manage_secrets, created_at
            from rbac_groups
            where tenant_id = %s
            order by slug
            """,
            (tenant_id,),
        )
        groups = cur.fetchall()

        cur.execute(
            """
            select group_id, array_agg(user_id order by user_id) as members
            from rbac_group_members
            where tenant_id = %s
            group by group_id
            """,
            (tenant_id,),
        )
        members_by_group = {row["group_id"]: list(row["members"] or []) for row in cur.fetchall()}

        cur.execute(
            """
            select group_id, department, permission_level
            from rbac_swimlane_permissions
            where tenant_id = %s
            """,
            (tenant_id,),
        )
        swimlane_rows = cur.fetchall()

        cur.execute(
            """
            select group_id, count(*)::int as n
            from rbac_node_permissions
            where tenant_id = %s
            group by group_id
            """,
            (tenant_id,),
        )
        override_counts = {row["group_id"]: row["n"] for row in cur.fetchall()}

    swimlane_by_group: dict[UUID, dict[str, str]] = {}
    for row in swimlane_rows:
        swimlane_by_group.setdefault(row["group_id"], {})[row["department"]] = row[
            "permission_level"
        ]

    return [
        {
            "id": str(g["id"]),
            "slug": g["slug"],
            "name": g["name"],
            "description": g["description"],
            "idp_group_name": g["idp_group_name"],
            "is_tenant_admin": bool(g["is_tenant_admin"]),
            "can_manage_secrets": bool(g["can_manage_secrets"]),
            "members": members_by_group.get(g["id"], []),
            "swimlane_permissions": swimlane_by_group.get(g["id"], {}),
            "node_override_count": override_counts.get(g["id"], 0),
            "created_at": _iso(g["created_at"]),
        }
        for g in groups
    ]


def create_rbac_group(conn, *, auth: AuthContext, body: dict[str, Any]) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    group_id = uuid7()
    slug = str(body["slug"]).strip()
    name = str(body["name"]).strip()
    description = str(body.get("description") or "")
    idp_group_name = _normalize_idp_group_name(body.get("idp_group_name"))
    is_tenant_admin = bool(body.get("is_tenant_admin", False))
    can_manage_secrets = bool(body.get("can_manage_secrets", False)) or is_tenant_admin

    with conn.cursor() as cur:
        try:
            cur.execute(
                """
                insert into rbac_groups (
                  id, tenant_id, slug, name, description, idp_group_name,
                  is_tenant_admin, can_manage_secrets
                ) values (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    group_id,
                    auth.tenant_id,
                    slug,
                    name,
                    description,
                    idp_group_name,
                    is_tenant_admin,
                    can_manage_secrets,
                ),
            )
        except UniqueViolation as exc:
            raise NodeConflictError(f"group slug already exists: {slug}") from exc

        for user_id in body.get("members") or []:
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                values (%s, %s, %s)
                on conflict do nothing
                """,
                (auth.tenant_id, group_id, str(user_id)),
            )

        for department, permission_level in (body.get("swimlane_permissions") or {}).items():
            if permission_level not in PERMISSION_RANK:
                raise NodeValidationError(f"invalid permission_level: {permission_level}")
            cur.execute(
                """
                insert into rbac_swimlane_permissions (
                  tenant_id, group_id, department, permission_level
                ) values (%s, %s, %s, %s)
                on conflict (tenant_id, group_id, department)
                do update set permission_level = excluded.permission_level, updated_at = now()
                """,
                (auth.tenant_id, group_id, department, permission_level),
            )

    emit_security_audit(
        "rbac.group.created",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"group_id": str(group_id), "slug": slug},
    )
    groups = list_rbac_groups(conn, tenant_id=auth.tenant_id)
    created = next(g for g in groups if g["id"] == str(group_id))
    return created


def patch_rbac_group(
    conn,
    *,
    auth: AuthContext,
    group_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, is_tenant_admin from rbac_groups
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, group_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"group not found: {group_id}")

        if "is_tenant_admin" in body or "members" in body:
            cur.execute(
                """
                select user_id from rbac_group_members
                where tenant_id = %s and group_id = %s
                order by user_id
                """,
                (auth.tenant_id, group_id),
            )
            current_members = [member_row["user_id"] for member_row in cur.fetchall()]
            new_is_admin = (
                bool(body["is_tenant_admin"])
                if "is_tenant_admin" in body and body["is_tenant_admin"] is not None
                else bool(row["is_tenant_admin"])
            )
            if "members" in body and body["members"] is not None:
                new_members = [str(user_id) for user_id in body["members"]]
            else:
                new_members = current_members
            _assert_tenant_has_admin_after(
                conn,
                tenant_id=auth.tenant_id,
                replaced_group_id=group_id,
                replaced_group_is_admin=new_is_admin,
                replaced_group_members=new_members,
            )

        updates: list[str] = []
        params: list[Any] = []
        for field in ("name", "description"):
            if field in body and body[field] is not None:
                updates.append(f"{field} = %s")
                params.append(body[field])
        if "idp_group_name" in body:
            updates.append("idp_group_name = %s")
            params.append(_normalize_idp_group_name(body["idp_group_name"]))
        if "is_tenant_admin" in body and body["is_tenant_admin"] is not None:
            updates.append("is_tenant_admin = %s")
            params.append(bool(body["is_tenant_admin"]))
        if "can_manage_secrets" in body and body["can_manage_secrets"] is not None:
            updates.append("can_manage_secrets = %s")
            params.append(bool(body["can_manage_secrets"]))
        if updates:
            params.extend([auth.tenant_id, group_id])
            cur.execute(
                f"update rbac_groups set {', '.join(updates)} where tenant_id = %s and id = %s",
                params,
            )

        if "members" in body and body["members"] is not None:
            cur.execute(
                "delete from rbac_group_members where tenant_id = %s and group_id = %s",
                (auth.tenant_id, group_id),
            )
            for user_id in body["members"]:
                cur.execute(
                    """
                    insert into rbac_group_members (tenant_id, group_id, user_id)
                    values (%s, %s, %s)
                    on conflict do nothing
                    """,
                    (auth.tenant_id, group_id, str(user_id)),
                )

        if body.get("swimlane_permissions") is not None:
            for department, permission_level in body["swimlane_permissions"].items():
                if permission_level not in PERMISSION_RANK:
                    raise NodeValidationError(f"invalid permission_level: {permission_level}")
                cur.execute(
                    """
                    insert into rbac_swimlane_permissions (
                      tenant_id, group_id, department, permission_level
                    ) values (%s, %s, %s, %s)
                    on conflict (tenant_id, group_id, department)
                    do update set permission_level = excluded.permission_level, updated_at = now()
                    """,
                    (auth.tenant_id, group_id, department, permission_level),
                )

    emit_security_audit(
        "rbac.group.updated",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"group_id": str(group_id), "slug": row["slug"]},
    )
    groups = list_rbac_groups(conn, tenant_id=auth.tenant_id)
    return next(g for g in groups if g["id"] == str(group_id))


def delete_rbac_group(conn, *, auth: AuthContext, group_id: UUID) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    with conn.cursor() as cur:
        cur.execute(
            "select slug from rbac_groups where tenant_id = %s and id = %s",
            (auth.tenant_id, group_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"group not found: {group_id}")
        if row["slug"] == "admins":
            raise NodeValidationError("admins group cannot be deleted")
        _assert_tenant_has_admin_after(
            conn,
            tenant_id=auth.tenant_id,
            deleted_group_id=group_id,
        )
        cur.execute(
            "delete from rbac_groups where tenant_id = %s and id = %s",
            (auth.tenant_id, group_id),
        )
    emit_security_audit(
        "rbac.group.deleted",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"group_id": str(group_id), "slug": row["slug"]},
    )
    return {"ok": True, "deleted_group_id": str(group_id)}


def _tenant_slug_and_org(conn, tenant_id: UUID) -> tuple[str, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "select slug, auth0_org_id from tenants where id = %s",
            (tenant_id,),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"tenant not found: {tenant_id}")
    return str(row["slug"]), row["auth0_org_id"]


def _resolve_invitation_groups(
    conn,
    *,
    tenant_id: UUID,
    group_ids: list[str] | None,
) -> list[UUID]:
    if group_ids:
        resolved: list[UUID] = []
        for raw in group_ids:
            try:
                resolved.append(UUID(str(raw)))
            except ValueError as exc:
                raise NodeValidationError(f"invalid group_id: {raw}") from exc
        with conn.cursor() as cur:
            cur.execute(
                """
                select id from rbac_groups
                where tenant_id = %s and id = any(%s)
                """,
                (tenant_id, resolved),
            )
            found = {row["id"] for row in cur.fetchall()}
        missing = [str(gid) for gid in resolved if gid not in found]
        if missing:
            raise NodeValidationError(f"unknown group_ids for tenant: {', '.join(missing)}")
        return resolved

    with conn.cursor() as cur:
        cur.execute(
            """
            select id from rbac_groups
            where tenant_id = %s and slug = 'admins'
            """,
            (tenant_id,),
        )
        admin_row = cur.fetchone()
    if not admin_row:
        raise NodeValidationError("admins group not found for tenant")
    return [admin_row["id"]]


def _groups_by_ids(
    conn,
    *,
    tenant_id: UUID,
    group_ids: list[UUID],
) -> list[dict[str, Any]]:
    if not group_ids:
        return []
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, slug, name, is_tenant_admin
            from rbac_groups
            where tenant_id = %s and id = any(%s)
            order by slug
            """,
            (tenant_id, group_ids),
        )
        rows = cur.fetchall()
    return [
        {
            "id": str(row["id"]),
            "slug": row["slug"],
            "name": row["name"],
            "is_tenant_admin": bool(row.get("is_tenant_admin", False)),
        }
        for row in rows
    ]


def _serialize_tenant_invitation(
    conn,
    *,
    tenant_id: UUID,
    row: dict[str, Any],
) -> dict[str, Any]:
    raw_group_ids = list(row.get("group_ids") or [])
    group_uuids = [UUID(str(gid)) for gid in raw_group_ids]
    groups = _groups_by_ids(conn, tenant_id=tenant_id, group_ids=group_uuids)
    invite_groups = [
        {"id": g["id"], "slug": g["slug"], "name": g["name"]} for g in groups
    ]
    return {
        "id": str(row["id"]),
        "email": row["email"],
        "group_ids": [str(gid) for gid in raw_group_ids],
        "groups": invite_groups,
        "auth0_invitation_id": row.get("auth0_invitation_id"),
        "invite_url": row.get("invite_url"),
        "invited_by": row["invited_by"],
        "status": row["status"],
        "expires_at": _iso(row.get("expires_at")),
        "accepted_by_user_id": row.get("accepted_by_user_id"),
        "accepted_at": _iso(row.get("accepted_at")),
        "created_at": _iso(row.get("created_at")),
    }


def _serialize_sso_connection(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "display_name": row["display_name"],
        "strategy": row["strategy"],
        "auth0_connection_id": row.get("auth0_connection_id"),
        "status": row["status"],
        "domains": list(row.get("domains") or []),
        "show_as_button": bool(row.get("show_as_button", True)),
        "assign_membership_on_login": bool(row.get("assign_membership_on_login", True)),
        "ticket_url": row.get("ticket_url"),
        "ticket_expires_at": _iso(row.get("ticket_expires_at")),
        "metadata": row.get("metadata") or {},
        "created_by": row["created_by"],
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
    }


def _normalize_sso_domains(domains: Any) -> list[str]:
    if domains is None:
        raise NodeValidationError("domains is required")
    if not isinstance(domains, list):
        raise NodeValidationError("domains must be a list")
    normalized: list[str] = []
    for domain in domains:
        clean = str(domain).strip().lower()
        if clean:
            normalized.append(clean)
    if not normalized:
        raise NodeValidationError("domains must include at least one domain")
    return normalized


def _validate_sso_connection_name(name: str) -> str:
    clean = name.strip().lower()
    if not _TENANT_SLUG_RE.match(clean):
        raise NodeValidationError(
            "name must match ^[a-z0-9][a-z0-9-]{1,62}$ (lowercase letters, digits, hyphens)"
        )
    return clean


def onboard_self_serve_tenant(
    *,
    principal: OnboardingPrincipal,
    name: str,
    slug: str,
    blueprint_slug: str = DEFAULT_BLUEPRINT_SLUG,
) -> dict[str, Any]:
    with db.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select allow_self_signup, default_starter_tokens from get_public_signup_settings()"
            )
            settings = cur.fetchone()
        allow_self_signup = bool(settings and settings["allow_self_signup"])
        default_starter_tokens = (
            Decimal(str(settings["default_starter_tokens"]))
            if settings
            else Decimal("0")
        )
        if not allow_self_signup:
            raise NodePermissionError(
                "Self-service signup is disabled during Early Access"
            )

        clean_name = name.strip()
        if not clean_name:
            raise NodeValidationError("name must be non-empty")
        clean_slug = slug.strip().lower()
        if not _TENANT_SLUG_RE.match(clean_slug):
            raise NodeValidationError(
                "slug must match ^[a-z0-9][a-z0-9-]{1,62}$ (lowercase letters, digits, hyphens)"
            )
        load_blueprint(blueprint_slug)

        org = auth0_mgmt.ensure_organization(slug=clean_slug, display_name=clean_name)
        auth0_org_id = str(org["id"])
        auth0_mgmt.add_organization_members(
            auth0_org_id=auth0_org_id,
            user_ids=[principal.actor_id],
        )

        tenant_id = uuid7()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, slug, name, status, auth0_org_id, token_balance, created_at
                    from create_self_serve_tenant(%s, %s, %s, %s)
                    """,
                    (tenant_id, clean_slug, clean_name, auth0_org_id),
                )
                create_row = cur.fetchone()
        except UniqueViolation as exc:
            raise NodeValidationError(f"tenant slug already exists: {clean_slug}") from exc
        except Exception as exc:
            if "self_signup_disabled" in str(exc).lower():
                raise NodePermissionError(
                    "Self-service signup is disabled during Early Access"
                ) from exc
            raise

        if not create_row:
            raise NodeValidationError(f"tenant could not be created: {clean_slug}")

        conn.commit()

    final_balance = float(create_row["token_balance"])
    with db.connect(tenant_id=tenant_id) as tenant_conn:
        materialize_starter_graph(
            tenant_conn,
            tenant_id=tenant_id,
            tenant_slug=clean_slug,
            blueprint_slug=blueprint_slug,
            initial_admin_user_id=principal.actor_id,
        )
        ledger_entry_id = uuid7()
        with tenant_conn.cursor() as cur:
            cur.execute(
                """
                select token_balance, ledger_entry_id
                from grant_tenant_starter_tokens(%s, %s::numeric, %s, %s, %s)
                """,
                (
                    tenant_id,
                    Decimal(str(default_starter_tokens)),
                    ledger_entry_id,
                    principal.actor_id,
                    "Self-service starter token grant",
                ),
            )
            grant_row = cur.fetchone()
            cur.execute(
                """
                insert into tenant_users (
                  tenant_id, user_id, email, display_name, status
                ) values (%s, %s, %s, %s, 'active')
                on conflict (tenant_id, user_id) do update set
                  email = excluded.email,
                  display_name = excluded.display_name,
                  updated_at = now()
                """,
                (
                    tenant_id,
                    principal.actor_id,
                    principal.email or f"{principal.actor_id}@{clean_slug}.local",
                    principal.display_name or principal.actor_id,
                ),
            )
        if grant_row:
            final_balance = float(grant_row["token_balance"])

    emit_security_audit(
        "tenant.self_signup.created",
        tenant_id=tenant_id,
        actor_id=principal.actor_id,
        ip_address=principal.ip_address,
        detail={
            "slug": clean_slug,
            "blueprint_slug": blueprint_slug,
            "default_starter_tokens": float(default_starter_tokens),
        },
    )
    return {
        "tenant_id": str(tenant_id),
        "id": str(tenant_id),
        "slug": clean_slug,
        "name": clean_name,
        "status": "active",
        "auth0_org_id": auth0_org_id,
        "token_balance": final_balance,
        "blueprint_slug": blueprint_slug,
    }


def list_tenant_users(conn, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select user_id, email, display_name, status, first_seen_at, last_seen_at
            from tenant_users
            where tenant_id = %s
            """,
            (tenant_id,),
        )
        user_rows = cur.fetchall()
        cur.execute(
            """
            select m.user_id, g.id, g.slug, g.name, g.is_tenant_admin
            from rbac_group_members m
            join rbac_groups g
              on g.id = m.group_id and g.tenant_id = m.tenant_id
            where m.tenant_id = %s
            order by g.slug
            """,
            (tenant_id,),
        )
        membership_rows = cur.fetchall()

    merged: dict[str, dict[str, Any]] = {}
    for row in user_rows:
        merged[row["user_id"]] = {
            "user_id": row["user_id"],
            "email": row["email"],
            "display_name": row["display_name"],
            "status": row["status"],
            "groups": [],
            "first_seen_at": row.get("first_seen_at"),
            "last_seen_at": row.get("last_seen_at"),
        }
    for row in membership_rows:
        user_id = row["user_id"]
        if user_id not in merged:
            merged[user_id] = {
                "user_id": user_id,
                "email": None,
                "display_name": None,
                "status": "active",
                "groups": [],
                "first_seen_at": None,
                "last_seen_at": None,
            }
        merged[user_id]["groups"].append(
            {
                "id": str(row["id"]),
                "slug": row["slug"],
                "name": row["name"],
                "is_tenant_admin": bool(row["is_tenant_admin"]),
            }
        )

    results = sorted(
        merged.values(),
        key=lambda item: ((item.get("email") or "").lower(), item["user_id"]),
    )
    for item in results:
        item["first_seen_at"] = _iso(item.get("first_seen_at"))
        item["last_seen_at"] = _iso(item.get("last_seen_at"))
    return results


def remove_tenant_user(conn, *, auth: AuthContext, user_id: str) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    _assert_tenant_has_admin_after(
        conn,
        tenant_id=auth.tenant_id,
        exclude_user_id=user_id,
    )

    auth0_org_id = _tenant_auth0_org_id(conn, auth.tenant_id)
    if auth0_org_id:
        auth0_mgmt.remove_organization_member(
            auth0_org_id=auth0_org_id,
            user_id=user_id,
        )

    revoked_oauth_grants = 0
    revoked_api_keys = 0
    with conn.cursor() as cur:
        cur.execute(
            """
            delete from rbac_group_members
            where tenant_id = %s and user_id = %s
            """,
            (auth.tenant_id, user_id),
        )
        cur.execute(
            """
            delete from tenant_users
            where tenant_id = %s and user_id = %s
            """,
            (auth.tenant_id, user_id),
        )
        cur.execute(
            """
            update mcp_oauth_grants
            set revoked_at = now()
            where tenant_id = %s and user_id = %s and revoked_at is null
            """,
            (auth.tenant_id, user_id),
        )
        revoked_oauth_grants = cur.rowcount
        cur.execute(
            """
            update api_keys
            set revoked_at = now()
            where tenant_id = %s and user_id = %s and revoked_at is null
            """,
            (auth.tenant_id, user_id),
        )
        revoked_api_keys = cur.rowcount

    emit_security_audit(
        "rbac.user.removed",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={
            "removed_user_id": user_id,
            "revoked_oauth_grants": revoked_oauth_grants,
            "revoked_api_keys": revoked_api_keys,
        },
    )
    return {
        "ok": True,
        "removed_user_id": user_id,
        "revoked_oauth_grants": revoked_oauth_grants,
        "revoked_api_keys": revoked_api_keys,
    }


def list_tenant_invitations(conn, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, email, group_ids, auth0_invitation_id, invite_url, invited_by,
                   status, expires_at, accepted_by_user_id, accepted_at, created_at
            from tenant_invitations
            where tenant_id = %s
            order by created_at desc
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()
    return [
        _serialize_tenant_invitation(conn, tenant_id=tenant_id, row=row) for row in rows
    ]


def create_tenant_invitation(
    conn,
    *,
    auth: AuthContext,
    email: str,
    group_ids: list[str] | None = None,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    clean_email = email.strip().lower()
    if "@" not in clean_email:
        raise NodeValidationError("email must contain @")

    resolved_group_ids = _resolve_invitation_groups(
        conn,
        tenant_id=auth.tenant_id,
        group_ids=group_ids,
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select id from tenant_invitations
            where tenant_id = %s and lower(email) = %s and status = 'pending'
            """,
            (auth.tenant_id, clean_email),
        )
        if cur.fetchone():
            raise NodeValidationError(
                "A pending invitation already exists for this email"
            )

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    inv = auth0_mgmt.create_organization_invitation(
        auth0_org_id=org_id,
        inviter_name=auth.display_name or auth.email or auth.actor_id,
        invitee_email=clean_email,
    )

    invitation_id = uuid7()
    expires_at = inv.get("expires_at")
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into tenant_invitations (
              id, tenant_id, email, group_ids, auth0_invitation_id, invite_url,
              invited_by, status, expires_at
            ) values (%s, %s, %s, %s, %s, %s, %s, 'pending', coalesce(%s, now() + interval '7 days'))
            returning id, email, group_ids, auth0_invitation_id, invite_url, invited_by,
                      status, expires_at, accepted_by_user_id, accepted_at, created_at
            """,
            (
                invitation_id,
                auth.tenant_id,
                clean_email,
                resolved_group_ids,
                str(inv.get("id") or ""),
                inv.get("invitation_url"),
                auth.actor_id,
                expires_at,
            ),
        )
        row = cur.fetchone()

    emit_security_audit(
        "rbac.invitation.created",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"invitation_id": str(invitation_id), "email": clean_email},
    )
    return _serialize_tenant_invitation(conn, tenant_id=auth.tenant_id, row=row)


def revoke_tenant_invitation(
    conn,
    *,
    auth: AuthContext,
    invitation_id: UUID,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, email, group_ids, auth0_invitation_id, invite_url, invited_by,
                   status, expires_at, accepted_by_user_id, accepted_at, created_at
            from tenant_invitations
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, invitation_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"invitation not found: {invitation_id}")

        cur.execute(
            """
            update tenant_invitations
            set status = 'revoked', updated_at = now()
            where tenant_id = %s and id = %s
            returning id, email, group_ids, auth0_invitation_id, invite_url, invited_by,
                      status, expires_at, accepted_by_user_id, accepted_at, created_at
            """,
            (auth.tenant_id, invitation_id),
        )
        updated = cur.fetchone()

    auth0_org_id = _tenant_auth0_org_id(conn, auth.tenant_id)
    auth0_invitation_id = row.get("auth0_invitation_id")
    if auth0_invitation_id and auth0_org_id:
        auth0_mgmt.revoke_organization_invitation(
            auth0_org_id=auth0_org_id,
            auth0_invitation_id=str(auth0_invitation_id),
        )

    emit_security_audit(
        "rbac.invitation.revoked",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"invitation_id": str(invitation_id), "email": row["email"]},
    )
    return _serialize_tenant_invitation(
        conn,
        tenant_id=auth.tenant_id,
        row=updated or row,
    )


def list_sso_connections(conn, *, tenant_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, name, display_name, strategy, auth0_connection_id, status, domains,
                   show_as_button, assign_membership_on_login, ticket_url, ticket_expires_at,
                   metadata, created_by, created_at, updated_at
            from tenant_sso_connections
            where tenant_id = %s
            order by created_at desc
            """,
            (tenant_id,),
        )
        rows = cur.fetchall()
    return [_serialize_sso_connection(row) for row in rows]


def create_sso_connection(
    conn,
    *,
    auth: AuthContext,
    body: dict[str, Any],
) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    display_name = str(body.get("display_name") or "").strip()
    if not display_name:
        raise NodeValidationError("display_name is required")

    raw_name = body.get("name")
    if raw_name is None or not str(raw_name).strip():
        name = _validate_sso_connection_name(_slugify(display_name))
    else:
        name = _validate_sso_connection_name(str(raw_name))

    strategy = str(body.get("strategy") or "").strip().lower()
    if strategy not in VALID_SSO_STRATEGIES:
        raise NodeValidationError(
            f"strategy must be one of: {', '.join(VALID_SSO_STRATEGIES)}"
        )

    domains = _normalize_sso_domains(body.get("domains"))
    show_as_button = bool(body.get("show_as_button", True))
    assign_membership_on_login = bool(body.get("assign_membership_on_login", True))
    options = body.get("options")
    if options is not None and not isinstance(options, dict):
        raise NodeValidationError("options must be an object")

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    created = auth0_mgmt.create_enterprise_sso_connection(
        auth0_org_id=org_id,
        tenant_slug=tenant_slug,
        name=name,
        display_name=display_name,
        strategy=strategy,
        domains=domains,
        show_as_button=show_as_button,
        assign_membership_on_login=assign_membership_on_login,
        options=options,
    )

    connection_id = uuid7()
    status = created.get("status") or "pending_setup"
    metadata = created.get("metadata") or {}
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into tenant_sso_connections (
                  id, tenant_id, name, display_name, strategy, auth0_connection_id, status,
                  domains, show_as_button, assign_membership_on_login, ticket_url,
                  ticket_expires_at, metadata, created_by
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                returning id, name, display_name, strategy, auth0_connection_id, status,
                          domains, show_as_button, assign_membership_on_login, ticket_url,
                          ticket_expires_at, metadata, created_by, created_at, updated_at
                """,
                (
                    connection_id,
                    auth.tenant_id,
                    name,
                    display_name,
                    strategy,
                    created.get("auth0_connection_id"),
                    status,
                    domains,
                    show_as_button,
                    assign_membership_on_login,
                    created.get("ticket_url"),
                    created.get("ticket_expires_at"),
                    db.jsonb(metadata),
                    auth.actor_id,
                ),
            )
            row = cur.fetchone()
    except UniqueViolation as exc:
        raise NodeValidationError("SSO connection name already exists") from exc

    emit_security_audit(
        "rbac.sso_connection.created",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"connection_id": str(connection_id), "name": name, "strategy": strategy},
    )
    return _serialize_sso_connection(row)


def update_sso_connection(
    conn,
    *,
    auth: AuthContext,
    connection_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, name, display_name, strategy, auth0_connection_id, status, domains,
                   show_as_button, assign_membership_on_login, ticket_url, ticket_expires_at,
                   metadata, created_by, created_at, updated_at
            from tenant_sso_connections
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, connection_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"SSO connection not found: {connection_id}")

    status = body.get("status")
    if status is not None:
        status = str(status).strip().lower()
        if status not in VALID_SSO_STATUSES:
            raise NodeValidationError(
                f"status must be one of: {', '.join(VALID_SSO_STATUSES)}"
            )

    display_name = body.get("display_name")
    if display_name is not None:
        display_name = str(display_name).strip()
        if not display_name:
            raise NodeValidationError("display_name must be non-empty")

    domains = None
    if "domains" in body:
        domains = _normalize_sso_domains(body.get("domains"))

    show_as_button = body.get("show_as_button")
    if show_as_button is not None:
        show_as_button = bool(show_as_button)
    assign_membership_on_login = body.get("assign_membership_on_login")
    if assign_membership_on_login is not None:
        assign_membership_on_login = bool(assign_membership_on_login)

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    auth0_connection_id = row.get("auth0_connection_id")
    if auth0_connection_id:
        updated_remote = auth0_mgmt.update_enterprise_sso_connection(
            auth0_org_id=org_id,
            auth0_connection_id=str(auth0_connection_id),
            display_name=display_name,
            domains=domains,
            show_as_button=show_as_button,
            assign_membership_on_login=assign_membership_on_login,
            status=status,
        )
        if status is None and updated_remote.get("status"):
            status = updated_remote.get("status")

    updates: list[str] = []
    params: list[Any] = []
    if display_name is not None:
        updates.append("display_name = %s")
        params.append(display_name)
    if domains is not None:
        updates.append("domains = %s")
        params.append(domains)
    if show_as_button is not None:
        updates.append("show_as_button = %s")
        params.append(show_as_button)
    if assign_membership_on_login is not None:
        updates.append("assign_membership_on_login = %s")
        params.append(assign_membership_on_login)
    if status is not None:
        updates.append("status = %s")
        params.append(status)
    if updates:
        updates.append("updated_at = now()")
        params.extend([auth.tenant_id, connection_id])
        with conn.cursor() as cur:
            cur.execute(
                f"""
                update tenant_sso_connections
                set {', '.join(updates)}
                where tenant_id = %s and id = %s
                returning id, name, display_name, strategy, auth0_connection_id, status,
                          domains, show_as_button, assign_membership_on_login, ticket_url,
                          ticket_expires_at, metadata, created_by, created_at, updated_at
                """,
                params,
            )
            row = cur.fetchone()

    emit_security_audit(
        "rbac.sso_connection.updated",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"connection_id": str(connection_id), "name": row["name"]},
    )
    return _serialize_sso_connection(row)


def delete_sso_connection(
    conn,
    *,
    auth: AuthContext,
    connection_id: UUID,
) -> dict[str, Any]:
    if not auth.is_admin:
        raise NodePermissionError("tenant admin required")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, name, auth0_connection_id
            from tenant_sso_connections
            where tenant_id = %s and id = %s
            for update
            """,
            (auth.tenant_id, connection_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"SSO connection not found: {connection_id}")

    tenant_slug, auth0_org_id = _tenant_slug_and_org(conn, auth.tenant_id)
    org_id = auth0_org_id or f"org_local_{tenant_slug}"
    auth0_connection_id = row.get("auth0_connection_id")
    if auth0_connection_id:
        auth0_mgmt.delete_enterprise_sso_connection(
            auth0_org_id=org_id,
            auth0_connection_id=str(auth0_connection_id),
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            delete from tenant_sso_connections
            where tenant_id = %s and id = %s
            """,
            (auth.tenant_id, connection_id),
        )

    emit_security_audit(
        "rbac.sso_connection.deleted",
        tenant_id=auth.tenant_id,
        actor_id=auth.actor_id,
        detail={"connection_id": str(connection_id), "name": row["name"]},
    )
    return {"ok": True, "deleted_connection_id": str(connection_id)}


_TEMPLATE_SELECT_COLUMNS = """
            slug, name, description, target_type, executor_kind, context_node_kind,
            target_connector_type, direction, handler_ref, default_model, default_prompt,
            default_allow_internet_access, default_config, default_collection_mode,
            default_schema_ref, default_markdown, default_properties,
            recommended_input_paths, recommended_output_paths
"""


def _serialize_template_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "target_type": row["target_type"],
        "executor_kind": row["executor_kind"],
        "context_node_kind": row.get("context_node_kind"),
        "target_connector_type": row.get("target_connector_type"),
        "direction": row.get("direction"),
        "handler_ref": row.get("handler_ref"),
        "default_model": row.get("default_model"),
        "default_prompt": row.get("default_prompt"),
        "default_allow_internet_access": bool(row.get("default_allow_internet_access", False)),
        "default_config": row.get("default_config") or {},
        "default_collection_mode": row.get("default_collection_mode"),
        "default_schema_ref": row.get("default_schema_ref"),
        "default_markdown": row.get("default_markdown"),
        "default_properties": row.get("default_properties") or {},
        "recommended_input_paths": list(row.get("recommended_input_paths") or []),
        "recommended_output_paths": list(row.get("recommended_output_paths") or []),
    }


def list_templates(
    conn,
    *,
    target_type: str | None = None,
    executor_kind: str | None = None,
    context_node_kind: str | None = None,
    target_connector_type: str | None = None,
    direction: str | None = None,
) -> list[dict[str, Any]]:
    clauses = ["1=1"]
    params: list[Any] = []
    if target_type is not None:
        clauses.append("target_type = %s")
        params.append(target_type)
    if executor_kind is not None:
        clauses.append("executor_kind = %s")
        params.append(executor_kind)
    if context_node_kind is not None:
        clauses.append("context_node_kind = %s")
        params.append(context_node_kind)
    if target_connector_type is not None:
        clauses.append("target_connector_type = %s")
        params.append(target_connector_type)
    if direction is not None:
        clauses.append("direction = %s")
        params.append(direction)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            select {_TEMPLATE_SELECT_COLUMNS}
            from node_templates
            where {' and '.join(clauses)}
            order by slug
            """,
            params,
        )
        rows = cur.fetchall()
    return [_serialize_template_row(row) for row in rows]


def list_models() -> list[dict[str, str]]:
    return get_llm_runtime().list_models()


_serialize_flag = supervisor.serialize_flag


def list_flags(
    conn,
    *,
    tenant_id: UUID,
    addressed: bool | None = None,
    agent_id: UUID | None = None,
    context_id: UUID | None = None,
) -> list[dict[str, Any]]:
    clauses = ["f.tenant_id = %s"]
    params: list[Any] = [tenant_id]
    if addressed is not None:
        clauses.append("f.addressed = %s")
        params.append(addressed)
    if agent_id is not None:
        clauses.append("f.agent_id = %s")
        params.append(agent_id)
    if context_id is not None:
        clauses.append("f.context_id = %s")
        params.append(context_id)

    with conn.cursor() as cur:
        cur.execute(
            f"""
            select f.*,
                   coalesce(a.name, c.title) as node_title,
                   case when f.agent_id is not null then av.executor_kind else c.node_kind end as node_kind_raw,
                   case when f.agent_id is not null then 'agent' else 'context' end as node_type,
                   coalesce(a.department, c.department) as department,
                   f.agent_id as join_agent_id
            from node_flags f
            left join agents a on a.id = f.agent_id and a.tenant_id = f.tenant_id
            left join agent_versions av on av.id = a.active_version_id
            left join contexts c on c.id = f.context_id and c.tenant_id = f.tenant_id
            where {' and '.join(clauses)}
            order by f.addressed asc, f.created_at desc
            """,
            params,
        )
        rows = cur.fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        if row["node_type"] == "agent":
            kind = _kind_for_agent(row["node_kind_raw"] or "llm")
        else:
            kind = row["node_kind_raw"]
        results.append(
            _serialize_flag(
                row,
                extra={
                    "node_type": row["node_type"],
                    "node_title": row["node_title"],
                    "kind": kind,
                    "department": row["department"],
                },
            )
        )
    return results


def create_flag(conn, *, auth: AuthContext, body: dict[str, Any]) -> dict[str, Any]:
    agent_id = body.get("agent_id")
    context_id = body.get("context_id")
    has_agent = agent_id is not None
    has_context = context_id is not None
    if has_agent == has_context:
        raise NodeValidationError("exactly one of agent_id or context_id is required")

    agent_uuid = UUID(str(agent_id)) if has_agent else None
    context_uuid = UUID(str(context_id)) if has_context else None

    if agent_uuid is not None:
        with conn.cursor() as cur:
            cur.execute(
                "select id, department from agents where tenant_id = %s and id = %s",
                (auth.tenant_id, agent_uuid),
            )
            target = cur.fetchone()
        if not target:
            raise NodeNotFoundError(f"agent not found: {agent_uuid}")
        department = target["department"]
    else:
        with conn.cursor() as cur:
            cur.execute(
                "select id, department from contexts where tenant_id = %s and id = %s",
                (auth.tenant_id, context_uuid),
            )
            target = cur.fetchone()
        if not target:
            raise NodeNotFoundError(f"context not found: {context_uuid}")
        department = target["department"]

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=department,
        agent_id=agent_uuid,
        context_id=context_uuid,
    )
    require_permission(effective, "edit")

    flag_id = uuid7()
    author_type = body.get("author_type") or "human"
    author_id = body.get("author_id") or auth.actor_id
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into node_flags (
              id, tenant_id, agent_id, context_id, concern, suggested_template_ref,
              author_type, author_id
            ) values (%s, %s, %s, %s, %s, %s, %s, %s)
            returning *
            """,
            (
                flag_id,
                auth.tenant_id,
                agent_uuid,
                context_uuid,
                body["concern"],
                body.get("suggested_template_ref"),
                author_type,
                author_id,
            ),
        )
        row = cur.fetchone()
    return _serialize_flag(row)


def patch_flag(
    conn,
    *,
    auth: AuthContext,
    flag_id: UUID,
    addressed: bool,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "select * from node_flags where tenant_id = %s and id = %s",
            (auth.tenant_id, flag_id),
        )
        flag = cur.fetchone()
        if not flag:
            raise NodeNotFoundError(f"flag not found: {flag_id}")

        agent_uuid = flag["agent_id"]
        context_uuid = flag["context_id"]
        if agent_uuid is not None:
            cur.execute(
                "select department from agents where tenant_id = %s and id = %s",
                (auth.tenant_id, agent_uuid),
            )
        else:
            cur.execute(
                "select department from contexts where tenant_id = %s and id = %s",
                (auth.tenant_id, context_uuid),
            )
        dept_row = cur.fetchone()
        if not dept_row:
            raise NodeNotFoundError("flag target node not found")

        effective = resolve_node_permission(
            conn,
            auth=auth,
            department=dept_row["department"],
            agent_id=agent_uuid,
            context_id=context_uuid,
        )
        require_permission(effective, "edit")

        addressed_by = auth.actor_id if addressed else None
        addressed_at = datetime.now(timezone.utc) if addressed else None
        cur.execute(
            """
            update node_flags
            set addressed = %s, addressed_by = %s, addressed_at = %s
            where tenant_id = %s and id = %s
            returning *
            """,
            (addressed, addressed_by, addressed_at, auth.tenant_id, flag_id),
        )
        row = cur.fetchone()
    return _serialize_flag(row)


def _has_cycle(edges: list[tuple[UUID, UUID]]) -> bool:
    adj: dict[UUID, list[UUID]] = {}
    nodes: set[UUID] = set()
    for upstream, downstream in edges:
        nodes.add(upstream)
        nodes.add(downstream)
        adj.setdefault(upstream, []).append(downstream)

    visiting: set[UUID] = set()
    visited: set[UUID] = set()

    def dfs(node: UUID) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for nxt in adj.get(node, []):
            if dfs(nxt):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(dfs(node) for node in nodes)


def recompute_agent_dependencies(conn, *, tenant_id: UUID) -> None:
    edges: list[tuple[UUID, UUID]] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            select distinct up_a.id as upstream_agent_id, down_a.id as downstream_agent_id
            from agents up_a
            join agent_version_outputs avo
              on avo.agent_version_id = up_a.active_version_id
             and avo.tenant_id = up_a.tenant_id
            join agent_version_sources avs
              on avs.source_context_id = avo.target_context_id
             and avs.tenant_id = avo.tenant_id
             and avs.triggers_run = true
            join agents down_a
              on down_a.active_version_id = avs.agent_version_id
             and down_a.tenant_id = avs.tenant_id
            where up_a.tenant_id = %s
              and down_a.tenant_id = %s
              and up_a.active_version_id is not null
              and down_a.active_version_id is not null
              and avo.target_context_id is not null
              and up_a.id <> down_a.id
            """,
            (tenant_id, tenant_id),
        )
        for row in cur.fetchall():
            edges.append((row["upstream_agent_id"], row["downstream_agent_id"]))

        cur.execute(
            """
            select distinct up_a.id as upstream_agent_id, avo.target_agent_id as downstream_agent_id
            from agents up_a
            join agent_version_outputs avo
              on avo.agent_version_id = up_a.active_version_id
             and avo.tenant_id = up_a.tenant_id
            join agents target_a
              on target_a.id = avo.target_agent_id
             and target_a.tenant_id = up_a.tenant_id
            join agent_versions target_av
              on target_av.id = target_a.active_version_id
            where up_a.tenant_id = %s
              and up_a.active_version_id is not null
              and avo.target_agent_id is not null
              and target_av.executor_kind <> 'python_connector'
            """,
            (tenant_id,),
        )
        for row in cur.fetchall():
            upstream = row["upstream_agent_id"]
            downstream = row["downstream_agent_id"]
            if upstream == downstream:
                raise NodeValidationError("self-loop agent edge is forbidden")
            edges.append((upstream, downstream))

    if _has_cycle(edges):
        raise NodeValidationError("cycle detected in agent_dependencies")

    with conn.cursor() as cur:
        cur.execute("delete from agent_dependencies where tenant_id = %s", (tenant_id,))
        for upstream, downstream in edges:
            cur.execute(
                """
                insert into agent_dependencies (
                  tenant_id, upstream_agent_id, downstream_agent_id
                ) values (%s, %s, %s)
                on conflict do nothing
                """,
                (tenant_id, upstream, downstream),
            )


def _assert_agent_allowed(row: dict[str, Any] | None, *, action: str) -> None:
    msg = supervisor.singleton_violation_message(row, action=action)
    if msg:
        raise NodeValidationError(msg)


def _context_exists(conn, *, tenant_id: UUID, context_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from contexts where tenant_id = %s and id = %s",
            (tenant_id, context_id),
        )
        return cur.fetchone() is not None


def _validate_and_write_agent_wiring(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    version_id: UUID,
    inputs: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
) -> None:
    with conn.cursor() as cur:
        for item in inputs:
            source_context_id = UUID(str(item["source_context_id"]))
            read_mode = item.get("read_mode") or "full_doc"
            if read_mode not in ("full_doc", "retrieval"):
                raise NodeValidationError(f"invalid read_mode: {read_mode}")
            if not _context_exists(conn, tenant_id=tenant_id, context_id=source_context_id):
                raise NodeNotFoundError(f"context not found: {source_context_id}")
            cur.execute(
                """
                insert into agent_version_sources (
                  id, tenant_id, agent_version_id, source_context_id, slot_name,
                  metadata_filter, read_mode, triggers_run
                ) values (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    version_id,
                    source_context_id,
                    item.get("slot_name"),
                    db.jsonb(item.get("metadata_filter") or {}),
                    read_mode,
                    bool(item.get("triggers_run", True)),
                ),
            )

        for item in outputs:
            target_context_id = item.get("target_context_id")
            target_agent_id = item.get("target_agent_id")
            has_context = target_context_id is not None
            has_agent = target_agent_id is not None
            if has_context == has_agent:
                raise NodeValidationError(
                    "each output must have exactly one of target_context_id or target_agent_id",
                )
            if target_agent_id is not None:
                target_agent_uuid = UUID(str(target_agent_id))
                if target_agent_uuid == agent_id:
                    raise NodeValidationError("self-loop edge is forbidden")
                if supervisor.is_supervisor_agent_id(
                    conn, tenant_id=tenant_id, agent_id=target_agent_uuid
                ):
                    raise NodeValidationError(supervisor.SUPERVISOR_NO_WIRING_MSG)
            try:
                cur.execute(
                    """
                    insert into agent_version_outputs (
                      id, tenant_id, agent_version_id, target_context_id,
                      target_agent_id, slot_name
                    ) values (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        uuid7(),
                        tenant_id,
                        version_id,
                        UUID(str(target_context_id)) if target_context_id else None,
                        UUID(str(target_agent_id)) if target_agent_id else None,
                        item.get("slot_name"),
                    ),
                )
            except CheckViolation as exc:
                raise NodeValidationError(
                    "guidance contexts cannot have upstream agent writers",
                ) from exc
            except UniqueViolation as exc:
                raise NodeConflictError(
                    "document context already has an owning writer agent",
                ) from exc


def _clone_version_wiring(
    conn,
    *,
    tenant_id: UUID,
    source_version_id: UUID,
    dest_version_id: UUID,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select source_context_id, slot_name, metadata_filter, read_mode, triggers_run
            from agent_version_sources
            where agent_version_id = %s
            """,
            (source_version_id,),
        )
        for row in cur.fetchall():
            cur.execute(
                """
                insert into agent_version_sources (
                  id, tenant_id, agent_version_id, source_context_id, slot_name,
                  metadata_filter, read_mode, triggers_run
                ) values (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    dest_version_id,
                    row["source_context_id"],
                    row["slot_name"],
                    db.jsonb(row["metadata_filter"] or {}),
                    row["read_mode"],
                    row["triggers_run"],
                ),
            )
        cur.execute(
            """
            select target_context_id, target_agent_id, slot_name
            from agent_version_outputs
            where agent_version_id = %s
            """,
            (source_version_id,),
        )
        for row in cur.fetchall():
            cur.execute(
                """
                insert into agent_version_outputs (
                  id, tenant_id, agent_version_id, target_context_id,
                  target_agent_id, slot_name
                ) values (%s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    dest_version_id,
                    row["target_context_id"],
                    row["target_agent_id"],
                    row["slot_name"],
                ),
            )


def _insert_agent_version_from_row(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    version_num: int,
    source: dict[str, Any],
    created_by: str,
    overrides: dict[str, Any] | None = None,
) -> UUID:
    overrides = overrides or {}
    version_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into agent_versions (
              id, tenant_id, agent_id, version_num, executor_kind, prompt, model,
              allow_internet_access, template_ref, handler_ref, connection_id,
              config, trigger_mode, debounce_seconds, max_wait_seconds, schedule_cron,
              created_by
            ) values (
              %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            """,
            (
                version_id,
                tenant_id,
                agent_id,
                version_num,
                overrides.get("executor_kind", source["executor_kind"]),
                overrides.get("prompt", source.get("prompt")),
                overrides.get("model", source.get("model")),
                overrides.get(
                    "allow_internet_access",
                    source.get("allow_internet_access", False),
                ),
                overrides.get("template_ref", source.get("template_ref")),
                overrides.get("handler_ref", source.get("handler_ref")),
                overrides.get("connection_id", source.get("connection_id")),
                db.jsonb(overrides.get("config", source.get("config") or {})),
                overrides.get("trigger_mode", source.get("trigger_mode", "reactive")),
                overrides.get("debounce_seconds", source.get("debounce_seconds", 60)),
                overrides.get("max_wait_seconds", source.get("max_wait_seconds", 900)),
                overrides.get("schedule_cron", source.get("schedule_cron")),
                created_by,
            ),
        )
    return version_id


def _next_version_num(conn, *, tenant_id: UUID, agent_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select coalesce(max(version_num), 0) as max_version
            from agent_versions
            where tenant_id = %s and agent_id = %s
            """,
            (tenant_id, agent_id),
        )
        return int(cur.fetchone()["max_version"]) + 1


def _load_template(conn, template_ref: str) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            f"""
            select {_TEMPLATE_SELECT_COLUMNS}
            from node_templates
            where slug = %s
            """,
            (template_ref,),
        )
        return cur.fetchone()


def _agent_flags(conn, *, tenant_id: UUID, agent_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select * from node_flags
            where tenant_id = %s and agent_id = %s
            order by addressed asc, created_at desc
            """,
            (tenant_id, agent_id),
        )
        return [_serialize_flag(row) for row in cur.fetchall()]


def resolve_connector_type_for_version(
    conn,
    *,
    tenant_id: UUID,
    version: dict[str, Any],
) -> str | None:
    connection_id = version.get("connection_id")
    if connection_id:
        with conn.cursor() as cur:
            cur.execute(
                """
                select connector_type from connector_connections
                where tenant_id = %s and id = %s
                """,
                (tenant_id, connection_id),
            )
            row = cur.fetchone()
            if row:
                return row["connector_type"]
    config = version.get("config") or {}
    if isinstance(config, dict):
        config_type = config.get("connector_type")
        if config_type:
            return str(config_type)
    handler = version.get("handler_ref") or ""
    if handler.startswith("connector."):
        suffix = handler.split(".", 1)[1]
        if suffix in SUPPORTED_CONNECTOR_TYPES:
            return suffix
        if "_" in suffix:
            prefix = suffix.split("_", 1)[0]
            if prefix in SUPPORTED_CONNECTOR_TYPES:
                return prefix
    return None


def _connector_type_for_version(conn, *, tenant_id: UUID, version: dict[str, Any]) -> str | None:
    return resolve_connector_type_for_version(conn, tenant_id=tenant_id, version=version)


def _connection_endpoints(
    conn,
    *,
    tenant_id: UUID,
    version_id: UUID,
) -> dict[str, list[dict[str, Any]]]:
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            select avs.slot_name, avs.read_mode, avs.triggers_run,
                   c.id, c.node_kind, c.title, c.department
            from agent_version_sources avs
            join contexts c on c.id = avs.source_context_id
            where avs.tenant_id = %s and avs.agent_version_id = %s
            order by avs.slot_name nulls last, c.title
            """,
            (tenant_id, version_id),
        )
        for row in cur.fetchall():
            inputs.append(
                {
                    "node_id": str(row["id"]),
                    "node_type": "context",
                    "kind": row["node_kind"],
                    "title": row["title"],
                    "department": row["department"],
                    "slot_name": row["slot_name"],
                    "read_mode": row["read_mode"],
                    "triggers_run": bool(row["triggers_run"]),
                }
            )

        cur.execute(
            """
            select avo.slot_name, avo.target_context_id, avo.target_agent_id,
                   c.id as context_id, c.node_kind, c.title as context_title, c.department as context_department,
                   a.id as agent_node_id, a.name as agent_name, a.department as agent_department,
                   av.executor_kind
            from agent_version_outputs avo
            left join contexts c on c.id = avo.target_context_id
            left join agents a on a.id = avo.target_agent_id
            left join agent_versions av on av.id = a.active_version_id
            where avo.tenant_id = %s and avo.agent_version_id = %s
            order by avo.slot_name nulls last
            """,
            (tenant_id, version_id),
        )
        for row in cur.fetchall():
            if row["target_context_id"] is not None:
                outputs.append(
                    {
                        "node_id": str(row["context_id"]),
                        "node_type": "context",
                        "kind": row["node_kind"],
                        "title": row["context_title"],
                        "department": row["context_department"],
                        "slot_name": row["slot_name"],
                    }
                )
            else:
                outputs.append(
                    {
                        "node_id": str(row["agent_node_id"]),
                        "node_type": "agent",
                        "kind": _kind_for_agent(row["executor_kind"] or "llm"),
                        "title": row["agent_name"],
                        "department": row["agent_department"],
                        "slot_name": row["slot_name"],
                    }
                )
    return {"inputs": inputs, "outputs": outputs}


def _run_status_message(row: dict[str, Any]) -> str | None:
    status = row.get("status")
    if status == "running":
        return str(row.get("error_message") or "Running agent")
    if status == "succeeded":
        summary = row.get("change_summary")
        if summary:
            return str(summary)
        err = row.get("error_message")
        if err:
            return str(err)
        return "Completed (no output changes)"
    if status == "skipped_noop":
        err = row.get("error_message")
        if err and str(err).startswith("Stopped"):
            return str(err)
        return "Skipped (no upstream changes)"
    if status == "pending" and not row.get("error_message"):
        return "Queued to run"
    return None


def _run_error_message(row: dict[str, Any]) -> str | None:
    status = row.get("status")
    err = row.get("error_message")
    if status == "failed":
        return str(err or "Agent execution failed")
    if status == "pending" and err:
        return str(err)
    if status == "blocked_upstream":
        return str(err or "Blocked by a failed upstream agent run")
    return None


def get_agent_detail(conn, *, auth: AuthContext, agent_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id, a.tenant_id, a.slug, a.name, a.description, a.department,
                   a.is_enabled, a.active_version_id,
                   av.id as agent_version_id, av.version_num, av.executor_kind, av.prompt,
                   av.model, av.allow_internet_access, av.template_ref, av.handler_ref,
                   av.connection_id, av.config, av.trigger_mode, av.debounce_seconds
            from agents a
            join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            """,
            (auth.tenant_id, agent_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        agent_id=agent_id,
    )
    if effective == "minimum":
        raise NodePermissionError("requires view permission (current: minimum)")

    version_id = row["active_version_id"]
    agent_version_id = row["agent_version_id"]

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, version_num, model, allow_internet_access, template_ref,
                   created_by, created_at
            from agent_versions
            where tenant_id = %s and agent_id = %s
            order by version_num desc
            """,
            (auth.tenant_id, agent_id),
        )
        version_rows = cur.fetchall()

        cur.execute(
            """
            select r.id, r.status, r.trigger_reason, r.attempt_count, r.model,
                   r.input_tokens, r.output_tokens, r.cost_usd, r.error_message,
                   r.langfuse_trace_id, r.nodelet_count, r.completed_nodelet_count,
                   r.started_at, r.finished_at, r.created_at,
                   (
                     select cv.change_summary
                     from context_versions cv
                     where cv.tenant_id = r.tenant_id
                       and cv.run_id = r.id
                       and cv.change_summary is not null
                       and cv.change_summary <> ''
                     order by cv.created_at desc
                     limit 1
                   ) as change_summary
            from agent_runs r
            where r.tenant_id = %s and r.agent_id = %s
            order by r.created_at desc
            limit 20
            """,
            (auth.tenant_id, agent_id),
        )
        runs = cur.fetchall()

        cur.execute(
            """
            select id, variant_key, external_session_id, status, duration_sec,
                   metadata, created_at, ended_at
            from agent_sessions
            where tenant_id = %s and agent_id = %s
            order by created_at desc
            limit 20
            """,
            (auth.tenant_id, agent_id),
        )
        sessions = cur.fetchall()

    config = row["config"] or {}
    read_only = supervisor.is_supervisor_agent(row)
    connector_type = _connector_type_for_version(
        conn,
        tenant_id=auth.tenant_id,
        version=row,
    )

    summary_status = resolve_agent_display_status(
        is_enabled=bool(row["is_enabled"]),
        has_running_run=any(r["status"] == "running" for r in runs),
        latest_run_db_status=runs[0]["status"] if runs else None,
        canvas_status=config.get("canvas_status"),
    )

    active_sessions = sum(1 for s in sessions if s["status"] in ("pending", "active"))
    access_payload = get_node_access_payload(
        conn,
        auth=auth,
        department=row["department"],
        agent_id=agent_id,
    )

    return {
        "id": str(agent_id),
        "node_type": "agent",
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "department": row["department"],
        "kind": _kind_for_agent(row["executor_kind"]),
        "executor_kind": row["executor_kind"],
        "is_enabled": bool(row["is_enabled"]),
        "effective_permission": effective,
        "configure": {
            "active_version_id": str(agent_version_id),
            "version_num": row["version_num"],
            "executor_kind": row["executor_kind"],
            "model": row.get("model"),
            "prompt": row.get("prompt"),
            "allow_internet_access": bool(row.get("allow_internet_access", False)),
            "template_ref": row.get("template_ref"),
            "handler_ref": row.get("handler_ref"),
            "connection_id": str(row["connection_id"]) if row.get("connection_id") else None,
            "connector_type": connector_type,
            "config": config,
            "trigger_mode": row["trigger_mode"],
            "debounce_seconds": row["debounce_seconds"],
            "read_only": read_only,
            "versions": [
                {
                    "id": str(v["id"]),
                    "version_num": v["version_num"],
                    "model": v.get("model"),
                    "allow_internet_access": bool(v.get("allow_internet_access", False)),
                    "template_ref": v.get("template_ref"),
                    "created_by": v["created_by"],
                    "created_at": _iso(v["created_at"]),
                }
                for v in version_rows
            ],
        },
        "status": {
            "summary_status": summary_status,
            "active_nodelet_count": 0,
            "active_session_count": active_sessions,
            "runs": [
                {
                    "id": str(r["id"]),
                    "status": r["status"],
                    "trigger_reason": r["trigger_reason"],
                    "attempt_count": int(r.get("attempt_count") or 0),
                    "model": r.get("model"),
                    "input_tokens": int(r["input_tokens"]),
                    "output_tokens": int(r["output_tokens"]),
                    "cost_usd": str(r["cost_usd"]),
                    "status_message": _run_status_message(r),
                    "error_message": _run_error_message(r),
                    "langfuse_trace_id": r.get("langfuse_trace_id"),
                    "nodelet_count": int(r["nodelet_count"]),
                    "completed_nodelet_count": int(r["completed_nodelet_count"]),
                    "started_at": _iso(r.get("started_at")),
                    "finished_at": _iso(r.get("finished_at")),
                    "created_at": _iso(r["created_at"]),
                }
                for r in runs
            ],
            "sessions": [
                {
                    "id": str(s["id"]),
                    "variant_key": s.get("variant_key"),
                    "external_session_id": s.get("external_session_id"),
                    "status": s["status"],
                    "duration_sec": s.get("duration_sec"),
                    "metadata": s.get("metadata") or {},
                    "created_at": _iso(s["created_at"]),
                    "ended_at": _iso(s.get("ended_at")),
                }
                for s in sessions
            ],
        },
        "connections": _connection_endpoints(
            conn, tenant_id=auth.tenant_id, version_id=version_id
        ),
        "flags": _agent_flags(conn, tenant_id=auth.tenant_id, agent_id=agent_id),
        "access": {
            "effective_permission": access_payload["effective_permission"],
            "rules": access_payload["rules"],
        },
    }


def create_agent(
    conn,
    *,
    auth: AuthContext,
    body: dict[str, Any],
) -> dict[str, Any]:
    department = str(body["department"])
    swimlane = resolve_swimlane_permissions(conn, auth=auth).get(department, "minimum")
    if swimlane != "admin" and not auth.is_admin:
        raise NodePermissionError(f"requires admin swimlane permission for {department}")

    template_defaults: dict[str, Any] = {}
    template_ref = body.get("template_ref")
    if template_ref:
        template = _load_template(conn, str(template_ref))
        if not template:
            raise NodeNotFoundError(f"template not found: {template_ref}")
        template_defaults = {
            "executor_kind": template["executor_kind"],
            "model": template.get("default_model"),
            "prompt": template.get("default_prompt"),
            "allow_internet_access": bool(template.get("default_allow_internet_access", False)),
            "config": template.get("default_config") or {},
            "template_ref": template["slug"],
            "handler_ref": template.get("handler_ref"),
            "target_connector_type": template.get("target_connector_type"),
        }

    executor_kind = body.get("executor_kind") or template_defaults.get("executor_kind") or "llm"
    name = str(body["name"]).strip()
    raw_slug = body.get("slug")
    auto_slug = raw_slug is None or not str(raw_slug).strip()
    if auto_slug:
        slug = _derive_unique_agent_slug(conn, tenant_id=auth.tenant_id, name=name)
    else:
        slug = str(raw_slug).strip()

    merged_config = _merge_template_config(
        template_defaults.get("config"),
        body.get("config") if isinstance(body.get("config"), dict) else None,
    )
    connector_type = (
        body.get("connector_type")
        or merged_config.get("connector_type")
        or template_defaults.get("target_connector_type")
    )
    if connector_type is not None:
        connector_type = str(connector_type).strip().lower() or None
    if connector_type and connector_type not in SUPPORTED_CONNECTOR_TYPES:
        raise NodeValidationError(f"unsupported connector_type: {connector_type}")

    prompt = body.get("prompt", template_defaults.get("prompt"))
    handler_ref = body.get("handler_ref") or template_defaults.get("handler_ref")
    if executor_kind == "python_connector":
        if not handler_ref:
            handler_ref = (
                f"connector.{connector_type}"
                if connector_type
                else f"connector.{slug}"
            )
        if connector_type:
            merged_config["connector_type"] = connector_type
    elif executor_kind == "specialist":
        handler_ref = handler_ref or "specialist.tavus_sdr"
        if handler_ref == "specialist.tavus_sdr":
            merged_config = _ensure_tavus_sdr_config(merged_config, prompt=prompt)

    connection_id = body.get("connection_id")
    is_enabled = bool(body.get("is_enabled", True))
    if executor_kind == "python_connector" and not connection_id:
        is_enabled = False

    agent_id = uuid7()
    version_id = uuid7()

    with conn.cursor() as cur:
        try:
            cur.execute(
                """
                insert into agents (
                  id, tenant_id, slug, name, description, department, is_enabled
                ) values (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    agent_id,
                    auth.tenant_id,
                    slug,
                    name,
                    str(body.get("description") or ""),
                    department,
                    is_enabled,
                ),
            )
        except UniqueViolation as exc:
            raise NodeConflictError(f"agent slug already exists: {slug}") from exc

        cur.execute(
            """
            insert into agent_versions (
              id, tenant_id, agent_id, version_num, executor_kind, prompt, model,
              allow_internet_access, template_ref, handler_ref, connection_id,
              config, trigger_mode, debounce_seconds, created_by
            ) values (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                version_id,
                auth.tenant_id,
                agent_id,
                executor_kind,
                prompt,
                body.get("model", template_defaults.get("model")),
                bool(
                    body.get(
                        "allow_internet_access",
                        template_defaults.get("allow_internet_access", False),
                    )
                ),
                body.get("template_ref", template_defaults.get("template_ref")),
                handler_ref,
                connection_id,
                db.jsonb(merged_config),
                body.get("trigger_mode", "reactive"),
                int(body.get("debounce_seconds", 60)),
                auth.actor_id,
            ),
        )
        if executor_kind == "specialist" and handler_ref == "specialist.tavus_sdr":
            _insert_agent_embed_surface(
                conn,
                tenant_id=auth.tenant_id,
                agent_id=agent_id,
                slug=slug,
            )

    _validate_and_write_agent_wiring(
        conn,
        tenant_id=auth.tenant_id,
        agent_id=agent_id,
        version_id=version_id,
        inputs=body.get("inputs") or [],
        outputs=body.get("outputs") or [],
    )

    with conn.cursor() as cur:
        cur.execute(
            "update agents set active_version_id = %s, updated_at = now() where id = %s",
            (version_id, agent_id),
        )
        if body.get("x") is not None and body.get("y") is not None:
            cur.execute(
                """
                insert into graph_node_positions (
                  tenant_id, layout_name, node_type, node_id, x, y
                ) values (%s, 'default', 'agent', %s, %s, %s)
                on conflict (tenant_id, layout_name, node_type, node_id)
                do update set x = excluded.x, y = excluded.y, updated_at = now()
                """,
                (auth.tenant_id, agent_id, float(body["x"]), float(body["y"])),
            )

    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)
    sme.sync_agent_sme_flag(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    if connection_id:
        emit_security_audit(
            "secrets.attached",
            tenant_id=auth.tenant_id,
            actor_id=auth.actor_id,
            detail={
                "agent_id": str(agent_id),
                "connection_id": str(connection_id),
            },
        )
    return get_agent_detail(conn, auth=auth, agent_id=agent_id)


def patch_agent(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "select id, department from agents where tenant_id = %s and id = %s for update",
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    needs_admin = "is_enabled" in body and body["is_enabled"] is not None
    require_permission(effective, "admin" if needs_admin else "edit")

    if body.get("is_enabled") is True:
        with conn.cursor() as cur:
            cur.execute(
                """
                select av.executor_kind, av.connection_id
                from agents a
                join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s and a.id = %s
                """,
                (auth.tenant_id, agent_id),
            )
            active = cur.fetchone()
        if (
            active
            and active["executor_kind"] == "python_connector"
            and active.get("connection_id") is None
        ):
            raise NodeValidationError(
                "connector requires a bound connection secret before enabling",
            )

    updates: list[str] = []
    params: list[Any] = []
    for field in ("name", "description", "department"):
        if field in body and body[field] is not None:
            updates.append(f"{field} = %s")
            params.append(body[field])
    if needs_admin:
        updates.append("is_enabled = %s")
        params.append(bool(body["is_enabled"]))
    if updates:
        updates.append("updated_at = now()")
        params.extend([auth.tenant_id, agent_id])
        with conn.cursor() as cur:
            cur.execute(
                f"update agents set {', '.join(updates)} where tenant_id = %s and id = %s",
                params,
            )
            if needs_admin and not bool(body["is_enabled"]):
                cur.execute(
                    """
                    update agent_runs
                    set status = 'skipped_noop',
                        error_message = 'Stopped (node disabled)',
                        finished_at = now()
                    where tenant_id = %s
                      and agent_id = %s
                      and status in ('pending', 'running')
                    """,
                    (auth.tenant_id, agent_id),
                )

    return get_agent_detail(conn, auth=auth, agent_id=agent_id)


def delete_agent(conn, *, auth: AuthContext, agent_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id, a.department, a.active_version_id, a.slug, av.handler_ref
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            for update of a
            """,
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "admin")

    _assert_agent_allowed(agent, action="delete")

    with conn.cursor() as cur:
        cur.execute(
            """
            select distinct up_a.id as upstream_agent_id, up_a.active_version_id
            from agents up_a
            join agent_version_outputs avo on avo.agent_version_id = up_a.active_version_id
            where up_a.tenant_id = %s
              and avo.target_agent_id = %s
              and up_a.active_version_id is not null
            """,
            (auth.tenant_id, agent_id),
        )
        upstream_agents = cur.fetchall()

    for upstream in upstream_agents:
        _detach_upstream_target_agent(
            conn,
            tenant_id=auth.tenant_id,
            upstream_agent_id=upstream["upstream_agent_id"],
            active_version_id=upstream["active_version_id"],
            target_agent_id=agent_id,
            created_by=auth.actor_id,
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            delete from agent_version_outputs
            where tenant_id = %s and target_agent_id = %s
              and agent_version_id not in (
                select active_version_id from agents
                where tenant_id = %s and active_version_id is not null
              )
            """,
            (auth.tenant_id, agent_id, auth.tenant_id),
        )

        cur.execute(
            """
            update context_versions cv
            set agent_version_id = null, run_id = null
            where cv.tenant_id = %s
              and (
                cv.agent_version_id in (
                  select id from agent_versions where tenant_id = %s and agent_id = %s
                )
                or cv.run_id in (
                  select id from agent_runs where tenant_id = %s and agent_id = %s
                )
              )
            """,
            (
                auth.tenant_id,
                auth.tenant_id,
                agent_id,
                auth.tenant_id,
                agent_id,
            ),
        )

        cur.execute(
            """
            delete from graph_edge_routes
            where tenant_id = %s and (source_node_id = %s or target_node_id = %s)
            """,
            (auth.tenant_id, agent_id, agent_id),
        )
        cur.execute(
            "delete from graph_node_positions where tenant_id = %s and node_id = %s",
            (auth.tenant_id, agent_id),
        )
        cur.execute(
            "update agents set active_version_id = null, updated_at = now() where id = %s",
            (agent_id,),
        )
        cur.execute(
            "delete from agents where tenant_id = %s and id = %s",
            (auth.tenant_id, agent_id),
        )

    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)
    return {"ok": True, "deleted_agent_id": str(agent_id)}


def _detach_upstream_target_agent(
    conn,
    *,
    tenant_id: UUID,
    upstream_agent_id: UUID,
    active_version_id: UUID,
    target_agent_id: UUID,
    created_by: str,
) -> None:
    with conn.cursor() as cur:
        cur.execute("select * from agent_versions where id = %s", (active_version_id,))
        source_version = cur.fetchone()
        if not source_version:
            return

        version_num = _next_version_num(conn, tenant_id=tenant_id, agent_id=upstream_agent_id)
        new_version_id = _insert_agent_version_from_row(
            conn,
            tenant_id=tenant_id,
            agent_id=upstream_agent_id,
            version_num=version_num,
            source=source_version,
            created_by=created_by,
        )

        cur.execute(
            """
            select target_context_id, target_agent_id, slot_name
            from agent_version_outputs
            where agent_version_id = %s and target_agent_id is distinct from %s
            """,
            (active_version_id, target_agent_id),
        )
        kept_outputs = cur.fetchall()

        cur.execute(
            """
            select source_context_id, slot_name, metadata_filter, read_mode, triggers_run
            from agent_version_sources
            where agent_version_id = %s
            """,
            (active_version_id,),
        )
        sources = cur.fetchall()

        for src in sources:
            cur.execute(
                """
                insert into agent_version_sources (
                  id, tenant_id, agent_version_id, source_context_id, slot_name,
                  metadata_filter, read_mode, triggers_run
                ) values (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    new_version_id,
                    src["source_context_id"],
                    src["slot_name"],
                    db.jsonb(src["metadata_filter"] or {}),
                    src["read_mode"],
                    src["triggers_run"],
                ),
            )

        for out in kept_outputs:
            cur.execute(
                """
                insert into agent_version_outputs (
                  id, tenant_id, agent_version_id, target_context_id,
                  target_agent_id, slot_name
                ) values (%s, %s, %s, %s, %s, %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    new_version_id,
                    out["target_context_id"],
                    out["target_agent_id"],
                    out["slot_name"],
                ),
            )

        cur.execute(
            "update agents set active_version_id = %s, updated_at = now() where id = %s",
            (new_version_id, upstream_agent_id),
        )


def trigger_agent_run(conn, *, auth: AuthContext, agent_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id, a.department, a.is_enabled, a.active_version_id,
                   av.executor_kind, a.slug, av.handler_ref
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            """,
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
    if not agent:
        raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "edit")

    if not agent["is_enabled"]:
        raise NodeValidationError("agent must be enabled to run")
    if not supervisor.can_manual_run_agent(agent):
        raise NodeValidationError(
            "manual run is only supported for llm agents and Agent Supervisor"
        )

    usage_meter.require_allowance(conn, tenant_id=auth.tenant_id, agent_id=agent_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            insert into agent_runs (
              id, tenant_id, agent_id, agent_version_id, status, trigger_reason,
              has_direct_change, run_after, first_marked_at
            ) values (
              %s, %s, %s, %s, 'pending', 'manual', true, now(), now()
            )
            on conflict (tenant_id, agent_id) where (status = 'pending')
            do update set
              agent_version_id = excluded.agent_version_id,
              trigger_reason = 'manual',
              has_direct_change = true,
              error_message = null,
              run_after = now()
            returning id, status, trigger_reason
            """,
            (uuid7(), auth.tenant_id, agent_id, agent["active_version_id"]),
        )
        row = cur.fetchone()

    return {
        "run_id": str(row["id"]),
        "agent_id": str(agent_id),
        "status": row["status"],
        "trigger_reason": row["trigger_reason"],
    }


def stop_agent_run(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
) -> dict[str, Any]:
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
        raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "edit")

    with conn.cursor() as cur:
        cur.execute(
            """
            update agent_runs
            set status = 'skipped_noop',
                error_message = 'Stopped by user',
                finished_at = now()
            where tenant_id = %s
              and agent_id = %s
              and status in ('pending', 'running')
            returning id
            """,
            (auth.tenant_id, agent_id),
        )
        stopped = [str(row["id"]) for row in cur.fetchall()]

    return {
        "agent_id": str(agent_id),
        "stopped_run_ids": stopped,
        "stopped_count": len(stopped),
    }


def coedit_agent_draft(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.name, a.department, av.model, av.prompt, av.allow_internet_access
            from agents a
            join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            """,
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "edit")

    template = None
    if body.get("template_slug"):
        template = _load_template(conn, str(body["template_slug"]))

    draft = get_llm_runtime().coedit_agent(
        agent_name=agent["name"],
        current_prompt=body.get("current_prompt") or agent.get("prompt") or "",
        current_model=body.get("current_model") or agent.get("model") or "claude-sonnet-4-6",
        current_allow_internet_access=bool(
            body.get("current_allow_internet_access", agent.get("allow_internet_access", False))
        ),
        template=template,
        instruction=body.get("instruction"),
    )
    return {"draft": draft}


def list_agent_versions(conn, *, auth: AuthContext, agent_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            "select id, department, active_version_id from agents where tenant_id = %s and id = %s",
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "view")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, version_num, executor_kind, model, allow_internet_access,
                   template_ref, handler_ref, connection_id, trigger_mode,
                   debounce_seconds, created_by, created_at
            from agent_versions
            where tenant_id = %s and agent_id = %s
            order by version_num desc
            """,
            (auth.tenant_id, agent_id),
        )
        rows = cur.fetchall()

    active_id = agent["active_version_id"]
    return [
        {
            "id": str(row["id"]),
            "version_num": row["version_num"],
            "is_active": row["id"] == active_id,
            "executor_kind": row["executor_kind"],
            "model": row.get("model"),
            "allow_internet_access": bool(row.get("allow_internet_access", False)),
            "template_ref": row.get("template_ref"),
            "handler_ref": row.get("handler_ref"),
            "connection_id": str(row["connection_id"]) if row.get("connection_id") else None,
            "trigger_mode": row["trigger_mode"],
            "debounce_seconds": row["debounce_seconds"],
            "created_by": row["created_by"],
            "created_at": _iso(row["created_at"]),
        }
        for row in rows
    ]


def create_agent_version(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.department, a.slug, a.active_version_id,
                   av.executor_kind, av.prompt, av.model, av.allow_internet_access,
                   av.template_ref, av.handler_ref, av.connection_id, av.config,
                   av.trigger_mode, av.debounce_seconds, av.max_wait_seconds, av.schedule_cron
            from agents a
            join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            for update of a
            """,
            (auth.tenant_id, agent_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "edit")

    _assert_agent_allowed(row, action="update_version")

    version_num = _next_version_num(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    override_keys = (
        "model",
        "prompt",
        "allow_internet_access",
        "template_ref",
        "connection_id",
        "config",
        "trigger_mode",
        "debounce_seconds",
    )
    overrides = {
        k: body[k]
        for k in override_keys
        if k in body and (k == "connection_id" or body[k] is not None)
    }
    new_version_id = _insert_agent_version_from_row(
        conn,
        tenant_id=auth.tenant_id,
        agent_id=agent_id,
        version_num=version_num,
        source=row,
        created_by=auth.actor_id,
        overrides=overrides,
    )
    _clone_version_wiring(
        conn,
        tenant_id=auth.tenant_id,
        source_version_id=row["active_version_id"],
        dest_version_id=new_version_id,
    )
    new_connection_id = overrides.get("connection_id", row.get("connection_id"))
    with conn.cursor() as cur:
        cur.execute(
            "update agents set active_version_id = %s, updated_at = now() where id = %s",
            (new_version_id, agent_id),
        )
        if row["executor_kind"] == "python_connector" and new_connection_id is None:
            cur.execute(
                """
                update agents set is_enabled = false, updated_at = now()
                where tenant_id = %s and id = %s
                """,
                (auth.tenant_id, agent_id),
            )
    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)
    sme.sync_agent_sme_flag(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    if new_connection_id:
        emit_security_audit(
            "secrets.attached",
            tenant_id=auth.tenant_id,
            actor_id=auth.actor_id,
            detail={
                "agent_id": str(agent_id),
                "connection_id": str(new_connection_id),
            },
        )
    return {
        "agent_id": str(agent_id),
        "agent_version_id": str(new_version_id),
        "version_num": version_num,
    }


def get_agent_version_detail(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    version_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "select department, active_version_id from agents where tenant_id = %s and id = %s",
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "view")

    with conn.cursor() as cur:
        cur.execute(
            """
            select * from agent_versions
            where tenant_id = %s and agent_id = %s and id = %s
            """,
            (auth.tenant_id, agent_id, version_id),
        )
        version = cur.fetchone()
        if not version:
            raise NodeNotFoundError(f"agent version not found: {version_id}")

    return {
        "id": str(version["id"]),
        "agent_id": str(agent_id),
        "version_num": version["version_num"],
        "is_active": version["id"] == agent["active_version_id"],
        "executor_kind": version["executor_kind"],
        "model": version.get("model"),
        "prompt": version.get("prompt"),
        "allow_internet_access": bool(version.get("allow_internet_access", False)),
        "template_ref": version.get("template_ref"),
        "handler_ref": version.get("handler_ref"),
        "connection_id": str(version["connection_id"]) if version.get("connection_id") else None,
        "config": version.get("config") or {},
        "trigger_mode": version["trigger_mode"],
        "debounce_seconds": version["debounce_seconds"],
        "created_by": version["created_by"],
        "created_at": _iso(version["created_at"]),
        "connections": _connection_endpoints(
            conn, tenant_id=auth.tenant_id, version_id=version_id
        ),
    }


def revert_agent_version(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    version_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.department, a.slug, av.handler_ref
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            for update of a
            """,
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "edit")

    _assert_agent_allowed(agent, action="revert")

    with conn.cursor() as cur:
        cur.execute(
            """
            select * from agent_versions
            where tenant_id = %s and agent_id = %s and id = %s
            """,
            (auth.tenant_id, agent_id, version_id),
        )
        source = cur.fetchone()
        if not source:
            raise NodeNotFoundError(f"agent version not found: {version_id}")

    version_num = _next_version_num(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    new_version_id = _insert_agent_version_from_row(
        conn,
        tenant_id=auth.tenant_id,
        agent_id=agent_id,
        version_num=version_num,
        source=source,
        created_by=auth.actor_id,
    )
    _clone_version_wiring(
        conn,
        tenant_id=auth.tenant_id,
        source_version_id=version_id,
        dest_version_id=new_version_id,
    )
    with conn.cursor() as cur:
        cur.execute(
            "update agents set active_version_id = %s, updated_at = now() where id = %s",
            (new_version_id, agent_id),
        )
    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)
    sme.sync_agent_sme_flag(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    return {
        "agent_id": str(agent_id),
        "agent_version_id": str(new_version_id),
        "reverted_to_version_id": str(version_id),
        "version_num": version_num,
    }


def get_agent_connections(conn, *, auth: AuthContext, agent_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "select department, active_version_id from agents where tenant_id = %s and id = %s",
            (auth.tenant_id, agent_id),
        )
        agent = cur.fetchone()
        if not agent or not agent["active_version_id"]:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=agent["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "view")
    return _connection_endpoints(
        conn, tenant_id=auth.tenant_id, version_id=agent["active_version_id"]
    )


def put_agent_connections(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    inputs: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.department, a.slug, a.active_version_id,
                   av.executor_kind, av.prompt, av.model, av.allow_internet_access,
                   av.template_ref, av.handler_ref, av.connection_id, av.config,
                   av.trigger_mode, av.debounce_seconds, av.max_wait_seconds, av.schedule_cron
            from agents a
            join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            for update of a
            """,
            (auth.tenant_id, agent_id),
        )
        row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"agent not found: {agent_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        agent_id=agent_id,
    )
    require_permission(effective, "edit")

    _assert_agent_allowed(row, action="set_connections")

    version_num = _next_version_num(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    new_version_id = _insert_agent_version_from_row(
        conn,
        tenant_id=auth.tenant_id,
        agent_id=agent_id,
        version_num=version_num,
        source=row,
        created_by=auth.actor_id,
    )
    _validate_and_write_agent_wiring(
        conn,
        tenant_id=auth.tenant_id,
        agent_id=agent_id,
        version_id=new_version_id,
        inputs=inputs,
        outputs=outputs,
    )
    with conn.cursor() as cur:
        cur.execute(
            "update agents set active_version_id = %s, updated_at = now() where id = %s",
            (new_version_id, agent_id),
        )
    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)

    wired_inputs = [
        {
            "source_context_id": str(item["source_context_id"]),
            "slot_name": item.get("slot_name"),
            "read_mode": item.get("read_mode") or "full_doc",
            "triggers_run": bool(item.get("triggers_run", True)),
        }
        for item in inputs
    ]
    wired_outputs = [
        {
            "target_context_id": str(item["target_context_id"])
            if item.get("target_context_id")
            else None,
            "target_agent_id": str(item["target_agent_id"])
            if item.get("target_agent_id")
            else None,
            "slot_name": item.get("slot_name"),
        }
        for item in outputs
    ]
    sme.sync_agent_sme_flag(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    return {
        "agent_id": str(agent_id),
        "active_version_id": str(new_version_id),
        "version_num": version_num,
        "inputs": wired_inputs,
        "outputs": wired_outputs,
    }


def _kind_for_executor(executor_kind: str) -> str:
    return _kind_for_agent(executor_kind)


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "item"


def _agent_slug_taken(conn, *, tenant_id: UUID, slug: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from agents where tenant_id = %s and slug = %s",
            (tenant_id, slug),
        )
        return cur.fetchone() is not None


def _derive_unique_agent_slug(conn, *, tenant_id: UUID, name: str) -> str:
    base = _slugify(name)
    if not base:
        base = "agent"
    if not _agent_slug_taken(conn, tenant_id=tenant_id, slug=base):
        return base
    suffix = 2
    while _agent_slug_taken(conn, tenant_id=tenant_id, slug=f"{base}-{suffix}"):
        suffix += 1
    return f"{base}-{suffix}"


def _context_path_taken(conn, *, tenant_id: UUID, path: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "select 1 from contexts where tenant_id = %s and path = %s",
            (tenant_id, path),
        )
        return cur.fetchone() is not None


def _derive_unique_context_path(conn, *, tenant_id: UUID, department: str, title: str) -> str:
    leaf = _slugify(title) or "context"
    base = f"{department}/{leaf}"
    if not _context_path_taken(conn, tenant_id=tenant_id, path=base):
        return base
    suffix = 2
    while _context_path_taken(conn, tenant_id=tenant_id, path=f"{base}-{suffix}"):
        suffix += 1
    return f"{base}-{suffix}"


def _merge_template_config(
    template_config: dict[str, Any] | None,
    body_config: dict[str, Any] | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(template_config or {})
    merged.update(body_config or {})
    return merged


def _ensure_tavus_sdr_config(
    config: dict[str, Any],
    *,
    prompt: str | None,
) -> dict[str, Any]:
    out = dict(config)
    if not out.get("max_duration_sec"):
        out["max_duration_sec"] = 900
    variants = out.get("variants")
    if not isinstance(variants, dict) or not variants:
        base_prompt = (prompt or "You are a helpful inbound assistant.").strip()
        out["variants"] = {
            "A": {
                "label": "Default",
                "weight": 100,
                "prompt": base_prompt,
                "replica_id": DEFAULT_FACE_ID,
                "tts_speed": 1.0,
                "greeting": "Hi! How can I help you today?",
            },
        }
    return out


def _insert_agent_embed_surface(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    slug: str,
) -> None:
    base_key = f"pk_{re.sub(r'[^a-z0-9]+', '_', slug.lower()).strip('_') or 'agent'}"
    public_key = base_key
    suffix = 2
    with conn.cursor() as cur:
        while True:
            cur.execute(
                "select 1 from agent_surfaces where public_key = %s",
                (public_key,),
            )
            if not cur.fetchone():
                break
            public_key = f"{base_key}_{suffix}"
            suffix += 1
        cur.execute(
            """
            insert into agent_surfaces (
              id, tenant_id, agent_id, public_key, allowed_origins, is_enabled
            ) values (%s, %s, %s, %s, %s, true)
            """,
            (
                uuid7(),
                tenant_id,
                agent_id,
                public_key,
                [
                    "http://localhost:3001",
                    "http://127.0.0.1:3001",
                ],
            ),
        )


def _slot_name_from_path(path: str) -> str:
    return path.split("/")[-1].replace("-", "_")


def _normalize_agent_id_list(items: list[Any]) -> list[UUID]:
    normalized: list[UUID] = []
    for item in items:
        if isinstance(item, dict):
            raw = item.get("agent_id") or item.get("node_id")
        else:
            raw = item
        if raw is None:
            raise NodeValidationError("agent id entry is missing agent_id / node_id")
        normalized.append(UUID(str(raw)))
    return normalized


def _context_department(conn, *, tenant_id: UUID, context_id: UUID) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "select department from contexts where tenant_id = %s and id = %s",
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"context not found: {context_id}")
    return row["department"]


def _fetch_context_row(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from contexts
            where tenant_id = %s and id = %s and not is_archived
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"context not found: {context_id}")
    return row


def _context_flags(conn, *, tenant_id: UUID, context_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select * from node_flags
            where tenant_id = %s and context_id = %s
            order by addressed asc, created_at desc
            """,
            (tenant_id, context_id),
        )
        rows = cur.fetchall()
    return [_serialize_flag(row) for row in rows]


def _context_scope_ids(
    conn,
    *,
    tenant_id: UUID,
    row: dict[str, Any],
) -> list[UUID]:
    if row["node_kind"] != "collection":
        return [row["id"]]
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from contexts
            where tenant_id = %s and parent_context_id = %s and not is_archived
            """,
            (tenant_id, row["id"]),
        )
        child_ids = [child["id"] for child in cur.fetchall()]
    return [row["id"], *child_ids]


def _read_context_blob_properties_markdown(
    conn,
    *,
    tenant_id: UUID,
    blob_sha256: str,
    fallback_metadata: dict[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    raw = blobs.get_blob_bytes(tenant_id=tenant_id, sha256=blob_sha256).decode("utf-8")
    return commit.parse_properties_markdown(raw, fallback_metadata)


def _commit_context_document(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    **kwargs: Any,
) -> UUID:
    try:
        return commit.commit_document(
            conn,
            tenant_id=tenant_id,
            context_id=context_id,
            **kwargs,
        )
    except ValueError as exc:
        if commit.APPEND_ONLY_IMMUTABLE_MSG in str(exc):
            raise NodeConflictError(
                "append_only collection items are immutable after creation",
            ) from exc
        raise


def _agent_context_wiring_state(
    conn,
    *,
    tenant_id: UUID,
    active_version_id: UUID,
    context_id: UUID,
) -> tuple[bool, bool]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select 1 from agent_version_outputs
            where tenant_id = %s and agent_version_id = %s and target_context_id = %s
            """,
            (tenant_id, active_version_id, context_id),
        )
        writes = cur.fetchone() is not None
        cur.execute(
            """
            select 1 from agent_version_sources
            where tenant_id = %s and agent_version_id = %s and source_context_id = %s
            """,
            (tenant_id, active_version_id, context_id),
        )
        reads = cur.fetchone() is not None
    return writes, reads


def _mint_agent_version_context_membership(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    context_id: UUID,
    context_path: str,
    should_write: bool,
    should_read: bool,
    created_by: str,
) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.active_version_id, av.executor_kind, av.prompt, av.model,
                   av.allow_internet_access, av.template_ref, av.handler_ref,
                   av.connection_id, av.config, av.trigger_mode, av.debounce_seconds,
                   av.max_wait_seconds, av.schedule_cron
            from agents a
            join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            for update of a
            """,
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
    if not row or not row["active_version_id"]:
        return False

    active_version_id = row["active_version_id"]
    writes, reads = _agent_context_wiring_state(
        conn,
        tenant_id=tenant_id,
        active_version_id=active_version_id,
        context_id=context_id,
    )
    if writes == should_write and reads == should_read:
        return False

    version_num = _next_version_num(conn, tenant_id=tenant_id, agent_id=agent_id)
    new_version_id = _insert_agent_version_from_row(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        version_num=version_num,
        source=row,
        created_by=created_by,
    )

    slot_name = _slot_name_from_path(context_path)
    with conn.cursor() as cur:
        cur.execute(
            """
            select source_context_id, slot_name, metadata_filter, read_mode, triggers_run
            from agent_version_sources
            where agent_version_id = %s
            """,
            (active_version_id,),
        )
        sources = cur.fetchall()
        cur.execute(
            """
            select target_context_id, target_agent_id, slot_name
            from agent_version_outputs
            where agent_version_id = %s
            """,
            (active_version_id,),
        )
        outputs = cur.fetchall()

    new_sources: list[dict[str, Any]] = []
    for src in sources:
        if src["source_context_id"] == context_id:
            if should_read:
                new_sources.append(
                    {
                        "source_context_id": src["source_context_id"],
                        "slot_name": src["slot_name"],
                        "metadata_filter": src["metadata_filter"] or {},
                        "read_mode": src["read_mode"],
                        "triggers_run": src["triggers_run"],
                    }
                )
            continue
        new_sources.append(
            {
                "source_context_id": src["source_context_id"],
                "slot_name": src["slot_name"],
                "metadata_filter": src["metadata_filter"] or {},
                "read_mode": src["read_mode"],
                "triggers_run": src["triggers_run"],
            }
        )
    if should_read and not any(
        item["source_context_id"] == context_id for item in new_sources
    ):
        new_sources.append(
            {
                "source_context_id": context_id,
                "slot_name": slot_name,
                "metadata_filter": {},
                "read_mode": "full_doc",
                "triggers_run": True,
            }
        )

    new_outputs: list[dict[str, Any]] = []
    for out in outputs:
        if out["target_context_id"] == context_id:
            if should_write:
                new_outputs.append(
                    {
                        "target_context_id": out["target_context_id"],
                        "target_agent_id": out["target_agent_id"],
                        "slot_name": out["slot_name"],
                    }
                )
            continue
        new_outputs.append(
            {
                "target_context_id": out["target_context_id"],
                "target_agent_id": out["target_agent_id"],
                "slot_name": out["slot_name"],
            }
        )
    if should_write and not any(
        item.get("target_context_id") == context_id for item in new_outputs
    ):
        new_outputs.append(
            {
                "target_context_id": context_id,
                "target_agent_id": None,
                "slot_name": slot_name,
            }
        )

    _validate_and_write_agent_wiring(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        version_id=new_version_id,
        inputs=new_sources,
        outputs=new_outputs,
    )
    with conn.cursor() as cur:
        cur.execute(
            "update agents set active_version_id = %s, updated_at = now() where id = %s",
            (new_version_id, agent_id),
        )
    return True


def _agents_linked_to_context(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
) -> set[UUID]:
    linked: set[UUID] = set()
    with conn.cursor() as cur:
        cur.execute(
            """
            select distinct a.id
            from agents a
            join agent_versions av on av.id = a.active_version_id
            join agent_version_outputs avo on avo.agent_version_id = av.id
            where a.tenant_id = %s and avo.target_context_id = %s
            """,
            (tenant_id, context_id),
        )
        linked.update(row["id"] for row in cur.fetchall())
        cur.execute(
            """
            select distinct a.id
            from agents a
            join agent_versions av on av.id = a.active_version_id
            join agent_version_sources avs on avs.agent_version_id = av.id
            where a.tenant_id = %s and avs.source_context_id = %s
            """,
            (tenant_id, context_id),
        )
        linked.update(row["id"] for row in cur.fetchall())
    return linked


def get_context_connections(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "view")

    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    if row["node_kind"] != "guidance":
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.id, a.name, a.department, av.executor_kind, avo.slot_name
                from agents a
                join agent_versions av on av.id = a.active_version_id
                join agent_version_outputs avo on avo.agent_version_id = av.id
                where a.tenant_id = %s
                  and avo.target_context_id = %s
                order by a.name
                """,
                (auth.tenant_id, context_id),
            )
            for agent_row in cur.fetchall():
                inputs.append(
                    {
                        "node_id": str(agent_row["id"]),
                        "node_type": "agent",
                        "kind": _kind_for_executor(agent_row["executor_kind"]),
                        "title": agent_row["name"],
                        "department": agent_row["department"],
                        "slot_name": agent_row["slot_name"],
                    }
                )

    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id, a.name, a.department, av.executor_kind,
                   avs.slot_name, avs.read_mode, avs.triggers_run
            from agents a
            join agent_versions av on av.id = a.active_version_id
            join agent_version_sources avs on avs.agent_version_id = av.id
            where a.tenant_id = %s and avs.source_context_id = %s
            order by a.name
            """,
            (auth.tenant_id, context_id),
        )
        for agent_row in cur.fetchall():
            outputs.append(
                {
                    "node_id": str(agent_row["id"]),
                    "node_type": "agent",
                    "kind": _kind_for_executor(agent_row["executor_kind"]),
                    "title": agent_row["name"],
                    "department": agent_row["department"],
                    "slot_name": agent_row["slot_name"],
                    "read_mode": agent_row["read_mode"],
                    "triggers_run": bool(agent_row["triggers_run"]),
                }
            )

    return {"inputs": inputs, "outputs": outputs}


def put_context_connections(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    input_agent_ids: list[Any],
    output_agent_ids: list[Any],
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "edit")

    desired_writers = set(_normalize_agent_id_list(input_agent_ids))
    desired_readers = set(_normalize_agent_id_list(output_agent_ids))

    if row["node_kind"] == "guidance" and desired_writers:
        raise NodeValidationError("guidance contexts cannot have agent writers")
    if row["node_kind"] == "document" and len(desired_writers) > 1:
        raise NodeConflictError("document contexts allow at most one writer agent")

    for agent_id in desired_writers | desired_readers:
        with conn.cursor() as cur:
            cur.execute(
                """
                select a.id, a.slug, av.handler_ref
                from agents a
                left join agent_versions av on av.id = a.active_version_id
                where a.tenant_id = %s and a.id = %s
                """,
                (auth.tenant_id, agent_id),
            )
            agent_row = cur.fetchone()
            if not agent_row:
                raise NodeNotFoundError(f"agent not found: {agent_id}")
            _assert_agent_allowed(agent_row, action="set_connections")

    affected = (
        _agents_linked_to_context(
            conn, tenant_id=auth.tenant_id, context_id=context_id
        )
        | desired_writers
        | desired_readers
    )
    for agent_id in affected:
        _mint_agent_version_context_membership(
            conn,
            tenant_id=auth.tenant_id,
            agent_id=agent_id,
            context_id=context_id,
            context_path=row["path"],
            should_write=agent_id in desired_writers,
            should_read=agent_id in desired_readers,
            created_by=auth.actor_id,
        )

    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)
    sme.sync_context_sme_flag(conn, tenant_id=auth.tenant_id, context_id=context_id)
    for agent_id in affected:
        sme.sync_agent_sme_flag(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    return get_context_connections(conn, auth=auth, context_id=context_id)


def get_context_detail(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "view")

    scope_ids = _context_scope_ids(conn, tenant_id=auth.tenant_id, row=row)
    properties: dict[str, Any] = {}
    markdown = ""
    current_version_id = row.get("current_version_id")
    version_num: int | None = None
    version_rows: list[dict[str, Any]] = []
    children: list[dict[str, Any]] = []

    if row["node_kind"] == "collection":
        properties = dict(row["metadata"] or {})
        children = list_collection_children(
            conn, auth=auth, collection_id=context_id
        )
    else:
        fallback_metadata = dict(row["metadata"] or {})
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, version_num, blob_sha256, actor_type, actor_id,
                       change_summary, reviewed_at, created_at
                from context_versions
                where tenant_id = %s and context_id = %s
                order by version_num desc
                """,
                (auth.tenant_id, context_id),
            )
            version_rows = cur.fetchall()
        if current_version_id:
            current = next(
                (v for v in version_rows if v["id"] == current_version_id),
                None,
            )
            if current:
                version_num = int(current["version_num"])
                properties, markdown = _read_context_blob_properties_markdown(
                    conn,
                    tenant_id=auth.tenant_id,
                    blob_sha256=current["blob_sha256"],
                    fallback_metadata=fallback_metadata,
                )

    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n from contexts
            where tenant_id = %s and parent_context_id = %s and not is_archived
            """,
            (auth.tenant_id, context_id),
        )
        child_count = int(cur.fetchone()["n"])

        cur.execute(
            """
            select count(*)::int as n
            from context_versions cv
            join contexts c on c.id = cv.context_id and c.tenant_id = cv.tenant_id
            where cv.tenant_id = %s
              and cv.context_id = any(%s)
              and cv.actor_type = 'agent'
              and cv.reviewed_at is null
            """,
            (auth.tenant_id, scope_ids),
        )
        unreviewed_count = int(cur.fetchone()["n"])

        cur.execute(
            """
            select cv.id as version_id, cv.context_id, c.title, cv.version_num,
                   cv.actor_type, cv.actor_id, cv.change_summary, cv.created_at
            from context_versions cv
            join contexts c on c.id = cv.context_id and c.tenant_id = cv.tenant_id
            where cv.tenant_id = %s and cv.context_id = any(%s)
            order by cv.created_at desc
            limit 20
            """,
            (auth.tenant_id, scope_ids),
        )
        activity_rows = cur.fetchall()

        cur.execute(
            """
            select count(*)::int as n, max(updated_at) as last_updated_at
            from contexts
            where tenant_id = %s and id = any(%s)
            """,
            (auth.tenant_id, scope_ids),
        )
        counts = cur.fetchone()
        cur.execute(
            """
            select count(*)::int as n
            from context_versions
            where tenant_id = %s and context_id = any(%s)
            """,
            (auth.tenant_id, scope_ids),
        )
        version_count = int(cur.fetchone()["n"])

    access_payload = get_node_access_payload(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )

    return {
        "id": str(context_id),
        "node_type": "context",
        "parent_context_id": str(row["parent_context_id"])
        if row.get("parent_context_id")
        else None,
        "node_kind": row["node_kind"],
        "collection_mode": row.get("collection_mode"),
        "path": row["path"],
        "title": row["title"],
        "description": row.get("description") or "",
        "department": row["department"],
        "is_enabled": bool(row.get("is_enabled", True)),
        "index_for_retrieval": bool(row.get("index_for_retrieval", False)),
        "schema_ref": row.get("schema_ref"),
        "effective_permission": effective,
        "configure": {
            "properties": properties,
            "markdown": markdown,
            "current_version_id": str(current_version_id) if current_version_id else None,
            "version_num": version_num,
            "versions": [
                {
                    "id": str(v["id"]),
                    "version_num": v["version_num"],
                    "actor_type": v["actor_type"],
                    "actor_id": v["actor_id"],
                    "change_summary": v["change_summary"],
                    "reviewed_at": _iso(v.get("reviewed_at")),
                    "created_at": _iso(v["created_at"]),
                }
                for v in version_rows
            ],
            "children": children,
        },
        "status": {
            "last_updated_at": _iso(counts["last_updated_at"]),
            "version_count": version_count,
            "child_count": child_count,
            "unreviewed_count": unreviewed_count,
            "recent_activity": [
                {
                    "version_id": str(act["version_id"]),
                    "context_id": str(act["context_id"]),
                    "title": act["title"],
                    "version_num": act["version_num"],
                    "actor_type": act["actor_type"],
                    "actor_id": act["actor_id"],
                    "change_summary": act["change_summary"],
                    "created_at": _iso(act["created_at"]),
                }
                for act in activity_rows
            ],
        },
        "connections": get_context_connections(conn, auth=auth, context_id=context_id),
        "flags": _context_flags(conn, tenant_id=auth.tenant_id, context_id=context_id),
        "access": {
            "effective_permission": access_payload["effective_permission"],
            "rules": access_payload["rules"],
        },
    }


def create_context(
    conn,
    *,
    auth: AuthContext,
    body: dict[str, Any],
) -> dict[str, Any]:
    title = str(body["title"]).strip()
    department = str(body["department"])
    template_defaults: dict[str, Any] = {}
    template_ref = body.get("template_ref")
    if template_ref:
        template = _load_template(conn, str(template_ref))
        if not template:
            raise NodeNotFoundError(f"template not found: {template_ref}")
        if template.get("target_type") != "context":
            raise NodeValidationError("template_ref must reference a context template")
        template_defaults = {
            "node_kind": template.get("context_node_kind"),
            "collection_mode": template.get("default_collection_mode"),
            "schema_ref": template.get("default_schema_ref"),
            "properties": template.get("default_properties") or {},
            "markdown": template.get("default_markdown"),
        }

    node_kind = body.get("node_kind") or template_defaults.get("node_kind")
    if not node_kind:
        raise NodeValidationError("node_kind is required")
    node_kind = str(node_kind)
    if node_kind not in ("document", "collection", "guidance"):
        raise NodeValidationError("node_kind must be document, collection, or guidance")
    if department not in SWIMLANE_DEPARTMENTS:
        raise NodeValidationError(f"invalid department: {department}")

    raw_path = body.get("path")
    auto_path = raw_path is None or not str(raw_path).strip()
    if auto_path:
        path = _derive_unique_context_path(
            conn,
            tenant_id=auth.tenant_id,
            department=department,
            title=title,
        )
    else:
        path = str(raw_path).strip()

    collection_mode = body.get("collection_mode", template_defaults.get("collection_mode"))
    if node_kind == "collection":
        if collection_mode not in ("append_only", "keyed"):
            raise NodeValidationError("collection_mode is required for collection contexts")
    elif collection_mode is not None:
        raise NodeValidationError("collection_mode must be null for document and guidance")

    effective = resolve_node_permission(conn, auth=auth, department=department)
    require_permission(effective, "admin")

    template_properties = template_defaults.get("properties") or {}
    body_properties = body.get("properties") or {}
    properties = {**template_properties, **body_properties}
    schema_ref = body.get("schema_ref", template_defaults.get("schema_ref"))
    context_id = uuid7()
    with conn.cursor() as cur:
        try:
            cur.execute(
                """
                insert into contexts (
                  id, tenant_id, parent_context_id, node_kind, path, title, description,
                  department, collection_mode, schema_ref, index_for_retrieval, is_enabled,
                  metadata
                ) values (%s, %s, null, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    context_id,
                    auth.tenant_id,
                    node_kind,
                    path,
                    title,
                    body.get("description") or "",
                    department,
                    collection_mode,
                    schema_ref,
                    bool(body.get("index_for_retrieval", False)),
                    bool(body.get("is_enabled", True)),
                    db.jsonb(properties),
                ),
            )
        except UniqueViolation as exc:
            raise NodeConflictError(f"context path already exists: {path}") from exc
        if body.get("x") is not None and body.get("y") is not None:
            cur.execute(
                """
                insert into graph_node_positions (
                  tenant_id, layout_name, node_type, node_id, x, y
                ) values (%s, 'default', 'context', %s, %s, %s)
                on conflict (tenant_id, layout_name, node_type, node_id)
                do update set x = excluded.x, y = excluded.y, updated_at = now()
                """,
                (
                    auth.tenant_id,
                    context_id,
                    float(body["x"]),
                    float(body["y"]),
                ),
            )

    if node_kind in ("document", "guidance"):
        raw_markdown = body.get("markdown")
        if raw_markdown is None or not str(raw_markdown).strip():
            markdown = template_defaults.get("markdown") or f"# {title}\n"
        else:
            markdown = str(raw_markdown)
        _commit_context_document(
            conn,
            tenant_id=auth.tenant_id,
            context_id=context_id,
            markdown=markdown,
            properties=properties,
            replace_metadata=True,
            actor_type="human",
            actor_id=auth.actor_id,
            change_summary=body.get("change_summary") or "Initial version",
        )

    if body.get("input_agent_ids") or body.get("output_agent_ids"):
        put_context_connections(
            conn,
            auth=auth,
            context_id=context_id,
            input_agent_ids=body.get("input_agent_ids") or [],
            output_agent_ids=body.get("output_agent_ids") or [],
        )

    sme.sync_context_sme_flag(
        conn,
        tenant_id=auth.tenant_id,
        context_id=context_id,
        latest_markdown=str(body.get("markdown")) if body.get("markdown") is not None else None,
    )
    return get_context_detail(conn, auth=auth, context_id=context_id)


def patch_context(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    needs_admin = any(
        key in body and body[key] is not None for key in ("is_enabled", "department")
    )
    require_permission(effective, "admin" if needs_admin else "edit")

    updates: list[str] = []
    params: list[Any] = []
    for field in (
        "title",
        "description",
        "department",
        "index_for_retrieval",
        "schema_ref",
    ):
        if field in body and body[field] is not None:
            updates.append(f"{field} = %s")
            params.append(body[field])
    if "is_enabled" in body and body["is_enabled"] is not None:
        updates.append("is_enabled = %s")
        params.append(bool(body["is_enabled"]))
    if updates:
        updates.append("updated_at = now()")
        params.extend([auth.tenant_id, context_id])
        with conn.cursor() as cur:
            cur.execute(
                f"update contexts set {', '.join(updates)} where tenant_id = %s and id = %s",
                params,
            )

    if row["node_kind"] == "collection":
        if "properties" in body and body["properties"] is not None:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update contexts
                    set metadata = %s::jsonb, updated_at = now()
                    where tenant_id = %s and id = %s
                    """,
                    (db.jsonb(body["properties"]), auth.tenant_id, context_id),
                )
    elif "properties" in body or "markdown" in body:
        cur_props = dict(row["metadata"] or {})
        cur_md = ""
        if row.get("current_version_id") and (
            "properties" not in body or "markdown" not in body
        ):
            with conn.cursor() as cur:
                cur.execute(
                    "select blob_sha256 from context_versions where id = %s",
                    (row["current_version_id"],),
                )
                version_row = cur.fetchone()
            if version_row:
                cur_props, cur_md = _read_context_blob_properties_markdown(
                    conn,
                    tenant_id=auth.tenant_id,
                    blob_sha256=version_row["blob_sha256"],
                    fallback_metadata=cur_props,
                )
        properties = body["properties"] if "properties" in body else cur_props
        markdown = body["markdown"] if "markdown" in body else cur_md
        _commit_context_document(
            conn,
            tenant_id=auth.tenant_id,
            context_id=context_id,
            markdown=str(markdown),
            properties=properties,
            actor_type="human",
            actor_id=auth.actor_id,
            change_summary=body.get("change_summary") or "",
        )

    return get_context_detail(conn, auth=auth, context_id=context_id)


def delete_context(conn, *, auth: AuthContext, context_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, department, path, node_kind
            from contexts
            where tenant_id = %s and id = %s and not is_archived
            for update
            """,
            (auth.tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"context not found: {context_id}")

    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "admin")

    for agent_id in _agents_linked_to_context(
        conn, tenant_id=auth.tenant_id, context_id=context_id
    ):
        _mint_agent_version_context_membership(
            conn,
            tenant_id=auth.tenant_id,
            agent_id=agent_id,
            context_id=context_id,
            context_path=row["path"],
            should_write=False,
            should_read=False,
            created_by=auth.actor_id,
        )

    recompute_agent_dependencies(conn, tenant_id=auth.tenant_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            update contexts
            set is_archived = true, is_enabled = false, updated_at = now()
            where tenant_id = %s and (id = %s or parent_context_id = %s)
            """,
            (auth.tenant_id, context_id, context_id),
        )
        cur.execute(
            """
            delete from graph_edge_routes
            where tenant_id = %s and (source_node_id = %s or target_node_id = %s)
            """,
            (auth.tenant_id, context_id, context_id),
        )
        cur.execute(
            "delete from graph_node_positions where tenant_id = %s and node_id = %s",
            (auth.tenant_id, context_id),
        )

    return {"ok": True, "deleted_context_id": str(context_id)}


def list_context_versions(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
) -> list[dict[str, Any]]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "view")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, version_num, parent_version_id, reverted_to_version_id, blob_sha256,
                   actor_type, actor_id, agent_version_id, run_id, change_summary,
                   reviewed_at, reviewed_by, created_at
            from context_versions
            where tenant_id = %s and context_id = %s
            order by version_num desc
            """,
            (auth.tenant_id, context_id),
        )
        rows = cur.fetchall()

    current_version_id = row.get("current_version_id")
    return [
        {
            "id": str(v["id"]),
            "version_num": v["version_num"],
            "is_current": v["id"] == current_version_id,
            "parent_version_id": str(v["parent_version_id"])
            if v.get("parent_version_id")
            else None,
            "reverted_to_version_id": str(v["reverted_to_version_id"])
            if v.get("reverted_to_version_id")
            else None,
            "blob_sha256": v["blob_sha256"],
            "actor_type": v["actor_type"],
            "actor_id": v["actor_id"],
            "agent_version_id": str(v["agent_version_id"])
            if v.get("agent_version_id")
            else None,
            "run_id": str(v["run_id"]) if v.get("run_id") else None,
            "change_summary": v["change_summary"],
            "reviewed_at": _iso(v.get("reviewed_at")),
            "reviewed_by": v.get("reviewed_by"),
            "created_at": _iso(v["created_at"]),
        }
        for v in rows
    ]


def create_context_version(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "edit")

    if row["node_kind"] == "collection":
        raise NodeValidationError("collection containers do not have versions")

    version_id = _commit_context_document(
        conn,
        tenant_id=auth.tenant_id,
        context_id=context_id,
        markdown=str(body.get("markdown") or ""),
        properties=body.get("properties"),
        actor_type=str(body.get("actor_type") or "human"),
        actor_id=str(body.get("actor_id") or auth.actor_id),
        change_summary=str(body.get("change_summary") or ""),
    )

    with conn.cursor() as cur:
        cur.execute(
            "select version_num from context_versions where id = %s",
            (version_id,),
        )
        version_num = int(cur.fetchone()["version_num"])

    sme.sync_context_sme_flag(
        conn,
        tenant_id=auth.tenant_id,
        context_id=context_id,
        latest_markdown=str(body.get("markdown") or ""),
    )

    return {
        "context_id": str(context_id),
        "context_version_id": str(version_id),
        "version_num": version_num,
    }


def get_context_version_detail(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    version_id: UUID,
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "view")

    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from context_versions
            where tenant_id = %s and context_id = %s and id = %s
            """,
            (auth.tenant_id, context_id, version_id),
        )
        version = cur.fetchone()
    if not version:
        raise NodeNotFoundError(f"context version not found: {version_id}")

    properties, markdown = _read_context_blob_properties_markdown(
        conn,
        tenant_id=auth.tenant_id,
        blob_sha256=version["blob_sha256"],
        fallback_metadata=dict(row["metadata"] or {}),
    )

    with conn.cursor() as cur:
        cur.execute(
            """
            select vs.source_version_id, cv.context_id, c.path, c.title, cv.version_num
            from version_sources vs
            join context_versions cv on cv.id = vs.source_version_id
            join contexts c on c.id = cv.context_id and c.tenant_id = cv.tenant_id
            where vs.tenant_id = %s and vs.context_version_id = %s
            order by c.path
            """,
            (auth.tenant_id, version_id),
        )
        source_rows = cur.fetchall()
        cur.execute(
            """
            select id, source_version_id, source_chunk_id, quote, note, created_at
            from version_citations
            where tenant_id = %s and context_version_id = %s
            order by created_at
            """,
            (auth.tenant_id, version_id),
        )
        citation_rows = cur.fetchall()

    current_version_id = row.get("current_version_id")
    return {
        "id": str(version["id"]),
        "context_id": str(context_id),
        "version_num": version["version_num"],
        "is_current": version["id"] == current_version_id,
        "parent_version_id": str(version["parent_version_id"])
        if version.get("parent_version_id")
        else None,
        "reverted_to_version_id": str(version["reverted_to_version_id"])
        if version.get("reverted_to_version_id")
        else None,
        "actor_type": version["actor_type"],
        "actor_id": version["actor_id"],
        "agent_version_id": str(version["agent_version_id"])
        if version.get("agent_version_id")
        else None,
        "run_id": str(version["run_id"]) if version.get("run_id") else None,
        "change_summary": version["change_summary"],
        "reviewed_at": _iso(version.get("reviewed_at")),
        "reviewed_by": version.get("reviewed_by"),
        "created_at": _iso(version["created_at"]),
        "properties": properties,
        "markdown": markdown,
        "sources": [
            {
                "source_version_id": str(src["source_version_id"]),
                "context_id": str(src["context_id"]),
                "path": src["path"],
                "title": src["title"],
                "version_num": src["version_num"],
            }
            for src in source_rows
        ],
        "citations": [
            {
                "id": str(cite["id"]),
                "source_version_id": str(cite["source_version_id"]),
                "source_chunk_id": str(cite["source_chunk_id"])
                if cite.get("source_chunk_id")
                else None,
                "quote": cite.get("quote"),
                "note": cite.get("note"),
                "created_at": _iso(cite["created_at"]),
            }
            for cite in citation_rows
        ],
    }


def revert_context_version(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    version_id: UUID,
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, "edit")

    with conn.cursor() as cur:
        cur.execute(
            """
            select version_num, blob_sha256
            from context_versions
            where tenant_id = %s and context_id = %s and id = %s
            """,
            (auth.tenant_id, context_id, version_id),
        )
        target = cur.fetchone()
    if not target:
        raise NodeNotFoundError(f"context version not found: {version_id}")

    properties, markdown = _read_context_blob_properties_markdown(
        conn,
        tenant_id=auth.tenant_id,
        blob_sha256=target["blob_sha256"],
        fallback_metadata=dict(row["metadata"] or {}),
    )
    new_version_id = _commit_context_document(
        conn,
        tenant_id=auth.tenant_id,
        context_id=context_id,
        markdown=markdown,
        properties=properties,
        replace_metadata=True,
        reverted_to_version_id=version_id,
        change_summary=f"Reverted to version {target['version_num']}",
        actor_type="human",
        actor_id=auth.actor_id,
    )
    with conn.cursor() as cur:
        cur.execute(
            "select version_num from context_versions where id = %s",
            (new_version_id,),
        )
        new_version_num = int(cur.fetchone()["version_num"])

    return {
        "context_id": str(context_id),
        "context_version_id": str(new_version_id),
        "reverted_to_version_id": str(version_id),
        "version_num": new_version_num,
    }


def list_collection_children(
    conn,
    *,
    auth: AuthContext,
    collection_id: UUID,
) -> list[dict[str, Any]]:
    collection = _fetch_context_row(
        conn, tenant_id=auth.tenant_id, context_id=collection_id
    )
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=collection["department"],
        context_id=collection_id,
    )
    require_permission(effective, "view")

    with conn.cursor() as cur:
        cur.execute(
            """
            select id, path, title, description, metadata, schema_ref,
                   current_version_id, created_at, updated_at
            from contexts
            where tenant_id = %s and parent_context_id = %s and not is_archived
            order by updated_at desc, created_at desc
            """,
            (auth.tenant_id, collection_id),
        )
        rows = cur.fetchall()

    return [
        {
            "id": str(child["id"]),
            "path": child["path"],
            "title": child["title"],
            "description": child.get("description") or "",
            "properties": dict(child["metadata"] or {}),
            "metadata": dict(child["metadata"] or {}),
            "schema_ref": child.get("schema_ref"),
            "current_version_id": str(child["current_version_id"])
            if child.get("current_version_id")
            else None,
            "created_at": _iso(child["created_at"]),
            "updated_at": _iso(child["updated_at"]),
        }
        for child in rows
    ]


def upsert_collection_child(
    conn,
    *,
    auth: AuthContext,
    collection_id: UUID,
    body: dict[str, Any],
) -> dict[str, Any]:
    collection = _fetch_context_row(
        conn, tenant_id=auth.tenant_id, context_id=collection_id
    )
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=collection["department"],
        context_id=collection_id,
    )
    require_permission(effective, "edit")
    if collection["node_kind"] != "collection":
        raise NodeValidationError("parent context must be a collection")

    explicit_path = body.get("path")
    key = body.get("key") or body.get("slug")
    if not key and not explicit_path:
        key = _slugify(str(body.get("title") or "item"))
    elif not key and explicit_path:
        key = explicit_path.rstrip("/").split("/")[-1]

    child_path = explicit_path or f"{collection['path'].rstrip('/')}/{key}"
    title = str(body.get("title") or key.replace("-", " ").title())
    properties = body.get("properties")
    markdown = str(body.get("markdown") or f"# {title}\n")
    change_summary = str(body.get("change_summary") or "Initial version")

    if collection["collection_mode"] == "append_only":
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (auth.tenant_id, child_path),
            )
            existing = cur.fetchone()
        if existing:
            if body.get("key") or body.get("slug") or body.get("path"):
                raise NodeConflictError(
                    "append_only collection cannot overwrite existing item key",
                )
            child_path = f"{collection['path'].rstrip('/')}/{key}-{str(uuid7())[:8]}"
        child_id, _ = commit.create_collection_child_document(
            conn,
            tenant_id=auth.tenant_id,
            parent_collection_id=collection_id,
            path=child_path,
            title=title,
            description=str(body.get("description") or ""),
            markdown=markdown,
            properties=properties,
            actor_type="human",
            actor_id=auth.actor_id,
            change_summary=change_summary,
            schema_ref=body.get("schema_ref") or collection.get("schema_ref"),
        )
        sme.sync_context_sme_flag(
            conn,
            tenant_id=auth.tenant_id,
            context_id=collection_id,
            latest_markdown=str(body.get("markdown") or ""),
        )
        return get_context_detail(conn, auth=auth, context_id=child_id)

    existing_child_id: UUID | None = None
    body_id = body.get("id")
    with conn.cursor() as cur:
        if body_id is not None:
            cur.execute(
                """
                select id from contexts
                where tenant_id = %s and parent_context_id = %s and id = %s and not is_archived
                """,
                (auth.tenant_id, collection_id, UUID(str(body_id))),
            )
            row = cur.fetchone()
            if row:
                existing_child_id = row["id"]
        if existing_child_id is None:
            cur.execute(
                """
                select id from contexts
                where tenant_id = %s and parent_context_id = %s and path = %s and not is_archived
                """,
                (auth.tenant_id, collection_id, child_path),
            )
            row = cur.fetchone()
            if row:
                existing_child_id = row["id"]

    if existing_child_id is not None:
        _commit_context_document(
            conn,
            tenant_id=auth.tenant_id,
            context_id=existing_child_id,
            markdown=markdown,
            properties=properties,
            replace_metadata=True,
            actor_type="human",
            actor_id=auth.actor_id,
            change_summary=change_summary,
        )
        if body.get("description") is not None or body.get("title") is not None:
            updates: list[str] = []
            params: list[Any] = []
            if body.get("title") is not None:
                updates.append("title = %s")
                params.append(body["title"])
            if body.get("description") is not None:
                updates.append("description = %s")
                params.append(body["description"])
            if updates:
                updates.append("updated_at = now()")
                params.extend([auth.tenant_id, existing_child_id])
                with conn.cursor() as cur:
                    cur.execute(
                        f"update contexts set {', '.join(updates)} where tenant_id = %s and id = %s",
                        params,
                    )
        sme.sync_context_sme_flag(
            conn,
            tenant_id=auth.tenant_id,
            context_id=collection_id,
            latest_markdown=str(body.get("markdown") or ""),
        )
        return get_context_detail(conn, auth=auth, context_id=existing_child_id)

    child_id, _ = commit.create_collection_child_document(
        conn,
        tenant_id=auth.tenant_id,
        parent_collection_id=collection_id,
        path=child_path,
        title=title,
        description=str(body.get("description") or ""),
        markdown=markdown,
        properties=properties,
        actor_type="human",
        actor_id=auth.actor_id,
        change_summary=change_summary,
        schema_ref=body.get("schema_ref") or collection.get("schema_ref"),
    )
    sme.sync_context_sme_flag(
        conn,
        tenant_id=auth.tenant_id,
        context_id=collection_id,
        latest_markdown=str(body.get("markdown") or ""),
    )
    return get_context_detail(conn, auth=auth, context_id=child_id)