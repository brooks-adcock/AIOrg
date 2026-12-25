from __future__ import annotations

from uuid import UUID

from aiorg import db
from aiorg.nodes import get_agent_detail
from aiorg.seed import seed_dogfood
from aiorg.uuid7 import uuid7
from handlers.graph import (
    EdgeRouteUpdate,
    EdgeRoutesUpdate,
    PositionUpdate,
    PositionsUpdate,
    RoutePoint,
    get_graph,
    put_graph_positions,
    put_graph_routes,
)
from aiorg.auth import AuthContext


def _auth(tenant_id: str) -> AuthContext:
    return AuthContext(
        tenant_id=UUID(tenant_id),
        actor_id="test",
        tenant_slug="dogfood",
        mode="dev_bypass",
    )


def test_graph_seed_and_positions_persist() -> None:
    seed = seed_dogfood()
    graph = get_graph(_auth(seed["tenant_id"]))
    titles = {node["title"] for node in graph["nodes"]}
    assert "Account & Prospect Conversations" in titles
    assert "Customer Issues" in titles
    assert "Zendesk Pull" in titles
    zendesk_pull = next(node for node in graph["nodes"] if node["title"] == "Zendesk Pull")
    assert zendesk_pull["kind"] == "agent-llm"
    assert zendesk_pull["subtitle"] == "Pulls zendesk tickets"
    gong = next(node for node in graph["nodes"] if node["title"] == "Gong Pull")
    assert gong["subtitle"] == "Pulls Gong Transcripts"
    assert "Competitive Researcher" in titles
    assert "Meeting Transcripts" in titles
    assert "Architecture Standards" in titles
    standards = next(node for node in graph["nodes"] if node["title"] == "Architecture Standards")
    assert standards["kind"] == "guidance"
    assert "Engineering Planning" in titles
    assert "Stories" in titles
    assert "Jira" in titles
    assert "Jira Push" in titles
    jira_push = next(node for node in graph["nodes"] if node["title"] == "Jira Push")
    assert jira_push["kind"] == "agent-llm"
    assert "Notion Push" in titles
    notion_push = next(node for node in graph["nodes"] if node["title"] == "Notion Push")
    assert notion_push["kind"] == "agent-llm"
    zoom_pull = next(node for node in graph["nodes"] if node["title"] == "Zoom Pull")
    assert zoom_pull["subtitle"] == "Pulls Zoom Transcripts"
    assert "Zoom" not in titles
    assert "Engineering Manager" in titles
    assert "Cursor" in titles
    assert "GitHub" in titles
    assert "Release Notes" in titles
    assert "Feature Analyst" not in titles
    assert "Feature Analysis" not in titles
    assert "Documentarian" in titles
    assert "Product Documentation" in titles
    assert "Product Strategy" in titles
    strategy = next(node for node in graph["nodes"] if node["title"] == "Product Strategy")
    assert strategy["kind"] == "guidance"
    assert "Positioning & Tone" in titles
    positioning = next(node for node in graph["nodes"] if node["title"] == "Positioning & Tone")
    assert positioning["kind"] == "guidance"
    assert "Relationship Status Updater" not in titles
    assert "Relationship Statuses" not in titles
    assert "Contacts" not in titles
    assert "Accounts" in titles
    assert "Opportunities" in titles
    accounts_node = next(node for node in graph["nodes"] if node["title"] == "Accounts")
    opportunities_node = next(node for node in graph["nodes"] if node["title"] == "Opportunities")
    assert accounts_node["schema_ref"] == "specialist.crm_account"
    assert opportunities_node["schema_ref"] == "specialist.crm_opportunity"
    assert accounts_node["kind"] == "collection"
    assert opportunities_node["kind"] == "collection"
    assert "Account Updater" in titles
    assert "Opportunity Updater" in titles
    assert "Salesforce Pull" in titles
    assert "Account Manager Guidance" in titles
    guidance = next(node for node in graph["nodes"] if node["title"] == "Account Manager Guidance")
    assert guidance["kind"] == "guidance"
    assert "AE Enablement" in titles
    ae_enablement_doc = next(
        node for node in graph["nodes"] if node["title"] == "AE Enablement" and node["kind"] == "document"
    )
    assert ae_enablement_doc["kind"] == "document"
    assert "Closed-Won Handoffs" in titles
    closed_won = next(node for node in graph["nodes"] if node["title"] == "Closed-Won Handoffs")
    assert closed_won["kind"] == "collection"
    assert "Account Actions" in titles
    account_actions = next(node for node in graph["nodes"] if node["title"] == "Account Actions")
    assert account_actions["kind"] == "collection"
    assert "Objection Handling" in titles
    objection_handling = next(node for node in graph["nodes"] if node["title"] == "Objection Handling")
    assert objection_handling["kind"] == "document"
    assert "Battlecards" in titles
    battlecards = next(node for node in graph["nodes"] if node["title"] == "Battlecards")
    assert battlecards["kind"] == "document"
    assert "Account Executive" not in titles
    ae_enablement_agent = next(
        node for node in graph["nodes"] if node["title"] == "AE Enablement" and node["kind"] == "agent-llm"
    )
    assert ae_enablement_agent["kind"] == "agent-llm"
    assert "Handoff Writer" in titles
    handoff_writer = next(node for node in graph["nodes"] if node["title"] == "Handoff Writer")
    assert handoff_writer["kind"] == "agent-llm"
    assert "Objection Analyst" in titles
    objection_analyst = next(node for node in graph["nodes"] if node["title"] == "Objection Analyst")
    assert objection_analyst["kind"] == "agent-llm"
    assert "Battlecard Writer" in titles
    battlecard_writer = next(node for node in graph["nodes"] if node["title"] == "Battlecard Writer")
    assert battlecard_writer["kind"] == "agent-llm"
    assert "Account Manager Assistant" in titles
    assert "Account Manager" not in titles
    assert "Salesforce Prospect Updater" not in titles
    assert "Salesforce Account Push" in titles
    assert "Salesforce Opportunity Push" in titles
    assert "Salesforce" in titles
    assert "Agent Supervisor" in titles
    supervisor = next(node for node in graph["nodes"] if node["title"] == "Agent Supervisor")
    assert supervisor["kind"] == "agent-specialist"
    assert "Notion" in titles
    assert "Prospect Calls" not in titles
    assert "Customer Calls" not in titles
    assert "Pricing & Packaging" in titles
    pricing_packaging = next(node for node in graph["nodes"] if node["title"] == "Pricing & Packaging")
    assert pricing_packaging["kind"] == "guidance"
    assert "Escalations" in titles
    escalations = next(node for node in graph["nodes"] if node["title"] == "Escalations")
    assert escalations["kind"] == "collection"
    assert "Support Agent" in titles
    support_agent = next(node for node in graph["nodes"] if node["title"] == "Support Agent")
    assert support_agent["kind"] == "agent-llm"
    competitive_researcher = next(node for node in graph["nodes"] if node["title"] == "Competitive Researcher")
    assert competitive_researcher["kind"] == "agent-llm"
    assert competitive_researcher["open_flag_count"] >= 1
    engineering_planning = next(node for node in graph["nodes"] if node["title"] == "Engineering Planning")
    assert engineering_planning["kind"] == "agent-llm"
    engineering_manager = next(node for node in graph["nodes"] if node["title"] == "Engineering Manager")
    assert engineering_manager["kind"] == "agent-llm"
    specialist_slugs = {
        node["slug"] for node in graph["nodes"] if node["kind"] == "agent-specialist"
    }
    assert specialist_slugs == {"inbound-sdr", "in-app-ai-support", "agent-supervisor"}
    conversations_node = next(
        node for node in graph["nodes"] if node["title"] == "Account & Prospect Conversations"
    )
    assert conversations_node["collection_mode"] == "append_only"
    for notes_title in ("CX Call Notes", "Product Call Notes", "Account Call Notes"):
        notes_node = next(node for node in graph["nodes"] if node["title"] == notes_title)
        assert notes_node["kind"] == "collection"
        assert notes_node["collection_mode"] == "keyed"
    for ear_title in ("CX Ear", "Product Ear", "Account Ear"):
        ear_node = next(node for node in graph["nodes"] if node["title"] == ear_title)
        assert ear_node["kind"] == "agent-llm"
    assert accounts_node["collection_mode"] == "keyed"
    assert opportunities_node["collection_mode"] == "keyed"
    for node in graph["nodes"]:
        assert "description" in node
        assert "is_enabled" in node
        assert "open_flag_count" in node
        assert "effective_permission" in node
    assert "Zendesk Push" in titles
    zendesk_push = next(node for node in graph["nodes"] if node["title"] == "Zendesk Push")
    assert zendesk_push["kind"] == "agent-llm"
    assert "Escalation Router" in titles
    escalation_router = next(node for node in graph["nodes"] if node["title"] == "Escalation Router")
    assert escalation_router["kind"] == "agent-llm"

    assert all(node.get("department") for node in graph["nodes"])
    assert all(node["department"] != "unassigned" for node in graph["nodes"])
    expected_departments = {
        ("Inbound SDR", None): "sales",
        ("Gong Pull", None): "sales",
        ("Account & Prospect Conversations", None): "sales",
        ("Account Ear", None): "sales",
        ("Account Call Notes", None): "sales",
        ("SDR Enablement", "document"): "sales",
        ("SDR Enablement", "agent-llm"): "sales",
        ("Accounts", None): "sales",
        ("Opportunities", None): "sales",
        ("Pricing & Packaging", None): "sales",
        ("Competitive Researcher", None): "marketing",
        ("Competitive Intelligence", None): "marketing",
        ("Objection Handling", None): "marketing",
        ("Battlecards", None): "marketing",
        ("Positioning & Tone", None): "marketing",
        ("Product Ear", None): "product",
        ("Product Call Notes", None): "product",
        ("Product Researcher", None): "product",
        ("Product Gaps", None): "product",
        ("PRDs", None): "product",
        ("Product Documentation", None): "product",
        ("Product Strategy", None): "product",
        ("CX Ear", None): "cx",
        ("CX Call Notes", None): "cx",
        ("CX Evangelist", None): "cx",
        ("CX Pain Points", None): "cx",
        ("Customer Issues", None): "cx",
        ("Escalations", None): "cx",
        ("Support Agent", None): "cx",
        ("Bug Triage", None): "engineering",
        ("Bugs", None): "engineering",
        ("Stories", None): "engineering",
        ("Architecture Standards", None): "engineering",
        ("Release Notes", "collection"): "engineering",
        ("Release Notes", "agent-llm"): "engineering",
        ("Meeting Transcripts", None): "operations",
        ("Agent Supervisor", None): "operations",
        ("Zoom Pull", None): "operations",
    }
    for (title, kind), department in expected_departments.items():
        matches = [
            node
            for node in graph["nodes"]
            if node["title"] == title and (kind is None or node["kind"] == kind)
        ]
        assert len(matches) == 1, title
        assert matches[0]["department"] == department, title

    by_title = {}
    for node in graph["nodes"]:
        by_title.setdefault(node["title"], []).append(node)
    edges = {(edge["source"], edge["target"]) for edge in graph["edges"]}

    def node_id(title: str, kind: str | None = None) -> str:
        matches = by_title[title]
        if kind:
            matches = [node for node in matches if node["kind"] == kind]
        assert len(matches) == 1
        return matches[0]["id"]

    assert (node_id("Account & Prospect Conversations"), node_id("CX Ear")) in edges
    assert (node_id("CX Ear"), node_id("CX Call Notes")) in edges
    assert (node_id("CX Call Notes"), node_id("CX Evangelist")) in edges
    assert (node_id("Account & Prospect Conversations"), node_id("CX Evangelist")) not in edges

    assert (node_id("Account & Prospect Conversations"), node_id("Product Ear")) in edges
    assert (node_id("Product Ear"), node_id("Product Call Notes")) in edges
    assert (node_id("Product Call Notes"), node_id("Product Researcher")) in edges
    assert (node_id("Product Call Notes"), node_id("Bug Triage")) in edges
    assert (node_id("Account & Prospect Conversations"), node_id("Product Researcher")) not in edges

    assert (node_id("Account & Prospect Conversations"), node_id("Account Ear")) in edges
    assert (node_id("Account Ear"), node_id("Account Call Notes")) in edges
    assert (node_id("Account Call Notes"), node_id("Account Updater")) in edges
    assert (node_id("Account & Prospect Conversations"), node_id("Account Updater")) not in edges
    assert (node_id("Account Updater"), node_id("Accounts")) in edges
    assert (node_id("Account Call Notes"), node_id("Opportunity Updater")) in edges
    assert (node_id("Account & Prospect Conversations"), node_id("Opportunity Updater")) not in edges
    assert (node_id("Accounts"), node_id("Opportunity Updater")) in edges
    assert (node_id("Opportunity Updater"), node_id("Opportunities")) in edges
    assert (node_id("Accounts"), node_id("Product Researcher")) in edges
    assert (node_id("Opportunities"), node_id("Product Researcher")) in edges
    assert (node_id("Accounts"), node_id("Account Manager Assistant")) in edges
    assert (node_id("Account Call Notes"), node_id("Account Manager Assistant")) in edges
    assert (node_id("Account & Prospect Conversations"), node_id("Account Manager Assistant")) not in edges
    assert (node_id("Account Manager Guidance"), node_id("Account Manager Assistant")) in edges
    assert not any(edge["target"] == node_id("Account Manager Guidance") for edge in graph["edges"])
    assert (node_id("Account Manager Assistant"), node_id("Account Actions")) in edges
    assert (node_id("Account Manager Assistant"), node_id("Account Manager Guidance")) not in edges
    assert (node_id("Product Documentation"), node_id("AE Enablement", "agent-llm")) in edges
    assert (node_id("Positioning & Tone"), node_id("AE Enablement", "agent-llm")) in edges
    assert (node_id("Battlecards"), node_id("AE Enablement", "agent-llm")) in edges
    assert (node_id("Objection Handling"), node_id("AE Enablement", "agent-llm")) in edges
    assert (node_id("AE Enablement", "agent-llm"), node_id("AE Enablement", "document")) in edges
    assert (node_id("Opportunities"), node_id("Handoff Writer")) in edges
    assert (node_id("Accounts"), node_id("Handoff Writer")) in edges
    assert (node_id("Account Call Notes"), node_id("Handoff Writer")) in edges
    assert (node_id("Account & Prospect Conversations"), node_id("Handoff Writer")) not in edges
    assert (node_id("Handoff Writer"), node_id("Closed-Won Handoffs")) in edges
    assert (node_id("Product Gaps"), node_id("Objection Analyst")) in edges
    assert (node_id("Positioning & Tone"), node_id("Objection Analyst")) in edges
    assert (node_id("Objection Analyst"), node_id("Objection Handling")) in edges
    assert (node_id("Competitive Intelligence"), node_id("Battlecard Writer")) in edges
    assert (node_id("Product Gaps"), node_id("Battlecard Writer")) in edges
    assert (node_id("Positioning & Tone"), node_id("Battlecard Writer")) in edges
    assert (node_id("Objection Handling"), node_id("Battlecard Writer")) in edges
    assert (node_id("Battlecard Writer"), node_id("Battlecards")) in edges
    assert (node_id("Objection Handling"), node_id("SDR Enablement", "agent-llm")) in edges
    assert (node_id("Accounts"), node_id("Salesforce Account Push")) in edges
    assert (node_id("Opportunities"), node_id("Salesforce Opportunity Push")) in edges
    assert (node_id("Salesforce Account Push"), node_id("Salesforce")) in edges
    assert (node_id("Salesforce Opportunity Push"), node_id("Salesforce")) in edges
    assert (node_id("Salesforce"), node_id("Salesforce Pull")) not in edges
    assert (node_id("Salesforce Pull"), node_id("Salesforce")) not in edges
    connector_ids = {node["id"] for node in graph["nodes"] if node["kind"] == "connector"}
    assert not any(
        edge["source"] in connector_ids and edge["target"] in connector_ids
        for edge in graph["edges"]
    )
    assert (node_id("Salesforce Pull"), node_id("Accounts")) in edges
    assert (node_id("Salesforce Pull"), node_id("Opportunities")) in edges
    supervisor_id = node_id("Agent Supervisor")
    assert not any(
        edge["source"] == supervisor_id or edge["target"] == supervisor_id
        for edge in graph["edges"]
    )
    assert (node_id("Competitive Intelligence"), node_id("Product Manager")) in edges
    assert (node_id("Product Strategy"), node_id("Product Manager")) in edges
    assert (node_id("Product Documentation"), node_id("Competitive Researcher")) in edges
    assert (node_id("Product Strategy"), node_id("Competitive Researcher")) in edges
    assert (node_id("Positioning & Tone"), node_id("SDR Enablement", "agent-llm")) in edges
    assert (node_id("Positioning & Tone"), node_id("Documentarian")) in edges
    assert (node_id("Positioning & Tone"), node_id("Release Notes", "agent-llm")) in edges
    assert not any(edge["target"] == node_id("Positioning & Tone") for edge in graph["edges"])
    assert (node_id("PRDs"), node_id("Engineering Planning")) in edges
    assert (node_id("Architecture Standards"), node_id("Engineering Planning")) in edges
    assert not any(edge["target"] == node_id("Architecture Standards") for edge in graph["edges"])
    assert (node_id("Engineering Planning"), node_id("Stories")) in edges
    assert (node_id("Stories"), node_id("Jira Push")) in edges
    assert (node_id("Jira Push"), node_id("Jira")) in edges
    assert (node_id("Stories"), node_id("Jira")) not in edges
    assert (node_id("Stories"), node_id("Engineering Manager")) in edges
    assert (node_id("Engineering Manager"), node_id("Cursor")) in edges
    assert (node_id("GitHub"), node_id("Documentarian")) in edges
    assert (node_id("GitHub"), node_id("Release Notes", "agent-llm")) in edges
    assert (node_id("Release Notes", "agent-llm"), node_id("Release Notes", "collection")) in edges
    assert (node_id("Documentarian"), node_id("Product Documentation")) in edges
    assert (node_id("Product Documentation"), node_id("Notion Push")) in edges
    assert (node_id("Notion Push"), node_id("Notion")) in edges
    assert (node_id("Product Documentation"), node_id("Notion")) not in edges
    assert (node_id("Product Documentation"), node_id("In-App AI Support")) in edges
    assert (node_id("In-App AI Support"), node_id("Account & Prospect Conversations")) in edges
    assert (node_id("In-App AI Support"), node_id("Customer Issues")) not in edges
    assert (node_id("Zendesk"), node_id("Zendesk Pull")) in edges
    assert (node_id("Zendesk Pull"), node_id("Customer Issues")) in edges
    assert (node_id("Zendesk"), node_id("Customer Issues")) not in edges
    assert (node_id("Customer Issues"), node_id("CX Evangelist")) in edges
    assert (node_id("Pricing & Packaging"), node_id("SDR Enablement", "agent-llm")) in edges
    assert (node_id("Pricing & Packaging"), node_id("AE Enablement", "agent-llm")) in edges
    assert not any(edge["target"] == node_id("Pricing & Packaging") for edge in graph["edges"])
    assert (node_id("Customer Issues"), node_id("Account Updater")) in edges
    assert (node_id("Customer Issues"), node_id("Support Agent")) in edges
    assert (node_id("Product Documentation"), node_id("Support Agent")) in edges
    assert (node_id("Support Agent"), node_id("Zendesk Push")) in edges
    assert (node_id("Zendesk Push"), node_id("Zendesk")) in edges
    assert (node_id("Customer Issues"), node_id("Escalation Router")) in edges
    assert (node_id("Escalation Router"), node_id("Escalations")) in edges
    assert "Bugs" in titles
    bugs_node = next(node for node in graph["nodes"] if node["title"] == "Bugs")
    assert bugs_node["kind"] == "collection"
    assert "Bug Triage" in titles
    bug_triage = next(node for node in graph["nodes"] if node["title"] == "Bug Triage")
    assert bug_triage["kind"] == "agent-llm"
    assert (node_id("Escalations"), node_id("Bug Triage")) in edges
    assert (node_id("Customer Issues"), node_id("Bug Triage")) in edges
    assert (node_id("Accounts"), node_id("Bug Triage")) in edges
    assert (node_id("Bug Triage"), node_id("Bugs")) in edges
    assert (node_id("Bugs"), node_id("Engineering Planning")) in edges
    assert (node_id("Bugs"), node_id("Jira Push")) in edges
    assert (node_id("Product Documentation"), node_id("SDR Enablement", "agent-llm")) in edges
    assert (node_id("SDR Enablement", "agent-llm"), node_id("SDR Enablement", "document")) in edges
    assert not any(
        edge["target"] == node_id("GitHub")
        for edge in graph["edges"]
    )

    zoom = next(node for node in graph["nodes"] if node["title"] == "Zoom Pull")
    put_graph_positions(
        PositionsUpdate(
            positions=[
                PositionUpdate(
                    node_type="agent",
                    node_id=UUID(zoom["id"]),
                    x=42.0,
                    y=84.0,
                )
            ]
        ),
        _auth(seed["tenant_id"]),
    )
    seed_dogfood(force=True)
    moved = next(node for node in get_graph(_auth(seed["tenant_id"]))["nodes"] if node["title"] == "Zoom Pull")
    assert moved["x"] == 42.0
    assert moved["y"] == 84.0

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select is_enabled from agents where tenant_id = %s and slug = %s",
                (seed["tenant_id"], "product-researcher"),
            )
            row = cur.fetchone()
    assert row["is_enabled"] is True


