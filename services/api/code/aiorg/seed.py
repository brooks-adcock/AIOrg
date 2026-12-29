"""Idempotent dogfood tenant seed for the Tavus Inbound SDR subgraph."""

from __future__ import annotations

import logging
import os
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from aiorg import blobs, commit, crm, db, secrets
from aiorg.nodes import recompute_agent_dependencies
from aiorg.crm import (
    ACCOUNT_SCHEMA_REF,
    CONTACT_SCHEMA_REF,
    OPPORTUNITY_SCHEMA_REF,
)
from aiorg.uuid7 import uuid7

log = logging.getLogger(__name__)

TENANT_SLUG = "dogfood"
DOGFOOD_SEED_GRANT_TOKENS = Decimal("5000000.00")
DOGFOOD_SEED_GRANT_DESCRIPTION = (
    "Initial dogfood AIOrg Token grant (5,000,000 AIOrg Tokens)"
)
EMBED_PUBLIC_KEY = "pk_dogfood_inbound_sdr"
IN_APP_EMBED_PUBLIC_KEY = "pk_dogfood_in_app_support"
ENABLEMENT_PATH = "sales/sdr-enablement"
PROSPECT_CALLS_PATH = "raw/prospect-calls"
SDR_AGENT_SLUG = "inbound-sdr"
SDR_AGENT_DESCRIPTION = "Qualifies inbound prospects and saves the call"
ENABLEMENT_DESCRIPTION = "Talking points the inbound SDR uses on calls"
PROSPECT_CALLS_DESCRIPTION = "Transcripts of prospect and customer calls"

APPEND_ONLY_COLLECTION_PATHS = {
    "raw/prospect-calls",
    "raw/meeting-transcripts",
    "engineering/release-notes",
    "sales/closed-won-handoffs",
}

RESET_WIPE_CHILD_COLLECTION_PATHS = (
    "raw/prospect-calls",
    "raw/meeting-transcripts",
    "cx/call-notes",
    "product/call-notes",
    "sales/call-notes",
    "product/prds",
    "engineering/stories",
    "engineering/bugs",
    "engineering/release-notes",
    "sales/closed-won-handoffs",
    "sales/account-actions",
    "cx/escalations",
)

SWIMLANE_DEPARTMENTS = ("sales", "marketing", "product", "engineering", "cx", "operations")

PYTHON_CONNECTOR_PLATFORM_NAME = {
    "gong-pull": "gong-platform",
    "zendesk": "zendesk-platform",
    "zoom-pull": "zoom-platform",
    "jira": "jira-platform",
    "cursor": "cursor-platform",
    "github": "github-platform",
    "notion": "notion-platform",
    "salesforce-pull": "salesforce-platform",
    "salesforce": "salesforce-platform",
}

# Canonical provider id for python_connector agents (handler_ref + config.connector_type).
PYTHON_CONNECTOR_PROVIDER_BY_SLUG: dict[str, str] = {
    "gong-pull": "gong",
    "zoom-pull": "zoom",
    "salesforce-pull": "salesforce",
    "zendesk": "zendesk",
    "jira": "jira",
    "notion": "notion",
    "github": "github",
    "cursor": "cursor",
    "salesforce": "salesforce",
}

# Home department for each starter-graph context path. Collection children inherit this.
CONTEXT_DEPARTMENT_BY_PATH = {
    "sales/sdr-enablement": "sales",
    "raw/prospect-calls": "sales",
    "cx/call-notes": "cx",
    "product/call-notes": "product",
    "sales/call-notes": "sales",
    "research/product-gaps": "product",
    "research/cx-pains": "cx",
    "product/prds": "product",
    "raw/customer-issues": "cx",
    "research/competitive-intelligence": "marketing",
    "raw/meeting-transcripts": "operations",
    "engineering/architecture-standards": "engineering",
    "engineering/stories": "engineering",
    "product/documentation": "product",
    "engineering/release-notes": "engineering",
    "product/strategy": "product",
    "product/positioning-tone": "marketing",
    "sales/account-manager-guidance": "sales",
    "sales/ae-enablement": "sales",
    "sales/closed-won-handoffs": "sales",
    "sales/account-actions": "sales",
    "marketing/objection-handling": "marketing",
    "marketing/battlecards": "marketing",
    "sales/pricing-packaging": "sales",
    "cx/escalations": "cx",
    "engineering/bugs": "engineering",
    "crm/accounts": "sales",
    "crm/opportunities": "sales",
    "crm/contacts": "sales",
}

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

IN_APP_VARIANT_A_PROMPT = """You are in-app AI support for AIOrg. Answer customer questions
using Product Documentation only. Keep replies concise, accurate, and grounded in shipped
product behavior — never invent features or pricing.
"""

IN_APP_VARIANT_B_PROMPT = """You are in-app AI support for AIOrg. Walk customers through
Product Documentation step by step. Confirm understanding before advancing, and cite the
relevant doc sections when helpful.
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

CX_EAR_PROMPT = """You are a senior Customer Experience & Customer Success leader reviewing prospect and customer call transcripts in `Account & Prospect Conversations`.

For each call transcript that does not yet have up-to-date notes (or whose transcript changed), emit one keyed output item into `cx/call-notes` (`mode: "upsert"`, `key` matching the source call slug, and `properties` containing `account`, `source_call_path`, `call_type`, `sentiment`, and `topics`).

Observe and distill what a CX / Customer Success leader keys into:
1. **Client-Specific Success Factors & Health** — desired business outcomes, what is working well for this account, onboarding and adoption friction, workflow bottlenecks, enablement or support gaps, and champion sentiment.
2. **Generalizable CX Patterns** — repeatable onboarding needs, documentation or training gaps, self-serve improvements, and support-process lessons that apply across customers.
3. **Immediate CX Risks & Follow-Ups** — acute frustrations, broken expectations, unresolved support issues, or time-sensitive CS interventions.

Formatting & evidence rules:
- Use concise bullet points and tag each observation as `[client-specific]` or `[general]`.
- Attach exact verbatim supporting quotes from the transcript (attributed to speaker when known) directly beneath each relevant bullet.
- Never invent facts or extrapolate beyond the transcript. Omit any section that has no supporting evidence in the call.
"""

PRODUCT_EAR_PROMPT = """You are a Principal Product Manager reviewing prospect and customer call transcripts in `Account & Prospect Conversations`.

For each call transcript that does not yet have up-to-date notes (or whose transcript changed), emit one keyed output item into `product/call-notes` (`mode: "upsert"`, `key` matching the source call slug, and `properties` containing `account`, `source_call_path`, `call_type`, `has_bugs`, and `topics`).

Separate underlying customer problems from proposed solutions, and strictly distinguish confirmed defects from capability gaps:
1. **Product Gaps** — unmet capability, integration, scale, security, compliance, or workflow needs; current customer workarounds; and stated business or ARR impact.
2. **Bugs & Defects** — concrete broken behavior, errors, timeouts, performance stalls, or regressions, including reproduction clues, thresholds (e.g., user/data volume), environment details, and severity.
3. **Strategic Opportunities** — emerging use cases, adjacent workflows, expansion surfaces, platform leverage, and competitive differentiation signals relevant to product direction.

Formatting & evidence rules:
- Use concise bullet points under each section.
- Attach exact verbatim supporting quotes from the transcript (attributed to speaker when known) directly beneath each relevant bullet.
- Do not conflate feature requests with bugs. Never invent facts; omit any section that has no supporting evidence in the call.
"""

ACCOUNT_EAR_PROMPT = """You are a strategic Enterprise Account Executive and Account Director reviewing prospect and customer call transcripts in `Account & Prospect Conversations`.

For each call transcript that does not yet have up-to-date notes (or whose transcript changed), emit one keyed output item into `sales/call-notes` (`mode: "upsert"`, `key` matching the source call slug, and `properties` containing `account`, `opportunity`, `source_call_path`, `call_type`, `commercial_signal`, and `topics`).

Extract everything germane to the revenue potential, retention, and commercial trajectory of the account:
1. **Commercial & Deal Signals** — named account and opportunity context, deal-stage movement, budget/pricing/packaging reactions, procurement/security/legal milestones, timelines, critical events, and decision criteria.
2. **Stakeholders & Relationship Dynamics** — champions, economic buyers, technical evaluators, blockers, internal alignment, and account health/sentiment.
3. **Revenue Potential & Risk** — expansion vectors (new business units, seats, tiers, use cases), renewal or churn risks, competitive threats, and commercial objections.
4. **Commitments & Next Steps** — promises made by either side, owners, target dates, and context needed for ongoing account management or Sales-to-CS handoffs.

Formatting & evidence rules:
- Use concise bullet points under each section and clearly distinguish explicit facts from commercial inference.
- Attach exact verbatim supporting quotes from the transcript (attributed to speaker when known) directly beneath each relevant bullet.
- Never invent figures, dates, or commitments not grounded in the transcript. Omit any section that has no supporting evidence in the call.
"""


def materialize_demo_subgraph(
    conn,
    *,
    tenant_id: UUID,
    tenant_slug: str,
    initial_admin_user_id: str | None = None,
    populate_sample_data: bool = True,
    seed_sample_transcripts: bool = True,
) -> dict[str, Any]:
    """Seed the full sample-populated demo subgraph for any tenant."""
    _ensure_node_templates(conn)
    connector_connections = _ensure_connector_connections(conn, tenant_id)

    enablement_id = _ensure_enablement(conn, tenant_id)
    collection_id = _ensure_collection(conn, tenant_id)
    connection_id = connector_connections["tavus-platform"]
    agent_id, version_id = _ensure_sdr_agent(
        conn,
        tenant_id=tenant_id,
        enablement_id=enablement_id,
        collection_id=collection_id,
        connection_id=connection_id,
    )
    embed_public_key = f"pk_{tenant_slug}_inbound_sdr"
    surface_id = _ensure_surface(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        public_key=embed_public_key,
    )
    contexts, agents, admins_group_id = _ensure_canvas_stubs(
        conn,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        enablement_id=enablement_id,
        collection_id=collection_id,
        agent_id=agent_id,
        connector_connections=connector_connections,
        populate_sample_data=populate_sample_data,
        seed_sample_transcripts=seed_sample_transcripts,
        initial_admin_user_id=initial_admin_user_id,
    )
    return {
        "tenant_id": str(tenant_id),
        "tenant_slug": tenant_slug,
        "blueprint_slug": "b2b_saas_demo",
        "contexts_count": len(contexts),
        "agents_count": len(agents),
        "admins_group_id": str(admins_group_id) if admins_group_id else None,
        "enablement_context_id": str(enablement_id),
        "prospect_calls_context_id": str(collection_id),
        "agent_id": str(agent_id),
        "agent_version_id": str(version_id),
        "surface_id": str(surface_id),
        "embed_public_key": embed_public_key,
    }


_TENANT_PURGE_DELETE_BEFORE_NULLING = (
    "version_citations",
    "version_sources",
    "context_chunks",
    "context_entity_links",
    "external_object_links",
    "connector_cursors",
    "graph_node_positions",
    "graph_edge_routes",
    "node_flags",
    "rbac_node_permissions",
    "rbac_swimlane_permissions",
    "rbac_group_members",
    "rbac_groups",
    "chat_messages",
    "chat_threads",
    "mcp_oauth_codes",
    "mcp_oauth_grants",
    "api_keys",
    "tenant_sso_connections",
    "tenant_invitations",
    "tenant_users",
    "agent_sessions",
    "agent_surfaces",
    "crm_contacts",
    "crm_opportunities",
    "crm_accounts",
    "billing_ledger_entries",
    "usage_events",
)

_TENANT_PURGE_DELETE_AFTER_NULLING = (
    "context_versions",
    "agent_runs",
    "agent_version_outputs",
    "agent_version_sources",
    "agent_dependencies",
    "blobs",
    "agent_versions",
    "agents",
    "contexts",
    "connector_connections",
    "secret_vault_entries",
)


def _parse_storage_uri(uri: str) -> tuple[str, str] | None:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.lstrip("/"):
        return None
    return parsed.netloc, parsed.path.lstrip("/")


def _resolve_dogfood_admin_email(admin_email: str | None) -> str:
    if admin_email and admin_email.strip():
        return admin_email.strip()
    env_email = os.environ.get("DOGFOOD_ADMIN_EMAIL", "").strip()
    if env_email:
        return env_email
    allowlist = os.environ.get("BACKOFFICE_STAFF_ALLOWLIST", "")
    for part in allowlist.split(","):
        candidate = part.strip()
        if candidate and "@" in candidate:
            return candidate
    return "brooks@ceptionlabs.ai"


def _best_effort_purge_tenant_storage(conn, *, tenant_id: UUID) -> None:
    vault = secrets.get_secret_vault()
    s3 = blobs._s3_client()
    with conn.cursor() as cur:
        cur.execute(
            "select storage_uri from blobs where tenant_id = %s",
            (tenant_id,),
        )
        for row in cur.fetchall():
            uri = row.get("storage_uri")
            if not uri:
                continue
            parsed = _parse_storage_uri(str(uri))
            if parsed is None:
                continue
            bucket, key = parsed
            try:
                s3.delete_object(Bucket=bucket, Key=key)
            except Exception:
                log.debug("S3 delete skipped for %s", uri, exc_info=True)

        cur.execute(
            """
            select secret_ref from connector_connections
            where tenant_id = %s and secret_ref is not null
            """,
            (tenant_id,),
        )
        for row in cur.fetchall():
            secret_ref = row.get("secret_ref")
            if not secret_ref:
                continue
            try:
                vault.delete_secret(
                    conn, tenant_id=tenant_id, secret_ref=str(secret_ref)
                )
            except Exception:
                log.debug(
                    "vault delete skipped for secret_ref %s",
                    secret_ref,
                    exc_info=True,
                )


def _delete_tenant_scoped_rows(conn, *, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        for table in _TENANT_PURGE_DELETE_BEFORE_NULLING:
            cur.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        cur.execute(
            "update contexts set current_version_id = null where tenant_id = %s",
            (tenant_id,),
        )
        cur.execute(
            "update agents set active_version_id = null where tenant_id = %s",
            (tenant_id,),
        )
        for table in _TENANT_PURGE_DELETE_AFTER_NULLING:
            cur.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))


def _reset_dogfood_tenant_row(conn, *, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            update tenants
            set status = 'active',
                name = 'AIOrg Dogfood',
                purged_at = null,
                flagged_for_deletion_at = null,
                purge_scheduled_at = null,
                token_balance = 0
            where id = %s
            """,
            (tenant_id,),
        )


