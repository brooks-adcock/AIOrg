# AIOrg MCP Server & API Access

Product requirements for exposing AIOrg's organizational graph, contexts, CRM state, and reports to external AI tools (Claude, ChatGPT, Cursor, etc.) via Model Context Protocol, and for first-party REST/API access—with the same auth-scoped **12-tool catalog** powering the in-app **AIOrg Assistant** (`ChatSidebar`).

## Why

Bespoke human work—AE discovery/deal prep, proposals, technical SE prep, outbound personalization, QBR decks, onboarding plans, marketing campaigns/case studies/launch plans, security questionnaires, and company-specific executive packs (`Weekly Business Review`, `Company Metrics`)—varies too much across SaaS companies to automate with rigid graph agents. Instead of building specialized drafting or dashboard nodes for every edge case, AIOrg exposes its curated, versioned context and deterministic reports over MCP and authenticated APIs so humans work in their preferred AI tool (or the docked in-app assistant) with live organizational memory.

## Server & execution boundary

- **In-process MCP in `services/api`:** Stateless **Streamable HTTP** on **`/mcp`** (`POST`, `GET`, `DELETE`) implementing MCP JSON-RPC 2.0 (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`). Unauthenticated requests return **`401`** with **`WWW-Authenticate: Bearer resource_metadata="..."`** for RFC 9728 discovery.
- **Shared domain layer:** MCP tools call shared Python functions in `aiorg/*.py` directly (not internal HTTP loopback to `/v1/*`). REST handlers and MCP share implementations (e.g. org graph assembly in `aiorg/nodes.py`).
- **In-app parity:** `POST /v1/chat/*` orchestration invokes the **exact same** tool dispatcher (`aiorg/mcp_tools.py`) as external MCP clients.

## Authentication & tenant policy

### Tier 2 OAuth 2.1 + PKCE (MCP clients)

Auto-discovery and token endpoints:

| Endpoint | Purpose |
|----------|---------|
| `GET /.well-known/oauth-protected-resource` | Protected-resource metadata |
| `GET /.well-known/oauth-authorization-server` | Authorization-server metadata |
| `POST /v1/oauth/register` | Dynamic client registration |
| `GET /v1/oauth/authorize` | Redirect to UI consent (`?oauth_authorize=1&…`) |
| `POST /v1/oauth/token` | `grant_type=authorization_code` and `grant_type=refresh_token` |

- **PKCE:** `code_challenge_method=S256` on authorization; verifier checked at token exchange.
- **Scopes:** `read_only` | `read_write`, bounded by user RBAC and tenant **`mcp_policy`** ceiling.
- **Tokens:** Bearer `aiorg_mcp_…` grants stored in `mcp_oauth_grants`; refresh rotation re-checks revocation and current tenant policy.

### Personal API Keys (`aiorg_pat_…`)

- Users create named keys with `read_only` | `read_write` scope and optional expiry via **`Users & Access` → `API & Docs`**.
- Keys authenticate **REST** (`/v1/*`) and **`/mcp`** alike.
- **REST read-only guard:** `read_only` keys reject mutating HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) on `/v1/*`; **`POST /mcp`** enforces scope per tool instead.

### Auth context (all channels)

`AuthContext` carries `token_scope` (`read_only` | `read_write`) and `auth_channel` (`session` | `mcp_oauth` | `api_key`). Tenant **`mcp_policy`** and **`api_policy`** each support **`disabled` | `read_only` | `read_write`**: `disabled` → `403`; `read_only` clamps effective scope even when the credential allows write.

## Users & Access control surface

**Users & Access** is visible to **all users** in the left rail (just above **Usage & Billing**), with content role-scoped by **`is_admin`**. Three tabs:

1. **`Groups & Permissions`:** Tenant Admins manage RBAC groups, swimlane/node permissions, invites, and Auth0 Enterprise SSO; non-admins see read-only **My Access**.
2. **`MCP Access`:** **Connect Card** (one-click **Connect in Cursor** deeplink + **Copy MCP URL** `/mcp`); personal active OAuth grants with **Revoke**; Tenant Admins set the **3-way tenant MCP policy** (`Disabled | Read-Only | Read & Write`) and manage org-wide OAuth grants.
3. **`API & Docs`:** Personal API Keys (create, scope, expiry, revoke); embedded native **OpenAPI explorer** from `${apiBase}/openapi.json` plus `/docs` and `/openapi.json` launchers (no extra npm deps); Tenant Admins set **3-way tenant API policy** and audit/revoke org-wide keys.

OAuth consent (browser) lets the user choose **Read-Only** or **Read & Write** within RBAC and tenant MCP policy.

## 12-tool composable catalog

| # | Tool | Class |
|---|------|-------|
| 1 | `get_org_graph` | Read |
| 2 | `search_contexts` | Read |
| 3 | `get_context` | Read |
| 4 | `get_agent` | Read |
| 5 | `query_crm` | Read |
| 6 | `get_report` | Read |
| 7 | `mutate_context` | Write / governance |
| 8 | `mutate_agent` | Write / governance |
| 9 | `mutate_crm` | Write / governance |
| 10 | `manage_flags` | Write / governance |
| 11 | `manage_access` | Write / governance |
| 12 | `manage_secrets` | Write / governance |

- **RBAC:** Same Postgres RLS and 4-level swimlane/node permissions as the web app (`minimum | view | edit | admin`); CRM reads require `view`, CRM writes require `edit` on the relevant collection or swimlane.
- **Read-only credentials:** Tools 7–12 raise permission errors when `token_scope == read_only`.
- **Metering:** Each tool invocation records **`usage_events`** with `source_type = 'mcp_tool'`.

### Template-backed SME advisor gate

`mutate_agent` and `mutate_context` load relevant **`node_templates`** and evaluate AIOrg SME rules. Every response includes:

- `advice: string`
- `assessment: "solid" | "good" | "neutral" | "worried" | "terrified"`

When `assessment` is **`worried`** or **`terrified`** and **`force` is not `true`**, the tool returns **`applied: false`** with a staged **`draft`** payload instead of committing. Pass **`force: true`** to commit despite the assessment.

Write mutations otherwise use the standard versioned commit path, human attribution, Salesforce commercial field locks, and never silently mutate human-owned **`guidance`** contexts.

## Core capabilities (read)

- **Context & guidance lookup:** Current versions (and provenance/history) of documents, guidance (`Pricing & Packaging`, `Positioning & Tone`, `Product Strategy`, `Account Manager Guidance`), battlecards, objection handling, product documentation, and closed-won handoffs.
- **Account & deal context:** `Accounts`, `Opportunities`, `Contacts`, linked product gaps / CX pain points, and relevant transcripts from conversations and customer issues.
- **Deterministic reports:** Pipeline Forecast, Upcoming Renewals, Revenue Impact by Gap/Pain, Account Health, Pricing Insights—exact SQL rollups, not LLM re-estimation.

## In-app AIOrg Assistant (shared tool layer)

A **Cursor-style docked right-sidebar** chatbot reuses the same 12-tool catalog:

- **Chrome:** Toggle from the app header or **`⌘J`**; persists across left-rail views; shrinks `<main>` rather than overlaying it.
- **Coexistence with `NodeDrawer`:** When both are open, the node drawer is **non-modal** (no overlay), shifted left by the chat column width so graph, drawer, and chat stay simultaneously interactive.
- **Turn API:** `GET/POST /v1/chat/threads`, `POST /v1/chat/threads/{id}/messages` (SSE/NDJSON or JSON), with `ui_context` (`active_view`, `selected_node_id`, `selected_node_type`) and `@`-referenced historical thread IDs.
- **Stream events:** `thinking_delta`, `tool_call_start`, `tool_call_result`, `text_delta`, `ui_card` (e.g. `sme_draft_review`, `entity_link`), `ui_effects` (`invalidate_keys`, `navigate`), `usage_snapshot` (context tokens, saturation %, cost).
- **UX:** Ephemeral thinking/tool steps auto-collapse to a one-line disclosure when the answer streams; context saturation meter at **≥ 80%** recommends **Start New Chat** with `@`-referenced context carried into the new thread.
- **SME drafts:** Inline cards offer **Commit Anyway (Force)** via deterministic **`POST /v1/chat/threads/{id}/confirm-draft`** (executes the staged tool call with `force: true` without LLM replay), **Open in Drawer**, **Cancel**, and entity deep links.
- **Persistence & billing:** `chat_threads` / `chat_messages` in Postgres; each turn records **`usage_events`** with `source_type = 'chat_turn'`.

## Security boundaries (summary)

- **Tenant isolation & RBAC** on every MCP, REST, and chat path.
- **Tenant policy knobs** (`mcp_policy`, `api_policy`) for org-wide read-only or disable.
- **Guidance** and Salesforce **commercial locks** unchanged from core product rules; write tools respect them.