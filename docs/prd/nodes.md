# Starter Graph Agents & Connectors

Roles, responsibilities, inputs/outputs, and boundaries for each agent and connector in AIOrg's starter org graph.

## Guiding boundaries

- **Enable humans, remove drudgery:** Agents handle signal capture, synthesis, CRM hygiene, triage, and first-pass drafts. Bespoke commercial, technical, and implementation judgment stays with humans.
- **Guidance is human-owned:** Contexts such as `Product Strategy`, `Positioning & Tone`, `Architecture Standards`, `Account Manager Guidance`, and `Pricing & Packaging` steer agents; agents may surface evidence or reports to inform them, never silently rewrite them.
- **No agent-owned dashboards:** Core deterministic rollups (Pipeline Forecast, Upcoming Renewals, Revenue Impact, Account Health, Pricing Insights) live in the **Reports** menu as SQL over typed projections; company-specific executive packs (`Weekly Business Review`, `Company Metrics`) consume AIOrg signals via MCP rather than dedicated graph agents.
- **PRDs are the proposed work:** Priority and status on `PRDs` determine readiness to move into `Engineering Planning` (`Stories`), eliminating separate `Roadmap` or `Proposed Work` nodes.
- **Plug into external dev/QA loops:** AIOrg does not reinvent coding, QA, or incident response; customer-reported defects enter via `Bug Triage` → `Bugs`, external AI coding tools handle implementation/QA, and merged `GitHub` PRs (and optionally deploy signals later) close the feedback loop back to `Product Documentation` and `Release Notes`.
- **Intentionally delegated to humans (no starter agent):** Account Executive (discovery, demos, closing), Outbound SDR / sequences, Sales Engineer, Proposals / CPQ, Onboarding Manager, Renewal Manager, QBR decks, marketing campaigns/content/case studies/launch plans, QA planning, incident response, and legal/contract review. Humans pull live AIOrg context into Claude or other external tools via the **AIOrg MCP Server** (`docs/prd/mcp.md`).

## Node kinds

- **`specialist`**: Platform-authored interactive or domain-specialized agent (e.g., live video/chat embeds, planning/coding handoffs).
- **`llm`**: General-purpose distillation or drafting agent transforming upstream contexts into a downstream context or external update.
- **`python_connector`**: Boundary integration syncing external systems in or providing MCP access.

Status tags: **Starter** = seeded in the starter org graph today; **Planned (Wave 2)** = next additions from `docs/prd/2026-12-10_node_gaps.md`.

---

## Sales

### Inbound SDR (`specialist` — Starter, live)
- **Responsibility:** Conduct live embedded qualification conversations (with built-in A/B prompt/methodology variants such as SPICED vs. BANT) and record the call transcript.
- **Inputs → Output:** `SDR Enablement` → `Account & Prospect Conversations`.
- **Boundary:** Never invents pricing or commitments outside `SDR Enablement`; hands qualified leads to a human AE.

### Gong Sync (`python_connector` — Starter)
- **Responsibility:** Ingest external prospect and customer call transcripts from Gong into the shared conversation corpus.
- **Inputs → Output:** Gong → `Account & Prospect Conversations`.

### Zoom Sync (`python_connector` — Starter)
- **Responsibility:** Ingest internal meeting transcripts from Zoom.
- **Inputs → Output:** Zoom → `Meeting Transcripts`.

### SDR Enablement (`llm` — Starter)
- **Responsibility:** Keep inbound SDR talking points, product facts, pricing, and objection guidance current as product docs and messaging evolve.
- **Inputs → Output:** `Product Documentation`, `Positioning & Tone`, `Objection Handling`, `Pricing & Packaging` → `SDR Enablement`.

### AE Enablement (`llm` — Starter)
- **Responsibility:** Maintain talk tracks, competitive framing, and pricing context for human AEs.
- **Inputs → Output:** `Product Documentation`, `Positioning & Tone`, `Battlecards`, `Objection Handling`, `Pricing & Packaging` → `AE Enablement`.

