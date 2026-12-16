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
        return get_org_graph(conn, auth=auth)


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
