# Approach — `26_12_16_mcp`

## Overview

Add a first-class, auth-scoped **AIOrg MCP Server** (`/mcp` over stateless Streamable HTTP inside `services/api`) paired with **Tier 2 OAuth 2.1 + PKCE auto-discovery**, **Personal API Keys (`aiorg_pat_...`)**, a **3-tab `Users & Access` control surface** (`Groups & Permissions` | `MCP Access` | `API & Docs`), and a **Cursor-style docked right-sidebar chatbot** (`/v1/chat/*` + `chat-sidebar.tsx`) that reuses the exact same 12-tool MCP layer to execute authorized product actions and answer multi-hop organizational questions.

## Delegation & Verification Rule (Hard Invariant)

Per the `delegate` skill and project quality rules:
1. **Implementation delegees never write their own tests.** Each implementation task is restricted to production application/migration files only.
2. **Independent spec-driven test delegees** write unit, integration, scripted external MCP/API client, and Playwright E2E tests directly from the specification and `api_contract.md` / `plan.md` acceptance criteria, providing objective verification of the implementation delegees' work.

## Where the Code Goes

### 1. Database Migration (`services/db/migrations/010_mcp_api_access_and_chat.sql` & `services/db/Dockerfile.dev`)
- Add `COPY migrations/010_mcp_api_access_and_chat.sql /docker-entrypoint-initdb.d/010_mcp_api_access_and_chat.sql` to `services/db/Dockerfile.dev`, and write idempotent DDL (`IF NOT EXISTS`, `CREATE OR REPLACE`) so migration `010` applies cleanly both on fresh DB boot and via `psql` against an existing local Postgres volume.
- **`tenants` policy columns:**
  - `mcp_policy text not null default 'read_write' check (mcp_policy in ('disabled', 'read_only', 'read_write'))`
  - `api_policy text not null default 'read_write' check (api_policy in ('disabled', 'read_only', 'read_write'))`
- **OAuth 2.1 + PKCE tables (RLS-enabled + `SECURITY DEFINER` token/code resolvers):**
  - `mcp_oauth_clients` (`id`, `client_id`, `client_name`, `redirect_uris`, `created_at`)
  - `mcp_oauth_codes` (`code_hash`, `tenant_id`, `client_id`, `user_id`, `group_slugs`, `scope` [`read_only` | `read_write`], `code_challenge`, `code_challenge_method`, `redirect_uri`, `expires_at`, `used_at`)
  - `mcp_oauth_grants` (`id`, `tenant_id`, `client_id`, `client_name`, `user_id`, `group_slugs`, `scope` [`read_only` | `read_write`], `access_token_hash`, `refresh_token_hash`, `masked_hint`, `last_used_at`, `expires_at`, `revoked_at`, `created_at`)
- **Personal API Keys (`api_keys`, RLS-enabled + `SECURITY DEFINER` token resolver):**
  - `api_keys` (`id`, `tenant_id`, `user_id`, `group_slugs`, `name`, `scope` [`read_only` | `read_write`], `token_hash`, `masked_hint`, `last_used_at`, `expires_at`, `revoked_at`, `created_at`)
- **In-App Chat tables (RLS-enabled):**
  - `chat_threads` (`id`, `tenant_id`, `user_id`, `title`, `model`, `context_tokens`, `context_window_tokens`, `total_input_tokens`, `total_output_tokens`, `total_cost_usd`, `summary`, `parent_thread_id`, `created_at`, `updated_at`)
  - `chat_messages` (`id`, `tenant_id`, `thread_id`, `role` [`user` | `assistant`], `content`, `thinking_steps` JSONB, `tool_calls` JSONB, `ui_cards` JSONB, `ui_effects` JSONB, `referenced_thread_ids` UUID[], `input_tokens`, `output_tokens`, `cost_usd`, `created_at`)
- **`usage_events` constraint extension:**
  - Extend `usage_events_source_type_check` to permit `'agent_run'`, `'agent_session'`, `'embedding'`, `'mcp_tool'`, `'chat_turn'`.

### 2. Auth, OAuth 2.1, API Keys & Access Management (`services/api/code/`, `devops/local/.env`, `services/docker-compose.dev.yml`)
- `devops/local/.env` & `services/docker-compose.dev.yml` (modify):
  - Add `PUBLIC_UI_BASE_URL=http://localhost:3000` to `devops/local/.env` and pass `PUBLIC_UI_BASE_URL=${PUBLIC_UI_BASE_URL:-http://localhost:3000}` into `services/api`.