### Account Updater (`llm` — Starter)
- **Responsibility:** Extract account-level relationship status, health score, next steps, and narrative summaries from calls and support issues so humans do not manually log notes (product usage signals fold in later via Customer metering).
- **Inputs → Output:** `Account & Prospect Conversations`, `Customer Issues` (later: + Customer metering rollups) → `Accounts`.
- **Boundary:** Updates operational fields only when Salesforce is connected; commercial fields remain Salesforce-authoritative.

### Opportunity Updater (`llm` — Starter)
- **Responsibility:** Keep deal qualification state, blockers, and next steps current from call transcripts and account context.
- **Inputs → Output:** `Account & Prospect Conversations`, `Accounts` → `Opportunities`.
- **Boundary:** Operational fields only when Salesforce is connected; stage, amount, close date, and closed/won status remain Salesforce-authoritative.

### Salesforce (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Salesforce for inbound sync and outbound updates.
- **Inputs → Output:** Bidirectional boundary used by `Salesforce Sync`, `Salesforce Account Updater`, and `Salesforce Opportunity Updater`.

### Salesforce Sync (`python_connector` — Starter)
- **Responsibility:** Pull authoritative commercial account and opportunity fields from Salesforce into AIOrg CRM specialist contexts without overwriting AIOrg operational narrative.
- **Inputs → Output:** `Salesforce` → `Accounts`, `Opportunities`.

### Salesforce Account Updater (`llm` — Starter)
- **Responsibility:** Mirror AIOrg-owned operational account context back into Salesforce while avoiding sync loops on commercial-only commits.
- **Inputs → Output:** `Accounts` → `Salesforce`.

### Salesforce Opportunity Updater (`llm` — Starter)
- **Responsibility:** Mirror AIOrg-owned operational opportunity context (qualification, blockers, next steps) back into Salesforce.
- **Inputs → Output:** `Opportunities` → `Salesforce`.

### Account Manager Assistant (`llm` — Starter)
- **Responsibility:** Review account state, recent calls, and human-authored guidance to queue concrete follow-ups, outreach, and QBR actions.
- **Inputs → Output:** `Accounts`, `Account & Prospect Conversations`, `Account Manager Guidance` → `Account Actions`.
- **Boundary:** Queues recommended actions for human execution rather than running autonomous customer communications.

### Handoff Writer (`llm` — Starter)
- **Responsibility:** Distill won opportunities, account history, and sales calls into structured sales-to-CS handoff briefs so CS starts with full context.
- **Inputs → Output:** `Opportunities`, `Accounts`, `Account & Prospect Conversations` → `Closed-Won Handoffs`.
- **Boundary:** Replaces manual handoff doc writing; ongoing implementation/onboarding execution stays human-owned.

---

## Marketing

### Competitive Researcher (`specialist` — Starter)
- **Responsibility:** Track and compare competitors against AIOrg's product capabilities and strategic direction.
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
- **Inputs → Output:** Boundary used by `Zendesk Sync` and `Zendesk Updater`.

### Zendesk Sync (`llm` — Starter)
- **Responsibility:** Pull incoming support tickets from Zendesk into the shared `Customer Issues` collection.
- **Inputs → Output:** `Zendesk` → `Customer Issues`.

### In-App AI Support (`specialist` — Starter)
- **Responsibility:** Answer customer questions directly inside the product using current documentation and log unresolved or notable issues.
- **Inputs → Output:** `Product Documentation` → `Customer Issues`.

### CX Evangelist (`llm` — Starter)
- **Responsibility:** Synthesize customer calls and support tickets into a ranked view of recurring existing-customer pain points.
- **Inputs → Output:** `Account & Prospect Conversations`, `Customer Issues` → `CX Pain Points`.

