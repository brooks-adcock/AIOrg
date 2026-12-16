# Plan — `26_12_16_mcp`

**Goal:** Provide auth-scoped MCP access (`/mcp`) with Tier 2 OAuth 2.1 + PKCE auto-discovery, Personal API Keys (`aiorg_pat_...`), and a 3-tab `Users & Access` control surface (`Groups & Permissions` | `MCP Access` | `API & Docs`), and reuse that shared 12-tool MCP layer to power a Cursor-style docked right-sidebar chatbot in `services/ui` that executes authorized product actions and answers multi-hop organizational questions.

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify the implementation.

---

## Phase 1 — Schema, OAuth 2.1 + PKCE, Personal API Keys & Tenant Access Policies

### Step 1A (Impl Delegee) — Database Migration & Token/OAuth/Policy Backend
**What:** Add idempotent migration `010_mcp_api_access_and_chat.sql` (tenant `mcp_policy`/`api_policy`, `mcp_oauth_clients`, `mcp_oauth_codes`, `mcp_oauth_grants`, `api_keys`, `chat_threads`, `chat_messages`, and `usage_events` source types) and wire it into `services/db/Dockerfile.dev` (plus apply via `psql` to any existing local Postgres volume); add `PUBLIC_UI_BASE_URL` to `devops/local/.env` and `services/docker-compose.dev.yml`; implement OAuth 2.1 + PKCE discovery/registration/browser-authorize redirect (`GET /v1/oauth/authorize` → `${PUBLIC_UI_BASE_URL}/?oauth_authorize=1&...`)/consent/token (`authorization_code` + `refresh_token`) endpoints, `aiorg_pat_...` Personal API Keys, REST write-blocking for `read_only` tokens in `get_auth_context` (exempting `POST /mcp`), CORS `expose_headers=["WWW-Authenticate", "Mcp-Session-Id"]`, and tenant policy enforcement in `aiorg/access_tokens.py`, `aiorg/auth.py`, `handlers/access_tokens.py`, and `app.py`.
**Why:** Establishes the database schema and complete OAuth 2.1 / PAT authentication and authorization foundation for external MCP clients, programmatic REST API callers, and chat persistence.
**Files:**
- `services/db/migrations/010_mcp_api_access_and_chat.sql` (create)
- `services/db/Dockerfile.dev` (modify)
- `devops/local/.env` (modify)
- `services/docker-compose.dev.yml` (modify)
- `services/api/code/aiorg/access_tokens.py` (create)
- `services/api/code/aiorg/auth.py` (modify)
- `services/api/code/handlers/access_tokens.py` (create)
- `services/api/code/app.py` (modify)
**Test criteria:** Migration `010` applies cleanly both on fresh DB boot and against an existing Postgres volume; `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server` return valid RFC metadata; `GET /v1/oauth/authorize` redirects to `${PUBLIC_UI_BASE_URL}` with preserved query params; OAuth 2.1 PKCE `S256` flow issues `aiorg_mcp_...` access + refresh tokens and supports `grant_type=refresh_token`; `POST /v1/access/api-keys` issues `aiorg_pat_...` tokens; `get_auth_context` resolves both token types, enforces revocation, expiry, and `Disabled | Read-Only | Read & Write` tenant policies, and rejects mutating HTTP methods (`POST`/`PUT`/`PATCH`/`DELETE`) on `/v1/*` when `token_scope == "read_only"` while allowing `POST /mcp`; CORS exposes `WWW-Authenticate`. Do not write test files in this step.
**Depends on:** —
**Status:** 🔲

### Step 1B (Test Delegee) — Spec-Driven Unit & Integration Tests for OAuth 2.1, API Keys & Policies
**What:** Write `services/api/code/tests/test_mcp_and_api_auth.py` directly from the Phase 1 spec to verify OAuth 2.1 + PKCE discovery/registration/authorize redirect/consent/exchange/`refresh_token`, Personal API Key lifecycle, REST write-blocking for `read_only` PATs and `api_policy = 'read_only'`, RLS tenant isolation, role-scoped grant/key listing and revocation, CORS `WWW-Authenticate` header exposure, and 3-way tenant policy enforcement.
**Why:** Objectively verifies Step 1A against the spec without trusting the implementation delegee's self-testing.
**Files:**
- `services/api/code/tests/test_mcp_and_api_auth.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_mcp_and_api_auth.py` passes and covers PKCE `S256` mismatch rejection, `grant_type=refresh_token` rotation and revocation checks, `read_only` vs `read_write` REST write blocking on `/v1/*`, tenant `disabled`/`read_only` policy ceilings, non-admin vs admin revocation, and cross-tenant isolation.
**Depends on:** Step 1A
**Status:** 🔲

