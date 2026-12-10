# AIOrg Product Requirements

## Organizational graph

The organizational graph is the primary way to explore the organization in AIOrg and a core product differentiator. It lets users see how their organization connects, including which contexts agents use and where their work flows next. The application also has a left-hand navigation menu.

- Contexts and specialist agents appear as first-class nodes on the same graph.
- Selecting a specialist node opens the editor for that specialist. Selecting a context opens the editor for that context.
- Users edit a node's connections in that node's editor. The editor presents the connection changes that the node supports. Some nodes may allow fewer changes than others.
- The inbound SDR illustrates the model. A visitor starts a live session from an embed, the specialist uses enablement context, and the resulting transcript becomes available for downstream work. A/B variants belong to the same specialist node.
- See `docs/prd/nodes.md` for the roles, responsibilities, inputs/outputs, and boundaries of each starter-graph agent and connector.

### Human enablement and automation boundaries

AIOrg's job is to enable people to the maximum degree possible while removing quotidian work—not to automate workflows whose commercial, technical, or implementation judgment varies sharply across companies.

- **Automate drudgery and signal flow:** Transcript capture, CRM operational hygiene, ticket triage/escalations, customer-reported bug triage, handoff summaries, enablement updates, product documentation, release notes, and first-pass support drafts.
- **Keep judgment and bespoke work human-owned:** AE discovery/demos/closing, outbound strategy/sequences, technical SE qualification/demos, proposals and commercial quoting/CPQ, onboarding execution, QBR decks, pricing decisions, marketing campaigns/content, and company-specific executive packs (`Weekly Business Review`, `Company Metrics`) stay with humans—supported by context, deterministic reports, and the **AIOrg MCP Server** (`docs/prd/mcp.md`) for working in external AI tools like Claude.
- **Steer agents through guidance:** Human-owned `guidance` contexts (such as `Product Strategy`, `Positioning & Tone`, `Architecture Standards`, `Account Manager Guidance`, and `Pricing & Packaging`) direct downstream agents; agents surface evidence to inform them rather than mutating them directly.

### How work moves through the organization

1. **Bring in outside signals.** Input nodes are a kind of specialist node. They bring conversations, tickets, and other external signals into the graph. Examples include conversations from AIOrg's SDR, Gong calls, Google Meet meetings, and Zendesk tickets.
2. **Turn signals into shared context.** General-purpose agent nodes distill upstream contexts into focused downstream contexts. Product insights feed PRDs; customer issues and escalations feed prioritized `Bugs`. Insights about objections inform product marketing, producing objection-handling guidance for the SDR and sales team.
3. **Propose work via PRDs and Bugs.** **PRDs are the proposed work**—their priority and status gate readiness to be turned into `Stories` (or surface in **For Humans** for approval), without maintaining a separate Roadmap or Proposed Work layer. Customer-reported `Bugs` follow the same path into engineering.
4. **Hand off engineering work.** AIOrg plugs into existing external AI coding tools (such as Cursor, Claude, or ChatGPT coding tools) rather than reinventing the dev/QA cycle—assuming bugs enter from customer issues rather than internal QA tracking. A Git connector identifies the target repository (e.g., GitHub or GitLab). The handoff and where repository settings belong are open.
5. **Feed changes back into the organization.** Merged Git pull requests (and optionally deploy signals later) close the feedback loop, triggering updates to `Product Documentation`, `Release Notes`, sales enablement, and support agents. The execution graph must remain acyclic while allowing feedback over time. The rules that prevent automatic retriggering loops are open.

### Work for humans

A proposed **For Humans** item in the left-hand menu gathers work that needs human attention from across the graph. Role-based access determines which items each person can see and which nodes they can edit.

### Reports

A **Reports** section in the left-hand menu surfaces operational views built from deterministic SQL over typed specialist projections (`crm_accounts`, `crm_opportunities`, `context_entity_links`, `context_versions`) rather than agent-owned dashboard nodes on the organizational graph. Lightweight LLM narrative may accompany the numbers for risk callouts or evidence synthesis without owning the math.

- **Pipeline Forecast:** Rollups by stage, close date, owner, weighted value, and slipped-deal diffs, with optional LLM callouts on unaddressed blockers and call risk.
- **Upcoming Renewals:** Customer accounts grouped by 30/60/90-day renewal window with ARR, health, open expansion opportunities, and linked product gaps or pain points.
- **Revenue Impact by Gap / Pain:** Deterministic ARR-at-risk and weighted-pipeline rollups linked to `Product Gaps` and `CX Pain Points`.
- **Account Health:** Account health and relationship status paired with open `Customer Issues` (and account-level usage trends once Customer metering ships), with an optional short LLM summary of why health moved.
- **Pricing Insights:** Combines opportunity outcomes (win rate, deal size, cycle time) with call-extracted pricing sensitivity signals (anchors, discount friction, packaging objections, lack of pushback) to surface evidence-backed pricing adjustments for humans to apply to `Pricing & Packaging` guidance.

## Metering and billing

Metering has two product use cases to define after the graph discussion.

- **AIOrg usage and billing.** Define how AIOrg measures its own usage, how external vendors and Langfuse contribute, and what users see about usage and billing in the application.
- **Customer metering.** Define how customers can use AIOrg's metering capabilities for their own usage via segmented metering streams. Account-level product usage (catching silent churn and quiet expansion) belongs here rather than in standalone product-analytics connectors, rolling directly into `Account Updater`, `Account Manager Assistant`, and the `Account Health` and `Upcoming Renewals` reports.
