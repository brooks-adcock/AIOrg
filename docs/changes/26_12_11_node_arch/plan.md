# Plan — `26_12_11_node_arch`

**Goal:** Establish a parsimonious node architecture spec across all canvas nodes (contexts, LLM agents, connectors, specialists): relational graph edge cleanup (`agent_version_outputs`), universal node chrome (`name`, `description`, `type`, `inputs`, `outputs`, `on/off`, `red flags`, 4-level swimlane/node RBAC) exposed via `/v1/agents/{id}` and `/v1/contexts/{id}`, consolidated specialist kinds (Tavus Conversation + Agent Supervisor), `allow_internet_access` on LLM agents, multi-writer `append_only` vs `keyed` collections with universal `Properties + Markdown Body` child contexts, materialized best-practice templates with global chat co-editing, tenant-admin `Connection Secrets` + `Users & Access`, and the unified 5-tab right-hand drawer UI with full-screen context expand.

Every phase has an explicit **Testing Gate** that must pass before advancing to the next phase.

---

## Phase 1 — Architecture & PRD Specification Update
**What:** Update PRD, data architecture, auth architecture, agent runtime architecture, and decision records to lock the unified node/context/secrets/RBAC specification, real `agent_id`/`context_id` foreign keys, and `/v1/agents/{id}` + `/v1/contexts/{id}` API design.
**Why:** Establishes the authoritative spec and schema contract before code changes.
**Files:**
- `docs/prd/nodes.md`
- `docs/prd/prd.md`
- `docs/architecture/data_architecture.md`
- `docs/architecture/data_model.mmd`
- `docs/architecture/data_dictionary.md`
- `docs/architecture/api_contract.md`
- `docs/architecture/auth.md`
- `docs/architecture/agent_runtime.md`
- `docs/architecture/infrastructure.md`
- `docs/decisions.md`
- `docs/changes/26_12_11_node_arch/change_contract.json`
- `docs/changes/26_12_11_node_arch/decision_log.md`
- `docs/changes/26_12_11_node_arch/distillation.md`
- `docs/changes/26_12_11_node_arch/approach.md`
- `docs/changes/26_12_11_node_arch/plan.md`
- `docs/changes/26_12_11_node_arch/testing_plan.md`
**Testing Gate:** Spec docs match all decisions in `decision_log.md` with zero unresolved open questions.
**Depends on:** —
**Status:** ✅

---

## Phase 2 — Relational Graph Edge Cleanup (`007_agent_version_outputs.sql`)
**What:** Add `007_agent_version_outputs.sql` (creating `agent_version_outputs` with RLS, `app_user` grants, single-writer enforcement on `document` and zero-writer enforcement on `guidance`, backfilling/stripping `canvas_output_context_id`, `canvas_output_context_ids`, and `canvas_source_agent_ids` from `agent_versions.config`, and dropping `agents.output_context_id` and `agents_output_context_idx`) and update `seed.py`, `handlers/graph.py`, `handlers/embed.py`, and `specialist_agents/tavus_sdr.py` so all `Agent → Context` and `Agent → Agent` edges live exclusively in `agent_version_outputs`.
**Why:** Eliminates the split 4-way edge storage (`output_context_id` + `agent_version_sources` + `config.canvas_*`) so `/v1/graph`, agent connections, and context connections read from one relational source of truth.
**Files:**
- `services/db/migrations/007_agent_version_outputs.sql`
- `services/db/Dockerfile.dev`
- `services/api/code/aiorg/seed.py`
- `services/api/code/handlers/graph.py`
- `services/api/code/handlers/embed.py`
- `services/api/code/specialist_agents/tavus_sdr.py`
- `services/api/code/tests/test_seed.py`
- `services/api/code/tests/test_graph.py`
**Testing Gate:**
- Apply `007_agent_version_outputs.sql` and run `docker exec aiorg-api-1 pytest /app/code/tests`.
- Verify `/v1/graph` produces the exact starter-graph edges with zero `canvas_output_context_id`, `canvas_output_context_ids`, or `canvas_source_agent_ids` keys in `agent_versions.config`.
- Verify `agent_version_outputs` enforces RLS under `app_user`, rejects agent writers on `guidance` contexts, rejects a second writer agent on `document` contexts, and allows multiple writer agents on `collection` contexts.
**Depends on:** Phase 1
**Status:** ✅

---

