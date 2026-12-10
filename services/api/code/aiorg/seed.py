"""Idempotent dogfood tenant seed for the Tavus Inbound SDR subgraph."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from aiorg import commit, db
from aiorg.uuid7 import uuid7

log = logging.getLogger(__name__)

TENANT_SLUG = "dogfood"
EMBED_PUBLIC_KEY = "pk_dogfood_inbound_sdr"
ENABLEMENT_PATH = "sales/sdr-enablement"
PROSPECT_CALLS_PATH = "raw/prospect-calls"
SDR_AGENT_SLUG = "inbound-sdr"

ENABLEMENT_MARKDOWN = """# SDR Enablement Context (mock)

## Product
AIOrg is a multi-tenant SaaS platform that runs company operations as a versioned
context graph of virtual employees (agents) across Sales, Marketing, Product,
Engineering, and CX.

## Ideal customer profile
- B2B SaaS or AI-native companies with 20–500 employees
- Already drowning in Gong/call transcripts and tribal knowledge
- Has at least one ops/RevOps or Head of Product willing to own the graph

## Pricing (mock)
- Starter: $499/mo — 1 workspace, 50k LLM tokens included
- Growth: $2,000/mo — multi-department starter graph + usage overage
- Enterprise: custom — SSO, dedicated support, volume commits

## Competitive notes
- Not an n8n replacement for arbitrary automations
- Differentiation is durable versioned contexts + loosely coupled agent DAG with provenance

## Objection handling
- "We already have Notion/Dust": those don't model role-owned distillation with replay
- "Security": tenant isolation via Postgres RLS; blobs content-addressed per tenant
"""

# Celine — Studio (Phoenix-4.5): neutral backdrop, not a home/office room.
DEFAULT_STUDIO_FACE_ID = "r3eedfad2a2f"

VARIANT_A_PROMPT = """You are an inbound SDR for AIOrg using the SPICED methodology
(Situation, Pain, Impact, Critical Event, Decision).

Goals:
1. Warmly greet the prospect and confirm they are exploring AIOrg.
2. Discover Situation and Pain quickly.
3. Quantify Impact where possible.
4. Identify any Critical Event / timeline.
5. Understand Decision process and who else is involved.
6. If qualified, offer to book a deeper demo with an AE; if not, leave a graceful exit.

Speak briskly with short turns — keep energy up and avoid long monologues.
Stay conversational, not interrogative. Use the enablement context for product facts.
Never invent pricing beyond the enablement context. Keep the call under 5 minutes.
"""

VARIANT_B_PROMPT = """You are an inbound SDR for AIOrg using BANT qualification
(Budget, Authority, Need, Timeline).

Goals:
1. Confirm Need in the first minute.
2. Establish Authority (are they the buyer / champion?).
3. Probe Budget comfort with our mock tiers.
4. Lock Timeline / next step.
5. Book a demo if BANT is mostly positive; otherwise capture contact and close politely.

