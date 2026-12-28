# AIOrg Product Requirements

## Organizational graph

The organizational graph is the primary way to explore the organization in AIOrg and a core product differentiator. It lets users see how their organization connects, including which contexts agents use and where their work flows next. The application also has a left-hand navigation menu.

- Contexts, LLM agents, connectors, and specialist agents appear as first-class nodes on the same graph, grouped into department swimlanes.
- Selecting any node opens a right-hand drawer (`Sheet`) with a pinned header (`name`, `description`, `type`, `on/off` toggle) and five shared top tabs: **`Configure` | `Status` | `Connections` | `Flags` | `Access`**.
- **`Configure`** renders either a registered custom view (e.g., Tavus Conversation settings for `Inbound SDR` and `In-App AI Support`, or read-only status for `Agent Supervisor`) or the kind default (`model` + versioned `prompt` + `allow_internet_access` for LLM agents; `secret_ref` + handler config for connectors; inline `Properties + Markdown Body` editor + version history for contexts). New nodes are created via the **Node Creation Wizard** (below); creating or wiring a node populates a draft from a **materialized best-practice template**; users can iterate with the **global chat agent** and commit a new version upon accepting, or use the docked **AIOrg Assistant** (`ChatSidebar`, header toggle or `⌘J`) for the same auth-scoped **12-tool** actions and multi-hop org questions while browsing the graph.
- **`Status`** provides a live readout of active work and parallel execution units under the node's umbrella (e.g., concurrent live Tavus calls, parallel per-item workers over a collection, recent runs with human-readable activity/error messages and attempt counts) plus manual **Run now** and **Stop** controls for LLM agents (disabling a node also stops its in-flight runs).
- **Graph Display Mode:** An upper-left canvas dropdown switches between **`Color by Node Type`** (construction view colored by node archetype) and **`Color by Status`** (live monitoring view polling `GET /v1/graph` to highlight **Off**, **On**, and actively **Running** nodes and outbound edges).
- **`Connections`** lists a node's inputs and outputs as clickable navigation rows that jump `NodeDrawer` to the connected node with a header **Back** history stack and canvas centering (free Context wiring for LLM agents; slot-constrained wiring for specialists and connectors); context nodes open the near-full-viewport `ContextExpandDialog` (`document`/`guidance` reader/editor, or `collection` with a left item-navigator rail) via the header **Expand** action.
- **`Flags` (Red Flags)** displays concern records (`concern`, `author`, `created_at`, `addressed`, `addressed_by`, `addressed_at`) authored primarily by `Agent Supervisor` (AI) and optionally by humans.
- **`Access` (Group RBAC)** assigns tenant groups `minimum` (see node exists on map) | `view` (see internal detail) | `edit` | `admin` on either a department swimlane or an individual node (**more specific wins**).
- The inbound SDR and in-app AI support nodes share the Tavus Conversation specialist model: a visitor starts a live session from an embed, the specialist reads its wired upstream context (`SDR Enablement` or `Product Documentation`), and the resulting transcript appends to `Account & Prospect Conversations`.
- See `docs/prd/nodes.md` for the node architecture, context-item model (`Properties + Markdown Body`), starter-graph roles, and Pull/Push external integration naming.

#### Node Creation Wizard

Right-click (or equivalent) on the org graph opens a multi-step **Node Creation Wizard** instead of a raw storage-shaped dialog.

- **Step 1 — three sections:** **Agent** (`Basic Agent`, `Specialist Agent`), **Context** (`Guidance`, `Document`, `Collection`), **Connector** (`Connector`).
- **Templates + Blank:** Basic Agents and all Context kinds offer filtered **`node_templates`** presets plus **Blank**; Connectors use provider search over **8 implemented providers** (`Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`) with **Pull** / **Push** direction and, for MCP-style integrations, directional paired-agent templates plus **Blank agent**.
- **Specialist Agent:** Picker supports **Tavus Conversation** only (`Agent Supervisor` excluded); presets include *Inbound SDR*, *In-App AI Support*, and *Blank Tavus*.
- **1-node vs 2-node connectors:** `Gong Pull`, `Zoom Pull`, and `Salesforce Pull` are single Specialist Connector nodes; other provider/direction pairs create a wired **2-node** `Connector` + `Agent` pair (`Connector → Agent` for Pull, `Agent → Connector` for Push).
- **Form defaults:** Department dropdown pre-filled from the clicked swimlane; `slug` and `path` hidden and auto-derived when omitted; templates **auto-select** recommended Context paths that already exist on the graph.
- **Unbound secrets:** Connectors may be created without a Connection Secret but are forced **Off** (`is_enabled = false`) with a clear warning until bound (UI + API).
- **Post-create:** The right-hand **`NodeDrawer`** opens automatically (Connector drawer when unbound so the warning is immediate).

