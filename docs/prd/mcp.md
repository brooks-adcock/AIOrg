# AIOrg MCP Server

Product requirements seed for exposing AIOrg's organizational graph, contexts, CRM state, and reports to external AI tools (Claude, ChatGPT, Cursor, etc.) via Model Context Protocol.

## Why

Bespoke human work—AE discovery/deal prep, proposals, technical SE prep, outbound personalization, QBR decks, onboarding plans, marketing campaigns/case studies/launch plans, security questionnaires, and company-specific executive packs (`Weekly Business Review`, `Company Metrics`)—varies too much across SaaS companies to automate with rigid graph agents. Instead of building specialized drafting or dashboard nodes for every edge case, AIOrg exposes its curated, versioned context and deterministic reports over MCP so humans work in their preferred AI tool with live organizational memory.

## Core capabilities (read-first)

- **Context & guidance lookup:** Read current versions (and provenance/history) of documents, guidance (`Pricing & Packaging`, `Positioning & Tone`, `Product Strategy`, `Account Manager Guidance`), `Battlecards`, `Objection Handling`, `Product Documentation`, and `Closed-Won Handoffs`.
- **Account & deal context:** Query `Accounts`, `Opportunities`, `Contacts`, linked `Product Gaps` / `CX Pain Points`, and relevant call transcripts from `Account & Prospect Conversations` and `Customer Issues`.
- **Deterministic reports:** Query structured rollups (Pipeline Forecast, Upcoming Renewals, Revenue Impact by Gap/Pain, Account Health, Pricing Insights) so external assistants cite exact numbers rather than re-estimating them.

## Security & write boundaries

- **Tenant isolation & RBAC:** Every MCP session authenticates as a tenant user and enforces the same Postgres RLS and role-based access rules as the web app (e.g. restricting sensitive deals, transcripts, or guidance by role).
- **Read-first by default:** Initial scope is read-only context retrieval to maximize human enablement safely.
- **Future write-back guardrails:** Any eventual write tools (e.g. logging a note or saving a drafted artifact back to a collection) must go through the standard versioned commit path with human attribution, respect Salesforce commercial field locks, and never silently mutate human-owned `guidance` contexts.

## Open questions (to revisit)

- **Auth flow:** OAuth 2.1 / PKCE (standard remote MCP auth) vs. scoped personal access tokens, aligned with Auth0 when tenant auth lands.
- **Tool granularity:** Coarse high-signal tools (e.g. `get_account_brief`, `search_calls`, `get_pricing_guidance`) vs. generic context/collection read tools—or both.
- **Usage metering:** How MCP tool calls and retrieval volume record into `usage_events`.
- **Write-back use cases:** Which human outputs (if any) are worth saving back into AIOrg so downstream agents learn from them (e.g. finalized proposals or QBR summaries).