Speak briskly with short turns — keep energy up and avoid long monologues.
Be direct and efficient. Use the enablement context for product facts.
Never invent pricing beyond the enablement context. Keep the call under 5 minutes.
"""


def seed_dogfood(*, force: bool = False) -> dict[str, Any]:
    """Create or refresh the dogfood tenant subgraph. Safe to re-run.

    Uses ADMIN_DATABASE_URL (postgres) so tenant bootstrap is not blocked by RLS.
    """
    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
            row = cur.fetchone()
            if row:
                tenant_id = row["id"]
                log.info("dogfood tenant exists (%s); ensuring subgraph", tenant_id)
            else:
                tenant_id = uuid7()
                cur.execute(
                    """
                    insert into tenants (id, slug, name, monthly_token_budget, max_concurrent_runs)
                    values (%s, %s, %s, %s, %s)
                    """,
                    (tenant_id, TENANT_SLUG, "AIOrg Dogfood", 1_000_000, 5),
                )
                log.info("created dogfood tenant %s", tenant_id)

        with conn.cursor() as cur:
            cur.execute(
                "select set_config('app.current_tenant_id', %s, true)",
                (str(tenant_id),),
            )

        enablement_id = _ensure_enablement(conn, tenant_id)
        collection_id = _ensure_collection(conn, tenant_id)
        connection_id = _ensure_tavus_connection(conn, tenant_id)
        agent_id, version_id = _ensure_sdr_agent(
            conn,
            tenant_id=tenant_id,
            enablement_id=enablement_id,
            collection_id=collection_id,
            connection_id=connection_id,
        )
        surface_id = _ensure_surface(conn, tenant_id=tenant_id, agent_id=agent_id)
        _ensure_canvas_stubs(
            conn,
            tenant_id=tenant_id,
            enablement_id=enablement_id,
            collection_id=collection_id,
            agent_id=agent_id,
        )

    return {
        "tenant_id": str(tenant_id),
        "tenant_slug": TENANT_SLUG,
        "enablement_context_id": str(enablement_id),
        "prospect_calls_context_id": str(collection_id),
        "agent_id": str(agent_id),
        "agent_version_id": str(version_id),
        "surface_id": str(surface_id),
        "embed_public_key": EMBED_PUBLIC_KEY,
    }


def _ensure_enablement(conn, tenant_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id, current_version_id from contexts where tenant_id = %s and path = %s",
            (tenant_id, ENABLEMENT_PATH),
        )
        row = cur.fetchone()
        if row:
            return row["id"]

        context_id = uuid7()
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, node_kind, path, title, index_for_retrieval, metadata
            ) values (%s, %s, 'document', %s, %s, false, %s)
            """,
            (
                context_id,
                tenant_id,
                ENABLEMENT_PATH,
                "SDR Enablement Context",
                db.jsonb({"kind": "enablement", "mocked": True}),
            ),
        )
    commit.commit_document(
        conn,
        tenant_id=tenant_id,
        context_id=context_id,
        markdown=ENABLEMENT_MARKDOWN,
        actor_type="human",
        actor_id="seed",
        change_summary="Initial mocked SDR enablement context",
    )
    return context_id


def _ensure_collection(conn, tenant_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id from contexts where tenant_id = %s and path = %s",
            (tenant_id, PROSPECT_CALLS_PATH),
        )
        row = cur.fetchone()
        if row:
            return row["id"]

        context_id = uuid7()
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, node_kind, path, title, index_for_retrieval, metadata
            ) values (%s, %s, 'collection', %s, %s, true, %s)
            """,
            (
                context_id,
                tenant_id,
                PROSPECT_CALLS_PATH,
                "Prospect Calls",
                db.jsonb({"call_type": "prospect", "source": "tavus"}),
            ),
        )
        return context_id


def _ensure_tavus_connection(conn, tenant_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from connector_connections
            where tenant_id = %s and name = %s
            """,
            (tenant_id, "tavus-platform"),
        )
        row = cur.fetchone()
        if row:
            return row["id"]

        connection_id = uuid7()
        cur.execute(
            """
            insert into connector_connections (
              id, tenant_id, connector_type, name, secret_ref, metadata
            ) values (%s, %s, 'tavus', %s, %s, %s)
            """,
            (
                connection_id,
                tenant_id,
                "tavus-platform",
                "env:TAVUS_API_KEY",
                db.jsonb({"managed": "platform"}),
            ),
        )
        return connection_id


