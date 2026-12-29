"""Chat system prompt and cross-turn history replay."""

from __future__ import annotations

from typing import Any

from aiorg import mcp_tools
from aiorg.auth import AuthContext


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


def append_history_to_llm_messages(
    llm_messages: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> None:
    """Replay prior turns as clean user/assistant prose.

    Persisted assistant rows flatten multi-iteration tool calls without provider
    reasoning signatures; replaying them as raw toolUse/toolResult blocks violates
    Bedrock Converse / Anthropic extended-thinking contracts and balloons context
    with stale JSON dumps. Include compact tool summaries when helpful instead.
    """
    for msg in history:
        role = msg.get("role")
        content = (msg.get("content") or "").strip()
        if role == "user":
            if content:
                llm_messages.append({"role": "user", "content": content})
            continue
        if role != "assistant":
            continue

        tool_calls_raw = msg.get("tool_calls") or []
        tool_notes: list[str] = []
        if isinstance(tool_calls_raw, list):
            for tc in tool_calls_raw:
                if not isinstance(tc, dict):
                    continue
                summary = (tc.get("summary") or "").strip()
                name = (tc.get("name") or "").strip()
                if summary:
                    tool_notes.append(summary)
                elif name:
                    tool_notes.append(name)

        if content and tool_notes:
            text = f"{content}\n\n[Tools used: {'; '.join(tool_notes)}]"
        elif content:
            text = content
        elif tool_notes:
            text = f"[Tools used: {'; '.join(tool_notes)}]"
        else:
            continue

        llm_messages.append({"role": "assistant", "content": text})