- `services/api/code/aiorg/access_tokens.py` (create):
  - Domain functions for tenant policy read/update (`get_access_policies`, `update_access_policies`), OAuth 2.1 dynamic client registration, PKCE `S256` verification, authorization code issuance/exchange, refresh token rotation (`grant_type=refresh_token` re-checking revocation + current tenant `mcp_policy`), OAuth grant listing/revocation, and `aiorg_pat_...` Personal API Key creation/listing/revocation.
- `services/api/code/aiorg/auth.py` (modify):
  - Extend `AuthContext` with `token_scope: str = "read_write"` (`"read_only" | "read_write"`) and `auth_channel: str = "session"` (`"session" | "mcp_oauth" | "api_key"`).
  - Accept `request: Request` in `get_auth_context` so it resolves `Authorization: Bearer aiorg_mcp_...` (via `mcp_oauth_grants`) and `Authorization: Bearer aiorg_pat_...` (via `api_keys`), enforces expiration, revocation, and tenant `mcp_policy` / `api_policy` (`403 Forbidden` when `disabled`, or clamping effective `token_scope` to `read_only` when tenant policy is `read_only`), **and rejects mutating HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) on REST routes (`/v1/*`) when `token_scope == "read_only"`** while allowing `POST /mcp` to enforce scope per MCP tool.
- `services/api/code/handlers/access_tokens.py` (create) & `services/api/code/app.py` (modify):
  - `GET /.well-known/oauth-protected-resource` & `GET /.well-known/oauth-authorization-server`
  - `POST /v1/oauth/register`, `GET /v1/oauth/authorize` (302 redirect to `${PUBLIC_UI_BASE_URL}/?oauth_authorize=1&...` preserving OAuth query parameters), `GET /v1/oauth/authorize-info`, `POST /v1/oauth/authorize`, `POST /v1/oauth/token` (`grant_type=authorization_code` + `grant_type=refresh_token`)
  - `GET /v1/access/policies`, `PATCH /v1/access/policies` (Tenant Admin)
  - `GET /v1/access/mcp/grants`, `DELETE /v1/access/mcp/grants/{grant_id}` (user revokes own; admin revokes any)
  - `GET /v1/access/api-keys`, `POST /v1/access/api-keys`, `DELETE /v1/access/api-keys/{key_id}` (user manages own; admin lists/revokes any)
  - Configure `CORSMiddleware` in `app.py` with `expose_headers=["WWW-Authenticate", "Mcp-Session-Id"]` for RFC 9728 browser MCP discovery.

### 3. RBAC Hardening, Shared 12-Tool Registry & `/mcp` Server (`services/api/code/`)
- `services/api/code/aiorg/nodes.py` & `services/api/code/handlers/graph.py` (modify):
  - Move graph assembly into `aiorg.nodes.get_org_graph(conn, *, auth)` so `GET /v1/graph` and MCP `get_org_graph` share one implementation.
- `services/api/code/aiorg/crm.py`, `services/api/code/handlers/crm.py`, `services/api/code/aiorg/reports.py`, `services/api/code/handlers/reports.py` (modify):
  - Enforce 4-level RBAC (`view` required for reads, `edit` for CRM writes) against the underlying `Accounts`/`Opportunities` collections or department swimlanes, and add `GET /v1/crm/opportunities/{context_id}`.
- `services/api/code/aiorg/mcp_tools.py` (create):
  - Defines the 12-tool schema catalog (`list_mcp_tools(auth)`) and dispatcher (`call_mcp_tool(conn, *, auth, name, arguments)`):
    - **Read/Query (1–6):** `get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`.
    - **Write/Governance (7–12):** `mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`.
  - **Template-backed SME advisor & gate:** `mutate_agent` and `mutate_context` load relevant `node_templates` and evaluate AIOrg SME rules, returning `assessment: "solid" | "good" | "neutral" | "worried" | "terrified"` and `advice: str`. When `assessment` is `"worried"` or `"terrified"` and `force` is not `true`, returns `applied: false` with a staged `draft` payload instead of committing.
  - Enforces `auth.token_scope == "read_only"` (`PermissionError` on tools 7–12) and logs tool invocations to `usage_events` (`source_type = 'mcp_tool'`).
- `services/api/code/handlers/mcp.py` (create):
  - Stateless Streamable HTTP `/mcp` endpoint (`POST /mcp`, `GET /mcp`, `DELETE /mcp`) implementing MCP JSON-RPC 2.0 (`initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`) and returning `401 Unauthorized` with `WWW-Authenticate: Bearer resource_metadata="..."` when unauthenticated.

