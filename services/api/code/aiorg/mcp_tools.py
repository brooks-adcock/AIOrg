"""MCP tool registry: read/query tools, dispatch, and usage metering."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

import psycopg

from aiorg import access_tokens, crm, db, nodes, reports, secrets, supervisor
from aiorg.auth import AuthContext
from aiorg.jsonutil import jsonable
from aiorg.metering import UsageEvent, usage_meter
from aiorg import commit as commit_mod
from aiorg.nodes import (
    NodeNotFoundError,
    NodePermissionError,
    has_min_permission,
    require_permission,
    resolve_node_permission,
)

AssessmentLevel = Literal["solid", "good", "neutral", "worried", "terrified"]
_ASSESSMENT_RANK: dict[str, int] = {
    "neutral": 0,
    "good": 1,
    "solid": 2,
    "worried": 3,
    "terrified": 4,
}
_SECRET_PATTERNS = (
    re.compile(r"sk-ant-"),
    re.compile(r"sk-proj-"),
    re.compile(r"AIza"),
    re.compile(r"aiorg_pat_"),
    re.compile(r"AKIA"),
)
_STATEFUL_ENTITY_TOKENS = (
    "account",
    "opportunity",
    "contact",
    "call notes",
    "issue",
    "gap",
)

ToolMode = Literal["read", "write"]
Handler = Callable[[Any, AuthContext, dict[str, Any]], dict[str, Any]]

_REPORT_SLUGS = (
    "pipeline-forecast",
    "upcoming-renewals",
    "revenue-impact",
    "account-health",
    "pricing-insights",
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    mode: ToolMode
    input_schema: dict[str, Any]
    handler: Handler


WRITE_TOOLS: dict[str, ToolSpec] = {}

READ_TOOLS: dict[str, ToolSpec] = {}


def ALL_TOOLS() -> dict[str, ToolSpec]:
    return {**READ_TOOLS, **WRITE_TOOLS}


def _clamp_int(value: Any, *, default: int, min_val: int, max_val: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(min_val, min(max_val, n))


def _parse_uuid(value: str | None, *, field: str) -> UUID:
    if not value or not str(value).strip():
        raise ValueError(f"{field} is required")
    try:
        return UUID(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"invalid {field}: {value}") from exc


def _optional_uuid(value: Any) -> UUID | None:
    if value is None or value == "":
        return None
    return _parse_uuid(str(value), field="uuid")


def _permission_error(exc: BaseException) -> PermissionError:
    if isinstance(exc, PermissionError):
        return exc
    if isinstance(exc, NodePermissionError):
        return PermissionError(str(exc))
    return PermissionError(str(exc))


def _has_explicit_context_override(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    group_ids: tuple[UUID, ...],
) -> bool:
    if not group_ids:
        return False
    with conn.cursor() as cur:
        cur.execute(
            """
            select 1 from rbac_node_permissions
            where tenant_id = %s and context_id = %s and group_id = any(%s)
            limit 1
            """,
            (tenant_id, context_id, list(group_ids)),
        )
        return cur.fetchone() is not None


def _load_context_department(conn, *, tenant_id: UUID, context_id: UUID) -> str:
    with conn.cursor() as cur:
        cur.execute(
            "select department from contexts where tenant_id = %s and id = %s",
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"context not found: {context_id}")
    return row["department"]


def _effective_context_permission(conn, *, auth: AuthContext, row: dict[str, Any]) -> str:
    context_id = row["id"]
    department = row["department"]
    if _has_explicit_context_override(
        conn,
        tenant_id=auth.tenant_id,
        context_id=context_id,
        group_ids=auth.group_ids,
    ):
        return nodes.resolve_node_permission(
            conn,
            auth=auth,
            department=department,
            context_id=context_id,
        )
    parent_id = row.get("parent_context_id")
    if parent_id:
        parent_department = _load_context_department(
            conn, tenant_id=auth.tenant_id, context_id=parent_id
        )
        return nodes.resolve_node_permission(
            conn,
            auth=auth,
            department=parent_department,
            context_id=parent_id,
        )
    return nodes.resolve_node_permission(
        conn,
        auth=auth,
        department=department,
        context_id=context_id,
    )


def _snippet(text: str | None, query: str, *, max_len: int = 240) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if not query.strip():
        return raw[:max_len] + ("…" if len(raw) > max_len else "")
    lower = raw.lower()
    q = query.strip().lower()
    idx = lower.find(q)
    if idx < 0:
        return raw[:max_len] + ("…" if len(raw) > max_len else "")
    start = max(0, idx - 60)
    end = min(len(raw), idx + len(q) + 120)
    piece = raw[start:end]
    if start > 0:
        piece = "…" + piece
    if end < len(raw):
        piece = piece + "…"
    return piece


def _filter_org_graph(
    payload: dict[str, Any],
    *,
    department: str | None,
    node_type: str | None,
    kind: str | None,
    include_edges: bool,
) -> dict[str, Any]:
    nodes_out = list(payload.get("nodes") or [])
    if department:
        nodes_out = [n for n in nodes_out if n.get("department") == department]
    if node_type == "agent":
        nodes_out = [n for n in nodes_out if n.get("node_type") == "agent"]
    elif node_type == "context":
        nodes_out = [n for n in nodes_out if n.get("node_type") == "context"]
    if kind:
        nodes_out = [n for n in nodes_out if n.get("kind") == kind]

    node_ids = {str(n.get("id")) for n in nodes_out if n.get("id")}
    edges_out: list[dict[str, Any]] = []
    if include_edges:
        for edge in payload.get("edges") or []:
            src = str(edge.get("source"))
            tgt = str(edge.get("target"))
            if src in node_ids and tgt in node_ids:
                edges_out.append(edge)

    return {
        "nodes": nodes_out,
        "edges": edges_out,
        "counts": {"nodes": len(nodes_out), "edges": len(edges_out)},
    }


def _handle_get_org_graph(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    payload = nodes.get_org_graph(conn, auth=auth)
    return _filter_org_graph(
        payload,
        department=arguments.get("department"),
        node_type=arguments.get("node_type"),
        kind=arguments.get("kind"),
        include_edges=bool(arguments.get("include_edges", True)),
    )


def _handle_search_contexts(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    query = str(arguments.get("query") or "")
    department = arguments.get("department")
    node_kind = arguments.get("node_kind")
    parent_context_id = _optional_uuid(arguments.get("parent_context_id"))
    limit = _clamp_int(arguments.get("limit"), default=20, min_val=1, max_val=50)

    pattern = f"%{query}%" if query.strip() else None
    fetch_limit = min(limit * 5, 250)

    clauses = [
        "c.tenant_id = %s",
        "not c.is_archived",
    ]
    params: list[Any] = [auth.tenant_id]

    if department:
        clauses.append("c.department = %s")
        params.append(department)
    if node_kind:
        clauses.append("c.node_kind = %s")
        params.append(node_kind)
    if parent_context_id:
        clauses.append("c.parent_context_id = %s")
        params.append(parent_context_id)

    if pattern:
        clauses.append(
            """(
              c.title ilike %s
              or c.path ilike %s
              or coalesce(c.description, '') ilike %s
              or exists (
                select 1 from context_chunks cc
                where cc.tenant_id = c.tenant_id
                  and cc.context_id = c.id
                  and cc.content ilike %s
              )
            )"""
        )
        params.extend([pattern, pattern, pattern, pattern])

    sql = f"""
        select c.id, c.title, c.path, c.node_kind, c.department, c.parent_context_id,
               c.schema_ref, c.description
        from contexts c
        where {' and '.join(clauses)}
        order by c.updated_at desc nulls last, c.path
        limit %s
    """
    params.append(fetch_limit)

    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        effective = _effective_context_permission(conn, auth=auth, row=row)
        if not has_min_permission(effective, "view"):
            continue
        desc = row.get("description") or ""
        items.append(
            {
                "id": str(row["id"]),
                "title": row["title"],
                "path": row["path"],
                "node_kind": row["node_kind"],
                "department": row["department"],
                "parent_context_id": str(row["parent_context_id"])
                if row.get("parent_context_id")
                else None,
                "schema_ref": row.get("schema_ref"),
                "description": desc,
                "effective_permission": effective,
                "snippet": _snippet(desc, query),
            }
        )
        if len(items) >= limit:
            break

    return {"items": items, "total": len(items)}


def _resolve_context_ids(
    conn,
    *,
    tenant_id: UUID,
    context_id: str | None,
    context_ids: list[str] | None,
    path: str | None,
    paths: list[str] | None,
) -> tuple[list[UUID], bool]:
    batch = bool(context_ids or paths)
    if batch:
        ids: list[UUID] = []
        if context_ids:
            ids.extend(_parse_uuid(str(x), field="context_id") for x in context_ids)
        if paths:
            for p in paths:
                with conn.cursor() as cur:
                    cur.execute(
                        "select id from contexts where tenant_id = %s and path = %s",
                        (tenant_id, str(p).strip()),
                    )
                    row = cur.fetchone()
                if not row:
                    raise NodeNotFoundError(f"context not found for path: {p}")
                ids.append(row["id"])
        return ids, True

    if context_id:
        return [_parse_uuid(context_id, field="context_id")], False
    if path:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (tenant_id, str(path).strip()),
            )
            row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"context not found for path: {path}")
        return [row["id"]], False

    raise ValueError("context_id, path, context_ids, or paths is required")


def _version_id_for_num(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    version_num: int,
) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from context_versions
            where tenant_id = %s and context_id = %s and version_num = %s
            """,
            (tenant_id, context_id, version_num),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(
            f"context version not found: context={context_id} version_num={version_num}"
        )
    return row["id"]


