# Distillation: `26_12_16_mcp`

**Branch:** `26_12_16_mcp`  
**Created:** `2026-12-16`  
**Audience:** Implementers building (1) **AIOrg MCP Server** as a tenant-facing product surface and (2) an **in-app side-panel chatbot** that reuses the same auth-scoped tool layer to act on the product and answer questions about graph context, CRM, reports, and causal lineage.

Read `docs/decisions.md` for settled directional choices; do not reopen them without new evidence.

---

## 1. Change objectives

| Goal | Summary |
|------|---------|
| **MCP as product** | Expose versioned organizational memory, CRM specialist projections, deterministic reports, and (eventually) guarded writes to external MCP clients (Claude, ChatGPT, Cursor, etc.) with **same tenant isolation and 4-level RBAC** as the web app. Seed: `docs/prd/mcp.md`. |
| **In-app chatbot** | Persistent UI beside the SPA (`services/ui`) that is the **primary command surface**: natural-language **read** (context, lineage, CRM health, report math) and **write** (auth-scoped product actions via the same tool implementations MCP uses). Not a separate ad-hoc API client. |

**Non-goals (for this distillation):** Executing third-party connector MCP tools inside customer SaaS sandboxes (Jira/Zendesk live tool calls) — those remain `python_connector` graph nodes. This change is **AIOrg → user/agent** MCP, not replacing connector handlers.

**Terminology:** In docs and graph UX, “MCP” also names **outbound integration hubs** (`python_connector` nodes wired via `agent_version_outputs.target_agent_id`). Do not confuse **product MCP server** (this change) with **connector boundary nodes**.

---

## 2. Product vision & organizational graph

### 2.1 What AIOrg is optimizing for

- **Automate drudgery and signal flow** on the org graph (transcripts → ears → synthesis → CRM hygiene → engineering handoffs).
- **Keep commercial/technical judgment with humans** (AE work, proposals, outbound, QBRs, campaigns). Those humans need **live organizational memory** in external AI tools — hence **read-first MCP** (`docs/prd/mcp.md`, `docs/prd/nodes.md`).
- **No agent-owned dashboards:** Pipeline, renewals, revenue-by-gap, account health, pricing insights are **SQL reports** in the left nav, optionally narrated by LLM; executive packs consume signals via MCP instead of new graph nodes (`docs/prd/prd.md` Reports section).

### 2.2 Canvas node model (single spine)

Every canvas entity is either an **`agent`** row (`agents` + `agent_versions`) or a **`context`** row (`contexts` + `context_versions`):

| `executor_kind` / `node_kind` | Role |
|------------------------------|------|
| `llm` | Prompt + model + `allow_internet_access`; reactive/manual runs; materialized templates; co-edit via global chat agent. |
| `python_connector` | External boundary (often labeled “Provides MCP Access” in seed); `secret_ref`; Pull/Push; may be 1-node (`Gong Pull`, `Zoom Pull`, `Salesforce Pull`) or **2-node** `Connector ↔ Agent` pairs from the Node Creation Wizard. |
| `specialist` | Platform flavors only: **Tavus Conversation** (`Inbound SDR`, `In-App AI Support`), **Agent Supervisor** (read-only configure). |
| `document` | Single-writer living doc; Properties + Markdown Body. |
| `guidance` | Human-owned document with **`inputs = []`**; agents must not mutate via commit (`commit_document` rejects non-human actors). |
| `collection` | Multi-writer container; `collection_mode`: **`append_only`** (immutable event streams) or **`keyed`** (upsert by key/ID). |

**Shared UI:** Right-hand `Sheet` drawer — **`Configure | Status | Connections | Flags | Access`**; near-full-viewport `Dialog` for context expand (`docs/architecture/ui_framework.md`).

**RBAC on graph:** `minimum | view | edit | admin` per group on swimlane (`rbac_swimlane_permissions`) or node (`rbac_node_permissions`); **more specific wins**; union across groups = **max** level (`docs/architecture/auth.md`).

### 2.3 Data & lineage (what MCP/chat must expose)

