"""In-app chat: thread CRUD, tool-loop turns, typed event streaming, SME draft confirm."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID

from aiorg import db, llm, mcp_tools
from aiorg.auth import AuthContext
from aiorg.jsonutil import jsonable
from aiorg.metering import UsageEvent, usage_meter
from aiorg.uuid7 import uuid7

MAX_TOOL_ITERATIONS = 8
_HISTORY_MESSAGE_LIMIT = 30
_REFERENCED_THREAD_MESSAGE_LIMIT = 10
_DEFAULT_MODEL = "claude-sonnet-4-6"
_DEFAULT_TITLE = "New chat"
_SATURATION_RECOMMEND_PCT = 80.0

_MUTATION_INVALIDATION_KEYS: dict[str, tuple[str, ...]] = {
    "mutate_context": ("graph", "node_detail", "contexts", "agents"),
    "mutate_agent": ("graph", "node_detail", "contexts", "agents"),
    "mutate_crm": ("crm", "reports", "graph", "node_detail"),
    "manage_flags": ("flags", "graph", "node_detail"),
    "manage_access": ("access", "rbac", "graph"),
    "manage_secrets": ("secrets", "graph"),
}


def _saturation_pct(context_tokens: int, context_window_tokens: int) -> float:
    return round(
        min(100.0, (context_tokens / max(context_window_tokens, 1)) * 100.0),
        1,
    )


def _thread_dict(row: dict[str, Any]) -> dict[str, Any]:
    out = jsonable(row)
    ctx = int(row.get("context_tokens") or 0)
    win = int(row.get("context_window_tokens") or 0)
    sat = _saturation_pct(ctx, win)
    out["saturation_pct"] = sat
    out["recommend_new_chat"] = sat >= _SATURATION_RECOMMEND_PCT
    return out


def _message_dict(row: dict[str, Any]) -> dict[str, Any]:
    return jsonable(row)


def _fetch_thread_row(
    conn,
    *,
    auth: AuthContext,
    thread_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_threads
            where id = %s and tenant_id = %s and user_id = %s
            """,
            (thread_id, auth.tenant_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat thread not found: {thread_id}")
    return row


def list_threads(
    conn,
    *,
    auth: AuthContext,
    limit: int = 50,
) -> list[dict[str, Any]]:
    capped = max(1, min(int(limit), 200))
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_threads
            where tenant_id = %s and user_id = %s
            order by updated_at desc
            limit %s
            """,
            (auth.tenant_id, auth.actor_id, capped),
        )
        rows = cur.fetchall()
    return [_thread_dict(row) for row in rows]


def create_thread(
    conn,
    *,
    auth: AuthContext,
    title: str | None = None,
    model: str | None = None,
    parent_thread_id: UUID | None = None,
) -> dict[str, Any]:
    active_model = model or _DEFAULT_MODEL
    active_title = title if title is not None else _DEFAULT_TITLE
    context_window = llm.model_context_window_tokens(active_model)

    if parent_thread_id is not None:
        _fetch_thread_row(conn, auth=auth, thread_id=parent_thread_id)

    thread_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into chat_threads (
              id, tenant_id, user_id, title, model,
              context_window_tokens, parent_thread_id
            ) values (%s, %s, %s, %s, %s, %s, %s)
            returning *
            """,
            (
                thread_id,
                auth.tenant_id,
                auth.actor_id,
                active_title,
                active_model,
                context_window,
                parent_thread_id,
            ),
        )
        row = cur.fetchone()
    return _thread_dict(row)