---

## Phase 2 — RBAC Hardening, Shared 12-Tool Registry (with SME Assessments) & `/mcp` Server

### Step 2A (Impl Delegee) — CRM/Reports RBAC Hardening, Shared Graph Helper & MCP Read Tools (1–6)
**What:** Extract shared graph assembly into `aiorg/nodes.py` (`get_org_graph`), add 4-level RBAC enforcement and `GET /v1/crm/opportunities/{context_id}` to `aiorg/crm.py`, `handlers/crm.py`, `aiorg/reports.py`, and `handlers/reports.py`, and implement the 6 composable read/query tools (`get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`) in `services/api/code/aiorg/mcp_tools.py`.
**Why:** Closes the CRM/reports RBAC gaps identified in `./docs` and provides the 6 composable read primitives needed to answer arbitrary multi-hop organizational questions.
**Files:**
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/handlers/graph.py` (modify)
- `services/api/code/aiorg/crm.py` (modify)
- `services/api/code/handlers/crm.py` (modify)
- `services/api/code/aiorg/reports.py` (modify)
- `services/api/code/handlers/reports.py` (modify)
- `services/api/code/aiorg/mcp_tools.py` (create)
**Test criteria:** All 6 read tools execute against shared `aiorg/*` functions under the caller's `AuthContext`, redact or block `minimum`-permission nodes, support batch IDs/paths and `include` slices (`lineage`, `children`, `entity_links`), and enforce node/swimlane `view` permissions on CRM and report queries. Do not write test files in this step.
**Depends on:** Step 1A
**Status:** 🔲

### Step 2B (Impl Delegee) — MCP Write/Governance Tools (7–12), Template SME Gate & `/mcp` Endpoint
**What:** Implement the 6 write/governance tools (`mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`) in `services/api/code/aiorg/mcp_tools.py`—baking `node_templates` context and SME anti-practice evaluation (`advice: str`, `assessment: "solid" | "good" | "neutral" | "worried" | "terrified"`, holding `"worried"`/`"terrified"` changes as drafts unless `force: true`) into `mutate_agent` and `mutate_context`—and mount the stateless Streamable HTTP `/mcp` JSON-RPC 2.0 endpoint in `services/api/code/handlers/mcp.py` and `services/api/code/app.py`.
**Why:** Completes the 12-tool catalog with SME guardrails and exposes `/mcp` over Streamable HTTP with `usage_events` metering and scope/policy enforcement.
**Files:**
- `services/api/code/aiorg/mcp_tools.py` (modify)
- `services/api/code/handlers/mcp.py` (create)
- `services/api/code/app.py` (modify)
**Test criteria:** `POST /mcp` supports `initialize`, `ping`, `tools/list`, and `tools/call` for all 12 tools; returns `401` with `WWW-Authenticate` discovery header when unauthenticated; blocks tools 7–12 when `token_scope == 'read_only'` or `mcp_policy == 'read_only'`; returns `assessment` + `advice` on `mutate_agent`/`mutate_context` and gates `worried`/`terrified` mutations until `force: true`; and logs `usage_events` (`source_type = 'mcp_tool'`). Do not write test files in this step.
**Depends on:** Step 2A
**Status:** 🔲

### Step 2C (Test Delegee) — Spec-Driven Unit & Integration Tests for 12 MCP Tools, RBAC & SME Gate
**What:** Write `services/api/code/tests/test_mcp_tools_and_server.py` directly from the Phase 2 spec to test all 12 tools, `/mcp` Streamable HTTP JSON-RPC protocol, CRM/reports RBAC enforcement, `read_only` vs `read_write` token scopes, and `mutate_agent`/`mutate_context` SME `assessment` (`solid`..`terrified`) + `force: true` override behavior.
**Why:** Objectively verifies Steps 2A and 2B against the contract and invariants.
**Files:**
- `services/api/code/tests/test_mcp_tools_and_server.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_mcp_tools_and_server.py` passes and verifies every tool, RBAC level (`minimum | view | edit | admin`), Salesforce commercial field lock, human-only `guidance` invariant, SME `worried`/`terrified` draft hold vs `force: true` commit, and `usage_events` recording.
**Depends on:** Step 2B
**Status:** 🔲

---

## Phase 3 — Multi-Provider Tool-Calling LLM Layer & In-App Chat Backend

### Step 3A (Impl Delegee) — Multi-Provider Tool-Calling & Context Window Metadata in `aiorg/llm.py`
**What:** Extend `services/api/code/aiorg/llm.py` to add `context_window_tokens` on `ModelSpec` / `MODEL_CATALOG`, structured tool schemas (`LlmRequest.tools`), multi-turn tool-use/tool-result message encoding, and structured `tool_calls` + `thinking` output fields on `LlmResponse` across `AnthropicProvider`, `GeminiProvider`, `BedrockConverseProvider`, and `LocalDeterministicProvider` (including a predictable deterministic tool-calling + SME-triggering path for offline pytest and Playwright E2E runs without breaking existing `executor.py` or `coedit_agent` callers).
**Why:** Isolates the multi-provider LLM wire-format refactor into a focused step so the chat orchestrator can build cleanly on a verified tool-calling interface.
**Files:**
- `services/api/code/aiorg/llm.py` (modify)
**Test criteria:** Existing `test_llm_runtime.py` passes unchanged; `LlmProvider.invoke` supports tool definitions and multi-turn tool results across `direct` (Anthropic + Gemini), `bedrock`, and `local_deterministic`; every catalog model exposes `context_window_tokens`. Do not write test files in this step.
**Depends on:** Step 2B
**Status:** 🔲

### Step 3B (Impl Delegee) — Chat Orchestrator, Multi-Turn Threads, Typed Event Stream & Deterministic Draft Confirm
**What:** Create `services/api/code/aiorg/chat.py` and `services/api/code/handlers/chat.py` (mounted in `services/api/code/app.py`) implementing `GET/POST /v1/chat/threads`, `GET/DELETE /v1/chat/threads/{thread_id}`, `POST /v1/chat/threads/{thread_id}/messages` (SSE/NDJSON stream + JSON mode), and `POST /v1/chat/threads/{thread_id}/confirm-draft` (deterministic `force: true` commit or cancel of a staged `sme_draft_review` card directly against `call_mcp_tool` without LLM replay). Orchestrates `LlmProvider` over the 12 MCP tools in `aiorg/mcp_tools.py`, injects `ui_context` and `@`-referenced historical threads, emits ephemeral thinking/tool events, `ui_cards`, `ui_effects` (cache invalidation + navigation hints), and `usage_snapshot` (context window saturation % + new-chat recommendation), and records `usage_events` (`source_type = 'chat_turn'`).
**Why:** Powers the in-app chatbot using the exact same MCP tool layer as external clients while guaranteeing deterministic SME draft commits, multi-turn persistence, cross-chat references, context saturation tracking, and token billing.
**Files:**
- `services/api/code/aiorg/chat.py` (create)
- `services/api/code/handlers/chat.py` (create)
- `services/api/code/app.py` (modify)
**Test criteria:** `/v1/chat/threads*` persists multi-turn conversations under RLS, executes MCP tools under the caller's `AuthContext`, emits typed stream events (`thinking_delta`, `tool_call_start`, `tool_call_result`, `ui_card`, `text_delta`, `ui_effects`, `usage_snapshot`), generates a `sme_draft_review` quick-action card when a mutation returns `worried`/`terrified`, deterministically commits or cancels staged drafts via `POST /v1/chat/threads/{thread_id}/confirm-draft`, tracks `saturation_pct` and `recommend_new_chat`, supports `referenced_thread_ids`, and records `usage_events`. Do not write test files in this step.
**Depends on:** Step 3A
**Status:** 🔲

### Step 3C (Test Delegee) — Spec-Driven Unit & Integration Tests for Tool-Calling LLM Layer & Chat Backend
**What:** Write `services/api/code/tests/test_chat.py` directly from the Phase 3 spec to verify `aiorg/llm.py` multi-provider tool-calling/context-window contracts, thread CRUD, multi-turn tool-loop execution, `@`-referenced thread context injection, SSE/JSON typed stream events, deterministic `confirm-draft` (`worried`/`terrified` force commit + cancel), context saturation threshold recommendation, and `usage_events` billing entries.
**Why:** Objectively verifies Steps 3A and 3B against the spec.
**Files:**
- `services/api/code/tests/test_chat.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_chat.py` passes across both streaming and non-streaming modes, and `test_llm_runtime.py` passes with zero regressions.
**Depends on:** Step 3B
**Status:** 🔲

---

## Phase 4 — Frontend UI: 3-Tab `Users & Access` (`Groups & Permissions` | `MCP Access` | `API & Docs`) & OAuth Consent

### Step 4A (Impl Delegee) — 3-Tab `Users & Access` View, Role-Scoped Left Rail & OAuth Consent Dialog
**What:** Un-gate `Users & Access` in `services/ui/code/src/components/app-shell.tsx` so all users can access it; update `services/ui/code/src/components/access/users-access-view.tsx` with three role-scoped tabs (`Groups & Permissions` gating `GET /v1/rbac/groups` on `is_admin`, `MCP Access` with Connect Card + personal/org grants + admin 3-way policy toggle, and `API & Docs` with Personal API Keys + admin policy/audit controls + native shadcn interactive OpenAPI explorer fetched from `${apiBase}/openapi.json` and `/docs` launcher without adding npm dependencies); and create `services/ui/code/src/components/access/oauth-consent-dialog.tsx` (wired into `App.tsx` on `?oauth_authorize=1&...`) for the browser OAuth 2.1 consent prompt (`Read-Only` vs `Read & Write`).
**Why:** Delivers the locked 3-tab control surface for MCP OAuth connections, Personal API Keys (`aiorg_pat_...`), interactive OpenAPI documentation, and Tenant Admin policy/revocation controls cleanly under the repo's zero-literal token system.
**Files:**
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/components/access/users-access-view.tsx` (modify)
- `services/ui/code/src/components/access/oauth-consent-dialog.tsx` (create)
- `services/ui/code/src/App.tsx` (modify)
**Test criteria:** `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build` pass; `Users & Access` renders all 3 tabs for admins and non-admins (gating `GET /v1/rbac/groups`, admin policy toggles, and org-wide tables to admins); `API & Docs` renders the native OpenAPI explorer from `/openapi.json`; OAuth consent dialog handles `?oauth_authorize=1&...`, allows selecting `Read-Only` or `Read & Write`, and approves/denies back to `redirect_uri`. Do not write test files in this step.
**Depends on:** Step 1A, Step 2B
**Status:** 🔲

---

## Phase 5 — Frontend UI: Persistent Docked Right-Sidebar Agent Chat & UI Choreography

### Step 5A (Impl Delegee) — Docked Right-Sidebar Chatbot, Non-Modal Adjacent `NodeDrawer` & Live UI Sync
**What:** Extend `services/ui/code/src/components/ui/sheet.tsx` (`SheetContent` optional `showOverlay?: boolean`, default `true`) so `NodeDrawer` can render non-modally without backdrop/focus-trapping while chat is open; create `services/ui/code/src/components/chat/chat-sidebar.tsx` (with lightweight pure-React markdown rendering and zero new npm dependencies); and wire it into `services/ui/code/src/index.css`, `services/ui/code/src/components/app-shell.tsx`, `services/ui/code/src/components/graph/node-drawer.tsx`, and `services/ui/code/src/App.tsx` as a persistent docked right sidebar (toggled via header button or `⌘J`) that shrinks `<main>`, shifts non-modal `NodeDrawer` immediately to its left (`var(--chat-sidebar-width)`) when both are open, renders ephemeral auto-collapsing thinking/tool disclosures, shows context saturation with a `Start New Chat` action, supports `@`-referencing historical threads, renders inline `QuickActionCard` items (`Commit Anyway (Force)` wired to `POST /v1/chat/threads/{id}/confirm-draft` / `Open in Drawer` / `Cancel` / entity deep links), invalidates TanStack Query caches on tool mutations, and bumps a refresh signal so any already-open `NodeDrawer` refetches live.
**Why:** Delivers the primary conversational command and analysis interface across the entire app while ensuring simultaneous `NodeDrawer` + `ChatSidebar` usability, live detail refresh, and full compliance with token and layout constraints.
**Files:**
- `services/ui/code/src/index.css` (modify)
- `services/ui/code/src/components/ui/sheet.tsx` (modify)
- `services/ui/code/src/components/chat/chat-sidebar.tsx` (create)
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/components/graph/node-drawer.tsx` (modify)
- `services/ui/code/src/App.tsx` (modify)
**Test criteria:** `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build` pass; opening both `ChatSidebar` and `NodeDrawer` displays them side-by-side without overlap and allows clicking/typing in both panels without Radix focus trapping; thinking steps auto-collapse when answer text arrives; `Commit Anyway (Force)` calls `confirm-draft` and updates both the canvas/view caches and an already-open `NodeDrawer` live. Do not write test files in this step.
**Depends on:** Step 3B, Step 4A
**Status:** 🔲

---

## Phase 6 — Scripted Mock External MCP/API Usage, Playwright E2E Suite & Docs Sync

### Step 6A (Test Delegee) — Scripted External MCP Client + REST API Dogfood Harness
**What:** Create `scripts/test_mcp_and_api_client.py` and `services/api/code/tests/test_external_mcp_api_scripted.py` to simulate an external MCP client (OAuth 2.1 discovery → dynamic client registration → PKCE consent → token exchange + refresh → JSON-RPC `/mcp` tool calls) and an external REST script (`Bearer aiorg_pat_...` against `/v1/*` and `/mcp`), exercising read queries, `read_only` REST write rejection, SME-gated writes (`worried`/`terrified` draft hold + `force: true`), RBAC boundaries, tenant policy switches (`Disabled | Read-Only | Read & Write`), and grant/key revocation.
**Why:** Objectively tests end-to-end external MCP and API consumption via scripted mock clients as both a pytest suite and a dogfood CLI helper.
**Files:**
- `scripts/test_mcp_and_api_client.py` (create)
- `scripts/AGENTS.md` (modify)
- `services/api/code/tests/test_external_mcp_api_scripted.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_external_mcp_api_scripted.py` passes and `scripts/test_mcp_and_api_client.py` runs cleanly against the local stack.
**Depends on:** Step 3C
**Status:** 🔲

### Step 6B (Test Delegee) — Playwright E2E Suite for 3-Tab `Users & Access`, Scripted External MCP/API & Docked Chat
**What:** Write `services/ui/code/e2e/mcp-and-chat.spec.ts` from the spec to verify: (1) `Users & Access` 3-tab controls (`Groups & Permissions`, `MCP Access`, `API & Docs` including native OpenAPI explorer) for admin and non-admin roles (injecting `X-Dev-User-Id` / `X-Dev-Group-Slug` via `page.route` for non-admin coverage) plus the `?oauth_authorize=1` OAuth 2.1 consent flow and scripted external MCP/API client usage updating grant/key state; and (2) the docked right-sidebar chatbot (`⌘J`), non-overlapping and simultaneously interactive coexistence with non-modal `NodeDrawer`, ephemeral auto-collapsing thinking disclosures, inline `worried`/`terrified` SME quick-action card (`Commit Anyway (Force)` via `confirm-draft`), live TanStack Query + already-open `NodeDrawer` refresh on chat mutations, deterministic ≥ 80% context saturation warning + `New Chat` handoff, and `@`-referencing historical chats.
**Why:** Provides objective end-to-end browser verification of all UI and scripted external MCP/API flows.
**Files:**
- `services/ui/code/e2e/mcp-and-chat.spec.ts` (create)
**Test criteria:** `npx --prefix services/ui/code playwright test e2e/mcp-and-chat.spec.ts` (and full `npm --prefix services/ui/code run test:e2e`) passes with zero regressions in `node-wizard.spec.ts` and `highlighting.spec.ts`.
**Depends on:** Step 5A, Step 6A
**Status:** 🔲

### Step 6C (Impl Delegee) — Architecture, PRD & Decisions Documentation Sync
**What:** Update `docs/prd/mcp.md`, `docs/prd/prd.md`, `docs/architecture/api_contract.md`, `docs/architecture/auth.md`, `docs/architecture/data_architecture.md`, `docs/architecture/ui_framework.md`, and `docs/decisions.md` to record the shipped `/mcp`, OAuth 2.1, API keys, `/v1/chat/*`, and UI architecture.
**Why:** Keeps `./docs` authoritative and consistent with the implemented system.
**Files:**
- `docs/prd/mcp.md` (modify)
- `docs/prd/prd.md` (modify)
- `docs/architecture/api_contract.md` (modify)
- `docs/architecture/auth.md` (modify)
- `docs/architecture/data_architecture.md` (modify)
- `docs/architecture/ui_framework.md` (modify)
- `docs/decisions.md` (modify)
**Test criteria:** Documentation matches all new tables, endpoints, MCP tools, and UI components.
**Depends on:** Step 6B
**Status:** 🔲