### 4. Multi-Provider Tool-Calling LLM Layer & In-App Chat Orchestrator (`services/api/code/`)
- `services/api/code/aiorg/llm.py` (modify):
  - Add `context_window_tokens` to `ModelSpec` / `MODEL_CATALOG`, structured tool definitions (`LlmRequest.tools`), multi-turn tool-use/tool-result message support, and `tool_calls` + `thinking` fields on `LlmResponse`.
  - Wire structured tool-calling across `AnthropicProvider`, `GeminiProvider`, `BedrockConverseProvider`, and a deterministic tool-calling mode in `LocalDeterministicProvider` (capable of executing read tools, emitting SME-gated write tool calls, and respecting test prompts for offline pytest and E2E determinism).
- `services/api/code/aiorg/chat.py` (create) & `services/api/code/handlers/chat.py` (create):
  - Thread CRUD (`GET/POST /v1/chat/threads`, `GET/DELETE /v1/chat/threads/{thread_id}`).
  - Turn execution (`POST /v1/chat/threads/{thread_id}/messages`, supporting `stream: true` SSE/NDJSON and `stream: false` JSON):
    - Injects caller `ui_context` (`active_view`, `selected_node_id`, `selected_node_type`) and any `@`-referenced historical threads (`referenced_thread_ids`).
    - Runs multi-step tool loop against `aiorg/mcp_tools.py` via `LlmProvider`, emitting typed events: `thinking_delta`, `tool_call_start`, `tool_call_result`, `ui_card` (e.g. `sme_draft_review` when `mutate_agent`/`mutate_context` returns `worried`/`terrified`, `entity_link` cards), `text_delta`, `ui_effects` (`invalidate_keys`, `navigate`), and `usage_snapshot` (`context_tokens`, `context_window_tokens`, `saturation_pct`, `recommend_new_chat`, `cost_usd`).
    - Persists `chat_messages`, updates `chat_threads` token/saturation totals, and writes `usage_events` (`source_type = 'chat_turn'`).
  - Deterministic SME draft confirmation (`POST /v1/chat/threads/{thread_id}/confirm-draft`): directly executes a staged `sme_draft_review` card's exact tool call with `force: true` (or marks it cancelled) under the caller's `AuthContext` without asking the LLM to replay the payload, updating card status, persisting the result, and returning `ui_effects`.

### 5. Frontend UI (`services/ui/code/src/`)
- `services/ui/code/src/components/access/users-access-view.tsx` & `services/ui/code/src/components/access/oauth-consent-dialog.tsx`:
  - 3-tab `Users & Access` view (`Groups & Permissions` | `MCP Access` | `API & Docs`), visible to all users in `app-shell.tsx` and role-scoped by `is_admin` (gating `GET /v1/rbac/groups` and admin policy/org-table queries on `is_admin`).
  - `API & Docs` tab renders Personal API Keys + a native shadcn interactive OpenAPI explorer fetched from `${apiBase}/openapi.json` (plus direct `/docs` and `/openapi.json` launchers, adding zero npm dependencies).
  - OAuth 2.1 consent modal/screen triggered when an external MCP client redirects to the UI with `?oauth_authorize=1&...` query params.
- `services/ui/code/src/components/ui/sheet.tsx`, `services/ui/code/src/components/chat/chat-sidebar.tsx`, `services/ui/code/src/components/app-shell.tsx`, `services/ui/code/src/components/graph/node-drawer.tsx`, `services/ui/code/src/App.tsx`:
  - Docked right-hand `ChatSidebar` in `AppShell` (toggled via header button or `⌘J`) that shrinks `<main>` and renders lightweight markdown in pure React + design tokens (zero new npm dependencies).
  - Extend `SheetContent` in `sheet.tsx` with `showOverlay?: boolean` (default `true`). When both `ChatSidebar` and `NodeDrawer` are open, `NodeDrawer` renders non-modally (`modal={false}`, `showOverlay={false}`, `onInteractOutside={(e) => e.preventDefault()}`) shifted left by `var(--chat-sidebar-width)` so both panels are simultaneously interactive without overlap or focus trapping.
  - Wire a refresh signal (`refreshNonce` / cache subscription) from `App.tsx` into `NodeDrawer` so `ui_effects.invalidate_keys` refreshes both TanStack Query views and any already-open `NodeDrawer` live.
  - Ephemeral thinking/tool steps auto-collapse into a 1-line summary disclosure on reply; context saturation meter prompts `Start New Chat` when ≥ 80%; `@`-button references historical threads; inline `QuickActionCard` renders `Commit Anyway (Force)` (calling `POST /v1/chat/threads/{id}/confirm-draft`) / `Open in Drawer` / `Cancel` and clickable entity deep links; `ui_effects` invalidates TanStack Query caches and navigates views/drawers.
