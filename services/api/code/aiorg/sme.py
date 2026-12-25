"""Domain SME assessment advisor and committed-state flag synchronization.

Used both for pre-commit MCP draft gating (`evaluate_sme_assessment`) and for
post-commit Tier-A supervisor flag synchronization (`sync_agent_sme_flag` /
`sync_context_sme_flag`) over the full committed node state.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from aiorg import blobs
from aiorg.supervisor.flags import record_sme_assessment_flag
from aiorg.supervisor.policy import singleton_violation_message

if TYPE_CHECKING:
    from aiorg.auth import AuthContext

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
_REPORT_AGENT_TOKENS = (
    "dashboard",
    "pipeline forecast report",
    "renewal report",
)


def _parse_uuid_optional(raw: Any) -> UUID | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        return raw if isinstance(raw, UUID) else UUID(str(raw).strip())
    except (ValueError, TypeError):
        return None


def _concat_text_fields(mapping: dict[str, Any], *keys: str) -> str:
    parts: list[str] = []
    for key in keys:
        val = mapping.get(key)
        if val is not None and str(val).strip():
            parts.append(str(val))
    return "\n".join(parts)


def contains_raw_secret(text: str | None) -> bool:
    if not text:
        return False
    return any(pat.search(text) for pat in _SECRET_PATTERNS)


def _secret_scan_arguments(arguments: dict[str, Any]) -> bool:
    for key in ("prompt", "markdown", "body"):
        val = arguments.get(key)
        if isinstance(val, str) and contains_raw_secret(val):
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
    target_type: str,
    template_ref: str | None,
    search_text: str,
) -> list[dict[str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select slug, name
            from node_templates
            where target_type = %s
            order by slug
            """,
            (target_type,),
        )
        templates = cur.fetchall()

    matched: list[dict[str, str]] = []
    if template_ref:
        for row in templates:
            if row["slug"] == str(template_ref):
                matched.append({"template_ref": row["slug"], "name": row["name"]})
                break

    hay = search_text.lower()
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
            select a.id, a.slug, a.name, a.description, a.department,
                   a.active_version_id, av.executor_kind, av.handler_ref,
                   av.prompt, av.template_ref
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
    if path in ("conversations/account-prospect", "raw/prospect-calls"):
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
        parsed = _parse_uuid_optional(raw)
        if parsed is not None:
            out.append(parsed)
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


def _resolve_agent_id_optional(
    conn, *, tenant_id: UUID, arguments: dict[str, Any]
) -> UUID | None:
    parsed = _parse_uuid_optional(arguments.get("agent_id"))
    if parsed is not None:
        return parsed
    slug = arguments.get("slug")
    if slug and str(slug).strip():
        with conn.cursor() as cur:
            cur.execute(
                "select id from agents where tenant_id = %s and slug = %s",
                (tenant_id, str(slug).strip()),
            )
            row = cur.fetchone()
        if row:
            return row["id"]
    return None


def _resolve_context_row_optional(
    conn, *, tenant_id: UUID, arguments: dict[str, Any]
) -> dict[str, Any] | None:
    cid = _parse_uuid_optional(arguments.get("context_id"))
    with conn.cursor() as cur:
        if cid is not None:
            cur.execute(
                """
                select id, path, title, node_kind, department, collection_mode,
                       parent_context_id
                from contexts
                where tenant_id = %s and id = %s and not is_archived
                """,
                (tenant_id, cid),
            )
            row = cur.fetchone()
            return dict(row) if row else None
        path = arguments.get("path")
        if path and str(path).strip():
            cur.execute(
                """
                select id, path, title, node_kind, department, collection_mode,
                       parent_context_id
                from contexts
                where tenant_id = %s and path = %s and not is_archived
                """,
                (tenant_id, str(path).strip()),
            )
            row = cur.fetchone()
            return dict(row) if row else None
    return None