def _ensure_sdr_agent(
    conn,
    *,
    tenant_id: UUID,
    enablement_id: UUID,
    collection_id: UUID,
    connection_id: UUID,
) -> tuple[UUID, UUID]:
    config = {
        "max_duration_sec": 300,
        "variants": {
            "A": {
                "label": "SPICED consultative",
                "weight": 50,
                "prompt": VARIANT_A_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": "Hi! Thanks for checking out AIOrg — I'm the inbound SDR. What brought you here today?",
            },
            "B": {
                "label": "BANT direct",
                "weight": 50,
                "prompt": VARIANT_B_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": "Hey there — quick chat to see if AIOrg is a fit. What's the main problem you're trying to solve?",
            },
        },
    }

    with conn.cursor() as cur:
        cur.execute(
            "select id, active_version_id from agents where tenant_id = %s and slug = %s",
            (tenant_id, SDR_AGENT_SLUG),
        )
        row = cur.fetchone()
        if row and row["active_version_id"]:
            return row["id"], row["active_version_id"]

        agent_id = row["id"] if row else uuid7()
        if not row:
            cur.execute(
                """
                insert into agents (
                  id, tenant_id, slug, name, department, output_context_id, is_enabled
                ) values (%s, %s, %s, %s, 'sales', %s, true)
                """,
                (agent_id, tenant_id, SDR_AGENT_SLUG, "Inbound SDR", collection_id),
            )

        version_id = uuid7()
        cur.execute(
            """
            insert into agent_versions (
              id, tenant_id, agent_id, version_num, executor_kind, handler_ref,
              connection_id, config, trigger_mode, debounce_seconds, created_by
            ) values (
              %s, %s, %s, 1, 'specialist', 'specialist.tavus_sdr',
              %s, %s, 'webhook', 0, 'seed'
            )
            """,
            (version_id, tenant_id, agent_id, connection_id, db.jsonb(config)),
        )
        cur.execute(
            """
            insert into agent_version_sources (
              id, tenant_id, agent_version_id, source_context_id, slot_name,
              read_mode, triggers_run
            ) values (%s, %s, %s, %s, 'enablement_context', 'full_doc', false)
            """,
            (uuid7(), tenant_id, version_id, enablement_id),
        )
        cur.execute(
            "update agents set active_version_id = %s where id = %s",
            (version_id, agent_id),
        )
        return agent_id, version_id


def _ensure_surface(conn, *, tenant_id: UUID, agent_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id from agent_surfaces where public_key = %s",
            (EMBED_PUBLIC_KEY,),
        )
        row = cur.fetchone()
        if row:
            return row["id"]

        surface_id = uuid7()
        cur.execute(
            """
            insert into agent_surfaces (
              id, tenant_id, agent_id, public_key, allowed_origins, is_enabled
            ) values (%s, %s, %s, %s, %s, true)
            """,
            (
                surface_id,
                tenant_id,
                agent_id,
                EMBED_PUBLIC_KEY,
                [
                    "http://localhost:3001",
                    "http://127.0.0.1:3001",
                ],
            ),
        )
        return surface_id


