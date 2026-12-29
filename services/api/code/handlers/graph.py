"""Provisional org graph read and layout persistence."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from aiorg import db
from aiorg.auth import AuthContext, get_auth_context
from aiorg.nodes import (
    get_org_graph,
    has_min_permission,
    resolve_all_node_permissions,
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


def _load_and_authorize_graph_nodes(
    conn: Any,
    *,
    auth: AuthContext,
    context_ids: set[UUID],
    agent_ids: set[UUID],
    unknown_ids: set[UUID] | None = None,
) -> None:
    unknown = unknown_ids or set()
    contexts_by_id: dict[UUID, dict[str, Any]] = {}
    agents_by_id: dict[UUID, dict[str, Any]] = {}
    context_query_ids = context_ids | unknown
    agent_query_ids = agent_ids | unknown

    with conn.cursor() as cur:
        if context_query_ids:
            cur.execute(
                "select id, department from contexts where tenant_id = %s and id = any(%s)",
                (auth.tenant_id, list(context_query_ids)),
            )
            for row in cur.fetchall():
                contexts_by_id[row["id"]] = row
        if agent_query_ids:
            cur.execute(
                "select id, department from agents where tenant_id = %s and id = any(%s)",
                (auth.tenant_id, list(agent_query_ids)),
            )
            for row in cur.fetchall():
                agents_by_id[row["id"]] = row

    for node_id in context_ids:
        if node_id not in contexts_by_id:
            raise HTTPException(status_code=404, detail="graph node not found")
    for node_id in agent_ids:
        if node_id not in agents_by_id:
            raise HTTPException(status_code=404, detail="graph node not found")
    for node_id in unknown:
        if node_id not in contexts_by_id and node_id not in agents_by_id:
            raise HTTPException(status_code=404, detail="graph node not found")

    context_perms, agent_perms = resolve_all_node_permissions(
        conn,
        auth=auth,
        contexts=list(contexts_by_id.values()),
        agents=list(agents_by_id.values()),
    )

    for node_id in context_ids:
        if not has_min_permission(context_perms[node_id], "view"):
            raise HTTPException(status_code=403, detail="insufficient permission")
    for node_id in agent_ids:
        if not has_min_permission(agent_perms[node_id], "view"):
            raise HTTPException(status_code=403, detail="insufficient permission")
    for node_id in unknown:
        if node_id in contexts_by_id:
            effective = context_perms[node_id]
        else:
            effective = agent_perms[node_id]
        if not has_min_permission(effective, "view"):
            raise HTTPException(status_code=403, detail="insufficient permission")


@router.get("/v1/graph")
def get_graph(auth: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    with db.connect(tenant_id=auth.tenant_id) as conn:
        return get_org_graph(conn, auth=auth)


@router.put("/v1/graph/positions")
def put_graph_positions(
    body: PositionsUpdate,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    context_ids = {p.node_id for p in body.positions if p.node_type == "context"}
    agent_ids = {p.node_id for p in body.positions if p.node_type == "agent"}
    deduped_by_key: dict[tuple[str, UUID], PositionUpdate] = {}
    for position in body.positions:
        deduped_by_key[(position.node_type, position.node_id)] = position
    deduped_positions = list(deduped_by_key.values())

    with db.connect(tenant_id=auth.tenant_id) as conn:
        _load_and_authorize_graph_nodes(
            conn,
            auth=auth,
            context_ids=context_ids,
            agent_ids=agent_ids,
        )
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into graph_node_positions (
                  tenant_id, layout_name, node_type, node_id, x, y
                )
                select %s::uuid, 'default', u.node_type, u.node_id, u.x, u.y
                from jsonb_to_recordset(%s::jsonb) as u(
                  node_type text,
                  node_id uuid,
                  x double precision,
                  y double precision
                )
                on conflict (tenant_id, layout_name, node_type, node_id)
                do update set x = excluded.x, y = excluded.y, updated_at = now()
                """,
                (
                    auth.tenant_id,
                    db.jsonb(
                        [
                            {
                                "node_type": p.node_type,
                                "node_id": str(p.node_id),
                                "x": float(p.x),
                                "y": float(p.y),
                            }
                            for p in deduped_positions
                        ]
                    ),
                ),
            )
    return {"ok": True, "updated": len(body.positions)}


@router.put("/v1/graph/routes")
def put_graph_routes(
    body: EdgeRoutesUpdate,
    auth: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    for route in body.routes:
        if route.source == route.target:
            raise HTTPException(status_code=400, detail="route endpoints must differ")

    all_endpoint_ids = {r.source for r in body.routes} | {r.target for r in body.routes}
    deduped_by_key: dict[tuple[UUID, UUID], EdgeRouteUpdate] = {}
    for route in body.routes:
        deduped_by_key[(route.source, route.target)] = route
    deduped_routes = list(deduped_by_key.values())
    to_delete = [r for r in deduped_routes if not r.points]
    to_upsert = [r for r in deduped_routes if r.points]

    with db.connect(tenant_id=auth.tenant_id) as conn:
        _load_and_authorize_graph_nodes(
            conn,
            auth=auth,
            context_ids=set(),
            agent_ids=set(),
            unknown_ids=all_endpoint_ids,
        )
        with conn.cursor() as cur:
            if to_delete:
                cur.execute(
                    """
                    delete from graph_edge_routes g
                    using jsonb_to_recordset(%s::jsonb) as u(
                      source_node_id uuid,
                      target_node_id uuid
                    )
                    where g.tenant_id = %s
                      and g.layout_name = 'default'
                      and g.source_node_id = u.source_node_id
                      and g.target_node_id = u.target_node_id
                    """,
                    (
                        db.jsonb(
                            [
                                {
                                    "source_node_id": str(r.source),
                                    "target_node_id": str(r.target),
                                }
                                for r in to_delete
                            ]
                        ),
                        auth.tenant_id,
                    ),
                )
            if to_upsert:
                cur.execute(
                    """
                    insert into graph_edge_routes (
                      tenant_id, layout_name, source_node_id, target_node_id, points
                    )
                    select %s::uuid, 'default', u.source_node_id, u.target_node_id, u.points
                    from jsonb_to_recordset(%s::jsonb) as u(
                      source_node_id uuid,
                      target_node_id uuid,
                      points jsonb
                    )
                    on conflict (tenant_id, layout_name, source_node_id, target_node_id)
                    do update set points = excluded.points, updated_at = now()
                    """,
                    (
                        auth.tenant_id,
                        db.jsonb(
                            [
                                {
                                    "source_node_id": str(r.source),
                                    "target_node_id": str(r.target),
                                    "points": [{"x": point.x, "y": point.y} for point in r.points],
                                }
                                for r in to_upsert
                            ]
                        ),
                    ),
                )
    return {"ok": True, "updated": len(body.routes)}