def _seed_dogfood_on_conn(
    conn, *, force: bool = False, reset: bool = False
) -> dict[str, Any]:
    tenant_existed = False
    with conn.cursor() as cur:
        cur.execute("select id from tenants where slug = %s", (TENANT_SLUG,))
        row = cur.fetchone()
        if row:
            tenant_id = row["id"]
            tenant_existed = True
            log.info("dogfood tenant exists (%s); ensuring subgraph", tenant_id)
        else:
            tenant_id = uuid7()
            cur.execute(
                """
                insert into tenants (id, slug, name, monthly_token_budget, max_concurrent_runs)
                values (%s, %s, %s, %s, %s)
                """,
                (tenant_id, TENANT_SLUG, "AIOrg Dogfood", None, 5),
            )
            log.info("created dogfood tenant %s", tenant_id)

    with conn.cursor() as cur:
        cur.execute(
            "select set_config('app.current_tenant_id', %s, true)",
            (str(tenant_id),),
        )

    if reset and tenant_existed:
        _wipe_dogfood_reset_state(conn, tenant_id=tenant_id)

    populate_sample_data = (not tenant_existed) or reset or force
    summary = materialize_demo_subgraph(
        conn,
        tenant_id=tenant_id,
        tenant_slug=TENANT_SLUG,
        populate_sample_data=populate_sample_data,
        seed_sample_transcripts=False,
    )

    if populate_sample_data:
        with conn.cursor() as cur:
            cur.execute(
                "delete from agent_runs where tenant_id = %s and status = 'pending'",
                (tenant_id,),
            )
        _reset_dogfood_billing_grant(conn, tenant_id=tenant_id)
    else:
        _ensure_dogfood_seed_grant_if_missing(conn, tenant_id=tenant_id)

    return summary


def seed_dogfood(*, force: bool = False, reset: bool = False) -> dict[str, Any]:
    """Create or refresh the dogfood tenant subgraph. Safe to re-run.

    Uses ADMIN_DATABASE_URL (postgres) so tenant bootstrap is not blocked by RLS.
    """
    with db.connect(admin=True) as conn:
        return _seed_dogfood_on_conn(conn, force=force, reset=reset)


def reestablish_dogfood_tenant(
    conn=None,
    *,
    auth0_org_id: str | None = None,
    admin_email: str | None = None,
    admin_user_id: str | None = None,
    wipe: bool = True,
) -> dict[str, Any]:
    if conn is None:
        with db.connect(admin=True) as conn:
            return reestablish_dogfood_tenant(
                conn,
                auth0_org_id=auth0_org_id,
                admin_email=admin_email,
                admin_user_id=admin_user_id,
                wipe=wipe,
            )

    effective_admin_email = _resolve_dogfood_admin_email(admin_email)
    tenant_id: UUID | None = None
    stored_auth0_org_id: str | None = None

    with conn.cursor() as cur:
        cur.execute(
            "select id, auth0_org_id from tenants where slug = %s",
            (TENANT_SLUG,),
        )
        row = cur.fetchone()

    if row:
        tenant_id = row["id"]
        stored_auth0_org_id = row.get("auth0_org_id")
        with conn.cursor() as cur:
            cur.execute(
                "select set_config('app.current_tenant_id', %s, true)",
                (str(tenant_id),),
            )

        if wipe:
            _best_effort_purge_tenant_storage(conn, tenant_id=tenant_id)
            _delete_tenant_scoped_rows(conn, tenant_id=tenant_id)
            _reset_dogfood_tenant_row(conn, tenant_id=tenant_id)
        elif (
            auth0_org_id
            and stored_auth0_org_id
            and stored_auth0_org_id != auth0_org_id
        ):
            with conn.cursor() as cur:
                cur.execute(
                    "delete from tenant_sso_connections where tenant_id = %s",
                    (tenant_id,),
                )
                cur.execute(
                    "delete from tenant_invitations where tenant_id = %s",
                    (tenant_id,),
                )
                cur.execute(
                    "delete from tenant_users where tenant_id = %s",
                    (tenant_id,),
                )
                cur.execute(
                    """
                    delete from rbac_group_members
                    where tenant_id = %s and user_id <> 'dev-admin'
                    """,
                    (tenant_id,),
                )

    seed_summary = _seed_dogfood_on_conn(conn, force=True, reset=wipe)
    tenant_id = UUID(str(seed_summary["tenant_id"]))

    final_auth0_org_id = stored_auth0_org_id
    if auth0_org_id and auth0_org_id.strip():
        final_auth0_org_id = auth0_org_id.strip()
        with conn.cursor() as cur:
            cur.execute(
                "update tenants set auth0_org_id = %s where id = %s",
                (final_auth0_org_id, tenant_id),
            )

    admins_group_id: UUID | None = None
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from rbac_groups
            where tenant_id = %s and slug = 'admins'
            """,
            (tenant_id,),
        )
        admins_row = cur.fetchone()
        if admins_row:
            admins_group_id = admins_row["id"]

    admin_already_accepted = False
    if admin_user_id and admin_user_id.strip():
        clean_user_id = admin_user_id.strip()
        if admins_group_id:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into rbac_group_members (tenant_id, group_id, user_id)
                    values (%s, %s, %s)
                    on conflict (tenant_id, group_id, user_id) do nothing
                    """,
                    (tenant_id, admins_group_id, clean_user_id),
                )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    insert into tenant_users (
                      tenant_id, user_id, email, status
                    ) values (%s, %s, %s, 'active')
                    on conflict (tenant_id, user_id) do update set
                      email = excluded.email,
                      status = 'active',
                      updated_at = now()
                    """,
                    (tenant_id, clean_user_id, effective_admin_email.lower()),
                )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select status from tenant_users
                    where tenant_id = %s and user_id = %s
                    """,
                    (tenant_id, clean_user_id),
                )
                user_row = cur.fetchone()
                admin_already_accepted = bool(
                    user_row and user_row.get("status") == "active"
                )

    if (
        effective_admin_email
        and admins_group_id
        and not admin_already_accepted
    ):
        invite_email = effective_admin_email.strip().lower()
        with conn.cursor() as cur:
            cur.execute(
                """
                delete from tenant_invitations
                where tenant_id = %s and lower(email) = %s and status = 'pending'
                """,
                (tenant_id, invite_email),
            )
            cur.execute(
                """
                insert into tenant_invitations (
                  id, tenant_id, email, group_ids, invited_by, status, expires_at
                ) values (%s, %s, %s, %s, 'system', 'pending', now() + interval '30 days')
                """,
                (uuid7(), tenant_id, invite_email, [admins_group_id]),
            )

    return {
        "tenant_id": str(tenant_id),
        "tenant_slug": TENANT_SLUG,
        "auth0_org_id": final_auth0_org_id,
        "admin_email": effective_admin_email,
        "admin_user_id": admin_user_id,
        "wiped": bool(wipe),
        "prospect_calls_context_id": seed_summary.get("prospect_calls_context_id"),
        "embed_public_key": seed_summary.get("embed_public_key"),
    }