def _fetch_entity_links(conn, *, tenant_id: UUID, context_id: UUID) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from context_entity_links
            where tenant_id = %s
              and (source_context_id = %s or entity_context_id = %s)
            order by created_at desc
            """,
            (tenant_id, context_id, context_id),
        )
        rows = cur.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = jsonable(dict(row))
        item["id"] = str(row["id"])
        item["source_context_id"] = str(row["source_context_id"])
        item["entity_context_id"] = str(row["entity_context_id"])
        if row.get("source_version_id"):
            item["source_version_id"] = str(row["source_version_id"])
        out.append(item)
    return out


def _fetch_lineage(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    version_num: int | None,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        if version_num is not None:
            cur.execute(
                """
                select id, run_id
                from context_versions
                where tenant_id = %s and context_id = %s and version_num = %s
                """,
                (auth.tenant_id, context_id, version_num),
            )
        else:
            cur.execute(
                """
                select cv.id, cv.run_id
                from contexts c
                join context_versions cv
                  on cv.id = c.current_version_id
                 and cv.tenant_id = c.tenant_id
                where c.tenant_id = %s and c.id = %s
                """,
                (auth.tenant_id, context_id),
            )
        version_row = cur.fetchone()
        if not version_row:
            return {"sources": [], "agent_runs": []}
        version_id = version_row["id"]
        run_id = version_row.get("run_id")

        cur.execute(
            """
            select vs.source_version_id, cv.context_id, c.path, c.title, c.department,
                   cv.version_num, cv.run_id
            from version_sources vs
            join context_versions cv on cv.id = vs.source_version_id
            join contexts c on c.id = cv.context_id and c.tenant_id = cv.tenant_id
            where vs.tenant_id = %s and vs.context_version_id = %s
            order by c.path
            """,
            (auth.tenant_id, version_id),
        )
        source_rows = cur.fetchall()

    sources: list[dict[str, Any]] = []
    for src in source_rows:
        effective = nodes.resolve_node_permission(
            conn,
            auth=auth,
            department=src["department"],
            context_id=src["context_id"],
        )
        if not has_min_permission(effective, "view"):
            continue
        sources.append(
            {
                "source_version_id": str(src["source_version_id"]),
                "context_id": str(src["context_id"]),
                "path": src["path"],
                "title": src["title"],
                "version_num": src["version_num"],
            }
        )

    agent_runs: list[dict[str, Any]] = []
    if run_id:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id, agent_id, agent_version_id, status, trigger_reason,
                       model, started_at, finished_at, created_at
                from agent_runs
                where tenant_id = %s and id = %s
                """,
                (auth.tenant_id, run_id),
            )
            run_row = cur.fetchone()
        if run_row:
            agent_runs.append(jsonable(dict(run_row)))
            agent_runs[0]["id"] = str(run_row["id"])

    return {"sources": sources, "agent_runs": agent_runs}


def _apply_context_include(
    detail: dict[str, Any],
    *,
    include: list[str] | None,
    extra: dict[str, Any],
) -> dict[str, Any]:
    if include is None:
        merged = dict(detail)
        merged.update(extra)
        return merged

    include_set = set(include)
    base = {
        "id": detail.get("id"),
        "node_type": detail.get("node_type"),
        "parent_context_id": detail.get("parent_context_id"),
        "node_kind": detail.get("node_kind"),
        "collection_mode": detail.get("collection_mode"),
        "path": detail.get("path"),
        "title": detail.get("title"),
        "description": detail.get("description"),
        "department": detail.get("department"),
        "is_enabled": detail.get("is_enabled"),
        "index_for_retrieval": detail.get("index_for_retrieval"),
        "schema_ref": detail.get("schema_ref"),
        "effective_permission": detail.get("effective_permission"),
        "access": detail.get("access"),
        "status": detail.get("status"),
    }
    out: dict[str, Any] = {k: v for k, v in base.items() if v is not None}

    if "content" in include_set:
        out["configure"] = detail.get("configure")
    if "versions" in include_set:
        out["versions"] = extra.get("versions") or detail.get("configure", {}).get("versions")
    if "lineage" in include_set:
        out["lineage"] = extra.get("lineage")
    if "children" in include_set:
        out["children"] = extra.get("children")
    if "entity_links" in include_set:
        out["entity_links"] = extra.get("entity_links")
    if "flags" in include_set:
        out["flags"] = detail.get("flags")
    if "connections" in include_set:
        out["connections"] = detail.get("connections")
    if "version" in extra:
        out["version"] = extra["version"]
    return out


def _load_one_context(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    arguments: dict[str, Any],
    batch: bool,
) -> dict[str, Any]:
    include = arguments.get("include")
    version_num = arguments.get("version_num")
    children_limit = _clamp_int(arguments.get("children_limit"), default=25, min_val=1, max_val=100)
    include_set = None if include is None else set(include)

    try:
        if version_num is not None and not batch:
            version_id = _version_id_for_num(
                conn,
                tenant_id=auth.tenant_id,
                context_id=context_id,
                version_num=int(version_num),
            )
            version_detail = nodes.get_context_version_detail(
                conn,
                auth=auth,
                context_id=context_id,
                version_id=version_id,
            )
            detail = nodes.get_context_detail(conn, auth=auth, context_id=context_id)
            extra: dict[str, Any] = {"version": version_detail}
            if include is None or (include_set and "versions" in include_set):
                extra["versions"] = nodes.list_context_versions(
                    conn, auth=auth, context_id=context_id
                )
            if include is None or (include_set and "lineage" in include_set):
                extra["lineage"] = _fetch_lineage(
                    conn, auth=auth, context_id=context_id, version_num=int(version_num)
                )
            if include is None or (include_set and "children" in include_set):
                if detail.get("node_kind") == "collection":
                    children = nodes.list_collection_children(
                        conn, auth=auth, collection_id=context_id
                    )
                    extra["children"] = children[:children_limit]
            if include is None or (include_set and "entity_links" in include_set):
                extra["entity_links"] = _fetch_entity_links(
                    conn, tenant_id=auth.tenant_id, context_id=context_id
                )
            return _apply_context_include(detail, include=include, extra=extra)

        detail = nodes.get_context_detail(conn, auth=auth, context_id=context_id)
        extra = {}
        if include is None or (include_set and "versions" in include_set):
            extra["versions"] = nodes.list_context_versions(conn, auth=auth, context_id=context_id)
        if include is None or (include_set and "lineage" in include_set):
            vnum = int(version_num) if version_num is not None else None
            extra["lineage"] = _fetch_lineage(
                conn, auth=auth, context_id=context_id, version_num=vnum
            )
        if include is None or (include_set and "children" in include_set):
            if detail.get("node_kind") == "collection":
                children = nodes.list_collection_children(
                    conn, auth=auth, collection_id=context_id
                )
                extra["children"] = children[:children_limit]
        if include is None or (include_set and "entity_links" in include_set):
            extra["entity_links"] = _fetch_entity_links(
                conn, tenant_id=auth.tenant_id, context_id=context_id
            )
        return _apply_context_include(detail, include=include, extra=extra)
    except NodePermissionError as exc:
        if batch:
            return {"id": str(context_id), "error": "forbidden"}
        raise _permission_error(exc) from exc
    except NodeNotFoundError as exc:
        if batch:
            return {"id": str(context_id), "error": "not_found"}
        raise LookupError(str(exc)) from exc


def _handle_get_context(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    ids, batch = _resolve_context_ids(
        conn,
        tenant_id=auth.tenant_id,
        context_id=arguments.get("context_id"),
        context_ids=arguments.get("context_ids"),
        path=arguments.get("path"),
        paths=arguments.get("paths"),
    )
    if arguments.get("version_num") is not None and (batch or len(ids) != 1):
        raise ValueError("version_num is only supported for a single context lookup")

    contexts_out = [
        _load_one_context(conn, auth=auth, context_id=cid, arguments=arguments, batch=batch)
        for cid in ids
    ]

    if not batch and len(contexts_out) == 1:
        return {"context": contexts_out[0], "contexts": contexts_out}
    return {
        "contexts": contexts_out,
        "context": contexts_out[0] if len(contexts_out) == 1 else None,
    }


def _handle_get_agent(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    agent_id_raw = arguments.get("agent_id")
    slug = arguments.get("slug")
    if not agent_id_raw and not slug:
        raise ValueError("agent_id or slug is required")

    if not agent_id_raw and slug:
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = %s",
                (auth.tenant_id, str(slug).strip()),
            )
            row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"agent not found for slug: {slug}")
        agent_id_raw = str(row["id"])

    agent_id = _parse_uuid(str(agent_id_raw), field="agent_id")
    try:
        detail = nodes.get_agent_detail(conn, auth=auth, agent_id=agent_id)
    except NodePermissionError as exc:
        raise _permission_error(exc) from exc
    except NodeNotFoundError as exc:
        raise LookupError(str(exc)) from exc

    include = arguments.get("include")
    if include is None:
        return {"agent": detail}

    include_set = set(include)
    agent_out: dict[str, Any] = {
        "id": detail["id"],
        "node_type": detail["node_type"],
        "slug": detail["slug"],
        "name": detail["name"],
        "description": detail.get("description"),
        "department": detail["department"],
        "kind": detail.get("kind"),
        "executor_kind": detail.get("executor_kind"),
        "is_enabled": detail.get("is_enabled"),
        "effective_permission": detail.get("effective_permission"),
        "access": detail.get("access"),
        "status": {"summary_status": detail.get("status", {}).get("summary_status")},
    }
    if "versions" in include_set:
        agent_out["versions"] = nodes.list_agent_versions(conn, auth=auth, agent_id=agent_id)
    if "runs" in include_set:
        agent_out["status"] = detail.get("status")
    if "connections" in include_set:
        agent_out["connections"] = detail.get("connections")
    if "flags" in include_set:
        agent_out["flags"] = detail.get("flags")
    return {"agent": agent_out}


def _crm_search_match(row: dict[str, Any], search: str) -> bool:
    if not search.strip():
        return True
    needle = search.strip().lower()
    for key in ("name", "full_name", "email", "domain", "title"):
        val = row.get(key)
        if val and needle in str(val).lower():
            return True
    return False