## Phase 3 — Migration 008 & Starter Graph Seed Reclassification
**What:** Add `008_node_arch_and_secrets.sql` (node descriptions, `allow_internet_access`, `collection_mode`, `node_templates`, `node_flags` with `agent_id`/`context_id` FKs, 4-level RBAC tables with `is_tenant_admin`/`can_manage_secrets` on `rbac_groups` and `agent_id`/`context_id` FKs on `rbac_node_permissions`, `connector_connections.masked_hint` + `secret_vault_entries`, and `agent_runs` nodelet/Langfuse columns) and update `crm.py`, `seed.py`, and `handlers/graph.py` to reclassify `competitive-researcher`, `support-agent`, `engineering-planning`, and `engineering-manager` to `llm`, share Tavus config on `in-app-ai-support`, and seed `collection_mode`, templates, RBAC groups, and flags.
**Why:** Establishes the node-architecture database schema, RLS policies, and updated starter graph data foundation matching `data_dictionary.md` and `data_model.mmd`.
**Files:**
- `services/db/migrations/008_node_arch_and_secrets.sql`
- `services/db/Dockerfile.dev`
- `services/api/code/aiorg/crm.py`
- `services/api/code/aiorg/seed.py`
- `services/api/code/handlers/graph.py`
- `services/api/code/tests/test_seed.py`
- `services/api/code/tests/test_graph.py`
**Testing Gate:**
- Apply migration and run `docker exec aiorg-api-1 pytest /app/code/tests/test_seed.py /app/code/tests/test_graph.py`.
- Verify all new tenant tables enforce `tenant_isolation_policy` RLS under `app_user` and real FK constraints (`check (num_nonnulls(agent_id, context_id) = 1)`) on `node_flags` and `rbac_node_permissions`.
- Verify `/v1/graph` returns only `inbound-sdr`, `in-app-ai-support`, and `agent-supervisor` as `agent-specialist`, returns the 4 reclassified nodes as `agent-llm`, and includes `collection_mode`, `description`, `is_enabled`, and `open_flag_count`.
**Depends on:** Phase 2
**Status:** 🔲

---

## Phase 4 — Dev/Prod Infrastructure Adapters (`IdentityProvider`, `SecretVault`, `LlmRuntime`) & `Connection Secrets` API (`/v1/secrets*`)
**What:** Declare explicit adapter mode variables (`AUTH_MODE=dev_bypass | auth0`, `SECRET_BACKEND=local_vault | aws_secrets_manager`, `LLM_BACKEND=local_deterministic | bedrock`) in `devops/local/.env`, `devops/prod/.env`, and `services/docker-compose.dev.yml`; implement the three typed `Protocol` adapters (`IdentityProvider` in `aiorg/auth.py` with `X-Dev-User-Id` / `X-Dev-Group-Slug` and `is_admin` / `can_manage_secrets`, `SecretVault` in `aiorg/secrets.py` with `LocalPostgresSecretVault` vs `AwsSecretsManagerVault`, and `LlmRuntime` in `aiorg/llm.py` with `LocalDeterministicLlmRuntime` vs `BedrockConverseLlmRuntime` + Langfuse hook) with fail-closed `APP_ENV=prod` enforcement; and implement `/v1/secrets` CRUD/rotation endpoints with permission-scoped payloads, `masked_hint`, `used_by` lookup, and `409 Conflict` delete protection when in use.
**Why:** Isolates all dev vs. prod infrastructure behind typed `Protocol` seams and delivers write-only credential storage (`can_manage_secrets`) before wiring connector configuration and node APIs.
**Files:**
- `devops/local/.env`
- `devops/prod/.env`
- `services/docker-compose.dev.yml`
- `services/api/code/aiorg/auth.py`
- `services/api/code/aiorg/llm.py`
- `services/api/code/aiorg/secrets.py`
- `services/api/code/handlers/secrets.py`
- `services/api/code/app.py`
- `services/api/code/tests/test_secrets.py`
**Testing Gate:**
- Run `docker exec aiorg-api-1 pytest /app/code/tests/test_secrets.py`.
- Verify `IdentityProvider`, `SecretVault`, and `LlmRuntime` resolve their local vs. prod implementations via env configuration and fail closed (`RuntimeError`) when `APP_ENV=prod` is paired with any dev adapter (`AUTH_MODE=dev_bypass`, `SECRET_BACKEND=local_vault`, `LLM_BACKEND=local_deterministic`), and verify `AwsSecretsManagerVault` against mocked `boto3` Secrets Manager calls.
- Verify `POST /v1/secrets` stores write-only values in `SecretVault` and never returns plaintext, `GET /v1/secrets` (with optional `?connector_type=`) returns full details (`masked_hint`, `metadata`, `used_by`) for `can_manage_secrets` callers and minimal `{id, name, connector_type}` for standard callers, `PATCH /v1/secrets/{id}` rotates secrets in place without changing `id`, `DELETE /v1/secrets/{id}` returns `409 Conflict` when bound to any `agent_versions.connection_id`, and callers without `can_manage_secrets` receive `403 Forbidden` on `POST`/`PATCH`/`DELETE`.
**Depends on:** Phase 3
**Status:** 🔲