def _ensure_enablement(conn, tenant_id: UUID) -> UUID:
    with conn.cursor() as cur:
        cur.execute(
            "select id, current_version_id from contexts where tenant_id = %s and path = %s",
            (tenant_id, ENABLEMENT_PATH),
        )
        row = cur.fetchone()
        if row:
            cur.execute(
                """
                update contexts
                set description = %s, updated_at = now()
                where tenant_id = %s and id = %s
                """,
                (ENABLEMENT_DESCRIPTION, tenant_id, row["id"]),
            )
            return row["id"]

        context_id = uuid7()
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, node_kind, path, title, description, index_for_retrieval,
              metadata, department
            ) values (%s, %s, 'document', %s, %s, %s, false, %s, %s)
            """,
            (
                context_id,
                tenant_id,
                ENABLEMENT_PATH,
                "SDR Enablement Context",
                ENABLEMENT_DESCRIPTION,
                db.jsonb({"kind": "enablement", "mocked": True}),
                CONTEXT_DEPARTMENT_BY_PATH[ENABLEMENT_PATH],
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
            cur.execute(
                """
                update contexts
                set collection_mode = 'append_only',
                    description = %s,
                    updated_at = now()
                where tenant_id = %s and id = %s
                """,
                (PROSPECT_CALLS_DESCRIPTION, tenant_id, row["id"]),
            )
            return row["id"]

        context_id = uuid7()
        cur.execute(
            """
            insert into contexts (
              id, tenant_id, node_kind, path, title, description, collection_mode,
              index_for_retrieval, metadata, department
            ) values (%s, %s, 'collection', %s, %s, %s, 'append_only', true, %s, %s)
            """,
            (
                context_id,
                tenant_id,
                PROSPECT_CALLS_PATH,
                "Prospect Calls",
                PROSPECT_CALLS_DESCRIPTION,
                db.jsonb({"call_type": "prospect", "source": "tavus"}),
                CONTEXT_DEPARTMENT_BY_PATH[PROSPECT_CALLS_PATH],
            ),
        )
        return context_id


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
            cur.execute(
                "update agents set department = %s, description = %s where id = %s",
                ("sales", SDR_AGENT_DESCRIPTION, row["id"]),
            )
            _ensure_version_output(
                conn,
                tenant_id=tenant_id,
                version_id=row["active_version_id"],
                target_context_id=collection_id,
                slot_name="conversations",
            )
            return row["id"], row["active_version_id"]

        agent_id = row["id"] if row else uuid7()
        if not row:
            cur.execute(
                """
                insert into agents (
                  id, tenant_id, slug, name, description, department, is_enabled
                ) values (%s, %s, %s, %s, %s, 'sales', true)
                """,
                (agent_id, tenant_id, SDR_AGENT_SLUG, "Inbound SDR", SDR_AGENT_DESCRIPTION),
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
        _ensure_version_output(
            conn,
            tenant_id=tenant_id,
            version_id=version_id,
            target_context_id=collection_id,
            slot_name="conversations",
        )
        cur.execute(
            "update agents set active_version_id = %s where id = %s",
            (version_id, agent_id),
        )
        return agent_id, version_id


def _ensure_surface(
    conn, *, tenant_id: UUID, agent_id: UUID, public_key: str | None = None
) -> UUID:
    key = public_key or EMBED_PUBLIC_KEY
    with conn.cursor() as cur:
        cur.execute(
            "select id from agent_surfaces where public_key = %s",
            (key,),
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
                key,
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
    tenant_slug: str = TENANT_SLUG,
    enablement_id: UUID,
    collection_id: UUID,
    agent_id: UUID,
    connector_connections: dict[str, UUID],
    populate_sample_data: bool = True,
    seed_sample_transcripts: bool = False,
    initial_admin_user_id: str | None = None,
) -> tuple[dict[str, UUID], dict[str, UUID], UUID]:
    """Seed the provisional canvas graph. Existing arranged positions are kept."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update contexts
            set title = %s,
                description = %s,
                metadata = metadata || %s::jsonb,
                updated_at = now()
            where id = %s
            """,
            (
                "SDR Enablement",
                ENABLEMENT_DESCRIPTION,
                db.jsonb({"canvas_subtitle": ENABLEMENT_DESCRIPTION}),
                enablement_id,
            ),
        )
        cur.execute(
            """
            update contexts
            set title = %s,
                description = %s,
                collection_mode = 'append_only',
                metadata = metadata || %s::jsonb,
                updated_at = now()
            where id = %s
            """,
            (
                "Account & Prospect Conversations",
                PROSPECT_CALLS_DESCRIPTION,
                db.jsonb({"canvas_subtitle": PROSPECT_CALLS_DESCRIPTION}),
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
        ("cx-call-notes", "cx/call-notes", "collection", "CX Call Notes", "Success factors, friction, and risks observed on calls"),
        ("product-call-notes", "product/call-notes", "collection", "Product Call Notes", "Product gaps, bugs, and strategic opportunities observed on calls"),
        ("account-call-notes", "sales/call-notes", "collection", "Account Call Notes", "Revenue, relationship, and deal signals observed on calls"),
        ("gaps", "research/product-gaps", "document", "Product Gaps", "Product gaps and win/loss reasons from calls"),
        ("pains", "research/cx-pains", "document", "CX Pain Points", "Main problems existing customers report"),
        ("prds", "product/prds", "collection", "PRDs", "Product requirements for upcoming work"),
        ("issues", "raw/customer-issues", "collection", "Customer Issues", "Support tickets"),
        ("intel", "research/competitive-intelligence", "document", "Competitive Intelligence", "How competitors compare with our product"),
        ("meetings", "raw/meeting-transcripts", "collection", "Meeting Transcripts", "Transcripts of internal team meetings"),
        ("standards", "engineering/architecture-standards", "guidance", "Architecture Standards", "Steers how engineering plans work"),
        ("stories", "engineering/stories", "collection", "Stories", "Engineering work items broken out of PRDs"),
        ("docs", "product/documentation", "document", "Product Documentation", "Product docs kept current with the code"),
        ("releases", "engineering/release-notes", "collection", "Release Notes", "Notes on what shipped, for customers and staff"),
        ("strategy", "product/strategy", "guidance", "Product Strategy", "Steers product priorities and direction"),
        ("positioning", "product/positioning-tone", "guidance", "Positioning & Tone", "Steers how we talk about product"),
        ("am-guidance", "sales/account-manager-guidance", "guidance", "Account Manager Guidance", "How account managers should handle each relationship"),
        ("ae-enablement", "sales/ae-enablement", "document", "AE Enablement", "Talk tracks, pricing, and competitive notes for AEs"),
        ("closed-won-handoffs", "sales/closed-won-handoffs", "collection", "Closed-Won Handoffs", "Sales-to-CS handoff for each newly won account"),
        ("account-actions", "sales/account-actions", "collection", "Account Actions", "Queued outreach, QBRs, and follow-ups"),
        ("objection-handling", "marketing/objection-handling", "document", "Objection Handling", "Current objections and approved responses"),
        ("battlecards", "marketing/battlecards", "document", "Battlecards", "Sales-facing competitive notes"),
        (
            "pricing-packaging",
            "sales/pricing-packaging",
            "guidance",
            "Pricing & Packaging",
            "Steers what can be sold and at what price",
        ),
        (
            "escalations",
            "cx/escalations",
            "collection",
            "Escalations",
            "Tickets that need engineering or a human owner",
        ),
        (
            "bugs",
            "engineering/bugs",
            "collection",
            "Bugs",
            "Prioritized product defects triaged from customer issues",
        ),
    ]
    for key, path, node_kind, title, subtitle in context_specs:
        contexts[key] = _ensure_stub_context(
            conn,
            tenant_id=tenant_id,
            path=path,
            node_kind=node_kind,
            title=title,
            subtitle=subtitle,
            department=CONTEXT_DEPARTMENT_BY_PATH[path],
            populate_sample_data=populate_sample_data,
        )

    crm_collections = crm.ensure_crm_collections(conn, tenant_id)
    contexts["accounts"] = crm_collections["accounts"]
    contexts["opportunities"] = crm_collections["opportunities"]
    contexts["contacts"] = crm_collections["contacts"]
    _ensure_crm_collection_canvas_metadata(conn, tenant_id=tenant_id, contexts=contexts)

    agents = {"sdr": agent_id}
    agent_specs = [
        {
            "key": "gong",
            "slug": "gong-pull",
            "name": "Gong Pull",
            "department": "sales",
            "executor_kind": "python_connector",
            "subtitle": "Pulls Gong Transcripts",
            "status": "succeeded",
            "output_key": "conversations",
            "source_keys": [],
        },
        {
            "key": "cx-ear",
            "slug": "cx-ear",
            "name": "CX Ear",
            "department": "cx",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "prompt": CX_EAR_PROMPT,
            "subtitle": "Extracts client-specific and general CX success factors and quotes from calls",
            "status": "succeeded",
            "output_key": "cx-call-notes",
            "source_keys": ["conversations"],
        },
        {
            "key": "product-ear",
            "slug": "product-ear",
            "name": "Product Ear",
            "department": "product",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "prompt": PRODUCT_EAR_PROMPT,
            "subtitle": "Extracts product gaps, bugs, strategic opportunities, and quotes from calls",
            "status": "succeeded",
            "output_key": "product-call-notes",
            "source_keys": ["conversations"],
        },
        {
            "key": "account-ear",
            "slug": "account-ear",
            "name": "Account Ear",
            "department": "sales",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "prompt": ACCOUNT_EAR_PROMPT,
            "subtitle": "Extracts revenue, deal, stakeholder, and risk signals with quotes from calls",
            "status": "succeeded",
            "output_key": "account-call-notes",
            "source_keys": ["conversations"],
        },
        {
            "key": "researcher",
            "slug": "product-researcher",
            "name": "Product Researcher",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Finds product gaps and win/loss reasons in calls",
            "status": "succeeded",
            "output_key": "gaps",
            "source_keys": ["product-call-notes", "accounts", "opportunities"],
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
            "source_keys": ["cx-call-notes", "issues"],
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
            "source_keys": [],
            "output_agent_keys": ["zendesk-pull"],
        },
        {
            "key": "zendesk-pull",
            "slug": "zendesk-pull",
            "name": "Zendesk Pull",
            "department": "cx",
            "executor_kind": "llm",
            "subtitle": "Pulls zendesk tickets",
            "status": "succeeded",
            "output_key": "issues",
            "source_keys": [],
        },
        {
            "key": "support-agent",
            "slug": "support-agent",
            "name": "Support Agent",
            "department": "cx",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "template_ref": "support-agent-zendesk",
            "allow_internet_access": False,
            "prompt": "Draft suggested replies and internal notes for support tickets using Product Documentation.",
            "subtitle": "Drafts suggested replies and internal notes for support tickets",
            "status": "pending",
            "output_key": None,
            "source_keys": ["issues", "docs"],
            "output_agent_keys": ["zendesk-push"],
        },
        {
            "key": "zendesk-push",
            "slug": "zendesk-push",
            "name": "Zendesk Push",
            "department": "cx",
            "executor_kind": "llm",
            "subtitle": "Writes drafted replies and internal notes back to Zendesk",
            "status": "pending",
            "output_key": None,
            "source_keys": [],
            "output_agent_keys": ["zendesk"],
        },
        {
            "key": "escalation-router",
            "slug": "escalation-router",
            "name": "Escalation Router",
            "department": "cx",
            "executor_kind": "llm",
            "subtitle": "Routes unresolved defects and urgent issues out of Customer Issues",
            "status": "pending",
            "output_key": "escalations",
            "source_keys": ["issues"],
        },
        {
            "key": "support",
            "slug": "in-app-ai-support",
            "name": "In-App AI Support",
            "department": "cx",
            "executor_kind": "specialist",
            "handler_ref": "specialist.tavus_sdr",
            "connection_name": "tavus-platform",
            "tavus_conversation": True,
            "subtitle": "Answers customers in-app using product docs",
            "status": "succeeded",
            "output_key": "conversations",
            "source_keys": ["docs"],
        },
        {
            "key": "competitive",
            "slug": "competitive-researcher",
            "name": "Competitive Researcher",
            "department": "marketing",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "template_ref": "competitive-researcher-default",
            "allow_internet_access": True,
            "prompt": "Compare competitors using Product Documentation, Product Strategy, and live web search.",
            "subtitle": "Compares competitors using docs and strategy",
            "status": "succeeded",
            "output_key": "intel",
            "source_keys": ["docs", "strategy"],
        },
        {
            "key": "zoom",
            "slug": "zoom-pull",
            "name": "Zoom Pull",
            "department": "operations",
            "executor_kind": "python_connector",
            "subtitle": "Pulls Zoom Transcripts",
            "status": "succeeded",
            "output_key": "meetings",
            "source_keys": [],
        },
        {
            "key": "bug-triage",
            "slug": "bug-triage",
            "name": "Bug Triage",
            "department": "engineering",
            "executor_kind": "llm",
            "subtitle": "Turns escalations, customer issues, and call notes into prioritized bugs",
            "status": "pending",
            "output_key": "bugs",
            "source_keys": ["escalations", "issues", "product-call-notes", "accounts"],
        },
        {
            "key": "planning",
            "slug": "engineering-planning",
            "name": "Engineering Planning",
            "department": "engineering",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "template_ref": "engineering-planning-default",
            "allow_internet_access": False,
            "prompt": "Turn prioritized PRDs and bugs into stories that follow Architecture Standards.",
            "subtitle": "Turns prioritized PRDs and bugs into stories that follow the standards",
            "status": "pending",
            "output_key": "stories",
            "source_keys": ["prds", "bugs", "standards"],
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
            "source_keys": [],
        },
        {
            "key": "jira-push",
            "slug": "jira-push",
            "name": "Jira Push",
            "department": "engineering",
            "executor_kind": "llm",
            "subtitle": "Updates Jira with engineering stories and bugs",
            "status": "pending",
            "output_key": None,
            "source_keys": ["stories", "bugs"],
            "output_agent_keys": ["jira"],
        },
        {
            "key": "engmgr",
            "slug": "engineering-manager",
            "name": "Engineering Manager",
            "department": "engineering",
            "executor_kind": "llm",
            "model": "claude-sonnet-4-6",
            "template_ref": "engineering-manager-cursor",
            "allow_internet_access": False,
            "prompt": "Hand engineering stories to Cursor to implement with test verification.",
            "subtitle": "Hands stories to Cursor to implement",
            "status": "pending",
            "output_key": None,
            "source_keys": ["stories"],
            "output_agent_keys": ["cursor"],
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
            "source_keys": [],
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
            "source_keys": [],
            "output_agent_keys": ["release-notes", "documentarian"],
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
            "source_keys": [],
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
            "source_keys": [],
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
            "source_keys": [],
        },
        {
            "key": "notion-push",
            "slug": "notion-push",
            "name": "Notion Push",
            "department": "product",
            "executor_kind": "llm",
            "subtitle": "Updates Notion with product documentation",
            "status": "pending",
            "output_key": None,
            "source_keys": ["docs"],
            "output_agent_keys": ["notion"],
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
            "source_keys": ["docs", "positioning", "objection-handling", "pricing-packaging"],
        },
        {
            "key": "account-updater",
            "slug": "account-updater",
            "name": "Account Updater",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Updates account relationship status, health, and context from calls and issues",
            "status": "pending",
            "output_key": "accounts",
            "source_keys": ["account-call-notes", "issues"],
        },
        {
            "key": "opportunity-updater",
            "slug": "opportunity-updater",
            "name": "Opportunity Updater",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Tracks deal progress and blockers from calls and accounts",
            "status": "pending",
            "output_key": "opportunities",
            "source_keys": ["account-call-notes", "accounts"],
        },
        {
            "key": "salesforce-pull",
            "slug": "salesforce-pull",
            "name": "Salesforce Pull",
            "department": "sales",
            "executor_kind": "python_connector",
            "subtitle": "Pulls commercial account and opportunity fields from Salesforce",
            "status": "pending",
            "output_key": "accounts",
            "output_context_keys": ["accounts", "opportunities"],
            "source_keys": [],
        },
        {
            "key": "sf-account",
            "slug": "salesforce-account-push",
            "name": "Salesforce Account Push",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Updates account records in Salesforce",
            "status": "pending",
            "output_key": None,
            "source_keys": ["accounts"],
            "output_agent_keys": ["salesforce"],
        },
        {
            "key": "sf-opportunity",
            "slug": "salesforce-opportunity-push",
            "name": "Salesforce Opportunity Push",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Updates opportunity records in Salesforce",
            "status": "pending",
            "output_key": None,
            "source_keys": ["opportunities"],
            "output_agent_keys": ["salesforce"],
        },
        {
            "key": "account-manager",
            "slug": "account-manager",
            "name": "Account Manager Assistant",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Queues account actions from accounts, calls, and guidance",
            "status": "pending",
            "output_key": "account-actions",
            "source_keys": ["accounts", "account-call-notes", "am-guidance"],
        },
        {
            "key": "ae-enablement-agent",
            "slug": "ae-enablement",
            "name": "AE Enablement",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Keeps AE enablement current from docs, positioning, battlecards, and objections",
            "status": "pending",
            "output_key": "ae-enablement",
            "source_keys": ["docs", "positioning", "battlecards", "objection-handling", "pricing-packaging"],
        },
        {
            "key": "handoff-writer",
            "slug": "handoff-writer",
            "name": "Handoff Writer",
            "department": "sales",
            "executor_kind": "llm",
            "subtitle": "Writes sales-to-CS handoffs from won deals, accounts, and calls",
            "status": "pending",
            "output_key": "closed-won-handoffs",
            "source_keys": ["opportunities", "accounts", "account-call-notes"],
        },
        {
            "key": "objection-analyst",
            "slug": "objection-analyst",
            "name": "Objection Analyst",
            "department": "marketing",
            "executor_kind": "llm",
            "subtitle": "Turns win/loss, gaps, and positioning into objection handling",
            "status": "pending",
            "output_key": "objection-handling",
            "source_keys": ["gaps", "positioning"],
        },
        {
            "key": "battlecard-writer",
            "slug": "battlecard-writer",
            "name": "Battlecard Writer",
            "department": "marketing",
            "executor_kind": "llm",
            "subtitle": "Writes sales battlecards from intel, gaps, positioning, and objections",
            "status": "pending",
            "output_key": "battlecards",
            "source_keys": ["intel", "gaps", "positioning", "objection-handling"],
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
            "source_keys": [],
        },
        {
            "key": "supervisor",
            "slug": "agent-supervisor",
            "name": "Agent Supervisor",
            "department": "operations",
            "executor_kind": "specialist",
            "handler_ref": "specialist.agent_supervisor",
            "subtitle": "Continuously monitors prompts, configurations, runs, calls, meetings, and CRM state across the organization",
            "status": "succeeded",
            "output_key": None,
            "source_keys": [],
            "default_enabled": True,
            "trigger_mode": "reactive",
            "debounce_seconds": 2,
            "clear_edges": True,
        },
    ]
    for spec in agent_specs:
        agents[spec["key"]] = _ensure_stub_agent(
            conn,
            tenant_id=tenant_id,
            spec=spec,
            contexts=contexts,
            connector_connections=connector_connections,
            populate_sample_data=populate_sample_data,
        )

    _ensure_in_app_support_surface(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["support"],
        public_key=f"pk_{tenant_slug}_in_app_support",
    )
    admins_group_id = _ensure_rbac_seed(
        conn,
        tenant_id,
        initial_admin_user_id=initial_admin_user_id,
    )
    _ensure_flags_seed(conn, tenant_id=tenant_id, agents=agents, contexts=contexts)

    for ear_key in ("cx-ear", "product-ear", "account-ear"):
        _ensure_agent_source(
            conn,
            tenant_id=tenant_id,
            agent_id=agents[ear_key],
            context_id=contexts["conversations"],
            slot_name="conversations",
        )
    for agent_key, notes_key in (
        ("cx", "cx-call-notes"),
        ("researcher", "product-call-notes"),
        ("account-updater", "account-call-notes"),
        ("opportunity-updater", "account-call-notes"),
        ("account-manager", "account-call-notes"),
        ("handoff-writer", "account-call-notes"),
    ):
        _drop_agent_source(
            conn,
            tenant_id=tenant_id,
            agent_id=agents[agent_key],
            context_id=contexts["conversations"],
        )
        _ensure_agent_source(
            conn,
            tenant_id=tenant_id,
            agent_id=agents[agent_key],
            context_id=contexts[notes_key],
            slot_name=notes_key,
        )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["bug-triage"],
        context_id=contexts["product-call-notes"],
        slot_name="product-call-notes",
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
        context_id=contexts["accounts"],
        slot_name="accounts",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["researcher"],
        context_id=contexts["opportunities"],
        slot_name="opportunities",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["account-manager"],
        context_id=contexts["accounts"],
        slot_name="accounts",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["account-manager"],
        context_id=contexts["am-guidance"],
        slot_name="am-guidance",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["opportunity-updater"],
        context_id=contexts["accounts"],
        slot_name="accounts",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["sf-account"],
        context_id=contexts["accounts"],
        slot_name="accounts",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["sf-opportunity"],
        context_id=contexts["opportunities"],
        slot_name="opportunities",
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
        agent_id=agents["enablement-agent"],
        context_id=contexts["objection-handling"],
        slot_name="objection-handling",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["enablement-agent"],
        context_id=contexts["pricing-packaging"],
        slot_name="pricing-packaging",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["ae-enablement-agent"],
        context_id=contexts["pricing-packaging"],
        slot_name="pricing-packaging",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["account-updater"],
        context_id=contexts["issues"],
        slot_name="issues",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["planning"],
        context_id=contexts["bugs"],
        slot_name="bugs",
    )
    _ensure_agent_source(
        conn,
        tenant_id=tenant_id,
        agent_id=agents["jira-push"],
        context_id=contexts["bugs"],
        slot_name="bugs",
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
    _drop_stale_statuses_sources(conn, tenant_id=tenant_id, agent_ids=list(agents.values()))
    _remove_feature_analysis(conn, tenant_id)
    _remove_legacy_crm_nodes(conn, tenant_id)
    if populate_sample_data:
        _ensure_dogfood_crm_data(
            conn,
            tenant_id=tenant_id,
            contexts=contexts,
            seed_sample_transcripts=seed_sample_transcripts,
        )
    _assign_context_departments(conn, tenant_id)
    for spec in agent_specs:
        output_agent_keys = spec.get("output_agent_keys") or []
        if not output_agent_keys:
            continue
        _sync_agent_output_targets(
            conn,
            tenant_id=tenant_id,
            agent_id=agents[spec["key"]],
            target_agent_ids=[(agents[key], key) for key in output_agent_keys],
        )

    positions = [
        ("context", enablement_id, 0.0, -200.0, (0.0, 0.0)),
        ("agent", agent_id, 300.0, -200.0, (320.0, 40.0)),
        ("context", collection_id, 300.0, 50.0, (640.0, 40.0)),
        ("agent", agents["gong"], 0.0, 40.0, None),
        ("agent", agents["account-ear"], 380.0, -180.0, None),
        ("context", contexts["account-call-notes"], 540.0, -180.0, None),
        ("agent", agents["product-ear"], 380.0, -60.0, None),
        ("context", contexts["product-call-notes"], 500.0, -60.0, None),
        ("agent", agents["cx-ear"], 380.0, 160.0, None),
        ("context", contexts["cx-call-notes"], 500.0, 160.0, None),
        ("agent", agents["researcher"], 620.0, -60.0, None),
        ("agent", agents["cx"], 620.0, 160.0, None),
        ("context", contexts["gaps"], 940.0, -60.0, None),
        ("context", contexts["strategy"], 940.0, -220.0, None),
        ("context", contexts["pains"], 940.0, 160.0, None),
        ("agent", agents["pm"], 1260.0, 50.0, None),
        ("context", contexts["prds"], 1580.0, 50.0, None),
        ("agent", agents["zendesk"], 0.0, 320.0, None),
        ("agent", agents["zendesk-pull"], 160.0, 320.0, None),
        ("agent", agents["support"], 0.0, 460.0, None),
        ("context", contexts["issues"], 340.0, 390.0, None),
        ("agent", agents["competitive"], 620.0, 390.0, None),
        ("context", contexts["intel"], 940.0, 390.0, None),
        ("agent", agents["zoom"], 0.0, 640.0, None),
        ("context", contexts["meetings"], 300.0, 640.0, None),
        ("context", contexts["standards"], 1900.0, -80.0, None),
        ("agent", agents["planning"], 2220.0, 20.0, None),
        ("context", contexts["stories"], 2540.0, 20.0, None),
        ("agent", agents["jira-push"], 2700.0, -80.0, None),
        ("agent", agents["jira"], 2860.0, -80.0, None),
        ("agent", agents["engmgr"], 2860.0, 120.0, None),
        ("agent", agents["cursor"], 3180.0, 120.0, None),
        ("agent", agents["github"], 1900.0, 280.0, None),
        ("agent", agents["release-notes"], 3092.0, 220.0, None),
        ("context", contexts["releases"], 3410.0, 220.0, None),
        ("agent", agents["documentarian"], 1900.0, 480.0, None),
        ("context", contexts["docs"], 2220.0, 480.0, None),
        ("agent", agents["notion-push"], 2380.0, 400.0, None),
        ("agent", agents["notion"], 2540.0, 400.0, None),
        ("agent", agents["enablement-agent"], 2540.0, 560.0, None),
        ("agent", agents["account-updater"], 460.0, -360.0, None),
        ("agent", agents["opportunity-updater"], 460.0, -260.0, None),
        ("context", contexts["accounts"], 780.0, -540.0, None),
        ("context", contexts["opportunities"], 780.0, -420.0, None),
        ("agent", agents["sf-account"], 620.0, -420.0, None),
        ("agent", agents["sf-opportunity"], 620.0, -300.0, None),
        ("agent", agents["salesforce"], 940.0, -360.0, None),
        ("agent", agents["salesforce-pull"], 1100.0, -480.0, None),
        ("agent", agents["supervisor"], 600.0, 596.0, None),
        ("context", contexts["positioning"], 32.0, 700.0, None),
        ("agent", agents["account-manager"], 1100.0, -540.0, None),
        ("context", contexts["am-guidance"], 1420.0, -540.0, None),
        ("context", contexts["account-actions"], 1740.0, -540.0, None),
        ("context", contexts["ae-enablement"], 160.0, -80.0, None),
        ("agent", agents["ae-enablement-agent"], 160.0, -200.0, None),
        ("agent", agents["handoff-writer"], 1100.0, -300.0, None),
        ("context", contexts["closed-won-handoffs"], 1420.0, -300.0, None),
        ("agent", agents["objection-analyst"], 620.0, 520.0, None),
        ("context", contexts["objection-handling"], 940.0, 520.0, None),
        ("agent", agents["battlecard-writer"], 1100.0, 520.0, None),
        ("context", contexts["battlecards"], 1320.0, 520.0, None),
        ("context", contexts["pricing-packaging"], 480.0, -120.0, None),
        ("context", contexts["escalations"], 660.0, 390.0, None),
        ("agent", agents["support-agent"], 180.0, 480.0, None),
        ("agent", agents["zendesk-push"], 90.0, 400.0, None),
        ("agent", agents["escalation-router"], 500.0, 320.0, None),
        ("agent", agents["bug-triage"], 940.0, 320.0, None),
        ("context", contexts["bugs"], 1260.0, 320.0, None),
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

    recompute_agent_dependencies(conn, tenant_id=tenant_id)
    return contexts, agents, admins_group_id


_SEEDED_CRM_ACCOUNT_NAMES = ("Pindrop", "ServiceTrade", "Northstar Logistics")
_SEEDED_CRM_OPPORTUNITY_NAMES = (
    "Pindrop Multi-BU Expansion",
    "ServiceTrade Enterprise Rollout",
    "Northstar Growth Pilot",
    "Pindrop Initial Annual",
    "Northstar Enterprise Eval",
)


def _insert_dogfood_seed_grant(cur, *, tenant_id: UUID) -> None:
    grant_id = uuid7()
    cur.execute(
        """
        insert into billing_ledger_entries (
            id, tenant_id, entry_type, amount_tokens, balance_after_tokens,
            paid_amount_usd, bonus_pct, description, actor_id
        )
        values (%s, %s, 'seed_grant', %s, %s, %s, %s, %s, %s)
        """,
        (
            grant_id,
            tenant_id,
            DOGFOOD_SEED_GRANT_TOKENS,
            DOGFOOD_SEED_GRANT_TOKENS,
            Decimal("0"),
            Decimal("0"),
            DOGFOOD_SEED_GRANT_DESCRIPTION,
            "system:seed",
        ),
    )


def _reset_dogfood_billing_grant(conn, *, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "delete from billing_ledger_entries where tenant_id = %s",
            (tenant_id,),
        )
        cur.execute("delete from usage_events where tenant_id = %s", (tenant_id,))
        cur.execute(
            """
            update tenants
            set token_balance = %s,
                monthly_token_budget = null,
                margin_pct = null,
                status = 'active',
                flagged_for_deletion_at = null,
                purge_scheduled_at = null,
                purged_at = null
            where id = %s
            """,
            (DOGFOOD_SEED_GRANT_TOKENS, tenant_id),
        )
        _insert_dogfood_seed_grant(cur, tenant_id=tenant_id)


def _ensure_dogfood_seed_grant_if_missing(conn, *, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select 1
            from billing_ledger_entries
            where tenant_id = %s and entry_type = 'seed_grant'
            limit 1
            """,
            (tenant_id,),
        )
        if cur.fetchone():
            return
        cur.execute(
            """
            update tenants
            set token_balance = %s,
                monthly_token_budget = null,
                status = 'active'
            where id = %s
            """,
            (DOGFOOD_SEED_GRANT_TOKENS, tenant_id),
        )
        _insert_dogfood_seed_grant(cur, tenant_id=tenant_id)