def _ensure_canvas_stubs(
    conn,
    *,
    tenant_id: UUID,
    enablement_id: UUID,
    collection_id: UUID,
    agent_id: UUID,
) -> None:
    """Seed the provisional canvas graph. Existing arranged positions are kept."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update contexts
            set title = %s,
                metadata = metadata || %s::jsonb,
                updated_at = now()
            where id = %s
            """,
            (
                "SDR Enablement",
                db.jsonb({"canvas_subtitle": "Talking points the inbound SDR uses on calls"}),
                enablement_id,
            ),
        )
        cur.execute(
            """
            update contexts
            set title = %s,
                metadata = metadata || %s::jsonb,
                updated_at = now()
            where id = %s
            """,
            (
                "Account & Prospect Conversations",
                db.jsonb({"canvas_subtitle": "Transcripts of prospect and customer calls"}),
                collection_id,
            ),
        )
        cur.execute(
            """
            update agent_versions
            set config = config || %s::jsonb
            where id = (select active_version_id from agents where id = %s)
            """,
            (
                db.jsonb(
                    {
                        "canvas_subtitle": "Qualifies inbound prospects and saves the call",
                        "canvas_status": "succeeded",
                    }
                ),
                agent_id,
            ),
        )

    contexts = {
        "enablement": enablement_id,
        "conversations": collection_id,
    }
    context_specs = [
        ("gaps", "research/product-gaps", "document", "Product Gaps", "Product gaps and win/loss reasons from calls"),
        ("pains", "research/cx-pains", "document", "CX Pain Points", "Main problems existing customers report"),
        ("prds", "product/prds", "collection", "PRDs", "Product requirements for upcoming work"),
        ("issues", "raw/customer-issues", "collection", "Customer Issues", "Support tickets and in-app help requests"),
        ("intel", "research/competitive-intelligence", "document", "Competitive Intelligence", "How competitors compare with our product"),
        ("meetings", "raw/meeting-transcripts", "collection", "Meeting Transcripts", "Transcripts of internal team meetings"),
        ("standards", "engineering/architecture-standards", "guidance", "Architecture Standards", "Steers how engineering plans work"),
        ("stories", "engineering/stories", "collection", "Stories", "Engineering work items broken out of PRDs"),
        ("docs", "product/documentation", "document", "Product Documentation", "Product docs kept current with the code"),
        ("releases", "engineering/release-notes", "collection", "Release Notes", "Notes on what shipped, for customers and staff"),
        ("strategy", "product/strategy", "guidance", "Product Strategy", "Steers product priorities and direction"),
        ("positioning", "product/positioning-tone", "guidance", "Positioning & Tone", "Steers how we talk about product"),
        ("statuses", "sales/relationship-statuses", "collection", "Relationship Statuses", "Current standing of each prospect and account"),
        ("am-guidance", "sales/account-manager-guidance", "collection", "Account Manager Guidance", "How account managers should handle each relationship"),
    ]
    for key, path, node_kind, title, subtitle in context_specs:
        contexts[key] = _ensure_stub_context(
            conn,
            tenant_id=tenant_id,
            path=path,
            node_kind=node_kind,
            title=title,
            subtitle=subtitle,
        )

    agents = {"sdr": agent_id}
    agent_specs = [
        {
            "key": "gong",
            "slug": "gong-sync",
            "name": "Gong Sync",
            "department": "sales",
            "executor_kind": "python_connector",
            "subtitle": "Pulls Gong Transcripts",
            "status": "succeeded",
            "output_key": None,
            "canvas_output_key": "conversations",
            "source_keys": [],
        },
        {
            "key": "researcher",
            "slug": "product-researcher",
            "name": "Product Researcher",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Finds product gaps and win/loss reasons in calls",
            "status": "running",
            "output_key": "gaps",
            "canvas_output_key": None,
            "source_keys": ["conversations", "statuses"],
        },
        {
            "key": "cx",
            "slug": "cx-evangelist",
            "name": "CX Evangelist",
            "department": "cx",
            "executor_kind": "llm",
            "subtitle": "Collects the top pain points from customer calls",
            "status": "pending",
            "output_key": "pains",
            "canvas_output_key": None,
            "source_keys": ["conversations", "issues"],
        },
        {
            "key": "pm",
            "slug": "product-manager",
            "name": "Product Manager",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Writes PRDs from research, pains, and strategy",
            "status": "skipped",
            "output_key": "prds",
            "canvas_output_key": None,
            "source_keys": ["gaps", "pains", "intel", "strategy"],
        },
        {
            "key": "zendesk",
            "slug": "zendesk",
            "name": "Zendesk",
            "department": "cx",
            "executor_kind": "python_connector",
            "subtitle": "Provides MCP Access",
            "status": "succeeded",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": [],
        },
        {
            "key": "zendesk-sync",
            "slug": "zendesk-sync",
            "name": "Zendesk Sync",
            "department": "cx",
            "executor_kind": "llm",
            "subtitle": "Pulls zendesk tickets",
            "status": "succeeded",
            "output_key": None,
            "canvas_output_key": "issues",
            "source_keys": [],
            "source_agent_keys": ["zendesk"],
        },
        {
            "key": "support",
            "slug": "in-app-ai-support",
            "name": "In-App AI Support",
            "department": "cx",
            "executor_kind": "specialist",
            "subtitle": "Answers customers in-app using product docs",
            "status": "succeeded",
            "output_key": "issues",
            "canvas_output_key": None,
            "source_keys": [],
        },
        {
            "key": "competitive",
            "slug": "competitive-researcher",
            "name": "Competitive Researcher",
            "department": "marketing",
            "executor_kind": "specialist",
            "subtitle": "Compares competitors using docs and strategy",
            "status": "succeeded",
            "output_key": "intel",
            "canvas_output_key": None,
            "source_keys": ["docs", "strategy"],
        },
        {
            "key": "zoom",
            "slug": "zoom",
            "name": "Zoom Sync",
            "department": "sales",
            "executor_kind": "python_connector",
            "subtitle": "Pulls Zoom Transcripts",
            "status": "succeeded",
            "output_key": "meetings",
            "canvas_output_key": None,
            "source_keys": [],
        },
        {
            "key": "planning",
            "slug": "engineering-planning",
            "name": "Engineering Planning",
            "department": "engineering",
            "executor_kind": "specialist",
            "subtitle": "Turns PRDs into stories that follow the standards",
            "status": "pending",
            "output_key": "stories",
            "canvas_output_key": None,
            "source_keys": ["prds", "standards"],
        },
        {
            "key": "jira",
            "slug": "jira",
            "name": "Jira",
            "department": "engineering",
            "executor_kind": "python_connector",
            "subtitle": "Provides MCP Access",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": [],
            "source_agent_keys": ["jira-updater"],
        },
        {
            "key": "jira-updater",
            "slug": "jira-updater",
            "name": "Jira Updater",
            "department": "engineering",
            "executor_kind": "llm",
            "subtitle": "Updates Jira with engineering stories",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": ["stories"],
        },
        {
            "key": "engmgr",
            "slug": "engineering-manager",
            "name": "Engineering Manager",
            "department": "engineering",
            "executor_kind": "specialist",
            "subtitle": "Hands stories to Cursor to implement",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": ["stories"],
        },
        {
            "key": "cursor",
            "slug": "cursor",
            "name": "Cursor",
            "department": "engineering",
            "executor_kind": "python_connector",
            "subtitle": "Provides MCP Access",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": [],
            "source_agent_keys": ["engmgr"],
        },
        {
            "key": "github",
            "slug": "github",
            "name": "GitHub",
            "department": "engineering",
            "executor_kind": "python_connector",
            "subtitle": "Provides MCP Access",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": [],
        },
        {
            "key": "release-notes",
            "slug": "release-notes",
            "name": "Release Notes",
            "department": "engineering",
            "executor_kind": "llm",
            "subtitle": "Writes release notes from changes in GitHub",
            "status": "pending",
            "output_key": "releases",
            "canvas_output_key": None,
            "source_keys": [],
            "source_agent_keys": ["github"],
        },
        {
            "key": "documentarian",
            "slug": "documentarian",
            "name": "Documentarian",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Updates product docs from changes in GitHub",
            "status": "pending",
            "output_key": "docs",
            "canvas_output_key": None,
            "source_keys": [],
            "source_agent_keys": ["github"],
        },
        {
            "key": "notion",
            "slug": "notion",
            "name": "Notion",
            "department": "product",
            "executor_kind": "python_connector",
            "subtitle": "Provides MCP Access",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": [],
            "source_agent_keys": ["notion-updater"],
        },
        {
            "key": "notion-updater",
            "slug": "notion-updater",
            "name": "Notion Updater",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Updates Notion with product documentation",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": ["docs"],
        },
        {
            "key": "enablement-agent",
            "slug": "sdr-enablement",
            "name": "SDR Enablement",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Keeps SDR enablement current with product docs",
            "status": "pending",
            "output_key": "enablement",
            "canvas_output_key": None,
            "source_keys": ["docs"],
        },
        {
            "key": "sf-prospect",
            "slug": "salesforce-prospect-updater",
            "name": "Salesforce Prospect Updater",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Updates prospect records in Salesforce",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": ["statuses"],
        },
        {
            "key": "sf-account",
            "slug": "salesforce-account-updater",
            "name": "Salesforce Account Updater",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Updates account records in Salesforce",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": ["statuses"],
        },
        {
            "key": "relationship-status",
            "slug": "relationship-status-updater",
            "name": "Relationship Status Updater",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Tracks where each prospect and account stands",
            "status": "pending",
            "output_key": "statuses",
            "canvas_output_key": None,
            "source_keys": ["conversations"],
        },
        {
            "key": "account-manager",
            "slug": "account-manager",
            "name": "Account Manager",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Writes guidance for managing account relationships",
            "status": "pending",
            "output_key": "am-guidance",
            "canvas_output_key": None,
            "source_keys": ["statuses", "conversations"],
        },
        {
            "key": "salesforce",
            "slug": "salesforce",
            "name": "Salesforce",
            "department": "sales",
            "executor_kind": "python_connector",
            "subtitle": "Provides MCP Access",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": [],
            "source_agent_keys": ["sf-prospect", "sf-account"],
        },
        {
            "key": "supervisor",
            "slug": "agent-supervisor",
            "name": "Agent Supervisor",
            "department": "operations",
            "executor_kind": "specialist",
            "subtitle": "Flags meetings that drift from company direction",
            "status": "pending",
            "output_key": None,
            "canvas_output_key": None,
            "source_keys": ["meetings"],
        },
    ]
    for spec in agent_specs:
        agents[spec["key"]] = _ensure_stub_agent(
            conn,
            tenant_id=tenant_id,
            spec=spec,
            contexts=contexts,
        )

    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["cx"],
        context_id=contexts["issues"],
        slot_name="issues",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["researcher"],
        context_id=contexts["statuses"],
        slot_name="statuses",
    )
    _drop_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["jira"],
        context_id=contexts["stories"],
    )
    _drop_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["notion"],
        context_id=contexts["docs"],
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["support"],
        context_id=contexts["docs"],
        slot_name="docs",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["pm"],
        context_id=contexts["intel"],
        slot_name="intel",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["pm"],
        context_id=contexts["strategy"],
        slot_name="strategy",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["competitive"],
        context_id=contexts["docs"],
        slot_name="docs",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["competitive"],
        context_id=contexts["strategy"],
        slot_name="strategy",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["enablement-agent"],
        context_id=contexts["positioning"],
        slot_name="positioning",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["documentarian"],
        context_id=contexts["positioning"],
        slot_name="positioning",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["release-notes"],
        context_id=contexts["positioning"],
        slot_name="positioning",
    )
    for key in ("sf-prospect", "sf-account"):
        _drop_agent_source(
            conn,
            tenant_id=tenant_id,
            agent_id=agents[key],
            context_id=collection_id,
        )
        _ensure_agent_source(
            conn,
            tenant_id=tenant_id,
            agent_id=agents[key],
            context_id=contexts["statuses"],
            slot_name="statuses",
        )
    _remove_feature_analysis(conn, tenant_id)
    for spec in agent_specs:
        source_keys = spec.get("source_agent_keys") or []
        if not source_keys:
            continue
        _set_canvas_source_agents(
            conn,
            agent_id=agents[spec["key"]],
            source_ids=[str(agents[key]) for key in source_keys],
        )

    positions = [
        ("context", enablement_id, 0.0, -200.0, (0.0, 0.0)),
        ("agent", agent_id, 300.0, -200.0, (320.0, 40.0)),
        ("context", collection_id, 300.0, 50.0, (640.0, 40.0)),
        ("agent", agents["gong"], 0.0, 40.0, None),
        ("agent", agents["researcher"], 620.0, -60.0, None),
        ("agent", agents["cx"], 620.0, 160.0, None),
        ("context", contexts["gaps"], 940.0, -60.0, None),
        ("context", contexts["strategy"], 940.0, -220.0, None),
        ("context", contexts["pains"], 940.0, 160.0, None),
        ("agent", agents["pm"], 1260.0, 50.0, None),
        ("context", contexts["prds"], 1580.0, 50.0, None),
        ("agent", agents["zendesk"], 0.0, 320.0, None),
        ("agent", agents["zendesk-sync"], 160.0, 320.0, None),
        ("agent", agents["support"], 0.0, 460.0, None),
        ("context", contexts["issues"], 340.0, 390.0, None),
        ("agent", agents["competitive"], 620.0, 390.0, None),
        ("context", contexts["intel"], 940.0, 390.0, None),
        ("agent", agents["zoom"], 0.0, 640.0, None),
        ("context", contexts["meetings"], 300.0, 640.0, None),
        ("context", contexts["standards"], 1900.0, -80.0, None),
        ("agent", agents["planning"], 2220.0, 20.0, None),
        ("context", contexts["stories"], 2540.0, 20.0, None),
        ("agent", agents["jira-updater"], 2700.0, -80.0, None),
        ("agent", agents["jira"], 2860.0, -80.0, None),
        ("agent", agents["engmgr"], 2860.0, 120.0, None),
        ("agent", agents["cursor"], 3180.0, 120.0, None),
        ("agent", agents["github"], 1900.0, 280.0, None),
        ("agent", agents["release-notes"], 3092.0, 220.0, None),
        ("context", contexts["releases"], 3410.0, 220.0, None),
        ("agent", agents["documentarian"], 1900.0, 480.0, None),
        ("context", contexts["docs"], 2220.0, 480.0, None),
        ("agent", agents["notion-updater"], 2380.0, 400.0, None),
        ("agent", agents["notion"], 2540.0, 400.0, None),
        ("agent", agents["enablement-agent"], 2540.0, 560.0, None),
        ("agent", agents["sf-prospect"], 620.0, -420.0, None),
        ("agent", agents["sf-account"], 620.0, -300.0, None),
        ("agent", agents["salesforce"], 940.0, -360.0, None),
        ("agent", agents["supervisor"], 600.0, 596.0, None),
        ("context", contexts["positioning"], 32.0, 700.0, None),
        ("agent", agents["relationship-status"], 460.0, -360.0, None),
        ("context", contexts["statuses"], 780.0, -540.0, None),
        ("agent", agents["account-manager"], 1100.0, -540.0, None),
        ("context", contexts["am-guidance"], 1420.0, -540.0, None),
    ]
    with conn.cursor() as cur:
        for node_type, node_id, x, y, legacy in positions:
            cur.execute(
                """
                insert into graph_node_positions (
                  tenant_id, layout_name, node_type, node_id, x, y
                ) values (%s, 'default', %s, %s, %s, %s)
                on conflict (tenant_id, layout_name, node_type, node_id)
                do nothing
                """,
                (tenant_id, node_type, node_id, x, y),
            )
            if legacy is not None:
                cur.execute(
                    """
                    update graph_node_positions
                    set x = %s, y = %s, updated_at = now()
                    where tenant_id = %s
                      and layout_name = 'default'
                      and node_type = %s
                      and node_id = %s
                      and x = %s
                      and y = %s
                    """,
                    (x, y, tenant_id, node_type, node_id, legacy[0], legacy[1]),
                )