def _assess_agent_state(
    conn,
    *,
    tenant_id: UUID,
    state: dict[str, Any],
    agent_id: UUID | None,
    agent_slug_name: str,
    executor_kind: str,
    prompt: str | None,
    input_ids: list[UUID],
    output_context_ids: list[UUID],
    output_agent_ids: list[UUID],
    combined_report_text: str | None = None,
) -> None:
    if contains_raw_secret(prompt):
        _upgrade_assessment(
            state,
            level="terrified",
            advice=(
                "Raw secret material was detected in prompt/markdown/body. Store credentials "
                "in Connection Secrets via manage_secrets and bind connection_id instead of "
                "embedding secrets in node content."
            ),
        )

    if output_context_ids:
        contexts = _fetch_contexts_by_ids(
            conn, tenant_id=tenant_id, context_ids=output_context_ids
        )
        for cid in output_context_ids:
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
                    tenant_id=tenant_id,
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

    if output_agent_ids and agent_id and agent_id in output_agent_ids:
        _upgrade_assessment(
            state,
            level="terrified",
            advice="Agent outputs cannot target the same agent (self-loop).",
        )

    if input_ids:
        contexts = _fetch_contexts_by_ids(
            conn, tenant_id=tenant_id, context_ids=input_ids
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

    if combined_report_text:
        lowered = combined_report_text.lower()
        if any(token in lowered for token in _REPORT_AGENT_TOKENS):
            _upgrade_assessment(
                state,
                level="worried",
                advice=(
                    "Prefer deterministic SQL reports in the Reports view "
                    "(pipeline-forecast, upcoming-renewals) instead of agent-owned "
                    "dashboards or report agents."
                ),
            )

    if executor_kind == "llm" and prompt is not None and len(str(prompt).strip()) < 10:
        _upgrade_assessment(
            state,
            level="terrified",
            advice=(
                "LLM agents need a clear, grounded prompt (or start from a node_templates "
                "template) — prompts shorter than 10 characters are not actionable."
            ),
        )


def _assess_context_state(
    *,
    state: dict[str, Any],
    node_kind: str,
    collection_mode: str | None,
    title: str,
    markdown: str | None,
    writer_count: int,
) -> None:
    if contains_raw_secret(markdown):
        _upgrade_assessment(
            state,
            level="terrified",
            advice=(
                "Raw secret material was detected in prompt/markdown/body. Store credentials "
                "in Connection Secrets via manage_secrets and bind connection_id instead of "
                "embedding secrets in node content."
            ),
        )

    if node_kind == "guidance" and writer_count > 0:
        _upgrade_assessment(
            state,
            level="terrified",
            advice=(
                "Guidance contexts are strictly human-owned (inputs = []). "
                "Remove agent writers from guidance.set_connections."
            ),
        )
    if node_kind == "document" and writer_count > 1:
        _upgrade_assessment(
            state,
            level="worried",
            advice=(
                "Document contexts should have single-writer ownership. "
                "Use a collection (keyed or append_only) for multiple writers."
            ),
        )
    if node_kind == "collection" and collection_mode == "append_only":
        title_l = title.lower()
        if any(token in title_l for token in _STATEFUL_ENTITY_TOKENS):
            _upgrade_assessment(
                state,
                level="worried",
                advice=(
                    "Stateful entity collections (accounts, opportunities, contacts, call notes, "
                    "issues, gaps) should use collection_mode='keyed' so records update in place."
                ),
            )


def evaluate_sme_assessment(
    conn,
    *,
    auth: AuthContext,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    target_type = "agent" if tool_name == "mutate_agent" else "context"
    matched_templates = _matched_templates(
        conn,
        target_type=target_type,
        template_ref=arguments.get("template_ref"),
        search_text=_concat_text_fields(
            arguments, "name", "title", "description", "prompt", "node_kind"
        ),
    )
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
        agent_id = _resolve_agent_id_optional(
            conn, tenant_id=auth.tenant_id, arguments=arguments
        )
        agent_brief = (
            _load_agent_brief(conn, tenant_id=auth.tenant_id, agent_id=agent_id)
            if agent_id
            else None
        )
        singleton_msg = singleton_violation_message(
            agent_brief or arguments.get("slug"), action=action
        )
        if singleton_msg:
            _upgrade_assessment(state, level="terrified", advice=singleton_msg)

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

        if action in ("create", "update_version", "set_connections"):
            _assess_agent_state(
                conn,
                tenant_id=auth.tenant_id,
                state=state,
                agent_id=agent_id,
                agent_slug_name=agent_slug_name,
                executor_kind=executor_kind,
                prompt=arguments.get("prompt") if action in ("create", "update_version") else None,
                input_ids=_uuid_list_from_argument(
                    arguments, "source_context_ids", "input_context_ids"
                ),
                output_context_ids=_uuid_list_from_argument(
                    arguments, "output_context_ids", "target_context_ids"
                ),
                output_agent_ids=_uuid_list_from_argument(
                    arguments, "output_agent_ids", "target_agent_ids"
                ),
                combined_report_text=(
                    _concat_text_fields(arguments, "name", "description", "prompt")
                    if action == "create"
                    else None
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
        context_row = _resolve_context_row_optional(
            conn, tenant_id=auth.tenant_id, arguments=arguments
        )
        node_kind = str(
            arguments.get("node_kind") or (context_row or {}).get("node_kind") or ""
        )
        collection_mode = arguments.get("collection_mode") or (context_row or {}).get(
            "collection_mode"
        )
        writers = (
            arguments.get("input_agent_ids") or []
            if action == "set_connections"
            else []
        )
        _assess_context_state(
            state=state,
            node_kind=node_kind,
            collection_mode=collection_mode if action == "create" else None,
            title=str(arguments.get("title") or (context_row or {}).get("title") or ""),
            markdown=arguments.get("markdown") if isinstance(arguments.get("markdown"), str) else None,
            writer_count=len(writers),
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
                t["template_ref"] == str(arguments["template_ref"])
                for t in matched_templates
            )
        ) or (
            action == "commit_version"
            and (context_row or {}).get("node_kind") == "guidance"
        ):
            state["assessment"] = "solid"
            state["advice"] = (
                "Human-owned guidance or template-backed context change looks sound."
            )
        elif action in ("create", "commit_version", "upsert_child"):
            state["assessment"] = "good"
            state["advice"] = "Standard context versioning or collection child mutation."
        else:
            state["assessment"] = "neutral"
            state["advice"] = (
                "Operational context/metadata change with no additional SME concerns."
            )

    if not state["advice"]:
        state["advice"] = "No SME concerns detected for this mutation."
    return state


def sync_agent_sme_flag(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
) -> dict[str, Any] | None:
    """Evaluate full committed agent state (prompt + active wiring) and sync [SME] flag."""
    brief = _load_agent_brief(conn, tenant_id=tenant_id, agent_id=agent_id)
    if not brief or not brief.get("active_version_id"):
        return None

    version_id = brief["active_version_id"]
    with conn.cursor() as cur:
        cur.execute(
            """
            select source_context_id
            from agent_version_sources
            where tenant_id = %s and agent_version_id = %s
            """,
            (tenant_id, version_id),
        )
        input_ids = [row["source_context_id"] for row in cur.fetchall()]
        cur.execute(
            """
            select target_context_id, target_agent_id
            from agent_version_outputs
            where tenant_id = %s and agent_version_id = %s
            """,
            (tenant_id, version_id),
        )
        out_rows = cur.fetchall()

    output_context_ids = [
        r["target_context_id"] for r in out_rows if r.get("target_context_id")
    ]
    output_agent_ids = [
        r["target_agent_id"] for r in out_rows if r.get("target_agent_id")
    ]

    search_text = _concat_text_fields(brief, "name", "description", "prompt")
    matched = _matched_templates(
        conn,
        target_type="agent",
        template_ref=brief.get("template_ref"),
        search_text=search_text,
    )
    state: dict[str, Any] = {
        "assessment": "good",
        "advice": "",
        "matched_templates": matched,
    }
    _assess_agent_state(
        conn,
        tenant_id=tenant_id,
        state=state,
        agent_id=agent_id,
        agent_slug_name=f"{brief.get('slug') or ''} {brief.get('name') or ''}".lower(),
        executor_kind=str(brief.get("executor_kind") or "llm"),
        prompt=brief.get("prompt"),
        input_ids=input_ids,
        output_context_ids=output_context_ids,
        output_agent_ids=output_agent_ids,
        combined_report_text=search_text,
    )
    return record_sme_assessment_flag(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        assessment=state["assessment"],
        advice=state["advice"],
        matched_templates=matched,
    )


def sync_context_sme_flag(
    conn,
    *,
    tenant_id: UUID,
    context_id: UUID,
    latest_markdown: str | None = None,
) -> dict[str, Any] | None:
    """Evaluate full committed context state (content + writers + mode) and sync [SME] flag."""
    with conn.cursor() as cur:
        cur.execute(
            """
            select id, path, title, node_kind, collection_mode, parent_context_id,
                   current_version_id, metadata
            from contexts
            where tenant_id = %s and id = %s and not is_archived
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
        if not row:
            return None

        root_row = dict(row)
        if row.get("parent_context_id"):
            cur.execute(
                """
                select id, path, title, node_kind, collection_mode, parent_context_id,
                       current_version_id, metadata
                from contexts
                where tenant_id = %s and id = %s and not is_archived
                """,
                (tenant_id, row["parent_context_id"]),
            )
            parent = cur.fetchone()
            if parent:
                root_row = dict(parent)

        root_id = root_row["id"]
        cur.execute(
            """
            select count(distinct a.id)::int as n
            from agent_version_outputs avo
            join agents a
              on a.tenant_id = avo.tenant_id
             and a.active_version_id = avo.agent_version_id
            where avo.tenant_id = %s and avo.target_context_id = %s
            """,
            (tenant_id, root_id),
        )
        writer_count = int((cur.fetchone() or {}).get("n") or 0)

    markdown = latest_markdown
    if (
        markdown is None
        and root_row["node_kind"] in ("document", "guidance")
        and root_row.get("current_version_id")
    ):
        try:
            markdown = blobs.read_context_markdown(
                conn, tenant_id=tenant_id, context_id=root_id
            )
        except Exception:
            markdown = None

    metadata = root_row.get("metadata") or {}
    template_ref = metadata.get("template_ref") if isinstance(metadata, dict) else None
    matched = _matched_templates(
        conn,
        target_type="context",
        template_ref=template_ref,
        search_text=f"{root_row.get('title') or ''} {root_row.get('node_kind') or ''}",
    )
    state: dict[str, Any] = {
        "assessment": "good",
        "advice": "",
        "matched_templates": matched,
    }
    _assess_context_state(
        state=state,
        node_kind=str(root_row.get("node_kind") or ""),
        collection_mode=root_row.get("collection_mode"),
        title=str(root_row.get("title") or ""),
        markdown=markdown,
        writer_count=writer_count,
    )
    return record_sme_assessment_flag(
        conn,
        tenant_id=tenant_id,
        context_id=root_id,
        assessment=state["assessment"],
        advice=state["advice"],
        matched_templates=matched,
    )