def test_starter_graph_uses_push_pull_naming() -> None:
    seed = seed_dogfood()
    auth = _auth(seed["tenant_id"])
    graph = get_graph(auth)
    nodes = graph["nodes"]
    titles = {node["title"] for node in nodes}
    slugs = {node["slug"] for node in nodes if node.get("slug")}

    renamed_external = [
        ("Gong Pull", "gong-pull"),
        ("Zoom Pull", "zoom-pull"),
        ("Salesforce Pull", "salesforce-pull"),
        ("Zendesk Pull", "zendesk-pull"),
        ("Salesforce Account Push", "salesforce-account-push"),
        ("Salesforce Opportunity Push", "salesforce-opportunity-push"),
        ("Zendesk Push", "zendesk-push"),
        ("Notion Push", "notion-push"),
        ("Jira Push", "jira-push"),
    ]
    for title, slug in renamed_external:
        assert title in titles, title
        assert slug in slugs, slug

    retired_external_titles = {
        "Gong Sync",
        "Zoom Sync",
        "Salesforce Sync",
        "Zendesk Sync",
        "Salesforce Account Updater",
        "Salesforce Opportunity Updater",
        "Zendesk Updater",
        "Notion Updater",
        "Jira Updater",
    }
    assert retired_external_titles.isdisjoint(titles)

    assert "Account Updater" in titles
    assert "Opportunity Updater" in titles

    context_kinds = {"guidance", "document", "collection"}
    for node in nodes:
        if node.get("kind") in context_kinds and node.get("effective_permission") != "minimum":
            assert node.get("path"), node["title"]

    for node in nodes:
        if node.get("kind") == "connector" and node.get("effective_permission") != "minimum":
            assert node.get("connector_type"), node["title"]

    seed_dogfood()
    graph_after = get_graph(auth)
    pull_push_slugs = {slug for _, slug in renamed_external}
    matches = [node for node in graph_after["nodes"] if node.get("slug") in pull_push_slugs]
    assert len(matches) == len(renamed_external)