def _wipe_dogfood_reset_state(conn, *, tenant_id: UUID) -> None:
    """Clear transient run/output state while preserving seeded CRM and issue tickets."""
    with conn.cursor() as cur:
        cur.execute(
            """
            update context_versions
            set run_id = null
            where tenant_id = %s and run_id is not null
            """,
            (tenant_id,),
        )
        cur.execute("delete from agent_runs where tenant_id = %s", (tenant_id,))
        cur.execute("delete from usage_events where tenant_id = %s", (tenant_id,))
        cur.execute(
            "delete from billing_ledger_entries where tenant_id = %s",
            (tenant_id,),
        )
        cur.execute(
            """
            select c.id
            from contexts c
            join contexts parent
              on parent.id = c.parent_context_id
             and parent.tenant_id = c.tenant_id
            where c.tenant_id = %s
              and parent.path = any(%s)
            """,
            (tenant_id, list(RESET_WIPE_CHILD_COLLECTION_PATHS)),
        )
        child_ids: list[UUID] = [row["id"] for row in cur.fetchall()]

        cur.execute(
            """
            select context_id
            from crm_opportunities
            where tenant_id = %s and not (name = any(%s))
            """,
            (tenant_id, list(_SEEDED_CRM_OPPORTUNITY_NAMES)),
        )
        child_ids.extend(row["context_id"] for row in cur.fetchall())

        cur.execute(
            """
            select context_id
            from crm_accounts
            where tenant_id = %s and not (name = any(%s))
            """,
            (tenant_id, list(_SEEDED_CRM_ACCOUNT_NAMES)),
        )
        child_ids.extend(row["context_id"] for row in cur.fetchall())

        child_ids = list(dict.fromkeys(child_ids))
        if not child_ids:
            return
        cur.execute(
            """
            delete from version_citations
            where tenant_id = %s
              and (
                source_version_id in (
                  select id from context_versions
                  where tenant_id = %s and context_id = any(%s)
                )
                or context_version_id in (
                  select id from context_versions
                  where tenant_id = %s and context_id = any(%s)
                )
              )
            """,
            (tenant_id, tenant_id, child_ids, tenant_id, child_ids),
        )
        cur.execute(
            """
            delete from version_sources
            where tenant_id = %s
              and (
                source_version_id in (
                  select id from context_versions
                  where tenant_id = %s and context_id = any(%s)
                )
                or context_version_id in (
                  select id from context_versions
                  where tenant_id = %s and context_id = any(%s)
                )
              )
            """,
            (tenant_id, tenant_id, child_ids, tenant_id, child_ids),
        )
        cur.execute(
            """
            delete from agent_version_sources
            where tenant_id = %s and source_context_id = any(%s)
            """,
            (tenant_id, child_ids),
        )
        cur.execute(
            """
            delete from agent_version_outputs
            where tenant_id = %s and target_context_id = any(%s)
            """,
            (tenant_id, child_ids),
        )
        cur.execute(
            """
            delete from graph_edge_routes
            where tenant_id = %s
              and (source_node_id = any(%s) or target_node_id = any(%s))
            """,
            (tenant_id, child_ids, child_ids),
        )
        cur.execute(
            """
            delete from graph_node_positions
            where tenant_id = %s and node_id = any(%s)
            """,
            (tenant_id, child_ids),
        )
        cur.execute(
            """
            update contexts
            set current_version_id = null
            where tenant_id = %s and id = any(%s)
            """,
            (tenant_id, child_ids),
        )
        cur.execute(
            "delete from contexts where tenant_id = %s and id = any(%s)",
            (tenant_id, child_ids),
        )


def _ensure_stub_context(
    conn,
    *,
    tenant_id: UUID,
    path: str,
    node_kind: str,
    title: str,
    subtitle: str,
    department: str,
    populate_sample_data: bool = True,
) -> UUID:
    collection_mode = (
        "append_only"
        if node_kind == "collection" and path in APPEND_ONLY_COLLECTION_PATHS
        else ("keyed" if node_kind == "collection" else None)
    )
    current_version_id = None
    target_id: UUID
    with conn.cursor() as cur:
        cur.execute(
            "select id, current_version_id from contexts where tenant_id = %s and path = %s",
            (tenant_id, path),
        )
        row = cur.fetchone()
        if row:
            target_id = row["id"]
            current_version_id = row["current_version_id"]
            cur.execute(
                """
                update contexts
                set node_kind = %s,
                    department = %s,
                    description = %s,
                    collection_mode = %s,
                    metadata = metadata || %s::jsonb,
                    updated_at = now()
                where id = %s
                """,
                (
                    node_kind,
                    department,
                    subtitle,
                    collection_mode,
                    db.jsonb({"stub": True, "canvas_subtitle": subtitle}),
                    target_id,
                ),
            )
        else:
            target_id = uuid7()
            cur.execute(
                """
                insert into contexts (
                  id, tenant_id, node_kind, path, title, description, collection_mode,
                  index_for_retrieval, metadata, department
                ) values (%s, %s, %s, %s, %s, %s, %s, false, %s, %s)
                """,
                (
                    target_id,
                    tenant_id,
                    node_kind,
                    path,
                    title,
                    subtitle,
                    collection_mode,
                    db.jsonb({"stub": True, "canvas_subtitle": subtitle}),
                    department,
                ),
            )

    if current_version_id is None and (
        node_kind == "guidance" or (node_kind == "document" and populate_sample_data)
    ):
        commit.commit_document(
            conn,
            tenant_id=tenant_id,
            context_id=target_id,
            markdown=f"# {title}\n\n{subtitle}.\n",
            actor_type="human",
            actor_id="seed",
            change_summary=f"Initial {title} context",
        )
    return target_id


def _assign_context_departments(conn, tenant_id: UUID) -> None:
    """Set starter-graph context departments and copy them onto collection children."""
    with conn.cursor() as cur:
        for path, department in CONTEXT_DEPARTMENT_BY_PATH.items():
            cur.execute(
                """
                update contexts
                set department = %s, updated_at = now()
                where tenant_id = %s and path = %s
                """,
                (department, tenant_id, path),
            )
        cur.execute(
            """
            with recursive tree as (
              select id, department
              from contexts
              where tenant_id = %s and parent_context_id is null
              union all
              select child.id, parent.department
              from contexts child
              join tree parent on child.parent_context_id = parent.id
              where child.tenant_id = %s
            )
            update contexts as child
            set department = tree.department, updated_at = now()
            from tree
            where child.id = tree.id
              and child.parent_context_id is not null
              and child.department is distinct from tree.department
            """,
            (tenant_id, tenant_id),
        )


def _canvas_config(spec: dict[str, Any]) -> dict[str, Any]:
    config: dict[str, Any] = {
        "stub": True,
        "canvas_subtitle": spec["subtitle"],
        "canvas_status": spec["status"],
    }
    if spec.get("tavus_conversation"):
        config.update(_in_app_tavus_variant_config())
    if spec["executor_kind"] == "python_connector":
        provider = PYTHON_CONNECTOR_PROVIDER_BY_SLUG.get(spec["slug"])
        if provider:
            config["connector_type"] = provider
    return config


def _in_app_tavus_variant_config() -> dict[str, Any]:
    return {
        "max_duration_sec": 300,
        "variants": {
            "A": {
                "label": "Doc-grounded concise",
                "weight": 50,
                "prompt": IN_APP_VARIANT_A_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": "Hi! I'm your AIOrg product guide. What can I help you with today?",
            },
            "B": {
                "label": "Step-by-step guided",
                "weight": 50,
                "prompt": IN_APP_VARIANT_B_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.10,
                "greeting": "Welcome! I can walk you through any AIOrg feature step by step — where should we start?",
            },
        },
    }


def _handler_ref_for_spec(spec: dict[str, Any]) -> str | None:
    executor_kind = spec["executor_kind"]
    if executor_kind == "llm":
        return None
    if spec.get("handler_ref"):
        return spec["handler_ref"]
    if executor_kind == "python_connector":
        provider = PYTHON_CONNECTOR_PROVIDER_BY_SLUG.get(spec["slug"])
        if provider:
            return f"connector.{provider}"
    return "specialist.stub"


def _connection_id_for_spec(
    spec: dict[str, Any], connector_connections: dict[str, UUID]
) -> UUID | None:
    if spec["executor_kind"] == "llm":
        return None
    connection_name = spec.get("connection_name")
    if connection_name:
        return connector_connections[connection_name]
    platform_name = PYTHON_CONNECTOR_PLATFORM_NAME.get(spec["slug"])
    if platform_name:
        return connector_connections[platform_name]
    return None