- **Versioning:** Append-only `context_versions` + `version_sources` (+ `version_citations`); blobs in S3/MinIO as zstd snapshots keyed by `sha256` (`docs/architecture/data_architecture.md`, `docs/decisions.md`).
- **Properties + Markdown Body:** Serialized in blobs; CRM uses canonical JSON `commercial` / `operational` / `narrative` with Postgres projections (`crm_*` tables) when `schema_ref` is `specialist.crm_*`.
- **Specialist CRM contexts:** `Accounts`, `Opportunities`, `Contacts` keyed collections with **bidirectional Salesforce field ownership** — commercial fields locked when `commercial_source = 'salesforce'` (`docs/decisions.md`).
- **Entity links:** `context_entity_links` power deterministic **revenue impact** (ARR at risk, open/weighted pipeline) for gaps, pain points, bugs, etc.
- **Reports:** `services/api/code/aiorg/reports.py` — SQL over projections + links; five slugs wired in UI `reports-view.tsx`.

### 2.4 Starter graph flows relevant to MCP answers

Examples of questions the chatbot/MCP should answer with **evidence**, not guesswork:

- “How happy is &lt;customer&gt;?” → `crm_accounts` health/relationship + linked `Customer Issues` + recent **Account Call Notes** / transcripts (with `version_sources` / citations).
- “What gap gives the biggest SAM/ARR lift?” → `GET /v1/crm/revenue-impact` or report **`revenue-impact`** joined to `Product Gaps` collection items.
- “Why did this account health change?” → `context_versions` history on account child + upstream `version_sources` from `Account Updater` runs.

Persona **Ear** agents (`CX Ear`, `Product Ear`, `Account Ear`) write keyed **Call Notes** collections between raw `Account & Prospect Conversations` and downstream synthesis (`docs/decisions.md`, `docs/prd/nodes.md`).

### 2.5 `docs/prd/mcp.md` — product seed (requirements)

**Read-first capabilities:**

1. Context & guidance lookup (current version + provenance/history): docs, guidance (`Pricing & Packaging`, `Positioning & Tone`, …), battlecards, handoffs, product documentation.
2. Account & deal context: accounts, opportunities, contacts, linked gaps/pain, relevant transcripts/issues.
3. Deterministic reports: pipeline forecast, renewals, revenue impact, account health, pricing insights — **exact numbers**.

**Security:**

- Tenant isolation + RBAC identical to web app (Postgres RLS + permission resolution).
- Read-first initially; any write tools must use **versioned commit path**, human attribution, respect Salesforce commercial locks, never silently edit `guidance`.

**Open product questions from `docs/prd/mcp.md` — RESOLVED in `decision_log.md`:**

1. **Execution boundary:** In-process stateless Streamable HTTP (`/mcp`) inside `services/api`, calling shared Python functions in `aiorg/*.py` directly; `/v1/chat` invokes the exact same MCP tool layer.
2. **Tool granularity (12-Tool Composable Catalog):**
   - **Read/Query (6):** `get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`.
   - **Write/Governance (6):** `mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`.
