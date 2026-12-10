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
                db.jsonb({"canvas_subtitle": "sales/sdr-enablement · mocked"}),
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
                db.jsonb({"canvas_subtitle": "raw/account-prospect-conversations"}),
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
                        "canvas_subtitle": "specialist.tavus_sdr · A/B",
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
        ("gaps", "research/product-gaps", "document", "Product Gaps", "research/product-gaps"),
        ("pains", "research/cx-pains", "document", "CX Pain Points", "research/cx-pains"),
        ("prds", "product/prds", "collection", "PRDs", "product/prds"),
        ("issues", "raw/customer-issues", "collection", "Customer Issues", "raw/customer-issues"),
        ("intel", "research/competitive-intelligence", "document", "Competitive Intelligence", "research/competitive-intelligence"),
        ("meetings", "raw/meeting-transcripts", "collection", "Meeting Transcripts", "raw/meeting-transcripts"),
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
            "subtitle": "Pulls call transcripts",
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
            "subtitle": "Gaps, win/loss reasons",
            "status": "running",
            "output_key": "gaps",
            "canvas_output_key": None,
            "source_keys": ["conversations"],
        },
        {
            "key": "cx",
            "slug": "cx-evangelist",
            "name": "CX Evangelist",
            "department": "cx",
            "executor_kind": "llm",
            "subtitle": "Top customer pain points",
            "status": "pending",
            "output_key": "pains",
            "canvas_output_key": None,
            "source_keys": ["conversations"],
        },
        {
            "key": "pm",
            "slug": "product-manager",
            "name": "Product Manager",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Writes PRDs",
            "status": "skipped",
            "output_key": "prds",
            "canvas_output_key": None,
            "source_keys": ["gaps", "pains"],
        },
        {
            "key": "zendesk",
            "slug": "zendesk",
            "name": "Zendesk",
            "department": "cx",
            "executor_kind": "python_connector",
            "subtitle": "Pulls support tickets",
            "status": "succeeded",
            "output_key": None,
            "canvas_output_key": "issues",
            "source_keys": [],
        },
        {
            "key": "support",
            "slug": "in-app-ai-support",
            "name": "In-App AI Support",
            "department": "cx",
            "executor_kind": "specialist",
            "subtitle": "specialist stub",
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
            "subtitle": "specialist stub",
            "status": "succeeded",
            "output_key": "intel",
            "canvas_output_key": None,
            "source_keys": [],
        },
        {
            "key": "zoom",
            "slug": "zoom",
            "name": "Zoom",
            "department": "sales",
            "executor_kind": "python_connector",
            "subtitle": "Pulls meeting transcripts",
            "status": "succeeded",
            "output_key": "meetings",
            "canvas_output_key": None,
            "source_keys": [],
        },
    ]
    for spec in agent_specs:
        agents[spec["key"]] = _ensure_stub_agent(
            conn,
            tenant_id=tenant_id,
            spec=spec,
            contexts=contexts,
        )

    positions = [
        ("context", enablement_id, 0.0, -200.0, (0.0, 0.0)),
        ("agent", agent_id, 300.0, -200.0, (320.0, 40.0)),
        ("context", collection_id, 300.0, 50.0, (640.0, 40.0)),
        ("agent", agents["gong"], 0.0, 40.0, None),
        ("agent", agents["researcher"], 620.0, -60.0, None),
        ("agent", agents["cx"], 620.0, 160.0, None),
        ("context", contexts["gaps"], 940.0, -60.0, None),
        ("context", contexts["pains"], 940.0, 160.0, None),
        ("agent", agents["pm"], 1260.0, 50.0, None),
        ("context", contexts["prds"], 1580.0, 50.0, None),
        ("agent", agents["zendesk"], 0.0, 320.0, None),
        ("agent", agents["support"], 0.0, 460.0, None),
        ("context", contexts["issues"], 300.0, 390.0, None),
        ("agent", agents["competitive"], 620.0, 390.0, None),
        ("context", contexts["intel"], 940.0, 390.0, None),
        ("agent", agents["zoom"], 0.0, 640.0, None),
        ("context", contexts["meetings"], 300.0, 640.0, None),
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
                set metadata = metadata || %s::jsonb, updated_at = now()
                where id = %s
                """,
                (db.jsonb({"stub": True, "canvas_subtitle": subtitle}), row["id"]),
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


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(seed_dogfood())