def _ensure_stub_agent(
    conn,
    *,
    tenant_id: UUID,
    spec: dict[str, Any],
    contexts: dict[str, UUID],
    connector_connections: dict[str, UUID],
    populate_sample_data: bool = True,
) -> UUID:
    output_context_keys = list(
        spec.get("output_context_keys")
        or ([spec["output_key"]] if spec.get("output_key") else [])
    )
    config = _canvas_config(spec)
    handler_ref = _handler_ref_for_spec(spec)
    connection_id = _connection_id_for_spec(spec, connector_connections)
    default_enabled = bool(spec.get("default_enabled", spec["executor_kind"] == "llm"))
    trigger_mode = str(
        spec.get("trigger_mode")
        or ("reactive" if spec["executor_kind"] == "llm" else "manual")
    )
    debounce_seconds = int(
        spec.get("debounce_seconds", 2 if trigger_mode == "reactive" else 0)
    )
    clear_edges = bool(spec.get("clear_edges", False))

    with conn.cursor() as cur:
        cur.execute(
            "select id, active_version_id from agents where tenant_id = %s and slug = %s",
            (tenant_id, spec["slug"]),
        )
        row = cur.fetchone()
        if row and row["active_version_id"]:
            cur.execute(
                """
                update agents
                set name = %s, department = %s, description = %s
                where id = %s
                """,
                (spec["name"], spec["department"], spec["subtitle"], row["id"]),
            )
            version_id = row["active_version_id"]
            if spec["executor_kind"] == "llm":
                if populate_sample_data:
                    cur.execute(
                        "update agents set is_enabled = true where id = %s",
                        (row["id"],),
                    )
                cur.execute(
                    """
                    update agent_versions
                    set executor_kind = 'llm',
                        prompt = %s,
                        model = %s,
                        allow_internet_access = %s,
                        template_ref = %s,
                        handler_ref = null,
                        connection_id = null,
                        trigger_mode = 'reactive',
                        debounce_seconds = 2,
                        config = (config - 'canvas_output_context_id'
                          - 'canvas_output_context_ids' - 'canvas_source_agent_ids')
                          || %s::jsonb
                    where id = %s
                    """,
                    (
                        spec.get(
                            "prompt",
                            f"You are {spec['name']}. {spec['subtitle']}.",
                        ),
                        spec.get("model", "claude-sonnet-4-6"),
                        bool(spec.get("allow_internet_access", False)),
                        spec.get("template_ref"),
                        db.jsonb(config),
                        version_id,
                    ),
                )
                cur.execute(
                    """
                    update agent_version_sources
                    set triggers_run = true
                    where tenant_id = %s and agent_version_id = %s
                    """,
                    (tenant_id, version_id),
                )
            else:
                if default_enabled and populate_sample_data:
                    cur.execute(
                        "update agents set is_enabled = true where id = %s",
                        (row["id"],),
                    )
                cur.execute(
                    """
                    update agent_versions
                    set executor_kind = %s,
                        handler_ref = %s,
                        connection_id = %s,
                        prompt = null,
                        model = null,
                        allow_internet_access = false,
                        template_ref = null,
                        trigger_mode = %s,
                        debounce_seconds = %s,
                        config = (config - 'canvas_output_context_id'
                          - 'canvas_output_context_ids' - 'canvas_source_agent_ids')
                          || %s::jsonb
                    where id = %s
                    """,
                    (
                        spec["executor_kind"],
                        handler_ref,
                        connection_id,
                        trigger_mode,
                        debounce_seconds,
                        db.jsonb(config),
                        version_id,
                    ),
                )
                if clear_edges:
                    cur.execute(
                        """
                        delete from agent_version_sources
                        where tenant_id = %s and agent_version_id = %s
                        """,
                        (tenant_id, version_id),
                    )
                    cur.execute(
                        """
                        delete from agent_version_outputs
                        where tenant_id = %s
                          and (agent_version_id = %s or target_agent_id = %s)
                        """,
                        (tenant_id, version_id, row["id"]),
                    )
                    cur.execute(
                        """
                        delete from agent_dependencies
                        where tenant_id = %s
                          and (upstream_agent_id = %s or downstream_agent_id = %s)
                        """,
                        (tenant_id, row["id"], row["id"]),
                    )
            _sync_version_context_outputs(
                conn,
                tenant_id=tenant_id,
                version_id=version_id,
                target_contexts=[(contexts[key], key) for key in output_context_keys],
            )
            return row["id"]

        agent_id = row["id"] if row else uuid7()
        is_enabled = default_enabled
        if not row:
            cur.execute(
                """
                insert into agents (
                  id, tenant_id, slug, name, description, department, is_enabled
                ) values (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    agent_id,
                    tenant_id,
                    spec["slug"],
                    spec["name"],
                    spec["subtitle"],
                    spec["department"],
                    is_enabled,
                ),
            )
        elif is_enabled and populate_sample_data:
            cur.execute(
                "update agents set is_enabled = true where id = %s",
                (agent_id,),
            )

        version_id = uuid7()
        triggers_run = spec["executor_kind"] == "llm"
        if spec["executor_kind"] == "llm":
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, prompt, model,
                  allow_internet_access, template_ref, config, trigger_mode,
                  debounce_seconds, created_by
                ) values (%s, %s, %s, 1, 'llm', %s, %s, %s, %s, %s, 'reactive', 2, 'seed')
                """,
                (
                    version_id,
                    tenant_id,
                    agent_id,
                    spec.get("prompt", f"You are {spec['name']}. {spec['subtitle']}."),
                    spec.get("model", "claude-sonnet-4-6"),
                    bool(spec.get("allow_internet_access", False)),
                    spec.get("template_ref"),
                    db.jsonb(config),
                ),
            )
        else:
            cur.execute(
                """
                insert into agent_versions (
                  id, tenant_id, agent_id, version_num, executor_kind, handler_ref,
                  connection_id, config, trigger_mode, debounce_seconds, created_by
                ) values (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s, 'seed')
                """,
                (
                    version_id,
                    tenant_id,
                    agent_id,
                    spec["executor_kind"],
                    handler_ref,
                    connection_id,
                    db.jsonb(config),
                    trigger_mode,
                    debounce_seconds,
                ),
            )

        for source_key in spec["source_keys"]:
            cur.execute(
                """
                insert into agent_version_sources (
                  id, tenant_id, agent_version_id, source_context_id, slot_name,
                  read_mode, triggers_run
                ) values (%s, %s, %s, %s, %s, 'full_doc', %s)
                """,
                (
                    uuid7(),
                    tenant_id,
                    version_id,
                    contexts[source_key],
                    source_key,
                    triggers_run,
                ),
            )
        _sync_version_context_outputs(
            conn,
            tenant_id=tenant_id,
            version_id=version_id,
            target_contexts=[(contexts[key], key) for key in output_context_keys],
        )
        cur.execute(
            "update agents set active_version_id = %s where id = %s",
            (version_id, agent_id),
        )
        return agent_id


def _ensure_crm_collection_canvas_metadata(
    conn, *, tenant_id: UUID, contexts: dict[str, UUID]
) -> None:
    specs = (
        (
            contexts["accounts"],
            "Accounts",
            ACCOUNT_SCHEMA_REF,
            "Prospect and customer accounts with commercial and relationship state",
            False,
        ),
        (
            contexts["opportunities"],
            "Opportunities",
            OPPORTUNITY_SCHEMA_REF,
            "Active deals, stages, and qualification state",
            False,
        ),
        (
            contexts["contacts"],
            "Contacts",
            CONTACT_SCHEMA_REF,
            "",
            True,
        ),
    )
    with conn.cursor() as cur:
        for context_id, title, schema_ref, subtitle, hidden in specs:
            metadata_patch: dict[str, Any] = {}
            if subtitle:
                metadata_patch["canvas_subtitle"] = subtitle
            if hidden:
                metadata_patch["canvas_hidden"] = True
            cur.execute(
                """
                update contexts
                set title = %s,
                    schema_ref = %s,
                    department = %s,
                    description = %s,
                    collection_mode = 'keyed',
                    metadata = metadata || %s::jsonb,
                    updated_at = now()
                where tenant_id = %s and id = %s
                """,
                (
                    title,
                    schema_ref,
                    "sales",
                    subtitle,
                    db.jsonb(metadata_patch),
                    tenant_id,
                    context_id,
                ),
            )


