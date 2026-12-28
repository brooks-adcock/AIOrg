# Starter Graph Agents & Connectors

Roles, responsibilities, inputs/outputs, and boundaries for each agent and connector in AIOrg's starter org graph.

## Guiding boundaries

- **Enable humans, remove drudgery:** Agents handle signal capture, synthesis, CRM hygiene, triage, and first-pass drafts. Bespoke commercial, technical, and implementation judgment stays with humans.
- **Guidance is human-owned:** Contexts such as `Product Strategy`, `Positioning & Tone`, `Architecture Standards`, `Account Manager Guidance`, and `Pricing & Packaging` steer agents; agents may surface evidence or reports to inform them, never silently rewrite them.
- **No agent-owned dashboards:** Core deterministic rollups (Pipeline Forecast, Upcoming Renewals, Revenue Impact, Account Health, Pricing Insights) live in the **Reports** menu as SQL over typed projections; company-specific executive packs (`Weekly Business Review`, `Company Metrics`) consume AIOrg signals via MCP rather than dedicated graph agents.
- **PRDs are the proposed work:** Priority and status on `PRDs` determine readiness to move into `Engineering Planning` (`Stories`), eliminating separate `Roadmap` or `Proposed Work` nodes.
- **Plug into external dev/QA loops:** AIOrg does not reinvent coding, QA, or incident response; customer-reported defects enter via `Bug Triage` → `Bugs`, external AI coding tools handle implementation/QA, and merged `GitHub` PRs (and optionally deploy signals later) close the feedback loop back to `Product Documentation` and `Release Notes`.
- **Intentionally delegated to humans (no starter agent):** Account Executive (discovery, demos, closing), Outbound SDR / sequences, Sales Engineer, Proposals / CPQ, Onboarding Manager, Renewal Manager, QBR decks, marketing campaigns/content/case studies/launch plans, QA planning, incident response, and legal/contract review. Humans pull live AIOrg context into Claude or other external tools via the **AIOrg MCP Server** (`docs/prd/mcp.md`).

## Node architecture & shared spine

Every canvas node (Agents, Connectors, Specialists, and Contexts) shares a common spine and a unified right-hand drawer (`Sheet`) with a pinned header (`name`, `description`, `type` badge, `on/off` toggle) and five top tabs: **`Configure` | `Status` | `Connections` | `Flags` | `Access`**.