def _apply_limit(rows: list[Any], limit: int) -> list[Any]:
    return rows[:limit] if limit else rows


def _handle_query_crm(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    entity = str(arguments.get("entity") or "")
    if entity not in {"accounts", "opportunities", "contacts", "revenue_impact"}:
        raise ValueError("entity must be accounts, opportunities, contacts, or revenue_impact")

    limit = _clamp_int(arguments.get("limit"), default=50, min_val=1, max_val=50)
    search = str(arguments.get("search") or "")
    lifecycle_stage = arguments.get("lifecycle_stage")
    stage = arguments.get("stage")
    context_id = _optional_uuid(arguments.get("context_id"))
    account_context_id = _optional_uuid(arguments.get("account_context_id"))
    source_context_id = _optional_uuid(arguments.get("source_context_id"))

    if entity == "revenue_impact":
        crm.require_crm_permission(conn, auth=auth, collection="accounts", required="view")
        crm.require_crm_permission(conn, auth=auth, collection="opportunities", required="view")
        rows = crm.compute_revenue_impact(
            conn, tenant_id=auth.tenant_id, source_context_id=source_context_id
        )
        if search.strip():
            rows = [
                r
                for r in rows
                if search.lower() in (r.get("source_title") or "").lower()
                or search.lower() in (r.get("source_path") or "").lower()
            ]
        limited = _apply_limit(rows, limit)
        return {"entity": entity, "items": limited, "total": len(limited)}

    collection = "accounts" if entity == "contacts" else entity
    crm.require_crm_permission(conn, auth=auth, collection=collection, required="view")

    if entity == "accounts":
        if context_id:
            detail = crm.get_account_detail(
                conn, tenant_id=auth.tenant_id, context_id=context_id
            )
            if not detail:
                raise LookupError(f"account not found: {context_id}")
            return {"entity": entity, "data": detail}
        payload = crm.list_accounts(conn, tenant_id=auth.tenant_id)
        accounts = payload.get("accounts") or []
        if lifecycle_stage:
            accounts = [a for a in accounts if a.get("lifecycle_stage") == lifecycle_stage]
        if search.strip():
            accounts = [a for a in accounts if _crm_search_match(a, search)]
        accounts = _apply_limit(accounts, limit)
        return {
            "entity": entity,
            "accounts": accounts,
            "totals": payload.get("totals"),
            "total": len(accounts),
        }

    if entity == "opportunities":
        if context_id:
            detail = crm.get_opportunity_detail(
                conn, tenant_id=auth.tenant_id, context_id=context_id
            )
            if not detail:
                raise LookupError(f"opportunity not found: {context_id}")
            return {"entity": entity, "data": detail}
        rows = crm.list_opportunities(
            conn,
            tenant_id=auth.tenant_id,
            account_context_id=account_context_id,
        )
        if stage:
            rows = [r for r in rows if r.get("stage") == stage]
        if search.strip():
            rows = [r for r in rows if _crm_search_match(r, search)]
        rows = _apply_limit(rows, limit)
        return {"entity": entity, "items": rows, "total": len(rows)}

    rows = crm.list_contacts(
        conn,
        tenant_id=auth.tenant_id,
        account_context_id=account_context_id or context_id,
    )
    if search.strip():
        rows = [r for r in rows if _crm_search_match(r, search)]
    rows = _apply_limit(rows, limit)
    return {"entity": entity, "items": rows, "total": len(rows)}


def _handle_get_report(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    report_slug = str(arguments.get("report_slug") or "")
    if report_slug not in _REPORT_SLUGS:
        raise ValueError(f"report_slug must be one of: {', '.join(_REPORT_SLUGS)}")

    reports.require_report_permission(conn, auth=auth, report_slug=report_slug)

    dispatch: dict[str, Callable[..., dict[str, Any]]] = {
        "pipeline-forecast": reports.pipeline_forecast,
        "upcoming-renewals": reports.upcoming_renewals,
        "revenue-impact": reports.revenue_impact_summary,
        "account-health": reports.account_health,
        "pricing-insights": reports.pricing_insights,
    }
    result = dispatch[report_slug](conn, tenant_id=auth.tenant_id)
    return {"report_slug": report_slug, "data": result}


def _slot_name_from_path(path: str) -> str:
    return path.split("/")[-1].replace("-", "_")


def _concat_text_fields(arguments: dict[str, Any], *keys: str) -> str:
    parts: list[str] = []
    for key in keys:
        val = arguments.get(key)
        if val is not None and str(val).strip():
            parts.append(str(val))
    return "\n".join(parts)


def _contains_raw_secret(text: str | None) -> bool:
    if not text:
        return False
    return any(pat.search(text) for pat in _SECRET_PATTERNS)


def _secret_scan_arguments(arguments: dict[str, Any]) -> bool:
    for key in ("prompt", "markdown", "body"):
        if _contains_raw_secret(arguments.get(key) if isinstance(arguments.get(key), str) else None):
            return True
    return False


def _upgrade_assessment(
    state: dict[str, Any],
    *,
    level: AssessmentLevel,
    advice: str,
) -> None:
    if _ASSESSMENT_RANK[level] > _ASSESSMENT_RANK[state["assessment"]]:
        state["assessment"] = level
        state["advice"] = advice
    elif level == state["assessment"] and advice and not state.get("advice"):
        state["advice"] = advice


def _matched_templates(
    conn,
    *,
    tool_name: str,
    arguments: dict[str, Any],
) -> list[dict[str, str]]:
    target_type = "agent" if tool_name == "mutate_agent" else "context"
    templates = nodes.list_templates(conn, target_type=target_type)
    matched: list[dict[str, str]] = []
    template_ref = arguments.get("template_ref")
    if template_ref:
        for row in templates:
            if row["slug"] == str(template_ref):
                matched.append({"template_ref": row["slug"], "name": row["name"]})
                break

    hay = _concat_text_fields(
        arguments, "name", "title", "description", "prompt", "node_kind"
    ).lower()
    for row in templates:
        if len(matched) >= 3:
            break
        entry = {"template_ref": row["slug"], "name": row["name"]}
        if entry in matched:
            continue
        slug_spaced = row["slug"].replace("-", " ")
        if hay and (slug_spaced in hay or row["name"].lower() in hay):
            matched.append(entry)

    for row in templates:
        if len(matched) >= 3:
            break
        entry = {"template_ref": row["slug"], "name": row["name"]}
        if entry not in matched:
            matched.append(entry)
    return matched[:3]


def _fetch_contexts_by_ids(
    conn,
    *,
    tenant_id: UUID,
    context_ids: list[UUID],
) -> dict[UUID, dict[str, Any]]:
    if not context_ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, path, title, node_kind, department, collection_mode
            from contexts
            where tenant_id = %s and id = any(%s) and not is_archived
            """,
            (tenant_id, context_ids),
        )
        rows = cur.fetchall()
    return {row["id"]: dict(row) for row in rows}


def _load_agent_brief(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select a.id, a.slug, a.name, a.department, av.executor_kind
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            """,
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
    return dict(row) if row else None


def _document_existing_writer_agent_id(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    exclude_agent_id: UUID | None,
) -> UUID | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select distinct a.id
            from agent_version_outputs avo
            join agents a
              on a.tenant_id = avo.tenant_id
             and a.active_version_id = avo.agent_version_id
            where avo.tenant_id = %s and avo.target_context_id = %s
            """,
            (tenant_id, context_id),
        )
        rows = cur.fetchall()
    for row in rows:
        agent_id = row["id"]
        if exclude_agent_id is None or agent_id != exclude_agent_id:
            return agent_id
    return None


def _is_raw_account_prospect_conversation(row: dict[str, Any]) -> bool:
    path = str(row.get("path") or "")
    title = str(row.get("title") or "").lower()
    if path == "conversations/account-prospect":
        return True
    if "conversations" in path and "call-notes" not in path:
        return True
    if "account & prospect conversations" in title:
        return True
    return False


def _uuid_list_from_argument(arguments: dict[str, Any], *keys: str) -> list[UUID]:
    collected: list[Any] = []
    for key in keys:
        val = arguments.get(key)
        if val is None:
            continue
        if isinstance(val, list):
            collected.extend(val)
        else:
            collected.append(val)
    out: list[UUID] = []
    for item in collected:
        if isinstance(item, dict):
            raw = (
                item.get("source_context_id")
                or item.get("target_context_id")
                or item.get("context_id")
                or item.get("agent_id")
                or item.get("target_agent_id")
                or item.get("id")
            )
        else:
            raw = item
        if raw is None:
            continue
        out.append(_parse_uuid(str(raw), field="id"))
    return out


def _count_downstream_agent_readers(conn, *, tenant_id: UUID, context_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(distinct a.id)::int as n
            from agent_version_sources avs
            join agents a
              on a.tenant_id = avs.tenant_id
             and a.active_version_id = avs.agent_version_id
            where avs.tenant_id = %s and avs.source_context_id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    return int(row["n"]) if row else 0


def _count_downstream_agent_dependencies(
    conn,
    *,
    tenant_id: UUID,
    upstream_agent_id: UUID,
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            select count(*)::int as n
            from agent_dependencies
            where tenant_id = %s and upstream_agent_id = %s
            """,
            (tenant_id, upstream_agent_id),
        )
        row = cur.fetchone()
    return int(row["n"]) if row else 0


def _fetch_context_row(conn, *, tenant_id: UUID, context_id: UUID) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, path, title, node_kind, department, collection_mode, parent_context_id
            from contexts
            where tenant_id = %s and id = %s and not is_archived
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(f"context not found: {context_id}")
    return dict(row)


def _resolve_mutate_context_id(conn, *, tenant_id: UUID, arguments: dict[str, Any]) -> UUID:
    if arguments.get("context_id"):
        return _parse_uuid(str(arguments["context_id"]), field="context_id")
    if arguments.get("path"):
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s and not is_archived",
                (tenant_id, str(arguments["path"]).strip()),
            )
            row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"context not found for path: {arguments['path']}")
        return row["id"]
    raise ValueError("context_id or path is required")