def _drop_stale_statuses_sources(conn, *, tenant_id: UUID, agent_ids: list[UUID]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from contexts
            where tenant_id = %s and path = %s
            """,
            (tenant_id, "sales/relationship-statuses"),
        )
        row = cur.fetchone()
        if not row:
            return
        statuses_id = row["id"]
    for agent_id in agent_ids:
        _drop_agent_source(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            context_id=statuses_id,
        )


def _remove_legacy_crm_nodes(conn, tenant_id: UUID) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select id from agents
            where tenant_id = %s and slug = any(%s)
            """,
            (
                tenant_id,
                [
                    "relationship-status-updater",
                    "salesforce-prospect-updater",
                    "account-executive",
                ],
            ),
        )
        agents = cur.fetchall()
        cur.execute(
            """
            select id from contexts
            where tenant_id = %s and path = %s
            """,
            (tenant_id, "sales/relationship-statuses"),
        )
        context = cur.fetchone()
        node_ids = [row["id"] for row in agents]
        if context:
            node_ids.append(context["id"])
        if context:
            cur.execute(
                """
                delete from agent_version_sources
                where tenant_id = %s and source_context_id = %s
                """,
                (tenant_id, context["id"]),
            )
            cur.execute(
                """
                delete from agent_version_outputs
                where tenant_id = %s and target_context_id = %s
                """,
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
        for agent_row in agents:
            cur.execute(
                """
                delete from agent_version_outputs
                where tenant_id = %s and target_agent_id = %s
                """,
                (tenant_id, agent_row["id"]),
            )
            cur.execute(
                """
                update agents
                set active_version_id = null
                where id = %s
                """,
                (agent_row["id"],),
            )
            cur.execute("delete from agents where id = %s", (agent_row["id"],))
        if context:
            cur.execute("delete from contexts where id = %s", (context["id"],))


def _salesforce_external_exists(conn, *, tenant_id: UUID, external_id: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select 1 from external_object_links eol
            join connector_connections cc on cc.id = eol.connection_id
            where eol.tenant_id = %s
              and eol.external_system = 'salesforce'
              and eol.external_type = 'account'
              and eol.external_id = %s
            limit 1
            """,
            (tenant_id, external_id),
        )
        return cur.fetchone() is not None


def _lookup_salesforce_context(
    conn, *, tenant_id: UUID, external_type: str, external_id: str
) -> UUID | None:
    with conn.cursor() as cur:
        cur.execute(
            """
            select eol.context_id
            from external_object_links eol
            where eol.tenant_id = %s
              and eol.external_system = 'salesforce'
              and eol.external_type = %s
              and eol.external_id = %s
            limit 1
            """,
            (tenant_id, external_type, external_id),
        )
        row = cur.fetchone()
    return row["context_id"] if row else None


def _account_operational_is_default(conn, *, tenant_id: UUID, context_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select relationship_status, next_step, summary
            from crm_accounts
            where tenant_id = %s and context_id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        return True
    return (
        row["relationship_status"] == "new"
        and not (row["next_step"] or "").strip()
        and not (row["summary"] or "").strip()
    )


def _opportunity_operational_is_default(conn, *, tenant_id: UUID, context_id: UUID) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            select qualification_framework, blockers, next_step
            from crm_opportunities
            where tenant_id = %s and context_id = %s
            """,
            (tenant_id, context_id),
        )
        row = cur.fetchone()
    if not row:
        return True
    return (
        not row["qualification_framework"]
        and not (row["blockers"] or "").strip()
        and not (row["next_step"] or "").strip()
    )


def _ensure_dogfood_crm_data(
    conn,
    *,
    tenant_id: UUID,
    contexts: dict[str, UUID],
    seed_sample_transcripts: bool = False,
) -> None:
    account_specs = (
        {
            "external_id": "sf-acc-pindrop",
            "commercial": {
                "name": "Pindrop",
                "domain": "pindrop.com",
                "lifecycle_stage": "customer",
                "owner": "Maya Chen",
                "arr_cents": 18_000_000,
                "renewal_date": "2027-03-31",
            },
            "operational": {
                "relationship_status": "at_risk",
                "health_score": 64,
                "next_step": "Deliver SSO/SCIM timeline ahead of Q1 renewal review",
                "summary": "Enterprise voice-security customer evaluating renewal; blocked on SCIM provisioning.",
            },
            "narrative": "# Pindrop\n\nKey enterprise account. Champion wants automated SDR-to-Product gap tracking across 4 business units.",
        },
        {
            "external_id": "sf-acc-servicetrade",
            "commercial": {
                "name": "ServiceTrade",
                "domain": "servicetrade.com",
                "lifecycle_stage": "prospect",
                "owner": "Jordan Patel",
                "arr_cents": 0,
            },
            "operational": {
                "relationship_status": "evaluating",
                "health_score": 82,
                "next_step": "Technical review with RevOps + VP Sales",
                "summary": "Mid-market field-service SaaS evaluating Inbound SDR + Salesforce sync.",
            },
            "narrative": "# ServiceTrade\n\nRevOps champion pushing for connected SDR -> Salesforce -> Product gap workflow.",
        },
    )
    opportunity_specs = (
        {
            "external_id": "sf-opp-pindrop-exp",
            "account_external_id": "sf-acc-pindrop",
            "commercial": {
                "name": "Pindrop Multi-BU Expansion",
                "stage": "proposal",
                "amount_cents": 9_500_000,
                "probability_pct": 50,
                "close_date": "2027-02-28",
                "is_closed": False,
                "is_won": False,
                "owner": "Maya Chen",
            },
            "operational": {
                "qualification_framework": "SPICED",
                "blockers": "Needs SCIM provisioning",
                "next_step": "Security architecture review",
            },
        },
        {
            "external_id": "sf-opp-servicetrade-new",
            "account_external_id": "sf-acc-servicetrade",
            "commercial": {
                "name": "ServiceTrade Enterprise Rollout",
                "stage": "evaluation",
                "amount_cents": 14_500_000,
                "probability_pct": 60,
                "close_date": "2027-01-31",
                "is_closed": False,
                "is_won": False,
                "owner": "Jordan Patel",
            },
            "operational": {
                "qualification_framework": "SPICED",
                "blockers": "Bidirectional SFDC field locks",
                "next_step": "Live dogfood walkthrough",
            },
        },
    )

    needs_sf_import = not _salesforce_external_exists(
        conn, tenant_id=tenant_id, external_id="sf-acc-pindrop"
    )
    if needs_sf_import:
        crm.sync_salesforce_batch(
            conn,
            tenant_id=tenant_id,
            accounts=[
                {"external_id": spec["external_id"], **spec["commercial"]}
                for spec in account_specs
            ],
            opportunities=[
                {
                    "external_id": spec["external_id"],
                    "account_external_id": spec["account_external_id"],
                    **spec["commercial"],
                }
                for spec in opportunity_specs
            ],
            actor_id="seed",
        )

    account_context_ids: dict[str, UUID] = {}
    for spec in account_specs:
        context_id = _lookup_salesforce_context(
            conn,
            tenant_id=tenant_id,
            external_type="account",
            external_id=spec["external_id"],
        )
        if not context_id:
            continue
        account_context_ids[spec["external_id"]] = context_id
        if _account_operational_is_default(conn, tenant_id=tenant_id, context_id=context_id):
            crm.patch_account(
                conn,
                tenant_id=tenant_id,
                context_id=context_id,
                operational=spec["operational"],
                narrative=spec["narrative"],
                actor_type="human",
                actor_id="seed",
                change_summary="Seed account operational context",
            )

    opportunity_context_ids: dict[str, UUID] = {}
    for spec in opportunity_specs:
        context_id = _lookup_salesforce_context(
            conn,
            tenant_id=tenant_id,
            external_type="opportunity",
            external_id=spec["external_id"],
        )
        if not context_id:
            continue
        opportunity_context_ids[spec["external_id"]] = context_id
        if _opportunity_operational_is_default(
            conn, tenant_id=tenant_id, context_id=context_id
        ):
            crm.patch_opportunity(
                conn,
                tenant_id=tenant_id,
                context_id=context_id,
                operational=spec["operational"],
                actor_type="human",
                actor_id="seed",
                change_summary="Seed opportunity operational context",
            )

    northstar_id: UUID | None = None
    with conn.cursor() as cur:
        cur.execute(
            """
            select context_id from crm_accounts
            where tenant_id = %s and lower(domain) = %s
            """,
            (tenant_id, "northstarlogistics.io"),
        )
        row = cur.fetchone()
    if row:
        northstar_id = row["context_id"]
    else:
        northstar_id = crm.create_account(
            conn,
            tenant_id=tenant_id,
            data={
                "commercial": {
                    "name": "Northstar Logistics",
                    "domain": "northstarlogistics.io",
                    "lifecycle_stage": "prospect",
                    "owner": "Alex Rivera",
                    "arr_cents": 0,
                },
                "operational": {
                    "relationship_status": "engaged",
                    "health_score": 78,
                    "next_step": "Send Growth tier pilot proposal",
                    "summary": "Ops-heavy logistics SaaS running without Salesforce; testing standalone CRM.",
                },
                "narrative": "# Northstar Logistics\n\nStandalone prospect managing deal context directly in AIOrg.",
            },
            actor_type="human",
            actor_id="seed",
            commercial_source="aiorg",
            change_summary="Seed standalone account",
        )

    with conn.cursor() as cur:
        cur.execute(
            """
            select context_id from crm_opportunities
            where tenant_id = %s
              and account_context_id = %s
              and name = %s
            """,
            (tenant_id, northstar_id, "Northstar Growth Pilot"),
        )
        northstar_opp = cur.fetchone()
    if not northstar_opp:
        northstar_opp_id = crm.create_opportunity(
            conn,
            tenant_id=tenant_id,
            data={
                "commercial": {
                    "account_context_id": northstar_id,
                    "name": "Northstar Growth Pilot",
                    "stage": "discovery",
                    "amount_cents": 4_800_000,
                    "probability_pct": 40,
                    "close_date": "2027-02-15",
                    "is_closed": False,
                    "is_won": False,
                },
            },
            actor_type="human",
            actor_id="seed",
            commercial_source="aiorg",
            change_summary="Seed standalone opportunity",
        )
    else:
        northstar_opp_id = northstar_opp["context_id"]

    contacts = (
        (
            account_context_ids.get("sf-acc-pindrop"),
            "dana@pindrop.com",
            "Dana Brooks",
            "VP of Revenue Operations",
        ),
        (
            account_context_ids.get("sf-acc-servicetrade"),
            "marcus@servicetrade.com",
            "Marcus Grant",
            "Head of RevOps",
        ),
        (
            northstar_id,
            "priya@northstarlogistics.io",
            "Priya Nair",
            "COO",
        ),
    )
    for account_id, email, full_name, title in contacts:
        if not account_id:
            continue
        with conn.cursor() as cur:
            cur.execute(
                """
                select context_id from crm_contacts
                where tenant_id = %s and lower(email) = %s
                """,
                (tenant_id, email.lower()),
            )
            if cur.fetchone():
                continue
        crm.create_contact(
            conn,
            tenant_id=tenant_id,
            data={
                "commercial": {
                    "account_context_id": account_id,
                    "full_name": full_name,
                    "email": email,
                    "title": title,
                },
            },
            actor_type="human",
            actor_id="seed",
            change_summary="Seed contact",
        )

    pindrop_id = account_context_ids.get("sf-acc-pindrop")
    closed_opportunity_specs = (
        (
            pindrop_id,
            "Pindrop Initial Annual",
            {
                "commercial": {
                    "account_context_id": pindrop_id,
                    "name": "Pindrop Initial Annual",
                    "stage": "closed_won",
                    "amount_cents": 18_000_000,
                    "probability_pct": 100,
                    "close_date": "2026-04-01",
                    "is_closed": True,
                    "is_won": True,
                    "owner": "Maya Chen",
                },
            },
        ),
        (
            northstar_id,
            "Northstar Enterprise Eval",
            {
                "commercial": {
                    "account_context_id": northstar_id,
                    "name": "Northstar Enterprise Eval",
                    "stage": "closed_lost",
                    "amount_cents": 12_000_000,
                    "probability_pct": 0,
                    "close_date": "2026-10-15",
                    "is_closed": True,
                    "is_won": False,
                    "owner": "Alex Rivera",
                },
                "operational": {
                    "blockers": "Price exceeded Q4 budget; preferred phased Growth Pilot",
                },
            },
        ),
    )
    for account_id, name, data in closed_opportunity_specs:
        if not account_id:
            continue
        with conn.cursor() as cur:
            cur.execute(
                """
                select context_id from crm_opportunities
                where tenant_id = %s
                  and account_context_id = %s
                  and name = %s
                """,
                (tenant_id, account_id, name),
            )
            if cur.fetchone():
                continue
        crm.create_opportunity(
            conn,
            tenant_id=tenant_id,
            data=data,
            actor_type="human",
            actor_id="seed",
            commercial_source="aiorg",
            change_summary="Seed closed opportunity",
        )

    issue_child_specs = (
        (
            "raw/customer-issues/zd-1042-scim-sync",
            "ZD-1042: SCIM group sync stalls on >500 users",
            """# ZD-1042: SCIM group sync stalls on >500 users

**Account:** Pindrop (pindrop.com)
**Priority:** High | **Status:** Open

Okta SCIM group pushes stall once membership exceeds ~500 users. Blocks multi-BU provisioning ahead of the Q1 renewal review.
""",
        ),
        (
            "raw/customer-issues/zd-1088-sso-redirect",
            "ZD-1088: SAML SSO callback timeout on subdomain",
            """# ZD-1088: SAML SSO callback timeout on subdomain

**Account:** Pindrop (pindrop.com)
**Priority:** High | **Status:** Open

SAML SSO callback times out when customers use a branded login subdomain. Escalated with security architecture review.
""",
        ),
    )
    for path, title, markdown in issue_child_specs:
        with conn.cursor() as cur:
            cur.execute(
                "select id from contexts where tenant_id = %s and path = %s",
                (tenant_id, path),
            )
            existing = cur.fetchone()
        if existing:
            issue_context_id = existing["id"]
        else:
            issue_context_id, _version_id = commit.create_collection_child_document(
                conn,
                tenant_id=tenant_id,
                parent_collection_id=contexts["issues"],
                path=path,
                title=title,
                markdown=markdown,
                actor_type="human",
                actor_id="seed",
                change_summary="Seed customer issue ticket",
            )
        if pindrop_id:
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=issue_context_id,
                entity_context_id=pindrop_id,
                entity_kind="account",
                link_kind="issue_account",
                created_by="seed",
            )

    pricing_packaging_id = contexts["pricing-packaging"]
    pricing_signal_specs = (
        (pindrop_id, 0.88, "Zero pushback on $180k annual renewal; champion asked about multi-BU bundle pricing"),
        (
            account_context_ids.get("sf-acc-servicetrade"),
            0.82,
            "Flagged per-seat pricing friction vs. usage-based tier during technical review",
        ),
        (
            northstar_id,
            0.79,
            "Anchored around $48k Growth Pilot after $120k enterprise quote exceeded Q4 budget",
        ),
    )
    for account_id, confidence, note in pricing_signal_specs:
        if not account_id:
            continue
        crm.link_context_entity(
            conn,
            tenant_id=tenant_id,
            source_context_id=pricing_packaging_id,
            entity_context_id=account_id,
            entity_kind="account",
            link_kind="pricing_signal",
            confidence=confidence,
            note=note,
            created_by="seed",
        )

    all_account_ids = list(account_context_ids.values()) + [northstar_id]
    all_opp_ids = list(opportunity_context_ids.values()) + [northstar_opp_id]
    link_kind = "revenue_impact"
    for source_key in ("gaps", "pains"):
        source_id = contexts[source_key]
        for account_id in all_account_ids:
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=source_id,
                entity_context_id=account_id,
                entity_kind="account",
                link_kind=link_kind,
                created_by="seed",
            )
        for opp_id in all_opp_ids:
            crm.link_context_entity(
                conn,
                tenant_id=tenant_id,
                source_context_id=source_id,
                entity_context_id=opp_id,
                entity_kind="opportunity",
                link_kind=link_kind,
                created_by="seed",
            )

    if seed_sample_transcripts and "conversations" in contexts:
        transcript_specs = (
            (
                "raw/prospect-calls/call-pindrop-q1-renewal",
                "Pindrop — Q1 Renewal & Multi-BU Expansion Call",
                {
                    "account": "Pindrop",
                    "speaker": "Dana Brooks",
                    "call_type": "renewal",
                },
                """# Pindrop — Q1 Renewal & Multi-BU Expansion Call

**Account:** Pindrop (pindrop.com)
**Participant:** Dana Brooks (VP of Revenue Operations)

- Dana confirmed the $180k annual renewal is approved pending SCIM group sync resolution (>500 users).
- Wants to expand AIOrg across 4 business units ($95k expansion opportunity) once SAML subdomain callback and SCIM provisioning are verified.
""",
            ),
            (
                "raw/prospect-calls/call-servicetrade-discovery",
                "ServiceTrade — Enterprise Rollout Discovery Call",
                {
                    "account": "ServiceTrade",
                    "speaker": "Marcus Grant",
                    "call_type": "discovery",
                },
                """# ServiceTrade — Enterprise Rollout Discovery Call

**Account:** ServiceTrade (servicetrade.com)
**Participant:** Marcus Grant (Head of RevOps)

- Evaluating Inbound SDR + bidirectional Salesforce sync for a $145k rollout.
- Raised question on usage-based vs. per-seat packaging for seasonal field-service volume.
""",
            ),
        )
        for path, title, props, markdown in transcript_specs:
            with conn.cursor() as cur:
                cur.execute(
                    "select id from contexts where tenant_id = %s and path = %s",
                    (tenant_id, path),
                )
                if cur.fetchone():
                    continue
            commit.create_collection_child_document(
                conn,
                tenant_id=tenant_id,
                parent_collection_id=contexts["conversations"],
                path=path,
                title=title,
                properties=props,
                markdown=markdown,
                actor_type="human",
                actor_id="seed",
                change_summary="Seed sample call transcript",
            )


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
            cur.execute(
                "delete from agent_version_outputs where tenant_id = %s and target_context_id = %s",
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
                "delete from agent_version_outputs where tenant_id = %s and target_agent_id = %s",
                (tenant_id, agent["id"]),
            )
            cur.execute(
                "update agents set active_version_id = null where id = %s",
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
        cur.execute(
            """
            select a.active_version_id, av.executor_kind
            from agents a
            left join agent_versions av on av.id = a.active_version_id
            where a.tenant_id = %s and a.id = %s
            """,
            (tenant_id, agent_id),
        )
        row = cur.fetchone()
        if not row or not row["active_version_id"]:
            return
        triggers_run = row["executor_kind"] == "llm"
        cur.execute(
            """
            select id, triggers_run
            from agent_version_sources
            where tenant_id = %s and agent_version_id = %s and source_context_id = %s
            """,
            (tenant_id, row["active_version_id"], context_id),
        )
        existing = cur.fetchone()
        if existing:
            if triggers_run and not existing["triggers_run"]:
                cur.execute(
                    """
                    update agent_version_sources
                    set triggers_run = true
                    where id = %s
                    """,
                    (existing["id"],),
                )
            return
        cur.execute(
            """
            insert into agent_version_sources (
              id, tenant_id, agent_version_id, source_context_id, slot_name,
              read_mode, triggers_run
            ) values (%s, %s, %s, %s, %s, 'full_doc', %s)
            """,
            (
                uuid7(),
                tenant_id,
                row["active_version_id"],
                context_id,
                slot_name,
                triggers_run,
            ),
        )


def _ensure_version_output(
    conn,
    *,
    tenant_id: UUID,
    version_id: UUID,
    target_context_id: UUID | None = None,
    target_agent_id: UUID | None = None,
    slot_name: str | None = None,
) -> None:
    if (target_context_id is None) == (target_agent_id is None):
        raise ValueError("exactly one of target_context_id or target_agent_id is required")
    with conn.cursor() as cur:
        if target_context_id is not None:
            cur.execute(
                """
                insert into agent_version_outputs (
                  id, tenant_id, agent_version_id, target_context_id, slot_name
                ) values (%s, %s, %s, %s, %s)
                on conflict (tenant_id, agent_version_id, target_context_id)
                where target_context_id is not null
                do update set slot_name = excluded.slot_name
                """,
                (uuid7(), tenant_id, version_id, target_context_id, slot_name),
            )
        else:
            cur.execute(
                """
                insert into agent_version_outputs (
                  id, tenant_id, agent_version_id, target_agent_id, slot_name
                ) values (%s, %s, %s, %s, %s)
                on conflict (tenant_id, agent_version_id, target_agent_id)
                where target_agent_id is not null
                do update set slot_name = excluded.slot_name
                """,
                (uuid7(), tenant_id, version_id, target_agent_id, slot_name),
            )


def _sync_version_context_outputs(
    conn,
    *,
    tenant_id: UUID,
    version_id: UUID,
    target_contexts: list[tuple[UUID, str]],
) -> None:
    target_ids = [ctx_id for ctx_id, _ in target_contexts]
    with conn.cursor() as cur:
        if target_ids:
            cur.execute(
                """
                delete from agent_version_outputs
                where tenant_id = %s
                  and agent_version_id = %s
                  and target_context_id is not null
                  and not (target_context_id = any(%s::uuid[]))
                """,
                (tenant_id, version_id, target_ids),
            )
        else:
            cur.execute(
                """
                delete from agent_version_outputs
                where tenant_id = %s
                  and agent_version_id = %s
                  and target_context_id is not null
                """,
                (tenant_id, version_id),
            )
    for ctx_id, slot_name in target_contexts:
        _ensure_version_output(
            conn,
            tenant_id=tenant_id,
            version_id=version_id,
            target_context_id=ctx_id,
            slot_name=slot_name,
        )


def _sync_agent_output_targets(
    conn,
    *,
    tenant_id: UUID,
    agent_id: UUID,
    target_agent_ids: list[tuple[UUID, str]],
) -> None:
    with conn.cursor() as cur:
        cur.execute("select active_version_id from agents where id = %s", (agent_id,))
        row = cur.fetchone()
        if not row or not row["active_version_id"]:
            return
        version_id = row["active_version_id"]
        ids = [aid for aid, _ in target_agent_ids]
        if ids:
            cur.execute(
                """
                delete from agent_version_outputs
                where tenant_id = %s
                  and agent_version_id = %s
                  and target_agent_id is not null
                  and not (target_agent_id = any(%s::uuid[]))
                """,
                (tenant_id, version_id, ids),
            )
        else:
            cur.execute(
                """
                delete from agent_version_outputs
                where tenant_id = %s
                  and agent_version_id = %s
                  and target_agent_id is not null
                """,
                (tenant_id, version_id),
            )
    for target_id, slot_name in target_agent_ids:
        _ensure_version_output(
            conn,
            tenant_id=tenant_id,
            version_id=version_id,
            target_agent_id=target_id,
            slot_name=slot_name,
        )


def _node_template_row(
    slug: str,
    name: str,
    *,
    description: str = "",
    target_type: str = "agent",
    executor_kind: str | None = "llm",
    context_node_kind: str | None = None,
    target_connector_type: str | None = None,
    direction: str | None = None,
    handler_ref: str | None = None,
    default_model: str | None = None,
    default_allow_internet_access: bool = False,
    default_prompt: str | None = None,
    default_config: dict[str, Any] | None = None,
    default_collection_mode: str | None = None,
    default_schema_ref: str | None = None,
    default_markdown: str | None = None,
    default_properties: dict[str, Any] | None = None,
    recommended_input_paths: list[str] | None = None,
    recommended_output_paths: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "slug": slug,
        "name": name,
        "description": description,
        "target_type": target_type,
        "executor_kind": executor_kind,
        "context_node_kind": context_node_kind,
        "target_connector_type": target_connector_type,
        "direction": direction,
        "handler_ref": handler_ref,
        "default_model": default_model,
        "default_allow_internet_access": default_allow_internet_access,
        "default_prompt": default_prompt,
        "default_config": default_config or {},
        "default_collection_mode": default_collection_mode,
        "default_schema_ref": default_schema_ref,
        "default_markdown": default_markdown,
        "default_properties": default_properties or {},
        "recommended_input_paths": recommended_input_paths or [],
        "recommended_output_paths": recommended_output_paths or [],
    }


def _ensure_node_templates(conn) -> None:
    tavus_inbound_config: dict[str, Any] = {
        "max_duration_sec": 900,
        "variants": {
            "A": {
                "label": "SPICED consultative",
                "weight": 50,
                "prompt": VARIANT_A_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": (
                    "Hi! Thanks for checking out AIOrg — I'm the inbound SDR. "
                    "What brought you here today?"
                ),
            },
            "B": {
                "label": "BANT direct",
                "weight": 50,
                "prompt": VARIANT_B_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": (
                    "Hey there — quick chat to see if AIOrg is a fit. "
                    "What's the main problem you're trying to solve?"
                ),
            },
        },
    }
    tavus_in_app_config: dict[str, Any] = {
        "max_duration_sec": 600,
        "variants": {
            "A": {
                "label": "Doc-grounded concise",
                "weight": 50,
                "prompt": IN_APP_VARIANT_A_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.15,
                "greeting": "Hi! I'm your AIOrg product guide. What can I help you with today?",
            },
            "B": {
                "label": "Step-by-step guided",
                "weight": 50,
                "prompt": IN_APP_VARIANT_B_PROMPT,
                "replica_id": DEFAULT_STUDIO_FACE_ID,
                "tts_speed": 1.10,
                "greeting": (
                    "Welcome! I can walk you through any AIOrg feature step by step — "
                    "where should we start?"
                ),
            },
        },
    }

    templates = [
        # Basic Agents (LLM)
        _node_template_row(
            "competitive-researcher-default",
            "Competitive Researcher (Web Grounded)",
            description="Grounded competitive research with optional web search.",
            default_model="claude-sonnet-4-6",
            default_allow_internet_access=True,
            default_prompt=(
                "Compare competitors using Product Documentation, Product Strategy, "
                "and live web search. Highlight positioning gaps and pricing shifts."
            ),
            recommended_input_paths=["product/documentation", "product/strategy"],
            recommended_output_paths=["research/competitive-intelligence"],
        ),
        _node_template_row(
            "engineering-planning-default",
            "Engineering Planning (PRDs & Bugs → Stories)",
            description="Turn prioritized product input into implementation-ready stories.",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Turn prioritized PRDs and triaged bugs into implementation-ready "
                "engineering stories that adhere to Architecture Standards."
            ),
            recommended_input_paths=[
                "product/prds",
                "engineering/bugs",
                "engineering/architecture-standards",
            ],
            recommended_output_paths=["engineering/stories"],
        ),
        _node_template_row(
            "product-researcher-default",
            "Product Researcher (Calls & CRM)",
            description="Find product gaps and win/loss signals from calls and CRM context.",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Analyze product call notes and CRM account/opportunity context to surface "
                "product gaps, competitive losses, and expansion themes."
            ),
            recommended_input_paths=[
                "product/call-notes",
                "crm/accounts",
                "crm/opportunities",
            ],
            recommended_output_paths=["research/product-gaps"],
        ),
        _node_template_row(
            "enablement-writer-default",
            "Enablement Writer",
            description="Keep sales enablement aligned with docs, positioning, and packaging.",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Draft or refresh AE/SDR enablement using product documentation, "
                "positioning tone, and pricing & packaging guidance."
            ),
            recommended_input_paths=[
                "product/documentation",
                "product/positioning-tone",
                "sales/pricing-packaging",
            ],
            recommended_output_paths=["sales/ae-enablement"],
        ),
        _node_template_row(
            "battlecard-writer-default",
            "Battlecard Writer",
            description="Produce competitive battlecards from research and positioning.",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Write a concise competitive battlecard using competitive intelligence, "
                "product gaps, positioning, and objection handling patterns."
            ),
            recommended_input_paths=[
                "research/competitive-intelligence",
                "research/product-gaps",
                "product/positioning-tone",
                "marketing/objection-handling",
            ],
            recommended_output_paths=["marketing/battlecards"],
        ),
        # Tavus Specialist presets
        _node_template_row(
            "tavus-inbound-sdr",
            "Inbound SDR (Tavus)",
            description="Tavus inbound qualification using SDR enablement context.",
            executor_kind="specialist",
            handler_ref="specialist.tavus_sdr",
            default_config=tavus_inbound_config,
            recommended_input_paths=["sales/sdr-enablement"],
            recommended_output_paths=["raw/prospect-calls"],
        ),
        _node_template_row(
            "tavus-in-app-support",
            "In-App AI Support (Tavus)",
            description="Tavus in-product support grounded on product documentation.",
            executor_kind="specialist",
            handler_ref="specialist.tavus_sdr",
            default_config=tavus_in_app_config,
            recommended_input_paths=["product/documentation"],
            recommended_output_paths=["raw/prospect-calls"],
        ),
        # Deterministic Specialist Pull Connectors
        _node_template_row(
            "connector-gong-pull",
            "Gong Pull",
            description="Pull Gong call transcripts into the context graph.",
            executor_kind="python_connector",
            target_connector_type="gong",
            direction="pull",
            handler_ref="connector.gong",
            recommended_output_paths=["raw/prospect-calls"],
        ),
        _node_template_row(
            "connector-zoom-pull",
            "Zoom Pull",
            description="Pull Zoom meeting transcripts into the context graph.",
            executor_kind="python_connector",
            target_connector_type="zoom",
            direction="pull",
            handler_ref="connector.zoom",
            recommended_output_paths=["raw/meeting-transcripts"],
        ),
        _node_template_row(
            "connector-salesforce-pull",
            "Salesforce Pull",
            description="Pull Salesforce accounts and opportunities into keyed CRM collections.",
            executor_kind="python_connector",
            target_connector_type="salesforce",
            direction="pull",
            handler_ref="connector.salesforce",
            recommended_output_paths=["crm/accounts", "crm/opportunities"],
        ),
        # Directional MCP Pull agent templates
        _node_template_row(
            "zendesk-pull-tickets",
            "Zendesk Pull (Tickets)",
            description="Pull Zendesk tickets into customer issues context.",
            target_connector_type="zendesk",
            direction="pull",
            default_model="claude-sonnet-4-6",
            default_prompt="Pull and normalize Zendesk tickets into Customer Issues context.",
            recommended_output_paths=["raw/customer-issues"],
        ),
        _node_template_row(
            "github-pull-docs",
            "GitHub Pull (Docs)",
            description="Pull documentation changes from GitHub repos.",
            target_connector_type="github",
            direction="pull",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Ingest documentation changes from GitHub using positioning tone for voice."
            ),
            recommended_input_paths=["product/positioning-tone"],
            recommended_output_paths=["product/documentation"],
        ),
        _node_template_row(
            "github-pull-release-notes",
            "GitHub Pull (Release Notes)",
            description="Draft release notes from GitHub activity.",
            target_connector_type="github",
            direction="pull",
            default_model="claude-sonnet-4-6",
            default_prompt="Summarize shipped changes into customer-facing release notes.",
            recommended_input_paths=["product/positioning-tone"],
            recommended_output_paths=["engineering/release-notes"],
        ),
        _node_template_row(
            "jira-pull-issues",
            "Jira Pull (Issues)",
            description="Pull Jira issues into engineering stories context.",
            target_connector_type="jira",
            direction="pull",
            default_model="claude-sonnet-4-6",
            default_prompt="Sync Jira issues into engineering stories for planning.",
            recommended_output_paths=["engineering/stories"],
        ),
        _node_template_row(
            "notion-pull-docs",
            "Notion Pull (Docs)",
            description="Pull Notion pages into product documentation context.",
            target_connector_type="notion",
            direction="pull",
            default_model="claude-sonnet-4-6",
            default_prompt="Import Notion product docs into the versioned documentation context.",
            recommended_output_paths=["product/documentation"],
        ),
        # Directional MCP Push agent templates
        _node_template_row(
            "support-agent-zendesk",
            "Support Agent → Zendesk",
            description="Draft replies from issues and documentation; push to Zendesk.",
            target_connector_type="zendesk",
            direction="push",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Draft accurate suggested replies and internal triage notes for incoming "
                "Zendesk tickets using Product Documentation."
            ),
            recommended_input_paths=["raw/customer-issues", "product/documentation"],
        ),
        _node_template_row(
            "salesforce-push-accounts",
            "Salesforce Push (Accounts)",
            description="Push CRM account updates to Salesforce.",
            target_connector_type="salesforce",
            direction="push",
            default_model="claude-sonnet-4-6",
            default_prompt="Map keyed CRM account records to Salesforce account fields.",
            recommended_input_paths=["crm/accounts"],
        ),
        _node_template_row(
            "salesforce-push-opportunities",
            "Salesforce Push (Opportunities)",
            description="Push CRM opportunity updates to Salesforce.",
            target_connector_type="salesforce",
            direction="push",
            default_model="claude-sonnet-4-6",
            default_prompt="Map keyed CRM opportunity records to Salesforce opportunity fields.",
            recommended_input_paths=["crm/opportunities"],
        ),
        _node_template_row(
            "jira-push-stories-bugs",
            "Jira Push (Stories & Bugs)",
            description="Push engineering stories and bugs to Jira.",
            target_connector_type="jira",
            direction="push",
            default_model="claude-sonnet-4-6",
            default_prompt="Create or update Jira issues from engineering stories and bugs.",
            recommended_input_paths=["engineering/stories", "engineering/bugs"],
        ),
        _node_template_row(
            "notion-push-docs",
            "Notion Push (Docs)",
            description="Push product documentation updates to Notion.",
            target_connector_type="notion",
            direction="push",
            default_model="claude-sonnet-4-6",
            default_prompt="Publish product documentation revisions to Notion.",
            recommended_input_paths=["product/documentation"],
        ),
        _node_template_row(
            "engineering-manager-cursor",
            "Engineering Manager → Cursor",
            description="Dispatch stories to Cursor with acceptance criteria.",
            target_connector_type="cursor",
            direction="push",
            default_model="claude-sonnet-4-6",
            default_prompt=(
                "Dispatch ready engineering stories to Cursor background agents with "
                "clear acceptance criteria and test gates."
            ),
            recommended_input_paths=["engineering/stories"],
        ),
        _node_template_row(
            "engineering-manager-claude",
            "Engineering Manager → Claude",
            description="Dispatch stories to Claude coding agents.",
            target_connector_type="claude",
            direction="push",
            default_model="claude-opus-4-6",
            default_prompt=(
                "Dispatch ready engineering stories to Claude coding agents with "
                "architecture context and verification steps."
            ),
            recommended_input_paths=["engineering/stories"],
        ),
        # Context — guidance
        _node_template_row(
            "ctx-guidance-strategy",
            "Product Strategy",
            description="Long-lived product strategy guidance for planning agents.",
            target_type="context",
            executor_kind=None,
            context_node_kind="guidance",
            default_markdown=(
                "# Product Strategy\n\n"
                "## Vision\n"
                "What we are building and for whom.\n\n"
                "## Bets\n"
                "Current strategic bets and what we are explicitly not doing.\n\n"
                "## Success metrics\n"
                "How we measure progress this quarter.\n"
            ),
            recommended_output_paths=["product/strategy"],
        ),
        _node_template_row(
            "ctx-guidance-positioning",
            "Positioning & Tone",
            description="Voice, positioning, and messaging guardrails.",
            target_type="context",
            executor_kind=None,
            context_node_kind="guidance",
            default_markdown=(
                "# Positioning & Tone\n\n"
                "## Positioning statement\n"
                "For [ICP], AIOrg is [category] that [key benefit].\n\n"
                "## Tone\n"
                "Clear, confident, operator-focused — avoid hype and jargon.\n"
            ),
            recommended_output_paths=["product/positioning-tone"],
        ),
        _node_template_row(
            "ctx-guidance-architecture",
            "Architecture Standards",
            description="Engineering standards for story and implementation agents.",
            target_type="context",
            executor_kind=None,
            context_node_kind="guidance",
            default_markdown=(
                "# Architecture Standards\n\n"
                "## Principles\n"
                "Prefer small, testable changes; preserve tenant isolation; version context.\n\n"
                "## Testing\n"
                "New behavior requires automated tests or explicit verification steps.\n"
            ),
            recommended_output_paths=["engineering/architecture-standards"],
        ),
        # Context — document
        _node_template_row(
            "ctx-document-enablement",
            "Enablement Brief",
            description="Starter document for sales enablement drafts.",
            target_type="context",
            executor_kind=None,
            context_node_kind="document",
            default_markdown=(
                "# Enablement Brief\n\n"
                "## Audience\n"
                "AE / SDR team\n\n"
                "## Key messages\n"
                "- \n\n"
                "## Objections\n"
                "- \n"
            ),
            recommended_output_paths=["sales/ae-enablement", "sales/sdr-enablement"],
        ),
        _node_template_row(
            "ctx-document-battlecard",
            "Competitive Battlecard",
            description="Starter competitive battlecard document.",
            target_type="context",
            executor_kind=None,
            context_node_kind="document",
            default_markdown=(
                "# Battlecard: [Competitor]\n\n"
                "## When we win\n"
                "- \n\n"
                "## When we lose\n"
                "- \n\n"
                "## Talk track\n"
                "- \n"
            ),
            recommended_output_paths=["marketing/battlecards"],
        ),
        _node_template_row(
            "ctx-document-product-docs",
            "Product Documentation",
            description="Starter shard for product documentation.",
            target_type="context",
            executor_kind=None,
            context_node_kind="document",
            default_markdown=(
                "# Product Documentation\n\n"
                "## Overview\n"
                "What the product does and primary use cases.\n\n"
                "## How it works\n"
                "Key flows and constraints.\n"
            ),
            recommended_output_paths=["product/documentation"],
        ),
        # Context — collection
        _node_template_row(
            "ctx-collection-transcripts",
            "Transcript Stream",
            description="Append-only transcript collection (calls and meetings).",
            target_type="context",
            executor_kind=None,
            context_node_kind="collection",
            default_collection_mode="append_only",
            recommended_output_paths=[
                "raw/prospect-calls",
                "raw/meeting-transcripts",
            ],
        ),
        _node_template_row(
            "ctx-collection-work-items",
            "Work Items / PRDs",
            description="Keyed collection for stories, bugs, and PRDs.",
            target_type="context",
            executor_kind=None,
            context_node_kind="collection",
            default_collection_mode="keyed",
            recommended_output_paths=["product/prds", "engineering/stories"],
        ),
        _node_template_row(
            "ctx-collection-issues",
            "Customer Issues & Bugs",
            description="Keyed collection for support issues and triaged bugs.",
            target_type="context",
            executor_kind=None,
            context_node_kind="collection",
            default_collection_mode="keyed",
            recommended_output_paths=["raw/customer-issues", "engineering/bugs"],
        ),
        _node_template_row(
            "ctx-collection-crm-accounts",
            "CRM Accounts",
            description="Keyed CRM accounts aligned to the CRM account schema.",
            target_type="context",
            executor_kind=None,
            context_node_kind="collection",
            default_collection_mode="keyed",
            default_schema_ref=ACCOUNT_SCHEMA_REF,
            recommended_output_paths=["crm/accounts"],
        ),
    ]

    upsert_sql = """
        insert into node_templates (
          slug, name, description, target_type, executor_kind, context_node_kind,
          target_connector_type, direction, handler_ref, default_model,
          default_allow_internet_access, default_prompt, default_config,
          default_collection_mode, default_schema_ref, default_markdown,
          default_properties, recommended_input_paths, recommended_output_paths
        ) values (
          %(slug)s, %(name)s, %(description)s, %(target_type)s, %(executor_kind)s,
          %(context_node_kind)s, %(target_connector_type)s, %(direction)s,
          %(handler_ref)s, %(default_model)s, %(default_allow_internet_access)s,
          %(default_prompt)s, %(default_config)s::jsonb, %(default_collection_mode)s,
          %(default_schema_ref)s, %(default_markdown)s, %(default_properties)s::jsonb,
          %(recommended_input_paths)s::text[], %(recommended_output_paths)s::text[]
        )
        on conflict (slug) do update set
          name = excluded.name,
          description = excluded.description,
          target_type = excluded.target_type,
          executor_kind = excluded.executor_kind,
          context_node_kind = excluded.context_node_kind,
          target_connector_type = excluded.target_connector_type,
          direction = excluded.direction,
          handler_ref = excluded.handler_ref,
          default_model = excluded.default_model,
          default_allow_internet_access = excluded.default_allow_internet_access,
          default_prompt = excluded.default_prompt,
          default_config = excluded.default_config,
          default_collection_mode = excluded.default_collection_mode,
          default_schema_ref = excluded.default_schema_ref,
          default_markdown = excluded.default_markdown,
          default_properties = excluded.default_properties,
          recommended_input_paths = excluded.recommended_input_paths,
          recommended_output_paths = excluded.recommended_output_paths
    """

    with conn.cursor() as cur:
        for row in templates:
            params = {**row, "default_config": db.jsonb(row["default_config"])}
            params["default_properties"] = db.jsonb(row["default_properties"])
            cur.execute(upsert_sql, params)


