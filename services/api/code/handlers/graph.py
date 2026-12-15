"""Provisional org graph read and layout persistence."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from aiorg import db
from aiorg.auth import AuthContext, get_auth_context
from aiorg.nodes import (
    has_min_permission,
    resolve_agent_display_status,
    resolve_all_node_permissions,
    resolve_connector_type_for_version,
    resolve_node_permission,
)

router = APIRouter(tags=["graph"])


class PositionUpdate(BaseModel):
    node_type: Literal["context", "agent"]
    node_id: UUID
    x: float
    y: float


class PositionsUpdate(BaseModel):
    positions: list[PositionUpdate] = Field(min_length=1)


class RoutePoint(BaseModel):
    x: float
    y: float


class EdgeRouteUpdate(BaseModel):
    source: UUID
    target: UUID
    points: list[RoutePoint] = Field(max_length=80)


class EdgeRoutesUpdate(BaseModel):
    routes: list[EdgeRouteUpdate] = Field(min_length=1)


def _kind_for_agent(executor_kind: str) -> str:
    if executor_kind == "python_connector":
        return "connector"
    if executor_kind == "specialist":
        return "agent-specialist"
    return "agent-llm"


def _require_graph_node_view(
    conn: Any,
    *,
    auth: AuthContext,
    node_id: UUID,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select department from contexts where tenant_id = %s and id = %s",
            (auth.tenant_id, node_id),
        )
        row = cur.fetchone()
        if row:
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=row["department"],
                context_id=node_id,
            )
        else:
            cur.execute(
                "select department from agents where tenant_id = %s and id = %s",
                (auth.tenant_id, node_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="graph node not found")
            effective = resolve_node_permission(
                conn,
                auth=auth,
                department=row["department"],
                agent_id=node_id,
            )
    if not has_min_permission(effective, "view"):
        raise HTTPException(status_code=403, detail="insufficient permission")


@router.get("/v1/graph")
def get_graph(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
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
            context_flag_counts = {
                row["context_id"]: row["n"] for row in cur.fetchall()
            }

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
            latest_run_status = {
                row["agent_id"]: row["status"] for row in cur.fetchall()
            }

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


@router.put("/v1/graph/positions")
def put_graph_positions(
    body: PositionsUpdate,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            for position in body.positions:
                if position.node_type == "context":
                    cur.execute(
                        "select id from contexts where tenant_id = %s and id = %s",
                        (auth.tenant_id, position.node_id),
                    )
                else:
                    cur.execute(
                        "select id from agents where tenant_id = %s and id = %s",
                        (auth.tenant_id, position.node_id),
                    )
                if not cur.fetchone():
                    raise HTTPException(status_code=404, detail="graph node not found")
                _require_graph_node_view(conn, auth=auth, node_id=position.node_id)
                cur.execute(
                    """
                    insert into graph_node_positions (
                      tenant_id, layout_name, node_type, node_id, x, y
                    ) values (%s, 'default', %s, %s, %s, %s)
                    on conflict (tenant_id, layout_name, node_type, node_id)
                    do update set x = excluded.x, y = excluded.y, updated_at = now()
                    """,
                    (
                        auth.tenant_id,
                        position.node_type,
                        position.node_id,
                        position.x,
                        position.y,
                    ),
                )
    return {"ok": True, "updated": len(body.positions)}


def _graph_node_exists(cur: Any, tenant_id: UUID, node_id: UUID) -> bool:
    cur.execute(
        "select id from contexts where tenant_id = %s and id = %s",
        (tenant_id, node_id),
    )
    if cur.fetchone():
        return True
    cur.execute(
        "select id from agents where tenant_id = %s and id = %s",
        (tenant_id, node_id),
    )
    return cur.fetchone() is not None


@router.put("/v1/graph/routes")
def put_graph_routes(
    body: EdgeRoutesUpdate,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            for route in body.routes:
                if route.source == route.target:
                    raise HTTPException(status_code=400, detail="route endpoints must differ")
                if not _graph_node_exists(cur, auth.tenant_id, route.source) or not _graph_node_exists(
                    cur, auth.tenant_id, route.target
                ):
                    raise HTTPException(status_code=404, detail="graph node not found")
                _require_graph_node_view(conn, auth=auth, node_id=route.source)
                _require_graph_node_view(conn, auth=auth, node_id=route.target)
                points = [{"x": point.x, "y": point.y} for point in route.points]
                if not points:
                    cur.execute(
                        """
                        delete from graph_edge_routes
                        where tenant_id = %s
                          and layout_name = 'default'
                          and source_node_id = %s
                          and target_node_id = %s
                        """,
                        (auth.tenant_id, route.source, route.target),
                    )
                    continue
                cur.execute(
                    """
                    insert into graph_edge_routes (
                      tenant_id, layout_name, source_node_id, target_node_id, points
                    ) values (%s, 'default', %s, %s, %s)
                    on conflict (tenant_id, layout_name, source_node_id, target_node_id)
                    do update set points = excluded.points, updated_at = now()
                    """,
                    (
                        auth.tenant_id,
                        route.source,
                        route.target,
                        db.jsonb(points),
                    ),
                )
    return {"ok": True, "updated": len(body.routes)}
