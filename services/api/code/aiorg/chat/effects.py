"""Shared tool summaries, entity extraction, and UI effect computation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from aiorg.uuid7 import uuid7

MUTATION_INVALIDATION_KEYS: dict[str, tuple[str, ...]] = {
    "mutate_context": ("graph", "node_detail", "contexts", "agents"),
    "mutate_agent": ("graph", "node_detail", "contexts", "agents"),
    "mutate_crm": ("crm", "reports", "graph", "node_detail"),
    "manage_flags": ("flags", "graph", "node_detail"),
    "manage_access": ("access", "rbac", "graph"),
    "manage_secrets": ("secrets", "graph"),
}


def tool_call_summary(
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
        counts = result.get("counts")
        if isinstance(counts, dict) and ("nodes" in counts or "edges" in counts):
            return (
                f"Loaded org graph ({counts.get('nodes', 0)} nodes, "
                f"{counts.get('edges', 0)} edges)"
            )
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


def extract_entity(
    tool_name: str,
    tool_result: dict[str, Any],
) -> dict[str, str] | None:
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
                "title": str(agent.get("name") or agent.get("title") or "Agent"),
            }

    if "context" in payload and isinstance(payload["context"], dict):
        ctx = payload["context"]
        node_id = ctx.get("id")
        if node_id:
            return {
                "node_type": "context",
                "node_id": str(node_id),
                "title": str(ctx.get("title") or "Context"),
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


@dataclass
class UiEffectsAccumulator:
    """Single source of truth for chat mutation invalidations, cards, and navigation."""

    invalidate_keys: set[str] = field(default_factory=set)
    affected_nodes: list[dict[str, str]] = field(default_factory=list)
    navigate: dict[str, Any] | None = None

    def record_tool_result(
        self,
        *,
        tool_name: str,
        tool_arguments: dict[str, Any],
        tool_result: Any,
        emit_cards: bool = True,
    ) -> list[dict[str, Any]]:
        """Update accumulated UI effects and return any new UI cards to emit."""
        new_cards: list[dict[str, Any]] = []
        if not isinstance(tool_result, dict):
            return new_cards

        if (
            tool_name in ("mutate_agent", "mutate_context")
            and tool_result.get("force_required") is True
        ):
            if emit_cards:
                assessment = str(tool_result.get("assessment", "worried"))
                new_cards.append(
                    {
                        "id": str(uuid7()),
                        "kind": "sme_draft_review",
                        "status": "pending",
                        "assessment": assessment,
                        "advice": tool_result.get("advice", ""),
                        "tool": tool_name,
                        "arguments": (tool_result.get("draft") or {}).get("arguments")
                        or tool_arguments,
                        "matched_templates": tool_result.get("matched_templates") or [],
                        "title": f"SME {assessment.title()} Review",
                    }
                )
            # Draft is held uncommitted; do not invalidate caches or navigate yet.
            return new_cards

        if tool_name not in MUTATION_INVALIDATION_KEYS:
            return new_cards
        if tool_result.get("applied") is False:
            return new_cards

        for key in MUTATION_INVALIDATION_KEYS[tool_name]:
            self.invalidate_keys.add(key)

        entity = extract_entity(tool_name, tool_result)
        if entity:
            if not any(
                existing["node_id"] == entity["node_id"]
                and existing["node_type"] == entity["node_type"]
                for existing in self.affected_nodes
            ):
                self.affected_nodes.append(entity)
            if emit_cards:
                new_cards.append(
                    {
                        "id": str(uuid7()),
                        "kind": "entity_link",
                        "node_type": entity["node_type"],
                        "node_id": entity["node_id"],
                        "title": entity["title"],
                    }
                )
            self.navigate = {
                "node_type": entity["node_type"],
                "node_id": entity["node_id"],
                "title": entity["title"],
                "open_drawer": True,
            }
        return new_cards

    def to_dict(self) -> dict[str, Any]:
        return {
            "invalidate_keys": sorted(self.invalidate_keys),
            "affected_node_ids": list(self.affected_nodes),
            "navigate": self.navigate,
        }