def test_graph_edge_routes_persist() -> None:
    seed = seed_dogfood()
    graph = get_graph(_auth(seed["tenant_id"]))
    edge = next(item for item in graph["edges"] if item["source"] and item["target"])
    put_graph_routes(
        EdgeRoutesUpdate(
            routes=[
                EdgeRouteUpdate(
                    source=UUID(edge["source"]),
                    target=UUID(edge["target"]),
                    points=[RoutePoint(x=180.0, y=40.0)],
                )
            ]
        ),
        _auth(seed["tenant_id"]),
    )
    seed_dogfood()
    saved = next(
        item
        for item in get_graph(_auth(seed["tenant_id"]))["edges"]
        if item["source"] == edge["source"] and item["target"] == edge["target"]
    )
    assert saved["points"] == [{"x": 180.0, "y": 40.0}]
    put_graph_routes(
        EdgeRoutesUpdate(
            routes=[
                EdgeRouteUpdate(
                    source=UUID(edge["source"]),
                    target=UUID(edge["target"]),
                    points=[],
                )
            ]
        ),
        _auth(seed["tenant_id"]),
    )
    cleared = next(
        item
        for item in get_graph(_auth(seed["tenant_id"]))["edges"]
        if item["source"] == edge["source"] and item["target"] == edge["target"]
    )
    assert cleared["points"] == []