---

## Phase 5 — RBAC (`/v1/rbac/*`), Flags (`/v1/flags*`), Catalogs, Permission-Scoped `/v1/graph` & Agent APIs (`/v1/agents*`)
**What:** Implement the 4-level swimlane/node RBAC resolver (`minimum < view < edit < admin`), `/v1/rbac/*`, `/v1/flags*`, `/v1/templates`, `/v1/models`, permission-scoped `/v1/graph` (`minimum` card redaction and `view` guard on position/route writes), and the full `/v1/agents*` contract (`POST /v1/agents`, `GET/PATCH/DELETE /v1/agents/{id}`, `POST /v1/agents/{id}/coedit`, `GET/POST /v1/agents/{id}/versions`, `GET /v1/agents/{id}/versions/{version_id}`, `POST /v1/agents/{id}/versions/{version_id}/revert`, `GET/PUT /v1/agents/{id}/connections`, `GET/PUT /v1/agents/{id}/access`, and RBAC/Tavus updates to `/v1/agents/{id}/config` and `/v1/agents/{id}/sessions`).
**Why:** Completes the executable-node control plane, versioned graph wiring (`PUT /connections` and `DELETE` minting new `agent_versions`), historical version inspection/revert, red-flag lifecycle, and RBAC enforcement.
**Files:**
- `services/api/code/aiorg/nodes.py`
- `services/api/code/handlers/nodes.py`
- `services/api/code/handlers/graph.py`
- `services/api/code/handlers/embed.py`
- `services/api/code/app.py`
- `services/api/code/tests/test_graph.py`
- `services/api/code/tests/test_nodes.py`
**Testing Gate:**
- Run `docker exec aiorg-api-1 pytest /app/code/tests/test_graph.py /app/code/tests/test_nodes.py`.
- Verify RBAC resolver enforces `node_permission` over `swimlane_permission` across `minimum | view | edit | admin`, `GET /v1/graph` redacts internal fields when `effective_permission == "minimum"`, and `GET /v1/agents/{id}` returns `403 Forbidden` at `minimum`.
- Verify `POST /v1/agents` creates a custom agent with v1 wiring/coordinates and `DELETE /v1/agents/{id}` detaches upstream `target_agent_id` edges by minting new `agent_versions` on affected upstream agents.
- Verify `POST /v1/agents/{id}/coedit` returns a non-persisted draft, `POST /v1/agents/{id}/versions` and `PUT /v1/agents/{id}/connections` mint immutable `agent_versions` (enforcing `guidance` zero-writer `400`, `document` single-writer `409`, and cycle check `400`), and `GET /v1/agents/{id}/versions/{version_id}` + `POST .../revert` inspect and roll back versions with historical `inputs`/`outputs`.
**Depends on:** Phase 3, Phase 4
**Status:** 🔲

---

## Phase 6 — Context (`Properties + Markdown Body`), Version History/Revert, Connections & Collection Children APIs (`/v1/contexts*`)
**What:** Update `aiorg/commit.py` to support `reverted_to_version_id`, child `description`, and `Properties + Markdown Body` snapshot persistence, and implement the full `/v1/contexts*` contract (`POST /v1/contexts`, `GET/PATCH/DELETE /v1/contexts/{id}`, `GET/POST /v1/contexts/{id}/versions`, `GET /v1/contexts/{id}/versions/{version_id}`, `POST /v1/contexts/{id}/versions/{version_id}/revert`, `GET/PUT /v1/contexts/{id}/connections`, `GET/PUT /v1/contexts/{id}/access`, and `GET/POST /v1/contexts/{collection_id}/children` under `append_only` and `keyed` modes).
**Why:** Completes the context and collection control plane with accurate upstream writer (`inputs`) / downstream reader (`outputs`) wiring, causal version inspection/revert, and `append_only` vs `keyed` collection child semantics.
**Files:**
- `services/api/code/aiorg/commit.py`
- `services/api/code/aiorg/nodes.py`
- `services/api/code/handlers/nodes.py`
- `services/api/code/handlers/embed.py`
- `services/api/code/tests/test_nodes.py`
**Testing Gate:**
- Run `docker exec aiorg-api-1 pytest /app/code/tests` (all new and existing backend test suites must pass).
- Verify `GET /v1/contexts/{id}` returns upstream writer agents (`agent_version_outputs`) in `connections.inputs` (`[]` for `guidance`) and downstream reader agents (`agent_version_sources`) in `connections.outputs`, and `PUT /v1/contexts/{id}/connections` rewires affected agents by minting new `agent_versions`.
- Verify `POST /v1/contexts` and `DELETE /v1/contexts/{id}` create and archive contexts while detaching active agent edges via new `agent_versions`.
- Verify `GET/POST /v1/contexts/{id}/versions`, `GET /v1/contexts/{id}/versions/{version_id}`, `POST /v1/contexts/{id}/versions/{version_id}/revert`, and `GET/POST /v1/contexts/{collection_id}/children` read/write/revert `Properties + Markdown Body` across `document`, `guidance` (human-only), `append_only` collections (`409 Conflict` on child mutation after v1), and `keyed` collections (keyed upsert + CRM projection sync).
**Depends on:** Phase 5
**Status:** 🔲