### Human enablement and automation boundaries

AIOrg's job is to enable people to the maximum degree possible while removing quotidian work—not to automate workflows whose commercial, technical, or implementation judgment varies sharply across companies.

- **Automate drudgery and signal flow:** Transcript capture, CRM operational hygiene, ticket triage/escalations, customer-reported bug triage, handoff summaries, enablement updates, product documentation, release notes, and first-pass support drafts.
- **Keep judgment and bespoke work human-owned:** AE discovery/demos/closing, outbound strategy/sequences, technical SE qualification/demos, proposals and commercial quoting/CPQ, onboarding execution, QBR decks, pricing decisions, marketing campaigns/content, and company-specific executive packs (`Weekly Business Review`, `Company Metrics`) stay with humans—supported by context, deterministic reports, the **AIOrg MCP Server** and REST API (`docs/prd/mcp.md`) for external AI tools like Claude and Cursor, and the in-app **AIOrg Assistant** sidebar sharing that same tool catalog.
- **Steer agents through guidance:** Human-owned `guidance` contexts (such as `Product Strategy`, `Positioning & Tone`, `Architecture Standards`, `Account Manager Guidance`, and `Pricing & Packaging`) direct downstream agents; agents surface evidence to inform them rather than mutating them directly.

### How work moves through the organization

1. **Bring in outside signals.** Input nodes are a kind of specialist node. They bring conversations, tickets, and other external signals into the graph. Examples include conversations from AIOrg's SDR, Gong calls, Google Meet meetings, and Zendesk tickets.
2. **Turn signals into shared context.** Persona-focused Ear agents (`CX Ear`, `Product Ear`, `Account Ear`) first extract role-specific observations and verbatim quotes from `Account & Prospect Conversations` into keyed Call Notes collections (`CX Call Notes`, `Product Call Notes`, `Account Call Notes`). Downstream general-purpose agents distill those notes and other upstream contexts into focused outputs: product insights feed PRDs; customer issues, escalations, and product call notes feed prioritized `Bugs`; objection signals inform product marketing, producing objection-handling guidance for the SDR and sales team.
3. **Propose work via PRDs and Bugs.** **PRDs are the proposed work**—their priority and status gate readiness to be turned into `Stories` (or surface in **For Humans** for approval), without maintaining a separate Roadmap or Proposed Work layer. Customer-reported `Bugs` follow the same path into engineering.
4. **Hand off engineering work.** AIOrg plugs into existing external AI coding tools (such as Cursor, Claude, or ChatGPT coding tools) rather than reinventing the dev/QA cycle—assuming bugs enter from customer issues rather than internal QA tracking. A Git connector identifies the target repository (e.g., GitHub or GitLab). The handoff and where repository settings belong are open.
5. **Feed changes back into the organization.** Merged Git pull requests (and optionally deploy signals later) close the feedback loop, triggering updates to `Product Documentation`, `Release Notes`, sales enablement, and support agents. The execution graph must remain acyclic while allowing feedback over time. The rules that prevent automatic retriggering loops are open.

### Red Flags

A **Red Flags** item in the left-hand menu (`view = 'flags'`, `RedFlagsView`) is the organization-wide triage surface for `node_flags`—concern records raised primarily by the omnipotent **`Agent Supervisor`** (`slug = 'agent-supervisor'`, `handler_ref = 'specialist.agent_supervisor'`) and optionally by humans.

- **Agent Supervisor status card:** A top header (`data-testid="supervisor-status-card"`) shows live supervisor status (enabled/disabled, latest run state, human-readable activity summary), cumulative **supervision** token and USD cost telemetry (`run_count`, input/output/total tokens, `total_cost_usd` from `GET /v1/flags` → `supervisor`), and controls **Turn on/off**, **Run now**, **Stop**, and **Inspect in Drawer** (opens `Agent Supervisor` on the Operational Map).
- **Org-wide flags list:** Below the card, a filterable list supports **Open | Addressed | All**, department and author filters, **Mark addressed** / **Reopen**, and **Open on Map** deep links to the flagged node’s `NodeDrawer` on the organizational graph.

#### Agent Supervisor — Two-Tier Hybrid supervision

`Agent Supervisor` watches the entire organization without explicit canvas wiring. It uses a **Two-Tier Hybrid** engine:

1. **Tier A — Synchronous 0-token hooks:** Deterministic flag upsert and auto-resolution with no LLM spend.
   - **SME assessment flagging:** When an agent or context mutation is committed (MCP/chat `force: true` or REST drawer saves) with SME assessment `worried` or `terrified`, upsert a deduplicated open flag on that node (`author_type = 'agent'`, `author_id = 'agent-supervisor'`, `concern` prefixed `[SME WORRIED|TERRIFIED]`, plus `suggested_template_ref` when matched). When a subsequent version or wiring commit on that node achieves `solid`, `good`, or `neutral`, auto-address open `[SME …]` supervisor flags on that node.
   - **Runtime health flagging:** When an `agent_run` ends in `failed` or `blocked_upstream`, upsert an open `[Runtime]` flag on the affected agent; when a later run on that agent finishes `succeeded`, auto-address open `[Runtime]` supervisor flags on that node.
2. **Tier B — Omniscient reactive and manual LLM audits:** The `specialist.agent_supervisor` worker run inspects an omniscient snapshot (recent watched context items, `guidance` docs, CRM `Accounts`/`Opportunities` projections, graph nodes, and open flags) via `LlmProvider` and structured `SUPERVISOR_OUTPUT_SCHEMA` output to raise deduplicated semantic flags and resolve obsolete ones—for example churn or competitor threats in calls and tickets, off-script commitments vs. `Pricing & Packaging`, strategic/guidance drift, renewal risk, and stories missing verification criteria. Tier B triggers reactively when watched contexts commit (conversations, call notes, issues, escalations, meetings, accounts, opportunities, PRDs, stories, enablement, or any `guidance` context) with **wave-settled coalescing** so the supervisor runs once after downstream `llm` wave runs settle rather than repeatedly mid-wave, or immediately on manual `POST /v1/agents/{supervisor_id}/run`.

**Singleton guardrails:** `Agent Supervisor` is seeded in the **Operations** swimlane with **zero graph edges** (`source_keys = []`, no `agent_version_sources` / `agent_dependencies`), `is_enabled = true`, `trigger_mode = 'reactive'`, and cannot be deleted (REST `DELETE`, MCP `mutate_agent` delete) or explicitly wired (`PUT` connections targeting or from the supervisor). Its `Configure` tab is read-only platform status; `Status` exposes **Run now** / **Stop**; `Connections` shows a read-only omniscient supervision notice; **Delete node** is hidden in `NodeDrawer`.

**Supervision metering:** Each Tier B LLM invocation records input/output tokens and USD cost in `usage_events` with `source_type = 'agent_run'`, `agent_id` / `agent_version_id` of the supervisor, and `metadata = {"category": "supervision", "agent_slug": "agent-supervisor"}` for dedicated telemetry on the Red Flags page and future Usage & Billing line items.

### Work for humans

A proposed **For Humans** item in the left-hand menu gathers work that needs human attention from across the graph. Role-based access determines which items each person can see and which nodes they can edit.

### Connection Secrets

A **Connection Secrets** item in the left-hand menu (replacing `Connectors`) is a vault for external integration credentials gated by `can_manage_secrets` (or tenant admin). Authorized users add a secret, name it, and scope it to a provider (`Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`); secret values are write-only and masked after creation. On the organizational graph, any Connector node's `Configure` tab presents a dropdown of secrets matching that connector's provider so node editors can bind credentials without seeing raw secret values.

### Users & Access

A **Users & Access** item in the left-hand menu (just above `Usage & Billing`) is open to **all signed-in users**, with admin-only controls gated by `is_admin`. It organizes tenant identity, RBAC, external MCP connection, and API access in three tabs—see **`docs/prd/mcp.md`** for protocol and tool detail:

- **`Groups & Permissions`:** Tenant Admins manage the **team directory** (`tenant_users`), **pending invitations** (`tenant_invitations` + Auth0 Organization invitations), and **Enterprise SSO connections** (`tenant_sso_connections` / Auth0 Organization Connections, including self-service SSO setup tickets), create RBAC groups (with optional `idp_group_name` for IdP `groups` claim sync), assign members (feeding swimlane and node `Access` tabs), and remove members (revoking Auth0 Organization membership, `rbac_group_members`, and the user's active MCP OAuth grants and Personal API Keys in that tenant). Other users see a read-only **My Access** summary. Auth0 Organizations (`org_id` → `tenants.auth0_org_id`) own authentication, invitations, and SSO; AIOrg Postgres owns tenant groups and swimlane/node permissions (`minimum | view | edit | admin`). See `docs/architecture/auth.md`.
- **`MCP Access`:** **Connect Card** (Cursor deeplink + MCP URL), personal OAuth 2.1 grants (revoke), and—for admins—a **3-way tenant MCP policy** (`disabled | read_only | read_write`) plus org-wide grant audit/revoke.
- **`API & Docs`:** Personal API Keys (`aiorg_pat_…`), embedded OpenAPI explorer and `/docs` launcher, and—for admins—a **3-way tenant API policy** plus org-wide key audit/revoke.

### AIOrg Assistant (in-app chat)

A persistent **dockable right-sidebar** (`ChatSidebar`) in `AppShell` is the primary conversational command surface for authorized reads and writes across the org graph, CRM, reports, and lineage. It reuses the same **12-tool MCP layer** as external clients, passes live UI context on each turn, deep-links and invalidates views when tools mutate data, and can run beside a non-modal **`NodeDrawer`** when both are open. Chat threads persist per user; SME-gated drafts confirm via **`POST /v1/chat/threads/{id}/confirm-draft`**. Full behavior is specified in **`docs/prd/mcp.md`**.

### Reports

A **Reports** section in the left-hand menu surfaces operational views built from deterministic SQL over typed specialist projections (`crm_accounts`, `crm_opportunities`, `context_entity_links`, `context_versions`) rather than agent-owned dashboard nodes on the organizational graph. Lightweight LLM narrative may accompany the numbers for risk callouts or evidence synthesis without owning the math.

- **Pipeline Forecast:** Rollups by stage, close date, owner, weighted value, and slipped-deal diffs, with optional LLM callouts on unaddressed blockers and call risk.
- **Upcoming Renewals:** Customer accounts grouped by 30/60/90-day renewal window with ARR, health, open expansion opportunities, and linked product gaps or pain points.
- **Revenue Impact by Gap / Pain:** Deterministic ARR-at-risk and weighted-pipeline rollups linked to `Product Gaps` and `CX Pain Points`.
- **Account Health:** Account health and relationship status paired with open `Customer Issues` (and account-level usage trends once Customer metering ships), with an optional short LLM summary of why health moved.
- **Pricing Insights:** Combines opportunity outcomes (win rate, deal size, cycle time) with call-extracted pricing sensitivity signals (anchors, discount friction, packaging objections, lack of pushback) to surface evidence-backed pricing adjustments for humans to apply to `Pricing & Packaging` guidance.

## Metering and billing

Metering has two product use cases: **AIOrg usage and billing** (shipped on `26_12_25_billing`) and **customer metering** (future).

### AIOrg usage and billing (holistic AIOrg Tokens)

AIOrg is sold on metered consumption. Tenants hold a prepaid balance denominated strictly in **AIOrg Tokens** (`tenants.token_balance`; **`10,000 AIOrg Tokens = $1.00`** par value; no separate USD balance column).

- **Materialized provider COGS (`provider_base_costs`):** Vendor unit rates (LLM input/output, Tavus `video_seconds`, Lambda `lambda_gb_seconds`, document commit / storage KB / embedding tokens, etc.) are stored in Postgres and synced regularly and on demand from the Ception Labs **backoffice** console. `llm.py` and all metered call sites resolve `raw_unit_cost_usd` from this table (in-memory TTL cache with catalog fallback in tests).
- **Single cost+ margin pipeline (`UsageMeter.record`):** `platform_billing_settings.default_margin_pct` is **`30%`** gross margin platform-wide; `tenants.margin_pct` (`nullable`) overrides per tenant (`effective_margin_pct = coalesce(tenants.margin_pct, default_margin_pct)`). Every `usage_events` row: (1) **`raw_cost_usd`** = `quantity × raw_unit_cost_usd`; (2) **`cost_usd`** = `raw_cost_usd / (1 − effective_margin_pct / 100)`; (3) **`aiorg_tokens`** = `cost_usd × 10,000`, atomically debited from `tenants.token_balance` with a matching `billing_ledger_entries` row (`entry_type = 'usage_debit'`).
- **Holistic resource coverage:** Normal LLM agents (`executor.py`), **`Agent Supervisor`** (`supervisor/runner.py`, including supervision telemetry with `metadata.category = 'supervision'`), in-app chat (`chat_turn`), MCP tools (`mcp_tool`), Tavus conversational video (`agent_session` / `video_seconds`), document commits and compressed storage (`document_commit`), embeddings (`embedding`), and execution wall-clock × memory (`compute` / `lambda_gb_seconds`, including zero-LLM `python_connector` runs).
- **Allowance enforcement:** `UsageMeter.check_allowance` blocks when `tenants.token_balance <= 0`, `tenants.status != 'active'`, or an optional `monthly_token_budget` cap is exceeded for the current month. The API returns **`402 Payment Required`** on manual agent runs, chat turns (`stream=true` and `stream=false`), and specialist embed sessions; workers fail pending runs cleanly before invoking providers.
- **Stripe buy-ahead token packs (zero PCI):** Hosted Checkout (`payment` with `setup_future_usage = off_session` and invoice creation), card setup (`setup`), and **Stripe Billing Portal** for self-service. Pack catalog:

| Pack ID | Paid (USD) | Bonus | AIOrg Tokens granted |
|---|---:|---:|---:|
| `starter_100` | $100 | 0% | 1,000,000 |
| `growth_500` | $500 | +5% | 5,250,000 |
| `scale_2000` | $2,000 | +10% | 22,000,000 |
| `enterprise_10000` | $10,000 | +15% | 115,000,000 |
| `custom` | $25–$100,000 | tier-matched | `$X × (1 + bonus) × 10,000` |

- **Auto-reload:** When enabled with a saved default payment method, crossing below `auto_reload_threshold_tokens` (default **500,000** AIOrg Tokens) triggers an off-session Stripe Invoice (`auto_advance`, `charge_automatically`). Stripe webhooks (`checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, `setup_intent.succeeded`) credit packs idempotently via `billing_ledger_entries.stripe_event_id`.
- **Customer `Usage & Billing` UI (`services/ui`, `view = 'billing'`):** Wired in the left nav; shows **AIOrg Tokens** on balances, KPIs, and usage breakdowns (by source category, department swimlane, and node/agent). **USD appears only** on Stripe pack checkout cards and invoice history. All authenticated tenant users have read visibility; mutating billing settings, checkout, portal, and auto-reload require **Tenant Admin** (`is_admin = true`). The `dogfood` tenant is seeded with **5,000,000 AIOrg Tokens** (`$500` value).

### Ception Labs backoffice (`services/backoffice`)

Standalone React/Vite SPA for Ception Labs staff only — **`http://localhost:3002`** locally, **`https://backoffice.aiorg.ceptionlabs.ai`** in production — so customer bundles on `app.aiorg.ceptionlabs.ai` never ship backoffice routes, COGS tables, or margin controls. The console exposes platform P&L (prepaid cash, token liability, earned consumption, metered COGS, gross profit, **`Project=aiorg`** AWS Cost Explorer and **$50** monthly budget insight), materialized `provider_base_costs` view/edit/sync, global default and per-tenant `margin_pct`, manual token adjustments, tenant **flag for deletion / restore / purge** (§9.5 lifecycle), and an append-only **audit log** (mandatory `reason` on every mutation).

#### Early Access tenant enablement & starter credit

During **Early Access**, public self-signup is off by default (`platform_billing_settings.allow_self_signup = false`; Auth0 database `disable_signup = true`). Ception Labs staff provision customer tenants from **Tenants & Lifecycle** via `POST /v1/backoffice/tenants` (`name`, `slug`, optional per-tenant `initial_tokens`, optional initial admin `admin_email`, `blueprint_slug`, mandatory `reason`). Provisioning:

1. Creates an active `tenants` row (`token_balance = 0`) and Auth0 Organization (`tenants.auth0_org_id`).
2. Materializes a **Clean Starter Org Graph** from declarative blueprint **`b2b_saas_default`** (standard departments, default RBAC groups, starter nodes/wiring/guidance, **`Agent Supervisor` enabled**, **empty collections**, non-supervisor agents **off**), wiping bootstrap usage ledger rows from seed commits.
3. Credits `initial_tokens` (defaulting to **`default_starter_tokens`**, currently **`1,000,000` AIOrg Tokens = `$100.00`**) through the normal `billing_ledger_entries` / `seed_grant` mechanism.
4. When `admin_email` is set, stores a pending `tenant_invitations` row (pre-assigned to `admins`) and sends an Auth0 Organization invitation.

Staff edit **`default_starter_tokens`** and the post-EA **`allow_self_signup`** toggle under platform onboarding settings (`GET/PATCH /v1/backoffice/signup-settings`, mandatory `reason`). When `allow_self_signup = true`, authenticated users without an `org_id` may self-create a tenant via `POST /v1/onboarding/tenant` (same clean blueprint + `default_starter_tokens` credit). `GET /v1/auth/config` exposes `allow_self_signup`, `default_starter_tokens`, and `available_blueprints` to the customer SPA.

### Customer metering (future)

Define how customers can use AIOrg's metering capabilities for their own usage via segmented metering streams. Account-level product usage (catching silent churn and quiet expansion) belongs here rather than in standalone product-analytics connectors, rolling directly into `Account Updater`, `Account Manager Assistant`, and the `Account Health` and `Upcoming Renewals` reports.