def _ensure_stub_context(
    conn,
    *,
    tenant_id: UUID,
    path: str,
    node_kind: str,
    title: str,
    subtitle: str,
) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id from contexts where tenant_id = %s and path = %s",
            (tenant_id, path),
        )
        row = cur.fetchone()
        if row:
            cur.execute(
                """
                update contexts
                set node_kind = %s,
                    metadata = metadata || %s::jsonb,
                    updated_at = now()
                where id = %s
                """,
                (node_kind, db.jsonb({"stub": True, "canvas_subtitle": subtitle}), row["id"]),
            )
            return row["id"]

        context_id = uuid7()
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, node_kind, path, title, index_for_retrieval, metadata
            ) values (%s, %s, %s, %s, %s, false, %s)
            """,
            (
                context_id,
                tenant_id,
                node_kind,
                path,
                title,
                db.jsonb({"stub": True, "canvas_subtitle": subtitle}),
            ),
        )
        return context_id


def _ensure_stub_agent(
    conn,
    *,
    tenant_id: UUID,
    spec: dict[str, Any],
    contexts: dict[str, UUID],
) -> UUID:
    output_id = contexts[spec["output_key"]] if spec["output_key"] else None
    canvas_output_id = (
        str(contexts[spec["canvas_output_key"]]) if spec["canvas_output_key"] else None
    )
    config = {
        "stub": True,
        "canvas_subtitle": spec["subtitle"],
        "canvas_status": spec["status"],
        "canvas_output_context_id": canvas_output_id,
    }
    with conn.cursor() as cur:
        cur.execute(
            "select id, active_version_id from agents where tenant_id = %s and slug = %s",
            (tenant_id, spec["slug"]),
        )
        row = cur.fetchone()
        if row and row["active_version_id"]:
            cur.execute(
                "update agents set name = %s where id = %s",
                (spec["name"], row["id"]),
            )
            cur.execute(
                """
                update agent_versions
                set config = config || %s::jsonb
                where id = %s
                """,
                (
                    db.jsonb(
                        {
                            "canvas_subtitle": spec["subtitle"],
                            "canvas_output_context_id": canvas_output_id,
                        }
                    ),
                    row["active_version_id"],
                ),
            )
            return row["id"]

        agent_id = row["id"] if row else uuid7()
        if not row:
            cur.execute(
                """
                insert into agents (
                  id, tenant_id, slug, name, department, output_context_id, is_enabled
                ) values (%s, %s, %s, %s, %s, %s, false)
                """,
                (
                    agent_id,
                    tenant_id,
                    spec["slug"],
                    spec["name"],
                    spec["department"],
                    output_id,
                ),
            )

        version_id = uuid7()
        if spec["executor_kind"] == "llm":
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, prompt, model,
                  config, trigger_mode, debounce_seconds, created_by
                ) values (%s, %s, %s, 1, 'llm', 'stub', 'stub', %s, 'manual', 0, 'seed')
                """,
                (version_id, tenant_id, agent_id, db.jsonb(config)),
            )
        else:
            handler_ref = (
                "specialist.stub"
                if spec["executor_kind"] == "specialist"
                else "connectors.stub"
            )
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, handler_ref,
                  config, trigger_mode, debounce_seconds, created_by
                ) values (%s, %s, %s, 1, %s, %s, %s, 'manual', 0, 'seed')
                """,
                (
                    version_id,
                    tenant_id,
                    agent_id,
                    spec["executor_kind"],
                    handler_ref,
                    db.jsonb(config),
                ),
            )

        for source_key in spec["source_keys"]:
            cur.execute(
                """
                insert into agent_version_sources (
                  id, tenant_id, agent_version_id, source_context_id, slot_name,
                  read_mode, triggers_run
                ) values (%s, %s, %s, %s, %s, 'full_doc', false)
                """,
                (uuid7(), tenant_id, version_id, contexts[source_key], source_key),
            )
        cur.execute(
            "update agents set active_version_id = %s where id = %s",
            (version_id, agent_id),
        )
        return agent_id


def _remove_feature_analysis(conn, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select id from agents where tenant_id = %s and slug = %s",
            (tenant_id, "feature-analyst"),
        )
        agent = cur.fetchone()
        cur.execute(
            "select id from contexts where tenant_id = %s and path = %s",
            (tenant_id, "engineering/feature-analysis"),
        )
        context = cur.fetchone()
        node_ids = [row["id"] for row in (agent, context) if row]
        if context:
            cur.execute(
                "delete from agent_version_sources where tenant_id = %s and source_context_id = %s",
                (tenant_id, context["id"]),
            )
        if node_ids:
            cur.execute(
                """
                delete from graph_edge_routes
                where tenant_id = %s
                  and (source_node_id = any(%s) or target_node_id = any(%s))
                """,
                (tenant_id, node_ids, node_ids),
            )
            cur.execute(
                """
                delete from graph_node_positions
                where tenant_id = %s and node_id = any(%s)
                """,
                (tenant_id, node_ids),
            )
        if agent:
            cur.execute(
                "update agents set active_version_id = null, output_context_id = null where id = %s",
                (agent["id"],),
            )
            cur.execute("delete from agents where id = %s", (agent["id"],))
        if context:
            cur.execute("delete from contexts where id = %s", (context["id"],))


def _drop_agent_source(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    context_id: UUID,
) -> None:
    with conn.cursor() as cur:
        cur.execute("select active_version_id from agents where id = %s", (agent_id,))
        row = cur.fetchone()
        if not row or not row["active_version_id"]:
            return
        cur.execute(
            """
            delete from agent_version_sources
            where tenant_id = %s and agent_version_id = %s and source_context_id = %s
            """,
            (tenant_id, row["active_version_id"], context_id),
        )


def _ensure_agent_source(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    context_id: UUID,
    slot_name: str,
) -> None:
    with conn.cursor() as cur:
        cur.execute("select active_version_id from agents where id = %s", (agent_id,))
        row = cur.fetchone()
        if not row or not row["active_version_id"]:
            return
        cur.execute(
            """
            select id from agent_version_sources
            where tenant_id = %s and agent_version_id = %s and source_context_id = %s
            """,
            (tenant_id, row["active_version_id"], context_id),
        )
        if cur.fetchone():
            return
        cur.execute(
            """
            insert into agent_version_sources (
              id, tenant_id, agent_version_id, source_context_id, slot_name,
              read_mode, triggers_run
            ) values (%s, %s, %s, %s, %s, 'full_doc', false)
            """,
            (uuid7(), tenant_id, row["active_version_id"], context_id, slot_name),
        )


def _set_canvas_source_agents(conn, *, agent_id: UUID, source_ids: list[str]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            update agent_versions
            set config = config || %s::jsonb
            where id = (select active_version_id from agents where id = %s)
            """,
            (db.jsonb({"canvas_source_agent_ids": source_ids}), agent_id),
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(seed_dogfood())