def get_thread(
    conn,
    *,
    auth: AuthContext,
    thread_id: UUID,
) -> dict[str, Any]:
    thread = _fetch_thread_row(conn, auth=auth, thread_id=thread_id)
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_messages
            where tenant_id = %s and thread_id = %s
            order by created_at asc
            """,
            (auth.tenant_id, thread_id),
        )
        messages = [_message_dict(m) for m in cur.fetchall()]
    result = _thread_dict(thread)
    result["messages"] = messages
    return result


def delete_thread(
    conn,
    *,
    auth: AuthContext,
    thread_id: UUID,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            delete from chat_threads
            where id = %s and tenant_id = %s and user_id = %s
            returning id
            """,
            (thread_id, auth.tenant_id, auth.actor_id),
        )
        row = cur.fetchone()
    if not row:
        raise LookupError(f"chat thread not found: {thread_id}")
    return {"deleted": True, "id": str(thread_id)}


def _load_recent_messages(
    conn,
    *,
    tenant_id: UUID,
    thread_id: UUID,
    limit: int,
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_messages
            where tenant_id = %s and thread_id = %s
            order by created_at desc
            limit %s
            """,
            (tenant_id, thread_id, limit),
        )
        rows = list(cur.fetchall())
    rows.reverse()
    return rows


def _summarize_referenced_threads(
    conn,
    *,
    auth: AuthContext,
    referenced_thread_ids: list[UUID],
) -> str:
    if not referenced_thread_ids:
        return ""
    unique_ids = list(dict.fromkeys(referenced_thread_ids))
    blocks: list[str] = []
    for ref_id in unique_ids:
        try:
            thread = _fetch_thread_row(conn, auth=auth, thread_id=ref_id)
        except LookupError:
            continue
        title = thread.get("title") or "Untitled chat"
        msgs = _load_recent_messages(
            conn,
            tenant_id=auth.tenant_id,
            thread_id=ref_id,
            limit=_REFERENCED_THREAD_MESSAGE_LIMIT,
        )
        lines: list[str] = [f"### Referenced thread: {title} ({ref_id})"]
        for msg in msgs:
            role = msg.get("role", "user")
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            snippet = content[:400] + ("…" if len(content) > 400 else "")
            lines.append(f"- **{role}**: {snippet}")
        if len(lines) > 1:
            blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "## Referenced prior chats\n" + "\n\n".join(blocks)


def _mcp_tool_catalog_text(auth: AuthContext) -> str:
    lines: list[str] = []
    for tool in mcp_tools.list_mcp_tools(auth):
        lines.append(f"- `{tool['name']}`: {tool.get('description', '').strip()}")
    return "\n".join(lines)


def _build_system_prompt(
    *,
    auth: AuthContext,
    ui_context: dict[str, Any] | None,
    referenced_excerpt: str,
) -> str:
    ui = ui_context or {}
    active_view = ui.get("active_view") or "unknown"
    selected_node_id = ui.get("selected_node_id")
    selected_node_type = ui.get("selected_node_type")

    parts = [
        "You are the AIOrg in-app Global Chat Co-Editor and operations assistant.",
        "AIOrg models the tenant as an org graph of **context** nodes (knowledge, collections, CRM-linked "
        "artifacts) and **agent** nodes (LLM or handler executors) with RBAC swimlane permissions.",
        "Respect the caller's token scope and department permissions; never bypass SME gates.",
        "",
        "## Communication style",
        "- Default to 1–2 complete sentences. The user will ask follow-up questions if they want more detail.",
        "- Lead with the answer and include only the reasoning necessary to understand it.",
        "- Omit introductions, recaps, filler, unsolicited next-step suggestions, and redundant explanations.",
        "- Keep sentences complete and clear; never be cryptic.",
        "- Expand only when explicitly requested or when essential to answering the request "
        "(for example, listing multiple records or showing a drafted prompt).",
        "- Distinguish facts from assumptions, and disclose missing data or tool errors.",
        "- Do not dump raw tool output or repeat details already shown in inline UI cards "
        "(`entity_link`, `sme_draft_review`).",
        "- Prefer short prose and `- ` bullets (the chat UI does not render Markdown tables).",
        "",
        "When the user needs to make a decision, end in this format:",
        "",
        "**What I understand**",
        "- <relevant fact>",
        "- <relevant fact>",
        "",
        "**What I need from you**",
        "",
        "<specific decision or choice>",
        "",
        "**Recommendation:** <one-sentence recommendation with reason>",
        "",
        "## MCP tools (use when data or mutations are needed)",
        _mcp_tool_catalog_text(auth),
        "",
        "## SME review rules",
        "`mutate_agent` and `mutate_context` run template-backed SME assessment. When assessment is "
        "`worried` or `terrified` and `force` is not true, the tool returns `force_required: true` "
        "with a staged draft — summarize the risk briefly using the decision format above without "
        "repeating the full card text, and wait for the user to confirm via the UI card.",
        "Do not set `force: true` unless the user explicitly confirms they want to commit anyway.",
        "",
        "## Current UI context",
        f"- active_view: {active_view}",
        f"- selected_node_id: {selected_node_id or '(none)'}",
        f"- selected_node_type: {selected_node_type or '(none)'}",
        f"- tenant: {auth.tenant_slug} · actor: {auth.actor_id}",
    ]
    if referenced_excerpt.strip():
        parts.extend(["", referenced_excerpt.strip()])
    return "\n".join(parts)


def _append_history_to_llm_messages(
    llm_messages: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    for msg in history:
        role = msg.get("role")
        if role == "user":
            llm_messages.append({"role": "user", "content": msg.get("content") or ""})
            continue
        if role != "assistant":
            continue
        tool_calls_raw = msg.get("tool_calls") or []
        assistant_entry: dict[str, Any] = {
            "role": "assistant",
            "content": msg.get("content") or "",
        }
        replay_tool_calls: list[dict[str, Any]] = []
        if isinstance(tool_calls_raw, list) and tool_calls_raw:
            for tc in tool_calls_raw:
                if not isinstance(tc, dict):
                    continue
                tc_id = tc.get("tool_call_id") or tc.get("id")
                tc_name = tc.get("name")
                if not tc_id or not tc_name:
                    continue
                replay_tool_calls.append(
                    {
                        "id": str(tc_id),
                        "name": str(tc_name),
                        "arguments": dict(tc.get("arguments") or {}),
                    },
                )
            if replay_tool_calls:
                assistant_entry["tool_calls"] = replay_tool_calls
        llm_messages.append(assistant_entry)
        if replay_tool_calls:
            for tc in tool_calls_raw:
                if not isinstance(tc, dict):
                    continue
                tc_id = tc.get("tool_call_id") or tc.get("id")
                tc_name = tc.get("name")
                if not tc_id or not tc_name:
                    continue
                result_payload = tc.get("result")
                if result_payload is None and tc.get("ok") is False:
                    result_payload = {"error": tc.get("summary") or "tool failed"}
                content = (
                    json.dumps(result_payload, default=str)
                    if result_payload is not None
                    else (tc.get("summary") or "ok")
                )
                llm_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc_id),
                        "name": str(tc_name),
                        "content": content,
                    },
                )


def _tool_call_summary(
    name: str,
    *,
    ok: bool,
    arguments: dict[str, Any],
    result: Any,
) -> str:
    if not ok:
        if isinstance(result, dict) and result.get("error"):
            return f"{name} failed: {result['error']}"
        return f"{name} failed"

    if isinstance(result, dict):
        if result.get("force_required"):
            assessment = result.get("assessment", "worried")
            return f"{name} held draft for SME review ({assessment})"
        if "node_count" in result or "edge_count" in result:
            nodes = result.get("node_count", 0)
            edges = result.get("edge_count", 0)
            return f"Loaded org graph ({nodes} nodes, {edges} edges)"
        if "total" in result:
            return f"{name}: total {result.get('total')}"
        if "count" in result:
            return f"{name}: {result.get('count')} item(s)"
        inner = result.get("result")
        if isinstance(inner, dict):
            title = inner.get("title") or inner.get("name")
            if title:
                return f"{name} updated {title}"
        if result.get("applied") is True:
            return f"{name} applied successfully"
        if result.get("summary"):
            return str(result["summary"])

    action = arguments.get("action")
    if action:
        return f"{name} ({action}) completed"
    return f"{name} completed"


def _extract_entity(
    tool_name: str,
    tool_result: dict[str, Any],
) -> dict[str, Any] | None:
    payload: dict[str, Any] | None = None
    inner = tool_result.get("result")
    if isinstance(inner, dict):
        payload = inner
    elif isinstance(tool_result, dict):
        payload = tool_result

    if not payload:
        return None

    if "agent" in payload and isinstance(payload["agent"], dict):
        agent = payload["agent"]
        node_id = agent.get("id")
        if node_id:
            return {
                "node_type": "agent",
                "node_id": str(node_id),
                "title": agent.get("name") or agent.get("title") or "Agent",
            }

    if "context" in payload and isinstance(payload["context"], dict):
        ctx = payload["context"]
        node_id = ctx.get("id")
        if node_id:
            return {
                "node_type": "context",
                "node_id": str(node_id),
                "title": ctx.get("title") or "Context",
            }

    node_id = payload.get("id") or payload.get("agent_id") or payload.get("context_id")
    if not node_id:
        return None

    node_type = "agent" if tool_name == "mutate_agent" else "context"
    if tool_name not in ("mutate_agent", "mutate_context"):
        if payload.get("node_kind") or payload.get("path"):
            node_type = "context"
        elif payload.get("slug") or payload.get("executor_kind"):
            node_type = "agent"

    title = payload.get("title") or payload.get("name") or payload.get("slug") or "Node"
    return {"node_type": node_type, "node_id": str(node_id), "title": str(title)}


def _compute_ui_effects(
    *,
    tool_name: str | None,
    tool_result: dict[str, Any] | None,
    invalidate_keys: set[str],
    affected_node_ids: list[dict[str, Any]],
    navigate_hint: dict[str, Any] | None,
) -> dict[str, Any]:
    if tool_name and tool_name in _MUTATION_INVALIDATION_KEYS and tool_result:
        for key in _MUTATION_INVALIDATION_KEYS[tool_name]:
            invalidate_keys.add(key)
        entity = _extract_entity(tool_name, tool_result)
        if entity and entity not in affected_node_ids:
            affected_node_ids.append(entity)
    return {
        "invalidate_keys": sorted(invalidate_keys),
        "affected_node_ids": affected_node_ids,
        "navigate": navigate_hint,
    }


def iter_chat_turn_events(
    *,
    auth: AuthContext,
    thread_id: UUID,
    message: str,
    model: str | None = None,
    ui_context: dict[str, Any] | None = None,
    referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None,
    simulate_saturation: bool = False,
) -> Iterator[dict[str, Any]]:
    text = (message or "").strip()
    if not text:
        raise ValueError("message must not be empty")

    turn_started = time.monotonic()

    ref_ids = list(referenced_thread_ids or [])
    active_provider = provider or llm.get_llm_provider()

    with db.connect(tenant_id=auth.tenant_id) as conn:
        thread = _fetch_thread_row(conn, auth=auth, thread_id=thread_id)
        usage_meter.require_allowance(conn, tenant_id=auth.tenant_id)
        history = _load_recent_messages(
            conn,
            tenant_id=auth.tenant_id,
            thread_id=thread_id,
            limit=_HISTORY_MESSAGE_LIMIT,
        )
        referenced_excerpt = _summarize_referenced_threads(
            conn,
            auth=auth,
            referenced_thread_ids=ref_ids,
        )

        user_msg_id = uuid7()
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into chat_messages (
                  id, tenant_id, thread_id, role, content, referenced_thread_ids
                ) values (%s, %s, %s, 'user', %s, %s)
                """,
                (
                    user_msg_id,
                    auth.tenant_id,
                    thread_id,
                    text,
                    ref_ids,
                ),
            )
            if (thread.get("title") or "") == _DEFAULT_TITLE:
                new_title = text[:60]
                cur.execute(
                    """
                    update chat_threads
                    set title = %s, updated_at = now()
                    where id = %s and tenant_id = %s
                    """,
                    (new_title, thread_id, auth.tenant_id),
                )
                thread["title"] = new_title

    active_model = model or thread["model"]
    system_prompt = _build_system_prompt(
        auth=auth,
        ui_context=ui_context,
        referenced_excerpt=referenced_excerpt,
    )

    llm_messages: list[dict[str, Any]] = []
    _append_history_to_llm_messages(llm_messages, history)
    llm_messages.append({"role": "user", "content": text})

    tools = mcp_tools.list_mcp_tools(auth)

    turn_input_tokens = 0
    turn_output_tokens = 0
    turn_cost_usd = Decimal("0")
    last_context_tokens = 0
    last_provider = "unknown"

    thinking_steps: list[dict[str, Any]] = []
    recorded_tool_calls: list[dict[str, Any]] = []
    ui_cards: list[dict[str, Any]] = []
    invalidate_keys: set[str] = set()
    affected_node_ids: list[dict[str, Any]] = []
    navigate_hint: dict[str, Any] | None = None

    final_text = ""

    for _iteration in range(MAX_TOOL_ITERATIONS):
        force_required_meta = False
        for prior in recorded_tool_calls:
            prior_result = prior.get("result")
            if isinstance(prior_result, dict) and prior_result.get("force_required"):
                force_required_meta = True
                break

        resp = active_provider.invoke(
            llm.LlmRequest(
                model=active_model,
                system=system_prompt,
                messages=llm_messages,
                tools=tools,
                metadata={
                    "include_thinking": True,
                    "simulate_saturation": simulate_saturation,
                    "force_required": force_required_meta,
                    **(
                        {"references": [str(rid) for rid in ref_ids]}
                        if ref_ids
                        else {}
                    ),
                },
            ),
        )

        turn_input_tokens += resp.input_tokens
        turn_output_tokens += resp.output_tokens
        turn_cost_usd += resp.cost_usd
        last_context_tokens = resp.input_tokens + resp.output_tokens
        last_provider = resp.provider

        if resp.thinking:
            thinking_steps.append({"text": resp.thinking})
            yield {"type": "thinking_delta", "text": resp.thinking}

        if resp.tool_calls:
            preamble_text = (resp.text or "").strip()
            if preamble_text and preamble_text != (resp.thinking or "").strip():
                thinking_steps.append({"text": preamble_text})
                yield {"type": "thinking_delta", "text": preamble_text}

            raw_payload = resp.raw if isinstance(resp.raw, dict) else {}
            thinking_blocks = [
                b
                for b in (raw_payload.get("content") or [])
                if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking")
            ]
            bedrock_reasoning_blocks = [
                b
                for b in (
                    ((raw_payload.get("output") or {}).get("message") or {}).get("content") or []
                )
                if isinstance(b, dict) and "reasoningContent" in b
            ]
            llm_messages.append(
                {
                    "role": "assistant",
                    "content": resp.text or "",
                    "thinking_blocks": thinking_blocks,
                    "bedrock_reasoning_blocks": bedrock_reasoning_blocks,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                        }
                        for tc in resp.tool_calls
                    ],
                },
            )

            for tc in resp.tool_calls:
                yield {
                    "type": "tool_call_start",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "arguments": tc.arguments,
                }

                tool_ok = True
                tool_result: Any = None
                try:
                    with db.connect(tenant_id=auth.tenant_id) as tool_conn:
                        tool_result = mcp_tools.call_mcp_tool(
                            tool_conn,
                            auth=auth,
                            name=tc.name,
                            arguments=tc.arguments,
                            record_usage=True,
                        )
                except (PermissionError, LookupError, ValueError, Exception) as exc:
                    tool_ok = False
                    tool_result = {"error": str(exc)}

                summary = _tool_call_summary(
                    tc.name,
                    ok=tool_ok,
                    arguments=tc.arguments,
                    result=tool_result,
                )
                recorded_tool_calls.append(
                    {
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "arguments": tc.arguments,
                        "ok": tool_ok,
                        "summary": summary,
                        "result": tool_result,
                    },
                )

                yield {
                    "type": "tool_call_result",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "ok": tool_ok,
                    "summary": summary,
                    "result": tool_result,
                }

                if (
                    tool_ok
                    and tc.name in ("mutate_agent", "mutate_context")
                    and isinstance(tool_result, dict)
                    and tool_result.get("force_required") is True
                ):
                    card = {
                        "id": str(uuid7()),
                        "kind": "sme_draft_review",
                        "status": "pending",
                        "assessment": tool_result.get("assessment", "worried"),
                        "advice": tool_result.get("advice", ""),
                        "tool": tc.name,
                        "arguments": (tool_result.get("draft") or {}).get("arguments")
                        or tc.arguments,
                        "matched_templates": tool_result.get("matched_templates") or [],
                        "title": (
                            f"SME {str(tool_result.get('assessment', 'worried')).title()} Review"
                        ),
                    }
                    ui_cards.append(card)
                    yield {"type": "ui_card", "card": card}

                if tool_ok and tc.name in _MUTATION_INVALIDATION_KEYS:
                    for key in _MUTATION_INVALIDATION_KEYS[tc.name]:
                        invalidate_keys.add(key)
                    if isinstance(tool_result, dict):
                        entity = _extract_entity(tc.name, tool_result)
                        if entity:
                            affected_node_ids.append(entity)
                            link_card = {
                                "id": str(uuid7()),
                                "kind": "entity_link",
                                "node_type": entity["node_type"],
                                "node_id": entity["node_id"],
                                "title": entity["title"],
                            }
                            ui_cards.append(link_card)
                            yield {"type": "ui_card", "card": link_card}
                            navigate_hint = {
                                "node_type": entity["node_type"],
                                "node_id": entity["node_id"],
                                "open_drawer": True,
                            }

                llm_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(tool_result, default=str),
                    },
                )
            continue

        final_text = resp.text or ""
        yield {"type": "text_delta", "text": final_text}
        break

    context_window = llm.model_context_window_tokens(active_model)
    new_context_tokens = max(int(thread.get("context_tokens") or 0), last_context_tokens)
    saturation_pct = _saturation_pct(new_context_tokens, context_window)
    recommend_new_chat = saturation_pct >= _SATURATION_RECOMMEND_PCT

    ui_effects = {
        "invalidate_keys": sorted(invalidate_keys),
        "affected_node_ids": affected_node_ids,
        "navigate": navigate_hint,
    }
    usage_snapshot = {
        "context_tokens": new_context_tokens,
        "context_window_tokens": context_window,
        "saturation_pct": saturation_pct,
        "recommend_new_chat": recommend_new_chat,
        "input_tokens": turn_input_tokens,
        "output_tokens": turn_output_tokens,
        "cost_usd": float(turn_cost_usd),
    }

    assistant_msg_id = uuid7()
    total_tokens = turn_input_tokens + turn_output_tokens
    unit_cost = (
        (turn_cost_usd / Decimal(total_tokens))
        if total_tokens > 0
        else Decimal("0")
    )

    with db.connect(tenant_id=auth.tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into chat_messages (
                  id, tenant_id, thread_id, role, content,
                  thinking_steps, tool_calls, ui_cards, ui_effects,
                  input_tokens, output_tokens, cost_usd
                ) values (
                  %s, %s, %s, 'assistant', %s,
                  %s, %s, %s, %s,
                  %s, %s, %s
                )
                """,
                (
                    assistant_msg_id,
                    auth.tenant_id,
                    thread_id,
                    final_text,
                    db.jsonb(thinking_steps),
                    db.jsonb(recorded_tool_calls),
                    db.jsonb(ui_cards),
                    db.jsonb(ui_effects),
                    turn_input_tokens,
                    turn_output_tokens,
                    turn_cost_usd,
                ),
            )
            cur.execute(
                """
                update chat_threads
                set
                  model = %s,
                  context_tokens = %s,
                  context_window_tokens = %s,
                  total_input_tokens = total_input_tokens + %s,
                  total_output_tokens = total_output_tokens + %s,
                  total_cost_usd = total_cost_usd + %s,
                  updated_at = now()
                where id = %s and tenant_id = %s
                returning *
                """,
                (
                    active_model,
                    new_context_tokens,
                    context_window,
                    turn_input_tokens,
                    turn_output_tokens,
                    turn_cost_usd,
                    thread_id,
                    auth.tenant_id,
                ),
            )
            updated_thread = cur.fetchone()

        usage_meter.record(
            conn,
            UsageEvent(
                tenant_id=auth.tenant_id,
                provider=last_provider,
                meter_kind="chat_tokens",
                quantity=total_tokens,
                unit="token",
                source_type="chat_turn",
                source_id=assistant_msg_id,
                unit_cost_usd=unit_cost,
                raw_unit_cost_usd=unit_cost,
                metadata={
                    "thread_id": str(thread_id),
                    "model": active_model,
                    "input_tokens": turn_input_tokens,
                    "output_tokens": turn_output_tokens,
                    "context_tokens": new_context_tokens,
                    "saturation_pct": saturation_pct,
                },
            ),
        )
        elapsed = max(0.01, time.monotonic() - turn_started)
        gb_seconds = max(
            Decimal("0.01"),
            Decimal(str(elapsed)).quantize(Decimal("0.001")),
        )
        usage_meter.record(
            conn,
            UsageEvent(
                tenant_id=auth.tenant_id,
                provider="aws",
                meter_kind="lambda_gb_seconds",
                meter_key="aws:lambda_gb_seconds",
                quantity=gb_seconds,
                unit="gb_second",
                source_type="compute",
                source_id=assistant_msg_id,
                metadata={
                    "thread_id": str(thread_id),
                    "model": active_model,
                    "origin": "chat_turn",
                },
            ),
        )

    serialized_assistant = _message_dict(
        {
            "id": assistant_msg_id,
            "tenant_id": auth.tenant_id,
            "thread_id": thread_id,
            "role": "assistant",
            "content": final_text,
            "thinking_steps": thinking_steps,
            "tool_calls": recorded_tool_calls,
            "ui_cards": ui_cards,
            "ui_effects": ui_effects,
            "referenced_thread_ids": [],
            "input_tokens": turn_input_tokens,
            "output_tokens": turn_output_tokens,
            "cost_usd": turn_cost_usd,
        },
    )
    serialized_thread = _thread_dict(updated_thread)

    yield {"type": "ui_effects", "effects": ui_effects}
    yield {"type": "usage_snapshot", "usage": usage_snapshot}
    yield {
        "type": "done",
        "message": serialized_assistant,
        "thread": serialized_thread,
    }


def run_chat_turn(
    *,
    auth: AuthContext,
    thread_id: UUID,
    message: str,
    model: str | None = None,
    ui_context: dict[str, Any] | None = None,
    referenced_thread_ids: list[UUID] | None = None,
    provider: llm.LlmProvider | None = None,
    simulate_saturation: bool = False,
) -> dict[str, Any]:
    events = list(
        iter_chat_turn_events(
            auth=auth,
            thread_id=thread_id,
            message=message,
            model=model,
            ui_context=ui_context,
            referenced_thread_ids=referenced_thread_ids,
            provider=provider,
            simulate_saturation=simulate_saturation,
        ),
    )
    done_evt = next(e for e in reversed(events) if e.get("type") == "done")
    ui_effects = next(
        (e["effects"] for e in events if e.get("type") == "ui_effects"),
        {},
    )
    usage_snapshot = next(
        (e["usage"] for e in events if e.get("type") == "usage_snapshot"),
        {},
    )
    return {
        "message": done_evt["message"],
        "thread": done_evt["thread"],
        "events": events,
        "ui_effects": ui_effects,
        "usage": usage_snapshot,
    }


def confirm_draft(
    conn,
    *,
    auth: AuthContext,
    thread_id: UUID,
    message_id: UUID,
    card_id: str,
    decision: str,
) -> dict[str, Any]:
    if decision not in {"force", "cancel"}:
        raise ValueError("decision must be 'force' or 'cancel'")

    _fetch_thread_row(conn, auth=auth, thread_id=thread_id)

    with conn.cursor() as cur:
        cur.execute(
            """
            select *
            from chat_messages
            where id = %s and thread_id = %s and tenant_id = %s and role = 'assistant'
            """,
            (message_id, thread_id, auth.tenant_id),
        )
        msg_row = cur.fetchone()
    if not msg_row:
        raise LookupError(f"assistant message not found: {message_id}")

    ui_cards = list(msg_row.get("ui_cards") or [])
    card: dict[str, Any] | None = None
    for item in ui_cards:
        if isinstance(item, dict) and item.get("id") == card_id and item.get("kind") == "sme_draft_review":
            card = item
            break
    if card is None:
        raise LookupError(f"draft review card not found: {card_id}")

    if card.get("status") != "pending":
        raise ValueError(f"draft card already {card.get('status')}")

    if decision == "cancel":
        card["status"] = "cancelled"
        with conn.cursor() as cur:
            cur.execute(
                """
                update chat_messages
                set ui_cards = %s
                where id = %s and tenant_id = %s
                """,
                (db.jsonb(ui_cards), message_id, auth.tenant_id),
            )
        return {
            "status": "cancelled",
            "card": card,
            "ui_effects": {"invalidate_keys": [], "affected_node_ids": []},
        }

    forced_args = {**dict(card.get("arguments") or {}), "force": True}
    res = mcp_tools.call_mcp_tool(
        conn,
        auth=auth,
        name=str(card["tool"]),
        arguments=forced_args,
        record_usage=True,
    )

    card["status"] = "committed"
    card["commit_result"] = res

    invalidate_keys: set[str] = set()
    affected_node_ids: list[dict[str, Any]] = []
    navigate_hint: dict[str, Any] | None = None
    tool_name = str(card.get("tool") or "")
    ui_effects = _compute_ui_effects(
        tool_name=tool_name,
        tool_result=res if isinstance(res, dict) else None,
        invalidate_keys=invalidate_keys,
        affected_node_ids=affected_node_ids,
        navigate_hint=navigate_hint,
    )
    if ui_effects["affected_node_ids"]:
        entity = ui_effects["affected_node_ids"][-1]
        ui_effects["navigate"] = {
            "node_type": entity["node_type"],
            "node_id": entity["node_id"],
            "open_drawer": True,
        }

    with conn.cursor() as cur:
        cur.execute(
            """
            update chat_messages
            set ui_cards = %s
            where id = %s and tenant_id = %s
            """,
            (db.jsonb(ui_cards), message_id, auth.tenant_id),
        )
        cur.execute(
            """
            update chat_threads
            set updated_at = now()
            where id = %s and tenant_id = %s
            """,
            (thread_id, auth.tenant_id),
        )

    return {
        "status": "committed",
        "card": card,
        "result": res,
        "ui_effects": ui_effects,
    }