### Support Agent (`specialist` — Starter)
- **Responsibility:** Draft suggested support replies and internal troubleshooting notes for incoming tickets using product docs so human agents start from a grounded draft.
- **Inputs → Output:** `Customer Issues`, `Product Documentation` → draft replies / internal notes (via `Zendesk Updater`).
- **Boundary:** Human-enablement drafting for support tickets (distinct from `In-App AI Support`); does not send unreviewed customer replies.

### Zendesk Updater (`llm` — Starter)
- **Responsibility:** Write drafted replies, internal notes, and ticket status updates back into Zendesk.
- **Inputs → Output:** `Support Agent` outputs → `Zendesk`.

### Escalation Router (`llm` — Starter)
- **Responsibility:** Separate Tier-1 noise from confirmed defects and urgent account issues, routing escalations to engineering or a human owner.
- **Inputs → Output:** `Customer Issues` → `Escalations` (surfaces in **For Humans**).

---

## Product

### Product Researcher (`llm` — Starter)
- **Responsibility:** Identify product gaps and win/loss drivers from calls and link them to affected accounts and open opportunities for deterministic revenue-impact tracking.
- **Inputs → Output:** `Account & Prospect Conversations`, `Accounts`, `Opportunities` → `Product Gaps`.

### Product Manager (`llm` — Starter)
- **Responsibility:** Draft prioritized `PRDs` grounded in customer pain points, revenue-linked product gaps, competitive context, and human-authored strategy. `PRDs` serve directly as proposed work—their priority and status gate readiness for engineering.
- **Inputs → Output:** `Product Gaps`, `CX Pain Points`, `Competitive Intelligence`, `Product Strategy` → `PRDs`.
- **Boundary:** Proposes requirements with priority/status for human approval rather than unilaterally committing work.

### Documentarian (`llm` — Starter)
- **Responsibility:** Keep product documentation accurate as code changes ship in GitHub, matching company positioning and tone.
- **Inputs → Output:** `GitHub`, `Positioning & Tone` → `Product Documentation`.

### Notion (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Notion.
- **Inputs → Output:** Boundary used by `Notion Updater`.

### Notion Updater (`llm` — Starter)
- **Responsibility:** Mirror updated `Product Documentation` out to Notion for teams reading docs there.
- **Inputs → Output:** `Product Documentation` → `Notion`.

---

## Engineering

### Bug Triage (`llm` — Starter)
- **Responsibility:** Deduplicate and prioritize confirmed customer-reported product defects from `Escalations` and `Customer Issues`, linking affected `Accounts` for revenue impact.
- **Inputs → Output:** `Escalations`, `Customer Issues`, `Accounts` → `Bugs`.
- **Boundary:** Handles customer-reported defects only; internal dev/QA bug loops remain inside external coding/QA tools.

### Engineering Planning (`specialist` — Starter)
- **Responsibility:** Break ready `PRDs` and prioritized `Bugs` into actionable implementation stories that follow the team's architecture standards.
- **Inputs → Output:** `PRDs`, `Bugs`, `Architecture Standards` → `Stories`.

### Jira (`python_connector` — Starter)
- **Responsibility:** Provide authenticated boundary/MCP access to Jira.
- **Inputs → Output:** Boundary used by `Jira Updater`.

### Jira Updater (`llm` — Starter)
- **Responsibility:** Sync planned engineering stories and triaged bugs out to Jira.
- **Inputs → Output:** `Stories`, `Bugs` → `Jira`.

### Engineering Manager (`specialist` — Starter)
- **Responsibility:** Hand off approved implementation stories to external coding tools (`Cursor`).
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

### Agent Supervisor (`specialist` — Starter)
- **Responsibility:** Review internal meeting transcripts and flag drift from company direction or strategy for human attention.
- **Inputs → Output:** `Meeting Transcripts` → flags/alerts (surfaces in **Red Flags** / **For Humans**).