def test_graph_edges_relational_without_canvas_config_hacks() -> None:
    import psycopg
    import pytest

    seed = seed_dogfood()
    tenant_id = UUID(seed["tenant_id"])

    with db.connect(tenant_id=tenant_id) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select count(*) as cnt
                from information_schema.columns
                where table_schema = 'public'
                  and table_name = 'agents'
                  and column_name = 'output_context_id'
                """
            )
            assert cur.fetchone()["cnt"] == 0

            cur.execute(
                """
                select count(*) as cnt
                from agent_versions
                where tenant_id = %s
                  and (
                    config ? 'canvas_output_context_id'
                    or config ? 'canvas_output_context_ids'
                    or config ? 'canvas_source_agent_ids'
                  )
                """,
                (tenant_id,),
            )
            assert cur.fetchone()["cnt"] == 0

            # Multi-writer collection: conversations has Inbound SDR, Gong Pull, and In-App AI Support
            cur.execute(
                """
                select a.slug
                from agent_version_outputs avo
                join agents a on a.active_version_id = avo.agent_version_id
                join contexts c on c.id = avo.target_context_id
                where a.tenant_id = %s and c.path = 'raw/prospect-calls'
                order by a.slug
                """,
                (tenant_id,),
            )
            writers = [row["slug"] for row in cur.fetchall()]
            assert writers == ["gong-pull", "in-app-ai-support", "inbound-sdr"]

            # Guidance context rejects agent writer
            cur.execute(
                "select id from contexts where tenant_id = %s and node_kind = 'guidance' limit 1",
                (tenant_id,),
            )
            guidance_id = cur.fetchone()["id"]
            cur.execute(
                "select active_version_id from agents where tenant_id = %s and slug = 'inbound-sdr'",
                (tenant_id,),
            )
            sdr_version_id = cur.fetchone()["active_version_id"]

            cur.execute("savepoint sp_guidance")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    insert into agent_version_outputs (
                      id, tenant_id, agent_version_id, target_context_id, slot_name
                    ) values (gen_random_uuid(), %s, %s, %s, 'illegal_guidance')
                    """,
                    (tenant_id, sdr_version_id, guidance_id),
                )
            cur.execute("rollback to savepoint sp_guidance")

            # Document context rejects a second distinct writer agent
            cur.execute(
                """
                select c.id as context_id
                from contexts c
                where c.tenant_id = %s and c.path = 'sales/sdr-enablement'
                """,
                (tenant_id,),
            )
            enablement_doc_id = cur.fetchone()["context_id"]

            cur.execute("savepoint sp_doc_single_writer")
            with pytest.raises(psycopg.errors.UniqueViolation):
                cur.execute(
                    """
                    insert into agent_version_outputs (
                      id, tenant_id, agent_version_id, target_context_id, slot_name
                    ) values (gen_random_uuid(), %s, %s, %s, 'duplicate_doc_writer')
                    """,
                    (tenant_id, sdr_version_id, enablement_doc_id),
                )
            cur.execute("rollback to savepoint sp_doc_single_writer")

            # Verify re-seeding reconstructs all relational outputs cleanly
            cur.execute(
                "delete from agent_version_outputs where tenant_id = %s",
                (tenant_id,),
            )
    seed_dogfood()
    graph_after = get_graph(_auth(seed["tenant_id"]))
    assert len(graph_after["edges"]) >= 60