def _ensure_connector_connections(conn, tenant_id: UUID) -> dict[str, UUID]:
    specs = (
        (
            "tavus-platform",
            "tavus",
            "env:TAVUS_API_KEY",
            "••••tavus",
            {"managed": "platform"},
        ),
        (
            "salesforce-platform",
            "salesforce",
            "env:SALESFORCE_TOKEN",
            "••••sfdc",
            {"instance_url": "https://dogfood.my.salesforce.com"},
        ),
        (
            "zendesk-platform",
            "zendesk",
            "env:ZENDESK_TOKEN",
            "••••zd01",
            {"subdomain": "dogfood"},
        ),
        (
            "gong-platform",
            "gong",
            "env:GONG_TOKEN",
            "••••gong",
            {"workspace": "dogfood"},
        ),
        (
            "zoom-platform",
            "zoom",
            "env:ZOOM_TOKEN",
            "••••zoom",
            {"account": "dogfood"},
        ),
        (
            "jira-platform",
            "jira",
            "env:JIRA_TOKEN",
            "••••jira",
            {"site": "dogfood.atlassian.net"},
        ),
        (
            "notion-platform",
            "notion",
            "env:NOTION_TOKEN",
            "••••notn",
            {"workspace": "AIOrg"},
        ),
        (
            "github-platform",
            "github",
            "env:GITHUB_TOKEN",
            "••••ghub",
            {"org": "aiorg"},
        ),
        (
            "cursor-platform",
            "cursor",
            "env:CURSOR_API_KEY",
            "••••curs",
            {"team": "aiorg"},
        ),
    )
    out: dict[str, UUID] = {}
    with conn.cursor() as cur:
        for name, connector_type, secret_ref, masked_hint, metadata in specs:
            connection_id = uuid7()
            cur.execute(
                """
                insert into connector_connections (
                  id, tenant_id, connector_type, name, secret_ref, masked_hint, metadata
                ) values (%s, %s, %s, %s, %s, %s, %s)
                on conflict (tenant_id, name) do update set
                  connector_type = excluded.connector_type,
                  secret_ref = excluded.secret_ref,
                  masked_hint = excluded.masked_hint,
                  metadata = excluded.metadata,
                  updated_at = now()
                returning id
                """,
                (
                    connection_id,
                    tenant_id,
                    connector_type,
                    name,
                    secret_ref,
                    masked_hint,
                    db.jsonb(metadata),
                ),
            )
            out[name] = cur.fetchone()["id"]
    return out