- **Shared across all nodes:**
  - **Identity & state:** `name`, `description`, `type`, `is_enabled` (on/off toggle).
  - **`Status` tab:** Live readout of active work and parallel execution units under the node's umbrella (e.g., concurrent Tavus calls, parallel per-item workers over a collection, recent runs).
  - **`Connections` tab:** Clickable input and output rows that navigate `NodeDrawer` to the connected node (pushing to the drawer's **Back** history stack and centering the target node on the canvas). Context nodes expose an upper-left **Expand** button in the drawer header to open the near-full-viewport `ContextExpandDialog` reader/editor modal. `llm` agents allow free Context wiring; `specialist` and `python_connector` nodes restrict wiring to compatible slots.
  - **`Flags` tab (Red Flags):** First-class concern records (`node`, `concern`, `author`, `created_at`, `addressed`, `addressed_by`, `addressed_at`) authored primarily by `Agent Supervisor` (AI) and optionally by humans.
  - **`Access` tab (Group RBAC):** Tenant groups assigned on either a **department swimlane** or an individual **node** (**more specific wins**) with four levels: `minimum` (see node exists on map, no internal detail) | `view` (inspect internal detail) | `edit` (modify content/prompt/config/connections and address flags) | `admin` (manage RBAC, on/off, and lifecycle).
- **Agent & Connector `Configure` payloads:**
  - **`llm`**: General-purpose distillation or drafting agent (`model` dropdown, versioned `prompt`, and `allow_internet_access` toggle). Supports **materialized best-practice templates** (e.g., `Engineering Manager → Cursor` vs. `Engineering Manager → Claude`) and iterative co-editing with the **global chat agent**; accepting a draft commits a new `agent_version`.
  - **`python_connector`**: Boundary integration syncing external systems into contexts or exposing MCP actions to feeding agents, authenticated via `secret_ref` from the tenant secret pool.
  - **`specialist`**: Reserved for the two platform-authored specialist flavors that are not standard prompt-over-context transforms:
    1. **Tavus Conversation (`Inbound SDR`, `In-App AI Support`):** Identical node shape backed by a platform-shared Tavus key (`max_duration_sec`, embed surface, and weighted variants with face replica, speech speed, greeting, and prompt); `Connections` selects the upstream context and target transcript collection.
    2. **Agent Supervisor (`Agent Supervisor`, `specialist.agent_supervisor`):** Non-deletable, read-only **omniscient** singleton in **Operations** with **zero canvas edges** (`source_keys = []`); watches the org via Tier A synchronous SME/runtime hooks and Tier B reactive/manual LLM audits (see `docs/prd/prd.md` — Red Flags). **No user-editable `Configure` settings**; raises `node_flags` and may suggest best-practice templates.
- **Context nodes (`document` | `guidance` | `collection`) — Universal `Properties + Markdown Body` item shape:**
  - Every context item is a versioned **Structured Properties (typed header fields) + Markdown Body (narrative)** record.
  - **`guidance`**: A standalone `document` with `inputs = []` (human-owned; no upstream agent writers).
  - **`document`**: A singleton living artifact with at most one upstream writer agent.
  - **`collection`**: A multi-writer container of child `Properties + Markdown Body` items declared with an item `schema_ref` and `collection_mode`:
    - `append_only` (immutable event/transcript streams: `Account & Prospect Conversations`, `Meeting Transcripts`, `Release Notes`, `Closed-Won Handoffs`).
    - `keyed` (stateful work items, per-call notes, and CRM entities updated in place by key/ID: `CX Call Notes`, `Product Call Notes`, `Account Call Notes`, `PRDs`, `Bugs`, `Stories`, `Customer Issues`, `Escalations`, `Account Actions`, `Accounts`, `Opportunities`).

Status tags: **Starter** = seeded in the starter org graph today; **Planned (Wave 2)** = next additions from `docs/prd/2026-12-10_node_gaps.md`.

### Node Creation Wizard

Right-clicking a department swimlane (or the canvas) opens a guided **Node Creation Wizard** (`NodeWizardDialog`) that replaces the flat agent-vs-context dialog. UX taxonomy is separated from storage (`python_connector` connectors remain `agents` rows with `executor_kind = 'python_connector'`).

- **Step 1 — Type (three sections):**
  - **Agent:** `Basic Agent`, `Specialist Agent`
  - **Context:** `Guidance`, `Document`, `Collection`
  - **Connector:** `Connector` (top-level; not nested under Agent or Context)
- **Step 2 — Choose:**
  - **Basic Agent:** Materialized best-practice agent templates from `node_templates` (`target_type = 'agent'`, `executor_kind = 'llm'`) plus **Blank / None of these**.
  - **Specialist Agent:** Specialist picker framework with **Tavus Conversation** as the only selectable specialist today (`Inbound SDR`, `In-App AI Support` presets and **Blank Tavus**). **`Agent Supervisor` is excluded** (singleton platform-managed; not user-creatable).
  - **Context:** Kind-filtered context templates (`target_type = 'context'`) plus **Blank** for each of `guidance`, `document`, and `collection`.
  - **Connector:** Search across the **8 implemented providers** (`Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`), defaulting to providers already present on the canvas until search filters the list → **Pull** / **Push** direction → for MCP-style integrations, directional paired-agent templates plus **Blank agent** (see node shape below).
- **Step 3 — Configure & Create:**
  - **Name** / **Title**, **Description**, and an editable **Department** dropdown pre-filled from the swimlane where the user opened the wizard.
  - **`slug`** (agents/connectors) and **`path`** (contexts) are hidden; the client/API auto-derive unique values from name/title + department (with collision disambiguation) when omitted.
  - Templates may recommend Context wiring via `recommended_input_paths` / `recommended_output_paths`; when a recommended path already exists on the graph, the wizard **auto-selects** it (otherwise the slot stays unwired—no inline creation of missing Contexts in v1).
  - **Connectors:** Provider-filtered **Connection Secret** dropdown; bespoke provider setup fields from the shared connector catalog. If no secret is bound, show a warning banner—the connector is created with **`is_enabled = false` (Off)** until a secret is bound (enforced in UI and API).
  - **MCP Connector + Agent pairs (2 nodes):** For providers that are not single-node Specialist Pull connectors, creation places **Pull** as `Connector → Agent` (connector left) and **Push** as `Agent → Connector` (agent left), spaced on the canvas grid, with recommended Context edges when selected. Failed second `POST /v1/agents` rolls back the first node client-side.
  - **Specialist Pull connectors (1 node):** `Gong Pull`, `Zoom Pull`, and `Salesforce Pull` are deterministic single `python_connector` nodes with provider-specific handler/config (no paired agent).
- **After Create:** Auto-open the right-hand **`NodeDrawer`** on the created node—**Connector drawer first** when the secret is unbound (warning visible); otherwise the primary created Agent, paired Agent, or Context. Deep prompt co-editing stays in the drawer **`Configure`** tab, not inside the wizard.

External integration starter nodes use explicit **Pull** (inbound sync) and **Push** (outbound MCP/agent handoff) naming; internal AIOrg CRM agents **`Account Updater`** and **`Opportunity Updater`** retain their names because they update AIOrg-owned CRM contexts, not external systems.

---

## Sales

### Inbound SDR (`specialist` — Starter, live)
- **Responsibility:** Conduct live embedded qualification conversations (with built-in A/B prompt/methodology variants such as SPICED vs. BANT) and record the call transcript.
- **Inputs → Output:** `SDR Enablement` → `Account & Prospect Conversations`.
- **Boundary:** Never invents pricing or commitments outside `SDR Enablement`; hands qualified leads to a human AE.

### Gong Pull (`python_connector` — Starter)
- **Responsibility:** Ingest external prospect and customer call transcripts from Gong into the shared conversation corpus.
- **Inputs → Output:** Gong → `Account & Prospect Conversations`.

### SDR Enablement (`llm` — Starter)
- **Responsibility:** Keep inbound SDR talking points, product facts, pricing, and objection guidance current as product docs and messaging evolve.
- **Inputs → Output:** `Product Documentation`, `Positioning & Tone`, `Objection Handling`, `Pricing & Packaging` → `SDR Enablement`.

### AE Enablement (`llm` — Starter)
- **Responsibility:** Maintain talk tracks, competitive framing, and pricing context for human AEs.
- **Inputs → Output:** `Product Documentation`, `Positioning & Tone`, `Battlecards`, `Objection Handling`, `Pricing & Packaging` → `AE Enablement`.

### Account Ear (`llm` — Starter)
- **Responsibility:** Read call transcripts through a strategic AE/Account Director lens to extract revenue, deal-stage, stakeholder, expansion, renewal risk, and commitment signals with verbatim supporting quotes.
- **Inputs → Output:** `Account & Prospect Conversations` → `Account Call Notes`.

### Account Updater (`llm` — Starter)
- **Responsibility:** Extract account-level relationship status, health score, next steps, and narrative summaries from account call notes and support issues so humans do not manually log notes (product usage signals fold in later via Customer metering).
- **Inputs → Output:** `Account Call Notes`, `Customer Issues` (later: + Customer metering rollups) → `Accounts`.
- **Boundary:** Updates operational fields only when Salesforce is connected; commercial fields remain Salesforce-authoritative.

### Opportunity Updater (`llm` — Starter)
- **Responsibility:** Keep deal qualification state, blockers, and next steps current from account call notes and account context.
- **Inputs → Output:** `Account Call Notes`, `Accounts` → `Opportunities`.
- **Boundary:** Operational fields only when Salesforce is connected; stage, amount, close date, and closed/won status remain Salesforce-authoritative.

### Salesforce (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Salesforce for inbound sync and outbound updates.
- **Inputs → Output:** Outbound boundary used by `Salesforce Account Push` and `Salesforce Opportunity Push`.

### Salesforce Pull (`python_connector` — Starter)
- **Responsibility:** Pull authoritative commercial account and opportunity fields from Salesforce into AIOrg CRM specialist contexts without overwriting AIOrg operational narrative.
- **Inputs → Output:** Salesforce → `Accounts`, `Opportunities`.

### Salesforce Account Push (`llm` — Starter)
- **Responsibility:** Mirror AIOrg-owned operational account context back into Salesforce while avoiding sync loops on commercial-only commits.
- **Inputs → Output:** `Accounts` → `Salesforce`.

### Salesforce Opportunity Push (`llm` — Starter)
- **Responsibility:** Mirror AIOrg-owned operational opportunity context (qualification, blockers, next steps) back into Salesforce.
- **Inputs → Output:** `Opportunities` → `Salesforce`.

### Account Manager Assistant (`llm` — Starter)
- **Responsibility:** Review account state, recent account call notes, and human-authored guidance to queue concrete follow-ups, outreach, and QBR actions.
- **Inputs → Output:** `Accounts`, `Account Call Notes`, `Account Manager Guidance` → `Account Actions`.
- **Boundary:** Queues recommended actions for human execution rather than running autonomous customer communications.

### Handoff Writer (`llm` — Starter)
- **Responsibility:** Distill won opportunities, account history, and account call notes into structured sales-to-CS handoff briefs so CS starts with full context.
- **Inputs → Output:** `Opportunities`, `Accounts`, `Account Call Notes` → `Closed-Won Handoffs`.
- **Boundary:** Replaces manual handoff doc writing; ongoing implementation/onboarding execution stays human-owned.

---

## Marketing

### Competitive Researcher (`llm` — Starter)
- **Responsibility:** Track and compare competitors against AIOrg's product capabilities and strategic direction (with `allow_internet_access` enabled).
- **Inputs → Output:** `Product Documentation`, `Product Strategy` → `Competitive Intelligence`.

### Objection Analyst (`llm` — Starter)
- **Responsibility:** Distill recurring prospect objections and win/loss themes into approved objection-handling guidance aligned with brand positioning.
- **Inputs → Output:** `Product Gaps`, `Positioning & Tone` → `Objection Handling`.

### Battlecard Writer (`llm` — Starter)
- **Responsibility:** Produce concise, sales-facing competitive battlecards from intelligence, product gaps, positioning, and objection handling.
- **Inputs → Output:** `Competitive Intelligence`, `Product Gaps`, `Positioning & Tone`, `Objection Handling` → `Battlecards`.

---

## CX & Support

### Zendesk (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Zendesk.
- **Inputs → Output:** Boundary used by `Zendesk Pull` and `Zendesk Push`.

### Zendesk Pull (`llm` — Starter)
- **Responsibility:** Pull incoming support tickets from Zendesk into the shared `Customer Issues` collection.
- **Inputs → Output:** `Zendesk` → `Customer Issues`.

### In-App AI Support (`specialist` — Starter)
- **Responsibility:** Answer customer questions directly inside the product using current documentation and record the conversation (same Tavus Conversation specialist shape as `Inbound SDR`, wired to `Product Documentation`).
- **Inputs → Output:** `Product Documentation` → `Account & Prospect Conversations`.

### CX Ear (`llm` — Starter)
- **Responsibility:** Read call transcripts through a CX / Customer Success lens to extract client-specific and generalizable success factors, onboarding/adoption friction, and immediate CX risks with verbatim supporting quotes.
- **Inputs → Output:** `Account & Prospect Conversations` → `CX Call Notes`.

### CX Evangelist (`llm` — Starter)
- **Responsibility:** Synthesize CX call notes and support tickets into a ranked view of recurring existing-customer pain points.
- **Inputs → Output:** `CX Call Notes`, `Customer Issues` → `CX Pain Points`.

### Support Agent (`llm` — Starter)
- **Responsibility:** Draft suggested support replies and internal troubleshooting notes for incoming tickets using product docs so human agents start from a grounded draft.
- **Inputs → Output:** `Customer Issues`, `Product Documentation` → draft replies / internal notes (via `Zendesk Push`).
- **Boundary:** Human-enablement drafting for support tickets (distinct from `In-App AI Support`); does not send unreviewed customer replies.

### Zendesk Push (`llm` — Starter)
- **Responsibility:** Write drafted replies, internal notes, and ticket status updates back into Zendesk.
- **Inputs → Output:** `Support Agent` outputs → `Zendesk`.

### Escalation Router (`llm` — Starter)
- **Responsibility:** Separate Tier-1 noise from confirmed defects and urgent account issues, routing escalations to engineering or a human owner.
- **Inputs → Output:** `Customer Issues` → `Escalations` (surfaces in **For Humans**).

---

## Product

### Product Ear (`llm` — Starter)
- **Responsibility:** Read call transcripts through a Principal PM lens to separate product gaps, confirmed bugs/defects, and strategic opportunities with verbatim supporting quotes.
- **Inputs → Output:** `Account & Prospect Conversations` → `Product Call Notes`.

### Product Researcher (`llm` — Starter)
- **Responsibility:** Identify product gaps and win/loss drivers from product call notes and link them to affected accounts and open opportunities for deterministic revenue-impact tracking.
- **Inputs → Output:** `Product Call Notes`, `Accounts`, `Opportunities` → `Product Gaps`.

### Product Manager (`llm` — Starter)
- **Responsibility:** Draft prioritized `PRDs` grounded in customer pain points, revenue-linked product gaps, competitive context, and human-authored strategy. `PRDs` serve directly as proposed work—their priority and status gate readiness for engineering.
- **Inputs → Output:** `Product Gaps`, `CX Pain Points`, `Competitive Intelligence`, `Product Strategy` → `PRDs`.
- **Boundary:** Proposes requirements with priority/status for human approval rather than unilaterally committing work.

### Documentarian (`llm` — Starter)
- **Responsibility:** Keep product documentation accurate as code changes ship in GitHub, matching company positioning and tone.
- **Inputs → Output:** `GitHub`, `Positioning & Tone` → `Product Documentation`.

### Notion (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Notion.
- **Inputs → Output:** Boundary used by `Notion Push`.

### Notion Push (`llm` — Starter)
- **Responsibility:** Mirror updated `Product Documentation` out to Notion for teams reading docs there.
- **Inputs → Output:** `Product Documentation` → `Notion`.

---

## Engineering

### Bug Triage (`llm` — Starter)
- **Responsibility:** Deduplicate and prioritize confirmed customer-reported product defects from `Escalations`, `Customer Issues`, and `Product Call Notes`, linking affected `Accounts` for revenue impact.
- **Inputs → Output:** `Escalations`, `Customer Issues`, `Product Call Notes`, `Accounts` → `Bugs`.
- **Boundary:** Handles customer-reported defects only; internal dev/QA bug loops remain inside external coding/QA tools.

### Engineering Planning (`llm` — Starter)
- **Responsibility:** Break ready `PRDs` and prioritized `Bugs` into actionable implementation stories that follow the team's architecture standards.
- **Inputs → Output:** `PRDs`, `Bugs`, `Architecture Standards` → `Stories`.

### Jira (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Jira.
- **Inputs → Output:** Boundary used by `Jira Push`.

### Jira Push (`llm` — Starter)
- **Responsibility:** Sync planned engineering stories and triaged bugs out to Jira.
- **Inputs → Output:** `Stories`, `Bugs` → `Jira`.

### Engineering Manager (`llm` — Starter)
- **Responsibility:** Hand off approved implementation stories to external coding tools (`Cursor`, `Claude`, etc.) using materialized best-practice templates for the target tool.
- **Inputs → Output:** `Stories` → `Cursor`.

### Cursor (`python_connector` — Starter)
- **Responsibility:** Provide boundary/MCP access for dispatching coding tasks to Cursor.
- **Inputs → Output:** Receives work from `Engineering Manager`.

### GitHub (`python_connector` — Starter)
- **Responsibility:** Provide boundary/MCP access to GitHub so shipped code changes trigger documentation and release-note updates.
- **Inputs → Output:** GitHub → `Documentarian`, `Release Notes`.

### Release Notes (`llm` — Starter)
- **Responsibility:** Generate customer- and staff-facing release notes from merged changes in GitHub using current positioning and tone.
- **Inputs → Output:** `GitHub`, `Positioning & Tone` → `Release Notes`.

---

## Operations

### Zoom Pull (`python_connector` — Starter)
- **Responsibility:** Ingest internal meeting transcripts from Zoom.
- **Inputs → Output:** Zoom → `Meeting Transcripts`.

### Agent Supervisor (`specialist` — Starter, platform singleton)
- **Identity:** `slug = 'agent-supervisor'`, `handler_ref = 'specialist.agent_supervisor'`, seeded in **Operations**; **not** creatable via the Node Creation Wizard; **non-deletable** (REST, MCP, and UI).
- **Responsibility:** Omnipotent org supervision—Tier A (0-token) SME and runtime flag lifecycle plus Tier B omniscient LLM audits for churn/commitment/drift/renewal/execution risks (full catalog in change `26_12_16_supervisor`).
- **Inputs → Output:** **No explicit graph edges** (omniscient read of watched contexts, guidance, CRM projections, nodes, runs, and open flags) → deduplicated **`node_flags`** (`[SME …]`, `[Runtime]`, and semantic concerns) on affected nodes; surfaces on each node’s **Flags** tab, the left-nav **Red Flags** view (`RedFlagsView`), and **For Humans** where applicable; Tier B usage meters to `usage_events` with `metadata.category = 'supervision'`.
- **`NodeDrawer` guardrails:** **Delete node** hidden; **`Configure`** read-only platform status; **`Connections`** read-only omniscient supervision notice (no input/output wiring UI); **`Status`** enabled with **Run now** / **Stop** like other agents; explicit wiring to or from this node is rejected by API.
- **Automatic flag lifecycle (Tier A):**
  - **`[SME …]`:** Open on `worried` / `terrified` commit (MCP `force: true` or REST mutations); auto-address when a later commit on the same node is `solid`, `good`, or `neutral`.
  - **`[Runtime]`:** Open on `failed` or `blocked_upstream` runs; auto-address when a subsequent run on that agent `succeeded`.