def _resolve_mutate_agent_id(conn, *, tenant_id: UUID, arguments: dict[str, Any]) -> UUID:
    if arguments.get("agent_id"):
        return _parse_uuid(str(arguments["agent_id"]), field="agent_id")
    slug = arguments.get("slug")
    if slug:
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = %s",
                (tenant_id, str(slug).strip()),
            )
            row = cur.fetchone()
        if not row:
            raise NodeNotFoundError(f"agent not found for slug: {slug}")
        return row["id"]
    raise ValueError("agent_id or slug is required")


def _require_swimlane_admin(conn, *, auth: AuthContext, department: str) -> None:
    swimlane = nodes.resolve_swimlane_permissions(conn, auth=auth).get(department, "minimum")
    if swimlane != "admin" and not auth.is_admin:
        raise NodePermissionError(f"requires admin swimlane permission for {department}")


def _require_context_permission(
    conn,
    *,
    auth: AuthContext,
    context_id: UUID,
    required: str,
) -> dict[str, Any]:
    row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=row["department"],
        context_id=context_id,
    )
    require_permission(effective, required)
    return row


def _require_agent_permission(
    conn,
    *,
    auth: AuthContext,
    agent_id: UUID,
    required: str,
) -> dict[str, Any]:
    brief = _load_agent_brief(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
    if not brief:
        raise NodeNotFoundError(f"agent not found: {agent_id}")
    effective = resolve_node_permission(
        conn,
        auth=auth,
        department=brief["department"],
        agent_id=agent_id,
    )
    require_permission(effective, required)
    return brief


def _evaluate_sme_assessment(
    conn,
    *,
    auth: AuthContext,  # noqa: ARG001 — reserved for future actor-scoped SME rules
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    matched_templates = _matched_templates(conn, tool_name=tool_name, arguments=arguments)
    state: dict[str, Any] = {
        "assessment": "neutral",
        "advice": "",
        "matched_templates": matched_templates,
    }
    action = str(arguments.get("action") or "")

    if _secret_scan_arguments(arguments):
        _upgrade_assessment(
            state,
            level="terrified",
            advice=(
                "Raw secret material was detected in prompt/markdown/body. Store credentials "
                "in Connection Secrets via manage_secrets and bind connection_id instead of "
                "embedding secrets in node content."
            ),
        )

    if tool_name == "mutate_agent":
        agent_id: UUID | None = None
        if arguments.get("agent_id") or arguments.get("slug"):
            try:
                agent_id = _resolve_mutate_agent_id(conn, tenant_id=auth.tenant_id, arguments=arguments)
            except (ValueError, NodeNotFoundError):
                agent_id = None

        agent_brief = (
            _load_agent_brief(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
            if agent_id
            else None
        )
        agent_slug_name = " ".join(
            str(x or "")
            for x in (
                arguments.get("slug"),
                arguments.get("name"),
                (agent_brief or {}).get("slug"),
                (agent_brief or {}).get("name"),
            )
        ).lower()
        executor_kind = str(
            arguments.get("executor_kind")
            or (agent_brief or {}).get("executor_kind")
            or "llm"
        )

        if action == "delete" and (
            (agent_brief and supervisor.is_supervisor_agent(agent_brief))
            or arguments.get("slug") == "agent-supervisor"
        ):
            _upgrade_assessment(
                state,
                level="terrified",
                advice=(
                    "Agent Supervisor is a platform-managed singleton and cannot be deleted."
                ),
            )

        if action in ("update_version", "revert", "set_connections") and (
            (agent_brief and supervisor.is_supervisor_agent(agent_brief))
            or arguments.get("slug") == "agent-supervisor"
        ):
            if action == "set_connections":
                advice = (
                    "Agent Supervisor watches the entire organization implicitly "
                    "and cannot be wired to specific nodes."
                )
            else:
                advice = (
                    "Agent Supervisor configuration is platform-managed and read-only."
                )
            _upgrade_assessment(state, level="terrified", advice=advice)

        if action in ("create", "update_version", "set_connections"):
            output_ids = _uuid_list_from_argument(
                arguments, "output_context_ids", "target_context_ids"
            )
            output_agents = _uuid_list_from_argument(arguments, "output_agent_ids", "target_agent_ids")
            if output_ids:
                contexts = _fetch_contexts_by_ids(
                    conn, tenant_id=auth.tenant_id, context_ids=output_ids
                )
                for cid in output_ids:
                    ctx = contexts.get(cid)
                    if not ctx:
                        continue
                    if ctx["node_kind"] == "guidance":
                        _upgrade_assessment(
                            state,
                            level="terrified",
                            advice=(
                                "Guidance contexts are human-owned (inputs = []) and must never "
                                "be written by agents. Remove guidance outputs or retarget to a "
                                "document/collection."
                            ),
                        )
                    elif ctx["node_kind"] == "document":
                        existing = _document_existing_writer_agent_id(
                            conn,
                            tenant_id=auth.tenant_id,
                            context_id=cid,
                            exclude_agent_id=agent_id,
                        )
                        if existing is not None:
                            _upgrade_assessment(
                                state,
                                level="worried",
                                advice=(
                                    "A document context already has a different upstream writer "
                                    "agent. Use a keyed or append_only collection as a multi-writer "
                                    "container instead of attaching another document writer."
                                ),
                            )
            if output_agents and agent_id and agent_id in output_agents:
                _upgrade_assessment(
                    state,
                    level="terrified",
                    advice="Agent outputs cannot target the same agent (self-loop).",
                )

            input_ids = _uuid_list_from_argument(
                arguments, "source_context_ids", "input_context_ids"
            )
            if input_ids:
                contexts = _fetch_contexts_by_ids(
                    conn, tenant_id=auth.tenant_id, context_ids=input_ids
                )
                is_ear = "ear" in agent_slug_name
                is_connector = executor_kind == "python_connector"
                if not is_ear and not is_connector:
                    for cid in input_ids:
                        ctx = contexts.get(cid)
                        if ctx and _is_raw_account_prospect_conversation(ctx):
                            _upgrade_assessment(
                                state,
                                level="worried",
                                advice=(
                                    "Route raw Account & Prospect Conversations through persona-scoped "
                                    "Ear agents (CX Ear, Product Ear, Account Ear) and keyed Call Notes "
                                    "collections rather than feeding raw transcripts directly into "
                                    "downstream synthesis or CRM agents."
                                ),
                            )
                            break

        if action == "create":
            combined = _concat_text_fields(
                arguments, "name", "description", "prompt"
            ).lower()
            if any(
                token in combined
                for token in ("dashboard", "pipeline forecast report", "renewal report")
            ):
                _upgrade_assessment(
                    state,
                    level="worried",
                    advice=(
                        "Prefer deterministic SQL reports in the Reports view "
                        "(pipeline-forecast, upcoming-renewals) instead of agent-owned "
                        "dashboards or report agents."
                    ),
                )

        if action in ("create", "update_version"):
            prompt = arguments.get("prompt")
            if executor_kind == "llm" and prompt is not None and len(str(prompt).strip()) < 10:
                _upgrade_assessment(
                    state,
                    level="terrified",
                    advice=(
                        "LLM agents need a clear, grounded prompt (or start from a node_templates "
                        "template) — prompts shorter than 10 characters are not actionable."
                    ),
                )

        if action == "patch" and arguments.get("is_enabled") is False and agent_id:
            dep_count = _count_downstream_agent_dependencies(
                conn,
                tenant_id=auth.tenant_id,
                upstream_agent_id=agent_id,
            )
            if dep_count > 0:
                _upgrade_assessment(
                    state,
                    level="worried",
                    advice=(
                        f"Disabling this agent stops reactive updates for {dep_count} downstream "
                        "agent(s) in agent_dependencies. Confirm dependents are intentionally paused."
                    ),
                )

        if state["assessment"] in ("worried", "terrified"):
            pass
        elif arguments.get("template_ref") and any(
            t["template_ref"] == str(arguments["template_ref"]) for t in matched_templates
        ):
            state["assessment"] = "solid"
            state["advice"] = (
                "Template-backed change aligns with a curated node_templates starting point."
            )
        elif action in ("create", "update_version", "set_connections"):
            state["assessment"] = "good"
            state["advice"] = "Mutation follows standard agent wiring/versioning patterns."
        elif action in ("run", "stop", "revert", "patch", "delete"):
            state["assessment"] = "neutral"
            state["advice"] = "Operational agent change with no additional SME concerns."

    elif tool_name == "mutate_context":
        context_row: dict[str, Any] | None = None
        if arguments.get("context_id") or arguments.get("path"):
            try:
                cid = _resolve_mutate_context_id(
                    conn, tenant_id=auth.tenant_id, arguments=arguments
                )
                context_row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=cid)
            except (ValueError, NodeNotFoundError):
                context_row = None

        node_kind = str(arguments.get("node_kind") or (context_row or {}).get("node_kind") or "")
        collection_mode = arguments.get("collection_mode") or (context_row or {}).get(
            "collection_mode"
        )

        if action == "set_connections" and context_row:
            writers = arguments.get("input_agent_ids") or []
            if context_row["node_kind"] == "guidance" and len(writers) > 0:
                _upgrade_assessment(
                    state,
                    level="terrified",
                    advice=(
                        "Guidance contexts are strictly human-owned (inputs = []). "
                        "Remove agent writers from guidance.set_connections."
                    ),
                )
            if context_row["node_kind"] == "document" and len(writers) > 1:
                _upgrade_assessment(
                    state,
                    level="worried",
                    advice=(
                        "Document contexts should have single-writer ownership. "
                        "Use a collection (keyed or append_only) for multiple writers."
                    ),
                )

        if action == "create" and node_kind == "collection" and collection_mode == "append_only":
            title_l = str(arguments.get("title") or "").lower()
            if any(token in title_l for token in _STATEFUL_ENTITY_TOKENS):
                _upgrade_assessment(
                    state,
                    level="worried",
                    advice=(
                        "Stateful entity collections (accounts, opportunities, contacts, call notes, "
                        "issues, gaps) should use collection_mode='keyed' so records update in place."
                    ),
                )

        if action == "delete" and context_row:
            readers = _count_downstream_agent_readers(
                conn,
                tenant_id=auth.tenant_id,
                context_id=context_row["id"],
            )
            if readers > 0:
                _upgrade_assessment(
                    state,
                    level="worried",
                    advice=(
                        f"{readers} downstream agent(s) read this context via agent_version_sources. "
                        "Archiving it will break their inputs until rewired."
                    ),
                )

        if state["assessment"] in ("worried", "terrified"):
            pass
        elif (
            arguments.get("template_ref")
            and any(
                t["template_ref"] == str(arguments["template_ref"]) for t in matched_templates
            )
        ) or (
            action == "commit_version"
            and (context_row or {}).get("node_kind") == "guidance"
        ):
            state["assessment"] = "solid"
            state["advice"] = "Human-owned guidance or template-backed context change looks sound."
        elif action in ("create", "commit_version", "upsert_child"):
            state["assessment"] = "good"
            state["advice"] = "Standard context versioning or collection child mutation."
        else:
            state["assessment"] = "neutral"
            state["advice"] = "Operational context/metadata change with no additional SME concerns."

    if not state["advice"]:
        state["advice"] = "No SME concerns detected for this mutation."

    return state


def _apply_sme_gate(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    assessment_payload: dict[str, Any],
    execute: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    assessment = assessment_payload["assessment"]
    if assessment in ("worried", "terrified") and not bool(arguments.get("force", False)):
        return {
            "applied": False,
            "force_required": True,
            "assessment": assessment_payload["assessment"],
            "advice": assessment_payload["advice"],
            "matched_templates": assessment_payload["matched_templates"],
            "draft": {
                "tool": tool_name,
                "arguments": dict(arguments),
            },
        }
    result = execute()
    return {
        "applied": True,
        "force_required": False,
        "forced": bool(
            arguments.get("force", False) and assessment in ("worried", "terrified")
        ),
        "assessment": assessment_payload["assessment"],
        "advice": assessment_payload["advice"],
        "matched_templates": assessment_payload["matched_templates"],
        "result": result,
    }


def _agent_version_id_for_num(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    version_num: int,
) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from agent_versions
            where tenant_id = %s and agent_id = %s and version_num = %s
            """,
            (tenant_id, agent_id, version_num),
        )
        row = cur.fetchone()
    if not row:
        raise NodeNotFoundError(
            f"agent version not found: agent={agent_id} version_num={version_num}"
        )
    return row["id"]


def _build_agent_wiring(
    conn,
    *,
    tenant_id: UUID,
    arguments: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    input_ids = _uuid_list_from_argument(arguments, "source_context_ids", "input_context_ids")
    output_context_ids = _uuid_list_from_argument(
        arguments, "output_context_ids", "target_context_ids"
    )
    output_agent_ids = _uuid_list_from_argument(
        arguments, "output_agent_ids", "target_agent_ids"
    )

    all_context_ids = list(dict.fromkeys(input_ids + output_context_ids))
    meta_by_id = _fetch_contexts_by_ids(
        conn, tenant_id=tenant_id, context_ids=all_context_ids
    )
    inputs: list[dict[str, Any]] = []
    for cid in input_ids:
        path = str((meta_by_id.get(cid) or {}).get("path") or cid)
        slot = _slot_name_from_path(path)
        entry: dict[str, Any] = {
            "source_context_id": str(cid),
            "slot_name": slot,
            "read_mode": "full_doc",
            "triggers_run": True,
        }
        if isinstance(arguments.get("source_context_ids"), list):
            for raw in arguments["source_context_ids"]:
                if isinstance(raw, dict) and str(raw.get("source_context_id")) == str(cid):
                    entry.update(
                        {
                            k: raw[k]
                            for k in ("slot_name", "read_mode", "triggers_run", "metadata_filter")
                            if k in raw
                        }
                    )
        inputs.append(entry)

    outputs: list[dict[str, Any]] = []
    for cid in output_context_ids:
        path = str((meta_by_id.get(cid) or {}).get("path") or cid)
        outputs.append(
            {
                "target_context_id": str(cid),
                "slot_name": _slot_name_from_path(path),
            }
        )
    for aid in output_agent_ids:
        outputs.append({"target_agent_id": str(aid)})
    return inputs, outputs


def _node_body_from_arguments(
    arguments: dict[str, Any],
    *,
    exclude: set[str],
) -> dict[str, Any]:
    skip = exclude | {"force"}
    return {
        key: value
        for key, value in arguments.items()
        if key not in skip and value is not None
    }


def _handle_mutate_context(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    valid = (
        "create",
        "patch",
        "commit_version",
        "upsert_child",
        "revert",
        "set_connections",
        "delete",
    )
    if action not in valid:
        raise ValueError(f"action must be one of: {', '.join(valid)}")

    def _execute() -> dict[str, Any]:
        if action == "create":
            body = _node_body_from_arguments(
                arguments,
                exclude={"action", "context_id", "path", "version_num", "child_key"},
            )
            if arguments.get("input_agent_ids") or arguments.get("output_agent_ids"):
                body.setdefault("input_agent_ids", arguments.get("input_agent_ids") or [])
                body.setdefault("output_agent_ids", arguments.get("output_agent_ids") or [])
            return nodes.create_context(
                conn, auth=auth, body=body, _skip_sme_flag=True
            )

        context_id = _resolve_mutate_context_id(
            conn, tenant_id=auth.tenant_id, arguments=arguments
        )
        if action == "patch":
            body = _node_body_from_arguments(
                arguments,
                exclude={"action", "context_id", "path", "version_num", "child_key"},
            )
            return nodes.patch_context(conn, auth=auth, context_id=context_id, body=body)
        if action == "commit_version":
            body = _node_body_from_arguments(
                arguments,
                exclude={"action", "context_id", "path", "version_num", "child_key"},
            )
            return nodes.create_context_version(
                conn,
                auth=auth,
                context_id=context_id,
                body=body,
                _skip_sme_flag=True,
            )
        if action == "upsert_child":
            body = _node_body_from_arguments(
                arguments,
                exclude={"action", "context_id", "path", "version_num"},
            )
            return nodes.upsert_collection_child(
                conn,
                auth=auth,
                collection_id=context_id,
                body=body,
                _skip_sme_flag=True,
            )
        if action == "revert":
            version_num = arguments.get("version_num")
            if version_num is None:
                raise ValueError("version_num is required for revert")
            version_id = _version_id_for_num(
                conn,
                tenant_id=auth.tenant_id,
                context_id=context_id,
                version_num=int(version_num),
            )
            return nodes.revert_context_version(
                conn,
                auth=auth,
                context_id=context_id,
                version_id=version_id,
            )
        if action == "set_connections":
            return nodes.put_context_connections(
                conn,
                auth=auth,
                context_id=context_id,
                input_agent_ids=arguments.get("input_agent_ids") or [],
                output_agent_ids=arguments.get("output_agent_ids") or [],
            )
        if action == "delete":
            return nodes.delete_context(conn, auth=auth, context_id=context_id)
        raise ValueError(f"unsupported action: {action}")

    if action == "create":
        department = str(arguments.get("department") or "")
        if not department:
            raise ValueError("department is required for create")
        _require_swimlane_admin(conn, auth=auth, department=department)
    elif action == "upsert_child":
        collection_id = _resolve_mutate_context_id(
            conn, tenant_id=auth.tenant_id, arguments=arguments
        )
        _require_context_permission(conn, auth=auth, context_id=collection_id, required="edit")
    elif action != "create":
        context_id = _resolve_mutate_context_id(
            conn, tenant_id=auth.tenant_id, arguments=arguments
        )
        required = "admin" if action == "delete" else "edit"
        _require_context_permission(conn, auth=auth, context_id=context_id, required=required)

    assessment_payload = _evaluate_sme_assessment(
        conn,
        auth=auth,
        tool_name="mutate_context",
        arguments=arguments,
    )
    gated = _apply_sme_gate(
        tool_name="mutate_context",
        arguments=arguments,
        assessment_payload=assessment_payload,
        execute=_execute,
    )
    if gated.get("applied") is True and action in (
        "create",
        "commit_version",
        "upsert_child",
        "set_connections",
    ):
        target_context_id: UUID | None = None
        if action == "upsert_child":
            target_context_id = _resolve_mutate_context_id(
                conn, tenant_id=auth.tenant_id, arguments=arguments
            )
        elif action in ("commit_version", "set_connections", "create"):
            result = gated.get("result") or {}
            raw_ctx = result.get("context_id") or result.get("id")
            if raw_ctx:
                target_context_id = UUID(str(raw_ctx))
            elif action != "create":
                target_context_id = _resolve_mutate_context_id(
                    conn, tenant_id=auth.tenant_id, arguments=arguments
                )
        if target_context_id is not None:
            supervisor.record_sme_assessment_flag(
                conn,
                tenant_id=auth.tenant_id,
                context_id=target_context_id,
                assessment=gated["assessment"],
                advice=gated["advice"],
                matched_templates=gated.get("matched_templates"),
            )
    return gated


def _handle_mutate_agent(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    valid = (
        "create",
        "patch",
        "update_version",
        "set_connections",
        "run",
        "stop",
        "revert",
        "delete",
    )
    if action not in valid:
        raise ValueError(f"action must be one of: {', '.join(valid)}")

    def _execute() -> dict[str, Any]:
        if action == "create":
            body = _node_body_from_arguments(
                arguments,
                exclude={
                    "action",
                    "agent_id",
                    "slug",
                    "version_num",
                    "run_id",
                    "source_context_ids",
                    "input_context_ids",
                    "output_context_ids",
                    "target_context_ids",
                    "output_agent_ids",
                    "target_agent_ids",
                },
            )
            if (body.get("executor_kind") or "llm") == "llm":
                if not body.get("model"):
                    body["model"] = "claude-sonnet-4-6"
                if not body.get("prompt") and not body.get("template_ref"):
                    body["prompt"] = (
                        str(body.get("description") or "").strip()
                        or f"You are {body.get('name', 'an AIOrg agent')}."
                    )
            inputs, outputs = _build_agent_wiring(
                conn, tenant_id=auth.tenant_id, arguments=arguments
            )
            if inputs:
                body["inputs"] = inputs
            if outputs:
                body["outputs"] = outputs
            return nodes.create_agent(
                conn, auth=auth, body=body, _skip_sme_flag=True
            )

        agent_id = _resolve_mutate_agent_id(conn, tenant_id=auth.tenant_id, arguments=arguments)
        if action == "patch":
            body = _node_body_from_arguments(
                arguments,
                exclude={
                    "action",
                    "agent_id",
                    "slug",
                    "version_num",
                    "run_id",
                    "source_context_ids",
                    "input_context_ids",
                    "output_context_ids",
                    "target_context_ids",
                    "output_agent_ids",
                    "target_agent_ids",
                },
            )
            return nodes.patch_agent(conn, auth=auth, agent_id=agent_id, body=body)
        if action == "update_version":
            body = _node_body_from_arguments(
                arguments,
                exclude={
                    "action",
                    "agent_id",
                    "slug",
                    "version_num",
                    "run_id",
                    "source_context_ids",
                    "input_context_ids",
                    "output_context_ids",
                    "target_context_ids",
                    "output_agent_ids",
                    "target_agent_ids",
                },
            )
            return nodes.create_agent_version(
                conn,
                auth=auth,
                agent_id=agent_id,
                body=body,
                _skip_sme_flag=True,
            )
        if action == "set_connections":
            inputs, outputs = _build_agent_wiring(
                conn, tenant_id=auth.tenant_id, arguments=arguments
            )
            return nodes.put_agent_connections(
                conn,
                auth=auth,
                agent_id=agent_id,
                inputs=inputs,
                outputs=outputs,
                _skip_sme_flag=True,
            )
        if action == "run":
            return nodes.trigger_agent_run(conn, auth=auth, agent_id=agent_id)
        if action == "stop":
            return nodes.stop_agent_run(conn, auth=auth, agent_id=agent_id)
        if action == "revert":
            version_num = arguments.get("version_num")
            if version_num is None:
                raise ValueError("version_num is required for revert")
            version_id = _agent_version_id_for_num(
                conn,
                tenant_id=auth.tenant_id,
                agent_id=agent_id,
                version_num=int(version_num),
            )
            return nodes.revert_agent_version(
                conn,
                auth=auth,
                agent_id=agent_id,
                version_id=version_id,
            )
        if action == "delete":
            return nodes.delete_agent(conn, auth=auth, agent_id=agent_id)
        raise ValueError(f"unsupported action: {action}")

    if action == "create":
        department = str(arguments.get("department") or "")
        if not department:
            raise ValueError("department is required for create")
        _require_swimlane_admin(conn, auth=auth, department=department)
    else:
        agent_id = _resolve_mutate_agent_id(conn, tenant_id=auth.tenant_id, arguments=arguments)
        needs_admin = action == "delete" or (
            action == "patch" and arguments.get("is_enabled") is not None
        )
        _require_agent_permission(
            conn,
            auth=auth,
            agent_id=agent_id,
            required="admin" if needs_admin else "edit",
        )

    assessment_payload = _evaluate_sme_assessment(
        conn,
        auth=auth,
        tool_name="mutate_agent",
        arguments=arguments,
    )
    resolved_agent_id: UUID | None = None
    if action != "create":
        resolved_agent_id = _resolve_mutate_agent_id(
            conn, tenant_id=auth.tenant_id, arguments=arguments
        )
    gated = _apply_sme_gate(
        tool_name="mutate_agent",
        arguments=arguments,
        assessment_payload=assessment_payload,
        execute=_execute,
    )
    if gated.get("applied") is True and action in (
        "create",
        "update_version",
        "set_connections",
    ):
        result = gated.get("result") or {}
        raw_agent = result.get("agent_id") or result.get("id")
        target_agent_id = (
            UUID(str(raw_agent)) if raw_agent else resolved_agent_id
        )
        if target_agent_id is not None:
            supervisor.record_sme_assessment_flag(
                conn,
                tenant_id=auth.tenant_id,
                agent_id=target_agent_id,
                assessment=gated["assessment"],
                advice=gated["advice"],
                matched_templates=gated.get("matched_templates"),
            )
    return gated


def _patch_crm_contact(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    commercial: dict[str, Any] | None,
    operational: dict[str, Any] | None,
    narrative: str | None,
    actor_type: str,
    actor_id: str,
    change_summary: str,
) -> UUID:
    """Contact patch helper until crm.patch_contact exists."""
    existing = crm._load_context_payload(  # noqa: SLF001
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        schema_ref=crm.CONTACT_SCHEMA_REF,
        projection_loader=crm._contact_from_projection,  # noqa: SLF001
    )
    merged_commercial = {**existing["commercial"], **(commercial or {})}
    merged_operational = {**existing["operational"], **(operational or {})}
    merged_narrative = narrative if narrative is not None else existing["narrative"]
    account_id = merged_commercial.get("account_context_id")
    if isinstance(account_id, str):
        account_id = UUID(account_id)
        merged_commercial["account_context_id"] = account_id
    if account_id:
        crm._ensure_account_exists(  # noqa: SLF001
            conn, tenant_id=tenant_id, account_context_id=account_id
        )
    payload = crm._serialize_payload(  # noqa: SLF001
        schema_ref=crm.CONTACT_SCHEMA_REF,
        commercial=merged_commercial,
        operational=merged_operational,
        narrative=merged_narrative,
    )
    version_id = commit_mod.commit_document(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        markdown=payload,
        actor_type=actor_type,
        actor_id=actor_id,
        change_summary=change_summary,
        content_type="application/json",
    )
    with conn.cursor() as cur:
        cur.execute(
            """
            update crm_contacts set
              account_context_id = %s,
              full_name = %s,
              email = %s,
              title = %s,
              phone = %s,
              role = %s,
              sentiment = %s,
              updated_at = now()
            where tenant_id = %s and context_id = %s
            """,
            (
                merged_commercial["account_context_id"],
                merged_commercial["full_name"],
                merged_commercial.get("email"),
                merged_commercial.get("title"),
                merged_commercial.get("phone"),
                merged_operational.get("role", ""),
                merged_operational.get("sentiment", ""),
                tenant_id,
                context_id,
            ),
        )
        cur.execute(
            "update contexts set title = %s where tenant_id = %s and id = %s",
            (merged_commercial["full_name"], tenant_id, context_id),
        )
    return version_id


def _handle_mutate_crm(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    entity = str(arguments.get("entity") or "")
    action = str(arguments.get("action") or "")
    if entity not in {"account", "opportunity", "contact", "link"}:
        raise ValueError("entity must be account, opportunity, contact, or link")
    if action not in {"create", "patch"}:
        raise ValueError("action must be create or patch")

    actor_kwargs = {
        "actor_type": "human",
        "actor_id": auth.actor_id,
        "change_summary": str(arguments.get("change_summary") or f"CRM {action} via MCP"),
    }

    if entity == "link":
        crm.require_crm_permission(conn, auth=auth, collection="accounts", required="edit")
        source_context_id = _parse_uuid(
            str(arguments.get("source_context_id")), field="source_context_id"
        )
        entity_context_id = _parse_uuid(
            str(arguments.get("entity_context_id")), field="entity_context_id"
        )
        result = crm.link_context_entity(
            conn,
            tenant_id=auth.tenant_id,
            source_context_id=source_context_id,
            entity_context_id=entity_context_id,
            entity_kind=str(arguments.get("entity_kind") or ""),
            link_kind=str(arguments.get("link_kind") or "related"),
            created_by=auth.actor_id,
            confidence=arguments.get("confidence"),
            note=str(arguments.get("note") or ""),
        )
        return {"entity": entity, "action": action, "result": result}

    collection = (
        "accounts"
        if entity == "account"
        else "opportunities"
        if entity == "opportunity"
        else "contacts"
    )
    crm.require_crm_permission(conn, auth=auth, collection=collection, required="edit")

    commercial = dict(arguments.get("commercial") or {})
    operational = dict(arguments.get("operational") or {})
    narrative = arguments.get("narrative")

    if action == "create":
        data = {**commercial, **operational}
        if narrative is not None:
            data["narrative"] = narrative
        if entity == "account":
            context_id = crm.create_account(
                conn,
                tenant_id=auth.tenant_id,
                data=data,
                **actor_kwargs,
            )
        elif entity == "opportunity":
            context_id = crm.create_opportunity(
                conn,
                tenant_id=auth.tenant_id,
                data=data,
                **actor_kwargs,
            )
        else:
            context_id = crm.create_contact(
                conn,
                tenant_id=auth.tenant_id,
                data=data,
                **actor_kwargs,
            )
        return {
            "entity": entity,
            "action": action,
            "context_id": str(context_id),
        }

    context_id = _optional_uuid(arguments.get("context_id"))
    if context_id is None:
        raise ValueError("context_id is required for patch")
    patch_kwargs = {
        **actor_kwargs,
        "commercial": commercial or None,
        "operational": operational or None,
        "narrative": narrative,
    }
    if entity == "account":
        version_id = crm.patch_account(
            conn,
            tenant_id=auth.tenant_id,
            context_id=context_id,
            **patch_kwargs,
        )
    elif entity == "opportunity":
        version_id = crm.patch_opportunity(
            conn,
            tenant_id=auth.tenant_id,
            context_id=context_id,
            **patch_kwargs,
        )
    else:
        version_id = _patch_crm_contact(
            conn,
            tenant_id=auth.tenant_id,
            context_id=context_id,
            commercial=commercial or None,
            operational=operational or None,
            narrative=narrative,
            **actor_kwargs,
        )
    return {
        "entity": entity,
        "action": action,
        "context_id": str(context_id),
        "version_id": str(version_id),
    }


def _handle_manage_flags(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    valid = ("list", "create", "address", "reopen")
    if action not in valid:
        raise ValueError(f"action must be one of: {', '.join(valid)}")

    if action == "list":
        addressed = arguments.get("addressed")
        if addressed is not None and not isinstance(addressed, bool):
            addressed = bool(addressed)
        flags = nodes.list_flags(
            conn,
            tenant_id=auth.tenant_id,
            addressed=addressed,
            agent_id=_optional_uuid(arguments.get("agent_id")),
            context_id=_optional_uuid(arguments.get("context_id")),
        )
        return {"flags": flags, "total": len(flags)}

    if action == "create":
        concern = str(arguments.get("summary") or arguments.get("concern") or "").strip()
        details = str(arguments.get("details") or "").strip()
        severity = arguments.get("severity")
        if severity:
            concern = f"[{severity}] {concern}".strip()
        if details:
            concern = f"{concern}\n\n{details}".strip() if concern else details
        if not concern:
            raise ValueError("summary or concern is required for create")
        body: dict[str, Any] = {
            "concern": concern,
            "agent_id": arguments.get("agent_id"),
            "context_id": arguments.get("context_id"),
            "suggested_template_ref": arguments.get("suggested_template_ref"),
        }
        flag = nodes.create_flag(conn, auth=auth, body=body)
        return {"flag": flag}

    flag_id = _parse_uuid(str(arguments.get("flag_id")), field="flag_id")
    addressed = action == "address"
    flag = nodes.patch_flag(conn, auth=auth, flag_id=flag_id, addressed=addressed)
    return {"flag": flag}


def _handle_manage_access(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    valid = (
        "get_node_access",
        "set_node_access",
        "list_groups",
        "create_group",
        "patch_group",
        "delete_group",
        "get_policies",
        "update_policies",
        "list_grants",
        "revoke_grant",
        "list_api_keys",
        "revoke_api_key",
    )
    if action not in valid:
        raise ValueError(f"action must be one of: {', '.join(valid)}")

    if action == "get_node_access":
        agent_id = _optional_uuid(arguments.get("agent_id"))
        context_id = _optional_uuid(arguments.get("context_id"))
        if agent_id is None and context_id is None:
            raise ValueError("agent_id or context_id is required")
        if agent_id is not None:
            department = _load_agent_brief(
                conn, tenant_id=auth.tenant_id, agent_id=agent_id
            )
            if not department:
                raise NodeNotFoundError(f"agent not found: {agent_id}")
            dept = department["department"]
            payload = nodes.get_node_access_payload(
                conn,
                auth=auth,
                department=dept,
                agent_id=agent_id,
            )
        else:
            row = _fetch_context_row(conn, tenant_id=auth.tenant_id, context_id=context_id)  # type: ignore[arg-type]
            payload = nodes.get_node_access_payload(
                conn,
                auth=auth,
                department=row["department"],
                context_id=context_id,
            )
        return {"access": payload}

    if action == "set_node_access":
        agent_id = _optional_uuid(arguments.get("agent_id"))
        context_id = _optional_uuid(arguments.get("context_id"))
        overrides = arguments.get("overrides")
        if not isinstance(overrides, list):
            raise ValueError("overrides list is required for set_node_access")
        payload = nodes.put_node_access_overrides(
            conn,
            auth=auth,
            overrides=overrides,
            agent_id=agent_id,
            context_id=context_id,
        )
        return {"access": payload}

    if action == "list_groups":
        groups = nodes.list_rbac_groups(conn, tenant_id=auth.tenant_id)
        return {"groups": groups}

    if action == "create_group":
        body = _node_body_from_arguments(arguments, exclude={"action"})
        group = nodes.create_rbac_group(conn, auth=auth, body=body)
        return {"group": group}

    if action == "patch_group":
        group_id = _parse_uuid(str(arguments.get("group_id")), field="group_id")
        body = _node_body_from_arguments(arguments, exclude={"action", "group_id"})
        group = nodes.patch_rbac_group(conn, auth=auth, group_id=group_id, body=body)
        return {"group": group}

    if action == "delete_group":
        group_id = _parse_uuid(str(arguments.get("group_id")), field="group_id")
        return nodes.delete_rbac_group(conn, auth=auth, group_id=group_id)

    if action == "get_policies":
        policies = access_tokens.get_access_policies(conn, tenant_id=auth.tenant_id)
        return {"policies": policies}

    if action == "update_policies":
        policies = access_tokens.update_access_policies(
            conn,
            auth=auth,
            mcp_policy=arguments.get("mcp_policy"),
            api_policy=arguments.get("api_policy"),
        )
        return {"policies": policies}

    if action == "list_grants":
        include_all = bool(arguments.get("include_all", False))
        grants = access_tokens.list_oauth_grants(
            conn, auth=auth, include_all=include_all
        )
        return {"grants": grants}

    if action == "revoke_grant":
        grant_id = _parse_uuid(str(arguments.get("grant_id")), field="grant_id")
        grant = access_tokens.revoke_oauth_grant(conn, auth=auth, grant_id=grant_id)
        return {"grant": grant}

    if action == "list_api_keys":
        include_all = bool(arguments.get("include_all", False))
        keys = access_tokens.list_api_keys(conn, auth=auth, include_all=include_all)
        return {"api_keys": keys}

    if action == "revoke_api_key":
        key_id = _parse_uuid(str(arguments.get("key_id")), field="key_id")
        key = access_tokens.revoke_api_key(conn, auth=auth, key_id=key_id)
        return {"api_key": key}

    raise ValueError(f"unsupported manage_access action: {action}")


def _can_manage_secrets(auth: AuthContext) -> bool:
    return bool(getattr(auth, "can_manage_secrets", False) or getattr(auth, "is_admin", False))


def _handle_manage_secrets(conn, auth: AuthContext, arguments: dict[str, Any]) -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    valid = ("list", "create", "update", "delete")
    if action not in valid:
        raise ValueError(f"action must be one of: {', '.join(valid)}")

    if action == "list":
        rows = secrets.list_secrets(
            conn,
            tenant_id=auth.tenant_id,
            can_manage_secrets=_can_manage_secrets(auth),
            connector_type=arguments.get("connector_type"),
        )
        return {"secrets": rows, "total": len(rows)}

    if not _can_manage_secrets(auth):
        raise PermissionError("can_manage_secrets required")

    if action == "create":
        name = str(arguments.get("name") or "").strip()
        connector_type = str(arguments.get("connector_type") or "").strip()
        secret_value = str(arguments.get("secret_value") or "")
        if not name or not connector_type or not secret_value:
            raise ValueError("name, connector_type, and secret_value are required for create")
        metadata: dict[str, Any] = {}
        if arguments.get("description"):
            metadata["description"] = str(arguments["description"])
        row = secrets.create_secret(
            conn,
            tenant_id=auth.tenant_id,
            name=name,
            connector_type=connector_type,
            secret_value=secret_value,
            metadata=metadata or None,
        )
        return {"secret": row}

    secret_id = _parse_uuid(
        str(arguments.get("secret_id") or arguments.get("connection_id")),
        field="secret_id",
    )
    if action == "delete":
        return secrets.delete_secret(
            conn,
            tenant_id=auth.tenant_id,
            connection_id=secret_id,
        )

    metadata = None
    if arguments.get("description") is not None:
        metadata = {"description": str(arguments["description"])}
    row = secrets.update_secret(
        conn,
        tenant_id=auth.tenant_id,
        connection_id=secret_id,
        name=arguments.get("name"),
        secret_value=arguments.get("secret_value"),
        metadata=metadata,
    )
    return {"secret": row}


def list_mcp_tools(auth: AuthContext | None = None) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    read_only = auth is not None and auth.token_scope == "read_only"
    for spec in ALL_TOOLS().values():
        if read_only and spec.mode == "write":
            continue
        tools.append(
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": spec.input_schema,
            }
        )
    tools.sort(key=lambda item: item["name"])
    return tools


def record_mcp_tool_usage(
    conn,
    *,
    auth: AuthContext,
    tool_name: str,
    ok: bool,
    metadata: dict[str, Any] | None = None,
) -> None:
    meta = {
        "tool": tool_name,
        "ok": ok,
        "actor_id": auth.actor_id,
        "auth_channel": auth.auth_channel,
        **(metadata or {}),
    }
    usage_meter.record(
        conn,
        UsageEvent(
            tenant_id=auth.tenant_id,
            source_type="mcp_tool",
            provider="aiorg_mcp",
            meter_kind="mcp_tool_call",
            quantity=1,
            unit="call",
            unit_cost_usd=0,
            metadata=meta,
        ),
    )


def call_mcp_tool(
    conn,
    *,
    auth: AuthContext,
    name: str,
    arguments: dict[str, Any] | None = None,
    record_usage: bool = True,
) -> dict[str, Any]:
    spec = ALL_TOOLS().get(name)
    if spec is None:
        raise LookupError(f"unknown MCP tool: {name}")
    if spec.mode == "write" and auth.token_scope == "read_only":
        raise PermissionError(
            f"Tool '{name}' requires read_write scope; current token is read_only"
        )

    ok = True
    metadata: dict[str, Any] | None = None
    try:
        result = spec.handler(conn, auth, arguments or {})
        payload = jsonable(result) if isinstance(result, dict) else result
        if record_usage:
            record_mcp_tool_usage(
                conn,
                auth=auth,
                tool_name=name,
                ok=True,
                metadata=metadata,
            )
        return payload
    except Exception as exc:
        ok = False
        if record_usage:
            try:
                with db.connect(tenant_id=auth.tenant_id) as err_conn:
                    record_mcp_tool_usage(
                        err_conn,
                        auth=auth,
                        tool_name=name,
                        ok=False,
                        metadata=metadata,
                    )
            except Exception:
                pass
        if isinstance(exc, psycopg.Error):
            raise ValueError(str(exc)) from exc
        raise


def _register_read_tools() -> None:
    READ_TOOLS.clear()
    READ_TOOLS.update(
        {
            "get_org_graph": ToolSpec(
                name="get_org_graph",
                description="Return the organization canvas graph (nodes and agent wiring edges) for the tenant.",
                mode="read",
                input_schema={
                    "type": "object",
                    "properties": {
                        "department": {"type": "string"},
                        "node_type": {"type": "string", "enum": ["agent", "context"]},
                        "kind": {"type": "string"},
                        "include_edges": {"type": "boolean", "default": True},
                    },
                    "additionalProperties": False,
                },
                handler=_handle_get_org_graph,
            ),
            "search_contexts": ToolSpec(
                name="search_contexts",
                description="Search tenant contexts (including collection children) by title, path, description, or indexed chunk text.",
                mode="read",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "default": ""},
                        "department": {"type": "string"},
                        "node_kind": {"type": "string"},
                        "parent_context_id": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                    },
                    "additionalProperties": False,
                },
                handler=_handle_search_contexts,
            ),
            "get_context": ToolSpec(
                name="get_context",
                description="Fetch one or more contexts by id or path, optionally including versions, lineage, children, entity links, flags, and connections.",
                mode="read",
                input_schema={
                    "type": "object",
                    "properties": {
                        "context_id": {"type": "string"},
                        "context_ids": {"type": "array", "items": {"type": "string"}},
                        "path": {"type": "string"},
                        "paths": {"type": "array", "items": {"type": "string"}},
                        "version_num": {"type": "integer"},
                        "include": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": [
                                    "content",
                                    "versions",
                                    "lineage",
                                    "children",
                                    "entity_links",
                                    "flags",
                                    "connections",
                                ],
                            },
                        },
                        "children_limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 25,
                        },
                    },
                    "additionalProperties": False,
                },
                handler=_handle_get_context,
            ),
            "get_agent": ToolSpec(
                name="get_agent",
                description="Fetch an agent by id or slug, optionally including versions, runs, connections, and flags.",
                mode="read",
                input_schema={
                    "type": "object",
                    "properties": {
                        "agent_id": {"type": "string"},
                        "slug": {"type": "string"},
                        "include": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["versions", "runs", "connections", "flags"],
                            },
                        },
                    },
                    "additionalProperties": False,
                },
                handler=_handle_get_agent,
            ),
            "query_crm": ToolSpec(
                name="query_crm",
                description="Query CRM accounts, opportunities, contacts, or revenue-impact rollups with optional filters.",
                mode="read",
                input_schema={
                    "type": "object",
                    "properties": {
                        "entity": {
                            "type": "string",
                            "enum": ["accounts", "opportunities", "contacts", "revenue_impact"],
                        },
                        "context_id": {"type": "string"},
                        "account_context_id": {"type": "string"},
                        "source_context_id": {"type": "string"},
                        "search": {"type": "string"},
                        "lifecycle_stage": {"type": "string"},
                        "stage": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 50},
                    },
                    "required": ["entity"],
                    "additionalProperties": False,
                },
                handler=_handle_query_crm,
            ),
            "get_report": ToolSpec(
                name="get_report",
                description="Run a deterministic CRM analytics report rollup for the tenant.",
                mode="read",
                input_schema={
                    "type": "object",
                    "properties": {
                        "report_slug": {"type": "string", "enum": list(_REPORT_SLUGS)},
                    },
                    "required": ["report_slug"],
                    "additionalProperties": False,
                },
                handler=_handle_get_report,
            ),
        }
    )


def _register_write_tools() -> None:
    WRITE_TOOLS.clear()
    WRITE_TOOLS.update(
        {
            "mutate_context": ToolSpec(
                name="mutate_context",
                description=(
                    "Create, patch, version, connect, or archive contexts with SME "
                    "anti-practice assessment and optional force override."
                ),
                mode="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "create",
                                "patch",
                                "commit_version",
                                "upsert_child",
                                "revert",
                                "set_connections",
                                "delete",
                            ],
                        },
                        "context_id": {"type": "string"},
                        "path": {"type": "string"},
                        "force": {"type": "boolean", "default": False},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "department": {"type": "string"},
                        "node_kind": {"type": "string"},
                        "collection_mode": {"type": "string"},
                        "template_ref": {"type": "string"},
                        "properties": {"type": "object"},
                        "markdown": {"type": "string"},
                        "change_summary": {"type": "string"},
                        "child_key": {"type": "string"},
                        "version_num": {"type": "integer"},
                        "input_agent_ids": {"type": "array"},
                        "output_agent_ids": {"type": "array"},
                        "is_enabled": {"type": "boolean"},
                    },
                    "required": ["action"],
                    "additionalProperties": True,
                },
                handler=_handle_mutate_context,
            ),
            "mutate_agent": ToolSpec(
                name="mutate_agent",
                description=(
                    "Create, patch, version, wire, run, or delete agents with SME "
                    "anti-practice assessment and optional force override."
                ),
                mode="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "create",
                                "patch",
                                "update_version",
                                "set_connections",
                                "run",
                                "stop",
                                "revert",
                                "delete",
                            ],
                        },
                        "agent_id": {"type": "string"},
                        "slug": {"type": "string"},
                        "force": {"type": "boolean", "default": False},
                        "name": {"type": "string"},
                        "description": {"type": "string"},
                        "department": {"type": "string"},
                        "executor_kind": {"type": "string"},
                        "template_ref": {"type": "string"},
                        "prompt": {"type": "string"},
                        "model": {"type": "string"},
                        "allow_internet_access": {"type": "boolean"},
                        "config": {"type": "object"},
                        "connection_id": {"type": "string"},
                        "source_context_ids": {"type": "array"},
                        "input_context_ids": {"type": "array"},
                        "output_context_ids": {"type": "array"},
                        "target_context_ids": {"type": "array"},
                        "output_agent_ids": {"type": "array"},
                        "target_agent_ids": {"type": "array"},
                        "is_enabled": {"type": "boolean"},
                        "change_summary": {"type": "string"},
                        "version_num": {"type": "integer"},
                        "run_id": {"type": "string"},
                    },
                    "required": ["action"],
                    "additionalProperties": True,
                },
                handler=_handle_mutate_agent,
            ),
            "mutate_crm": ToolSpec(
                name="mutate_crm",
                description=(
                    "Create or patch CRM accounts, opportunities, and contacts, or "
                    "link contexts to CRM entities (enforces CRM RBAC)."
                ),
                mode="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "entity": {
                            "type": "string",
                            "enum": ["account", "opportunity", "contact", "link"],
                        },
                        "action": {"type": "string", "enum": ["create", "patch"]},
                        "context_id": {"type": "string"},
                        "commercial": {"type": "object"},
                        "operational": {"type": "object"},
                        "narrative": {"type": "string"},
                        "change_summary": {"type": "string"},
                        "source_context_id": {"type": "string"},
                        "entity_context_id": {"type": "string"},
                        "entity_kind": {"type": "string"},
                        "link_kind": {"type": "string"},
                        "confidence": {"type": "number"},
                        "note": {"type": "string"},
                    },
                    "required": ["entity", "action"],
                    "additionalProperties": True,
                },
                handler=_handle_mutate_crm,
            ),
            "manage_flags": ToolSpec(
                name="manage_flags",
                description="List, create, address, or reopen node flags on agents or contexts.",
                mode="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "create", "address", "reopen"],
                        },
                        "flag_id": {"type": "string"},
                        "context_id": {"type": "string"},
                        "agent_id": {"type": "string"},
                        "severity": {"type": "string"},
                        "summary": {"type": "string"},
                        "details": {"type": "string"},
                        "addressed": {"type": "boolean"},
                        "node_type": {"type": "string"},
                    },
                    "required": ["action"],
                    "additionalProperties": True,
                },
                handler=_handle_manage_flags,
            ),
            "manage_access": ToolSpec(
                name="manage_access",
                description=(
                    "Manage node RBAC overrides, groups, tenant access policies, OAuth "
                    "grants, and API keys."
                ),
                mode="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "get_node_access",
                                "set_node_access",
                                "list_groups",
                                "create_group",
                                "patch_group",
                                "delete_group",
                                "get_policies",
                                "update_policies",
                                "list_grants",
                                "revoke_grant",
                                "list_api_keys",
                                "revoke_api_key",
                            ],
                        },
                        "agent_id": {"type": "string"},
                        "context_id": {"type": "string"},
                        "overrides": {"type": "array"},
                        "group_id": {"type": "string"},
                        "mcp_policy": {"type": "string"},
                        "api_policy": {"type": "string"},
                        "grant_id": {"type": "string"},
                        "key_id": {"type": "string"},
                        "include_all": {"type": "boolean"},
                    },
                    "required": ["action"],
                    "additionalProperties": True,
                },
                handler=_handle_manage_access,
            ),
            "manage_secrets": ToolSpec(
                name="manage_secrets",
                description=(
                    "List, create, update, or delete connector connection secrets "
                    "(never returns raw secret values)."
                ),
                mode="write",
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "create", "update", "delete"],
                        },
                        "secret_id": {"type": "string"},
                        "name": {"type": "string"},
                        "connector_type": {"type": "string"},
                        "secret_value": {"type": "string"},
                        "description": {"type": "string"},
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
                handler=_handle_manage_secrets,
            ),
        }
    )


_register_write_tools()
_register_read_tools()