3. **SME Templates & Anti-Practice Gate:** `mutate_agent` and `mutate_context` incorporate `node_templates` + AIOrg SME rules internally and return `advice: str` and `assessment: "solid" | "good" | "neutral" | "worried" | "terrified"`, holding `"worried"`/`"terrified"` changes as uncommitted drafts unless `force: true`.
4. **UI-Coupled Chat Choreography:** Chat turns receive the current user's UI state (`activeView`, selected `nodeId`) and return tool-mutation + entity metadata so the active browser session invalidates matching TanStack Query caches and deep-links to nodes, drawers, and views.
5. **UI Layout:** Persistent docked right sidebar in `AppShell` (header toggle + `⌘J`) across all views; `NodeDrawer` opens immediately to its left when both are open.
6. **Chat Stream & UX:** Shadcn-native typed-block stream (`chat_threads` + `chat_messages` in Postgres) with auto-collapsing thinking/tool disclosures, context-window saturation indicator + "start new chat" prompt, `@`-referencing historical chats, `usage_events` token billing, and inline quick-action `ui_cards`.
7. **External MCP & REST API Control Surface (3-Tab `Users & Access`: `Groups & Permissions` | `MCP Access` | `API & Docs`):**
   - `Users & Access` is visible to all users in the left rail and role-scoped by `is_admin`:
     1. **`Groups & Permissions`:** Full group/swimlane management for admins; read-only `My Access` summary for non-admins.
     2. **`MCP Access`:** Tier 2 OAuth 2.1 + PKCE auto-discovery (`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, dynamic client registration, PKCE consent screen with `Read-Only` vs `Read & Write`), **Connect Card** (1-click **Connect in Cursor** deeplink, **Copy MCP URL**), personal OAuth grants + **Revoke** for all users, and 3-way tenant MCP policy toggle (`Disabled | Read-Only | Read & Write`) + org-wide grants table for admins.
     3. **`API & Docs`:** Personal API Keys (`aiorg_pat_...` with `Read-Only` / `Read & Write` scope, expiry, and revoke) + embedded interactive OpenAPI explorer / `/docs` & `/openapi.json` launcher for all users, and 3-way tenant API policy toggle (`Disabled | Read-Only | Read & Write`) + org-wide API keys audit/revoke table for admins.

---

## 3. API contract vs implementation

Authoritative contract: `docs/architecture/api_contract.md`.  
Routers: `services/api/code/app.py` mounts `health`, `embed`, `graph`, `nodes`, `crm`, `reports`, `secrets`.

### 3.1 Implemented control-plane surface (RBAC-aware via `aiorg/nodes.py`)

These routes use `get_auth_context`, `db.connect(tenant_id=...)`, and **`require_permission` / effective_permission** on agents and contexts:

| Area | Routes | Notes |
|------|--------|-------|
| Health | `GET /healthz`, `GET /v1/health` | Public |
| Graph | `GET /v1/graph`, `PUT /v1/graph/positions`, `PUT /v1/graph/routes` | `minimum` for graph payload truncation |
| Agents | Full `/v1/agents/*` CRUD, versions, connections, access, `coedit`, `run`, `stop` | Unbound `python_connector` forced off on create/patch |
| Contexts | Full `/v1/contexts/*` including children | Guidance human-only commit enforced in `commit.py` |
| Templates / models | `GET /v1/templates`, `GET /v1/models` | Wizard + configure |
| Flags | `GET/POST /v1/flags`, `PATCH /v1/flags/{id}` | |
| RBAC | `GET /v1/rbac/me`, groups CRUD | Auth0 management not wired in API yet |
| Secrets | `GET/POST/PATCH/DELETE /v1/secrets` | Permission-scoped list payload |
| Embed / specialist | `POST /v1/embed/sessions*`, `POST /v1/webhooks/tavus`, `GET/PUT /v1/agents/{id}/config`, `GET /v1/agents/{id}/sessions` | Public embed paths + Tavus |
| Dev | `POST /v1/seed/dogfood` | `reset` body supported |

### 3.2 Implemented but contract-marked “Unreviewed” — gaps vs contract

| Area | Implemented | Gaps / drift |
|------|-------------|--------------|
| **CRM** | `handlers/crm.py`: list/create/patch accounts; list/create opportunities + patch; list/create contacts; links; revenue-impact; salesforce sync | **No `require_permission` / per-node RBAC** on CRM routes (tenant RLS only). Contract lists `GET /v1/crm/opportunities/{context_id}` — **not implemented** (only list + PATCH). CRM handlers do not filter by caller’s node `view` on `Accounts`/`Opportunities` collections. |
| **Reports** | Five dedicated routes: `/v1/reports/pipeline-forecast`, `upcoming-renewals`, `revenue-impact`, `account-health`, `pricing-insights` | Contract documents `GET /v1/reports/{report_slug}` — functionally equivalent but not a single parametric route. **No RBAC** beyond tenant (no `minimum` hiding sensitive rollups). |
| **Usage** | `GET /v1/usage/summary` in `handlers/embed.py` | Marked unreviewed in contract; implement tenant-admin gating if exposing to UI/MCP. |

### 3.3 Not implemented (required for MCP + in-app chat)

| Capability | Status |
|------------|--------|
| **MCP transport** (SSE/streamable HTTP, tool listing, JSON-RPC) | **None** — no `services/mcp` or `/mcp` routes |
| **MCP auth** (OAuth/PAT tied to `AuthContext`) | **None** — `AUTH_MODE=auth0` returns **501** in `Auth0IdentityProvider` |
| **MCP tool registry** mapping to domain operations | **None** — must wrap existing `aiorg/*` modules |
| **In-app side chat UI** | **Partial** — “global chat agent” exists only as **co-edit** textarea in agent drawer (`node-drawer.tsx` → `POST /v1/agents/{id}/coedit`), not app-wide panel |
| **Chat session / thread API** | **None** — unlike `agent_sessions` for Tavus |
| **Tool execution from chat** (graph edits, commits, runs, flags) | **None** — would compose existing REST/domain layer |
| **Retrieval / search tools** | **Partial** — `index_for_retrieval` + `context_chunks` in schema; no dedicated search API in contract table |
| **Auth0 JWKS verification** | Stub |

### 3.4 Suggested tool ↔ API mapping (implementation checklist)

Design MCP tools (and chat function-calls) as thin facades over existing code paths:

| Tool category | Backing implementation |
|---------------|------------------------|
| Read context by path/id | `nodes.get_context_detail`, `get_context_version` |
| List collection children | `GET /v1/contexts/{id}/children` logic in `nodes.py` |
| Graph summary | `handlers/graph.py` `GET /v1/graph` (respect `minimum` redaction) |
| CRM read/write | `aiorg/crm.py` (+ add RBAC checks) |
| Reports | `aiorg/reports.py` |
| Revenue impact | `crm.compute_revenue_impact` |
| Lineage | `context_versions` + `version_sources` queries |
| Agent run / stop | `POST .../run`, `.../stop` |
| Commit context / version agent | Existing POST versions / PATCH context |
| Flags | `/v1/flags` |
| Secrets | **Never expose values**; bind only via existing secrets API with `can_manage_secrets` |

All tools must call **`resolve_effective_permission`** for the target node(s) and return **403** equivalent when below `view`/`edit`.

---

## 4. Authentication & RBAC

### 4.1 `get_auth_context` (`services/api/code/aiorg/auth.py`)

Single FastAPI dependency for all control-plane routes:

| Mode | Behavior |
|------|----------|
| `AUTH_MODE=dev_bypass` | `X-Tenant-Slug` (default `dogfood`), `X-Dev-User-Id`, optional `X-Dev-Group-Slug` (comma-separated). **Forbidden when `APP_ENV=prod`.** |
| `AUTH_MODE=auth0` | Bearer JWT; **`Auth0IdentityProvider` currently 501** — must implement JWKS, `org_id` → `tenants.id`, `sub` → `actor_id`, IdP group → `rbac_group_members` sync (`docs/architecture/auth.md`). |

`AuthContext` fields used everywhere: `tenant_id`, `actor_id`, `is_admin`, `can_manage_secrets`, `group_ids`.

### 4.2 Postgres RLS

- App DB role: **`app_user`**.
- On each request: `db.connect(tenant_id=auth.tenant_id)` sets `set_config('app.current_tenant_id', '<uuid>', true)` (`services/api/code/aiorg/db.py`).
- Migrations enable RLS policies on tenant-scoped tables (verified in tests e.g. `test_seed.py`).

Embed/webhook paths use **SECURITY DEFINER** resolvers (per `docs/decisions.md`) to set tenant context without granting broad anon access — see `handlers/embed.py`.

### 4.3 Four permission levels

Defined in `aiorg/nodes.py` (`PERMISSION_RANK`, `require_permission`):

| Level | Graph | Detail endpoints |
|-------|-------|------------------|
| `minimum` | Card + edges only on `GET /v1/graph` | `GET` agent/context detail → **403** |
| `view` | Full read | No mutations |
| `edit` | Read + commit versions, connections, coedit, run/stop, flags | No `is_enabled`/RBAC |
| `admin` | + `is_enabled`, access tab, delete |

**Tenant capabilities (group flags):** `is_tenant_admin` → Users & Access, Usage; implies `can_manage_secrets`. Secrets list is **permission-scoped** per contract.

### 4.4 MCP & chat implications

1. **Every MCP session** must resolve to the same `AuthContext` as a web user (no service-wide API keys that bypass RBAC).
2. **Tool handlers** must enforce **per-resource** effective permission, not only tenant RLS — **fix CRM/reports** to match nodes API before exposing via MCP.
3. **`minimum` nodes** should not leak titles/paths in MCP search results if web UI hides them — mirror graph redaction rules.

---

## 5. Agent runtime & LLM layer

### 5.1 `LlmProvider` (`services/api/code/aiorg/llm.py`)

| `LLM_BACKEND` | Implementation | `APP_ENV=prod` |
|---------------|----------------|--------------|
| `direct` | `AnthropicProvider` + `GeminiProvider` via `httpx` | **Rejected** |
| `bedrock` | `BedrockConverseProvider` | **Required** |
| `local_deterministic` | Offline tests | Forbidden in prod |

Catalog: `claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, `gemini-2.5-flash`. `GET /v1/models` exposes active subset.

**Co-edit / Global Chat Co-Editor:** `_COEDITOR_SYSTEM` in `llm.py`; `nodes.coedit_agent_draft` → `get_llm_runtime().coedit_agent(...)`. Records usage via same metering path as executor. UI: agent drawer only today.

**Prompt split** (`docs/architecture/agent_runtime.md`):

- **Tenant prompts:** `agent_versions.prompt` (versioned).
- **System prompts:** platform agents (Supervisor, Co-Editor) + execution harness at invoke time.
- **Langfuse:** traces (`langfuse_trace_id` on runs); not the billing ledger.

### 5.2 Execution & wave propagation

- **Worker:** `services/worker/code/main.py` polls `claim_ready_agent_runs` (`SKIP LOCKED`), `ThreadPoolExecutor` (`WORKER_MAX_CONCURRENCY` default 5).
- **Commit → wave:** `commit.commit_document` / collection child commits call `_mark_wave` — recursive CTE over `agent_dependencies` marks `agent_runs` `pending` with debounce (`services/api/code/aiorg/commit.py`).
- **Diamond safety:** `agent_dependencies` materialized acyclic; `python_connector` **MCP hub** targets excluded from reactive dependency back-edges (`recompute_agent_dependencies` — see `26_12_15_agents_work` decision log).
- **Executor:** `aiorg/executor.py` — cooperative cancel on stop/disable; usage recorded immediately after `invoke`; commits via `commit_document` with `source_version_ids`.
- **Manual run:** `POST /v1/agents/{id}/run` (`trigger_reason=manual`).

### 5.3 Chatbot runtime (to build)

Reuse:

- `LlmProvider.invoke` with a **product system prompt** (tool use, RBAC, commit boundaries).
- **Tool loop** calling shared domain functions (not raw SQL from the model).
- `usage_events` for chat + tool calls (open question in `mcp.md`).
- Optional: same provider stack as co-editor; consider streaming for UI.

Do **not** bypass `commit_document` / versioned agent wiring for mutations.

---

## 6. Infrastructure & UI constraints

### 6.1 Deployment topology (`docs/architecture/infrastructure.md`)

| Component | Local | AWS |
|-----------|-------|-----|
| UI | Vite `:3000` | S3 + CloudFront SPA |
| API | FastAPI `:8888` uvicorn | API Gateway → Lambda (Mangum) |
| Worker | Docker poll loop | SQS / EventBridge → Lambda |
| DB | PG17 + pgvector | Aurora Serverless v2, Data API |
| Blobs | MinIO | S3 |
| Secrets | `local_vault` in Postgres | AWS Secrets Manager |
| LLM | `direct` + Dashlane `dl://` keys | `bedrock` only |

**MCP server placement options (decide in `approach.md`):**

- **Same Lambda** as API (new router + long-lived SSE caveats on Lambda).
- **Sidecar service** locally; **Lambda Function URL / ALB** or **App Runner** if SSE timeout is problematic.
- Must respect **CORS** if browser clients ever connect directly (in-app chat likely uses **same-origin** REST/WebSocket to API, not remote MCP spec, unless embedding MCP SDK).

### 6.2 UI framework (`docs/architecture/ui_framework.md`)

- React 19 + Vite 8 SPA; Tailwind v4 + shadcn; **design tokens only** (`scripts/check-tokens.mjs`).
- **App shell:** left rail (`Operational Map`, `Connection Secrets`, `Red Flags`, `Accounts & Prospects`, `Reports`, `Users & Access`, `Usage & Billing`).
- **Drawer patterns:** `node-drawer.tsx` (5 tabs, Run/Stop), `context-expand-dialog.tsx`.
- **In-app chatbot UI** should follow:
  - Collapsible **right or left side panel** (new component; do not break graph canvas tokens).
  - TanStack Query for thread state.
  - Respect `can_manage_secrets` / `is_admin` gates mirroring nav.
  - Dark-first `next-themes`.

### 6.3 Existing “specialist” conversational UX

- **Tavus** embed (`/v1/embed/sessions`) is **customer-facing** WebRTC, not the internal chatbot.
- Contract note: future generalization for **turn-by-turn** `/v1/embed/sessions/{id}/messages` — relevant if in-app chat shares embed infrastructure (probably **separate** internal chat sessions table).

---

## 7. Task-focused implementation plan (suggested phases)

### Phase A — Shared tool layer (API-internal)

1. Add `aiorg/tools/` or `aiorg/mcp_tools.py` registry: typed tool definitions + RBAC-wrapped executors delegating to `nodes`, `crm`, `reports`, `commit`.
2. Add RBAC to **CRM** and **reports** routes (minimum: require `view` on relevant swimlanes or tenant-wide report policy).
3. Implement missing **`GET /v1/crm/opportunities/{context_id}`** if external clients need parity with accounts.
4. Add **search** tool: path/title lookup on contexts + optional `context_chunks` hybrid search when `index_for_retrieval`.

### Phase B — MCP product surface

1. Choose auth (**PAT** fastest for dogfood; **OAuth 2.1** for production).
2. Implement MCP server transport + session binding to `AuthContext`.
3. Ship **read-first** tool set per `docs/prd/mcp.md`; document tool schemas.
4. Record **`usage_events`** per tool invocation (`meter_kind` TBD).
5. Integration tests: permission denied across tenants and `minimum`-only nodes.

### Phase C — In-app chatbot

1. UI: side panel component in `app-shell.tsx`; persists thread id in session/local storage.
2. API: `POST /v1/chat/sessions`, `POST /v1/chat/sessions/{id}/messages` (streaming optional) orchestrating tool loop.
3. Wire **product actions**: open drawer routes, enqueue agent runs, create flags, commit drafts (with confirmation UX for writes).
4. Reuse **Phase A** executors — **no duplicate business logic**.

### Phase D — Auth0 & production hardening

1. Implement `Auth0IdentityProvider` JWKS + org mapping.
2. Fail-closed checks already present for `dev_bypass` / `bedrock` in prod.
3. Rate limits / budgets: `tenants.monthly_token_budget`, `max_concurrent_runs`.

---

## 8. Testing & verification hooks

- API: `services/api/code/tests/` — extend with MCP tool RBAC, tenant isolation, CRM permission tests.
- UI: Playwright in `services/ui/code/e2e/`; add chat panel smoke tests.
- Manual: `curl` with `X-Dev-Group-Slug` to simulate non-admin; dogfood seed `POST /v1/seed/dogfood`.
- Invariants: guidance non-agent commits; commercial field locks; wave acyclicity after graph edits.

Empty placeholders: `docs/changes/26_12_16_mcp/testing_plan.md`, `change_contract.json`, `decision_log.md` — fill as implementation proceeds.

---

## 9. Key file map

| Concern | Path |
|---------|------|
| PRD (MCP seed) | `docs/prd/mcp.md` |
| PRD (product) | `docs/prd/prd.md`, `docs/prd/nodes.md` |
| API contract | `docs/architecture/api_contract.md` |
| Auth | `docs/architecture/auth.md`, `services/api/code/aiorg/auth.py` |
| RBAC enforcement | `services/api/code/aiorg/nodes.py` |
| RLS connect | `services/api/code/aiorg/db.py` |
| Commits & waves | `services/api/code/aiorg/commit.py` |
| Executor | `services/api/code/aiorg/executor.py` |
| LLM | `services/api/code/aiorg/llm.py` |
| CRM domain | `services/api/code/aiorg/crm.py`, `handlers/crm.py` |
| Reports | `services/api/code/aiorg/reports.py`, `handlers/reports.py` |
| Routes | `services/api/code/handlers/*.py`, `app.py` |
| UI shell / drawer | `services/ui/code/src/components/app-shell.tsx`, `node-drawer.tsx` |
| UI framework rules | `docs/architecture/ui_framework.md` |
| Infra | `docs/architecture/infrastructure.md` |
| Settled decisions | `docs/decisions.md` |

---

## 10. Files inspected for this distillation

**`docs/prd/`:** `prd.md`, `mcp.md`, `nodes.md`, `2026-12-10_node_gaps.md` (referenced via grep), `early_thoughts.md` (not opened — low priority vs above).

**`docs/architecture/`:** `api_contract.md`, `auth.md`, `agent_runtime.md`, `data_architecture.md` (partial), `infrastructure.md` (partial), `ui_framework.md`, `data_dictionary.md` (referenced via grep).

**`docs/changes/` (excluding any `distillation.md`):** `26_12_16_mcp/change_contract.json`, `decision_log.md`, `notes.md`, `testing_plan.md`; `26_12_10_crm/approach.md` (partial); prior change metadata via grep (`26_12_15_agents_work` decision_log, plan, notes — not distillation files).

**`docs/`:** `decisions.md`, `AGENTS.md`.

**`services/api/code/`:** `app.py`, `handlers/{health,graph,nodes,embed,secrets,crm,reports}.py`, `aiorg/{auth,db,commit,nodes,llm,crm}.py` (partial reads), tests referenced via grep.

**`services/ui/code/`:** `node-drawer.tsx`, `ui_framework.md` cross-refs; grep for chat/coedit/global.

**Explicitly not read:** any existing `docs/changes/**/distillation.md` file (per `docs/AGENTS.md`).