def _ensure_in_app_support_surface(
    conn, *, tenant_id: UUID, agent_id: UUID, public_key: str | None = None
) -> None:
    key = public_key or IN_APP_EMBED_PUBLIC_KEY
    with conn.cursor() as cur:
        cur.execute(
            "select id from agent_surfaces where public_key = %s",
            (key,),
        )
        if cur.fetchone():
            return
        cur.execute(
            """
            insert into agent_surfaces (
              id, tenant_id, agent_id, public_key, allowed_origins, is_enabled
            ) values (%s, %s, %s, %s, %s, true)
            """,
            (
                uuid7(),
                tenant_id,
                agent_id,
                key,
                [
                    "http://localhost:3001",
                    "http://127.0.0.1:3001",
                ],
            ),
        )


def _ensure_swimlane_permissions(
    conn,
    *,
    tenant_id: UUID,
    group_id: UUID,
    permissions: dict[str, str],
) -> None:
    with conn.cursor() as cur:
        for department, permission_level in permissions.items():
            cur.execute(
                """
                insert into rbac_swimlane_permissions (
                  tenant_id, group_id, department, permission_level
                ) values (%s, %s, %s, %s)
                on conflict (tenant_id, group_id, department)
                do update set
                  permission_level = excluded.permission_level,
                  updated_at = now()
                """,
                (tenant_id, group_id, department, permission_level),
            )


def _ensure_rbac_group(
    conn,
    *,
    tenant_id: UUID,
    slug: str,
    name: str,
    description: str,
    is_tenant_admin: bool,
    can_manage_secrets: bool,
) -> UUID:
    group_id = uuid7()
    with conn.cursor() as cur:
        cur.execute(
            """
            insert into rbac_groups (
              id, tenant_id, slug, name, description, is_tenant_admin, can_manage_secrets
            ) values (%s, %s, %s, %s, %s, %s, %s)
            on conflict (tenant_id, slug) do update set
              name = excluded.name,
              description = excluded.description,
              is_tenant_admin = excluded.is_tenant_admin,
              can_manage_secrets = excluded.can_manage_secrets
            returning id
            """,
            (
                group_id,
                tenant_id,
                slug,
                name,
                description,
                is_tenant_admin,
                can_manage_secrets,
            ),
        )
        return cur.fetchone()["id"]


def _ensure_rbac_seed(
    conn, tenant_id: UUID, *, initial_admin_user_id: str | None = None
) -> UUID:
    admin_view = dict.fromkeys(SWIMLANE_DEPARTMENTS, "admin")
    security_view = dict.fromkeys(SWIMLANE_DEPARTMENTS, "view")

    admins_id = _ensure_rbac_group(
        conn,
        tenant_id=tenant_id,
        slug="admins",
        name="Admins",
        description="Full organization and access administration",
        is_tenant_admin=True,
        can_manage_secrets=True,
    )
    admin_users = ["dev-admin"]
    if initial_admin_user_id and str(initial_admin_user_id).strip():
        clean_admin = str(initial_admin_user_id).strip()
        if clean_admin not in admin_users:
            admin_users.append(clean_admin)
    with conn.cursor() as cur:
        for uid in admin_users:
            cur.execute(
                """
                insert into rbac_group_members (tenant_id, group_id, user_id)
                values (%s, %s, %s)
                on conflict (tenant_id, group_id, user_id) do nothing
                """,
                (tenant_id, admins_id, uid),
            )
    _ensure_swimlane_permissions(
        conn, tenant_id=tenant_id, group_id=admins_id, permissions=admin_view
    )

    security_id = _ensure_rbac_group(
        conn,
        tenant_id=tenant_id,
        slug="security-it",
        name="IT & Security",
        description="Manages external connection secrets and SSO",
        is_tenant_admin=False,
        can_manage_secrets=True,
    )
    _ensure_swimlane_permissions(
        conn, tenant_id=tenant_id, group_id=security_id, permissions=security_view
    )

    dept_labels = {
        "sales": "Sales",
        "marketing": "Marketing",
        "product": "Product",
        "engineering": "Engineering",
        "cx": "Customer Experience",
        "operations": "Operations",
    }
    for department in SWIMLANE_DEPARTMENTS:
        permissions = {dept: ("edit" if dept == department else "view") for dept in SWIMLANE_DEPARTMENTS}
        group_id = _ensure_rbac_group(
            conn,
            tenant_id=tenant_id,
            slug=department,
            name=dept_labels[department],
            description=f"{dept_labels[department]} swimlane contributors",
            is_tenant_admin=False,
            can_manage_secrets=False,
        )
        _ensure_swimlane_permissions(
            conn, tenant_id=tenant_id, group_id=group_id, permissions=permissions
        )
    return admins_id


def _ensure_flags_seed(
    conn,
    *,
    tenant_id: UUID,
    agents: dict[str, UUID],
    contexts: dict[str, UUID],
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "select count(*)::int as n from node_flags where tenant_id = %s",
            (tenant_id,),
        )
        if cur.fetchone()["n"] > 0:
            return
        cur.execute(
            """
            insert into node_flags (
              id, tenant_id, agent_id, concern, suggested_template_ref,
              author_type, author_id
            ) values (%s, %s, %s, %s, %s, 'agent', 'agent-supervisor')
            """,
            (
                uuid7(),
                tenant_id,
                agents["competitive"],
                "Competitor pricing section has not been refreshed since the latest Pricing & Packaging update.",
                "competitive-researcher-default",
            ),
        )
        cur.execute(
            """
            insert into node_flags (
              id, tenant_id, agent_id, concern, suggested_template_ref,
              author_type, author_id
            ) values (%s, %s, %s, %s, %s, 'agent', 'agent-supervisor')
            """,
            (
                uuid7(),
                tenant_id,
                agents["engmgr"],
                "Stories dispatched without explicit unit-test verification gate.",
                "engineering-manager-cursor",
            ),
        )


def seed_tenant_starter_graph(
    conn,
    *,
    tenant_id: UUID,
    tenant_slug: str,
    blueprint_slug: str = "b2b_saas_default",
    initial_admin_user_id: str | None = None,
) -> dict[str, Any]:
    from aiorg.blueprints import materialize_starter_graph

    return materialize_starter_graph(
        conn,
        tenant_id=tenant_id,
        tenant_slug=tenant_slug,
        blueprint_slug=blueprint_slug,
        initial_admin_user_id=initial_admin_user_id,
    )


def _cli_main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Seed or refresh an AIOrg workspace.")
    parser.add_argument("--slug", default=TENANT_SLUG, help="Tenant slug (default: dogfood)")
    parser.add_argument("--name", default="AIOrg Dogfood", help="Tenant display name")
    parser.add_argument(
        "--blueprint",
        default="b2b_saas_demo",
        help="Blueprint slug (b2b_saas_default or b2b_saas_demo)",
    )
    parser.add_argument("--reset", action="store_true", help="Reset transient runs and children")
    parser.add_argument(
        "--wipe",
        action="store_true",
        help="Wipe and reestablish the dogfood tenant",
    )
    parser.add_argument(
        "--auth0-org-id",
        default=None,
        help="Auth0 organization id for dogfood reestablish",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    if args.wipe:
        print(
            reestablish_dogfood_tenant(
                wipe=True,
                auth0_org_id=args.auth0_org_id,
            )
        )
        return
    if args.slug == TENANT_SLUG and args.blueprint == "b2b_saas_demo":
        print(seed_dogfood(reset=args.reset))
        return

    with db.connect(admin=True) as conn:
        with conn.cursor() as cur:
            cur.execute("select id from tenants where slug = %s", (args.slug,))
            row = cur.fetchone()
            if row:
                tenant_id = row["id"]
            else:
                tenant_id = uuid7()
                cur.execute(
                    """
                    insert into tenants (id, slug, name, monthly_token_budget, max_concurrent_runs)
                    values (%s, %s, %s, %s, %s)
                    """,
                    (tenant_id, args.slug, args.name, None, 5),
                )
            cur.execute(
                "select set_config('app.current_tenant_id', %s, true)",
                (str(tenant_id),),
            )
        if args.reset and row:
            _wipe_dogfood_reset_state(conn, tenant_id=tenant_id)
        result = seed_tenant_starter_graph(
            conn,
            tenant_id=tenant_id,
            tenant_slug=args.slug,
            blueprint_slug=args.blueprint,
            initial_admin_user_id="dev-admin",
        )
        _ensure_dogfood_seed_grant_if_missing(conn, tenant_id=tenant_id)
    print(result)


if __name__ == "__main__":
    _cli_main()