---

## Phase 7 — Left-Nav `Connection Secrets` & `Users & Access` UI
**What:** Update the left rail in `app-shell.tsx` (`Connectors` → `Connection Secrets` gated by `can_manage_secrets`, plus `Users & Access` above `Usage & Billing` gated by `is_admin`) and build `ConnectionSecretsView` (provider-scoped add, in-place rotate, `used_by` badges, delete guard) and `UsersAccessView` (users, RBAC groups with `is_tenant_admin` / `can_manage_secrets` toggles and swimlane permissions, Auth0 SSO status).
**Why:** Delivers the secret vault and RBAC group management views before wiring per-node drawers.
**Files:**
- `services/ui/code/src/components/app-shell.tsx`
- `services/ui/code/src/App.tsx`
- `services/ui/code/src/components/secrets/connection-secrets-view.tsx`
- `services/ui/code/src/components/access/users-access-view.tsx`
**Testing Gate:**
- Run `docker exec aiorg-ui-1 npm run lint` (`oxlint` + `check-tokens.mjs`) and `docker exec aiorg-ui-1 npm run build`.
- Verify in browser: create a provider-scoped secret, rotate it in place, verify delete is blocked when bound to a connector, and create/update a group's `can_manage_secrets` flag and swimlane permissions in `Users & Access`.
**Depends on:** Phase 4, Phase 5, Phase 6
**Status:** 🔲

---

## Phase 8 — 5-Tab Right-Hand `NodeDrawer` & Full-Screen `ContextExpandDialog`
**What:** Build the unified 5-tab right-hand `NodeDrawer` (`Configure | Status | Connections | Flags | Access` with pinned header, version history/revert, template + chat co-editor draft bar, and provider-scoped secret selector) and the near-full-viewport `ContextExpandDialog` (`~90vw × 88vh` with left collection child navigator + property badges + markdown editor + version history/revert), calling `/v1/agents/{id}` and `/v1/contexts/{id}`.
**Why:** Completes the interactive node architecture UX across all agent, connector, specialist, and context nodes.
**Files:**
- `services/ui/code/src/lib/graph-types.ts`
- `services/ui/code/src/components/graph/graph-node.tsx`
- `services/ui/code/src/components/graph/org-graph.tsx`
- `services/ui/code/src/components/graph/sdr-inspector.tsx`
- `services/ui/code/src/components/graph/node-drawer.tsx`
- `services/ui/code/src/components/graph/context-expand-dialog.tsx`
- `services/ui/code/src/App.tsx`
**Testing Gate:**
- Run `docker exec aiorg-ui-1 npm run lint` and `docker exec aiorg-ui-1 npm run build`, plus full backend `docker exec aiorg-api-1 pytest /app/code/tests`.
- Verify in browser across all node kinds (`llm`, Tavus `specialist`, `agent-supervisor`, `connector`, `document`, `guidance`, `collection`):
  - Pinned header (`name`, `description`, `type`, `on/off`) and all 5 tabs (`Configure` with version inspect/revert, `Status` nodelets, `Connections` with accurate upstream `inputs` and downstream `outputs`, `Flags` create/address, `Access` swimlane inheritance + node override)
  - Clicking **Expand** on a `document` and a `collection` (both from `Configure` and from a connected context row in `Connections`) opens `ContextExpandDialog` and returns to the active drawer on `Esc`.
**Depends on:** Phase 6, Phase 7
**Status:** 🔲