def test_graph_reflects_live_agent_run_status() -> None:
    seed = seed_dogfood(reset=True)
    tenant_id = UUID(seed["tenant_id"])
    auth = _auth(seed["tenant_id"])
    slug = "product-researcher"
    run_ids: list[UUID] = []
    original_enabled: bool | None = None
    agent_id: UUID | None = None
    agent_version_id: UUID | None = None

    def researcher_node() -> dict:
        graph = get_graph(auth)
        matches = [node for node in graph["nodes"] if node.get("slug") == slug]
        assert len(matches) == 1
        return matches[0]

    try:
        idle = researcher_node()
        assert idle["is_enabled"] is True
        assert idle["status"] == "succeeded"
        assert idle["status"] != "running"

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select id, is_enabled, active_version_id
                    from agents
                    where tenant_id = %s and slug = %s
                    """,
                    (tenant_id, slug),
                )
                agent = cur.fetchone()
                agent_id = agent["id"]
                agent_version_id = agent["active_version_id"]
                original_enabled = bool(agent["is_enabled"])
                run_id = uuid7()
                run_ids.append(run_id)
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change
                    ) values (
                      %s, %s, %s, %s, 'running', 'upstream_wave', false
                    )
                    """,
                    (run_id, tenant_id, agent_id, agent_version_id),
                )

        assert researcher_node()["status"] == "running"
        assert agent_id is not None
        with db.connect(tenant_id=tenant_id) as conn:
            detail = get_agent_detail(conn, auth=auth, agent_id=agent_id)
        assert detail["status"]["summary_status"] == "running"

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update agent_runs
                    set status = 'succeeded', finished_at = now()
                    where id = %s
                    """,
                    (run_id,),
                )

        assert researcher_node()["status"] == "succeeded"

        skipped_run_id = uuid7()
        run_ids.append(skipped_run_id)
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into agent_runs (
                      id, tenant_id, agent_id, agent_version_id, status,
                      trigger_reason, has_direct_change, finished_at
                    ) values (
                      %s, %s, %s, %s, 'skipped_noop', 'upstream_wave', false, now()
                    )
                    """,
                    (skipped_run_id, tenant_id, agent_id, agent_version_id),
                )

        assert researcher_node()["status"] == "skipped"

        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update agents
                    set is_enabled = false
                    where tenant_id = %s and id = %s
                    """,
                    (tenant_id, agent_id),
                )

        assert researcher_node()["status"] == "off"
        with db.connect(tenant_id=tenant_id) as conn:
            detail = get_agent_detail(conn, auth=auth, agent_id=agent_id)
        assert detail["status"]["summary_status"] == "off"

    finally:
        with db.connect(admin=True) as conn:
            with conn.cursor() as cur:
                for run_id in run_ids:
                    cur.execute(
                        "delete from agent_runs where tenant_id = %s and id = %s",
                        (tenant_id, run_id),
                    )
                if original_enabled is not None:
                    cur.execute(
                        """
                        update agents
                        set is_enabled = %s
                        where tenant_id = %s and slug = %s
                        """,
                        (original_enabled, tenant_id, slug),
                    )

