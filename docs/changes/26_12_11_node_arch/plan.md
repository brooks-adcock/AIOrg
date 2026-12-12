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
**What:** Add `008_node_arch_and_secrets.sql` (node descriptions, `allow_internet_access`, `collection_mode`, `node_templates`, `node_flags` with `agent_id`/`context_id` FKs, 4-level RBAC tables with `agent_id`/`context_id` FKs on `rbac_node_permissions`, `connector_connections.masked_hint` + `secret_vault_entries`, and `agent_runs` nodelet/Langfuse columns) and update `seed.py` + `handlers/graph.py` to reclassify `competitive-researcher`, `support-agent`, `engineering-planning`, and `engineering-manager` to `llm`, share Tavus config on `in-app-ai-support`, and seed `collection_mode`, templates, RBAC groups, and flags.
**Why:** Establishes the node-architecture database schema, RLS policies, and updated starter graph data foundation.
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
- Verify all new tables enforce `tenant_isolation_policy` RLS under `app_user` and real FK constraints on `agent_id` / `context_id`.
- Verify `/v1/graph` returns only `inbound-sdr`, `in-app-ai-support`, and `agent-supervisor` as `agent-specialist`, and returns the 4 reclassified nodes as `agent-llm`.
**Depends on:** Phase 2
**Status:** 🔲

---

## Phase 4 — `Connection Secrets` Vault & API
**What:** Implement `SecretVault` (local vault + AWS Secrets Manager seam) and `/v1/secrets` CRUD/rotation endpoints with provider scoping, `masked_hint`, `used_by` connector lookup, `409 Conflict` delete-protection when in use, and tenant-admin guard.
**Why:** Separates write-only credential storage/rotation from connector configuration before wiring the node drawer.
**Files:**
- `services/api/code/aiorg/secrets.py`
- `services/api/code/handlers/secrets.py`
- `services/api/code/app.py`
- `services/api/code/tests/test_secrets.py`
**Testing Gate:**
- Run `docker exec aiorg-api-1 pytest /app/code/tests/test_secrets.py`.
- Verify secret creation stores write-only values and returns only `masked_hint`, `GET /v1/secrets` returns full details (`masked_hint`, `metadata`, `used_by`) for `can_manage_secrets` users and minimal `{id, name, connector_type}` for standard users, in-place rotation updates the secret without changing `id`, deleting an in-use secret returns `409 Conflict`, and callers without `can_manage_secrets` receive `403 Forbidden` on `POST`/`PATCH`/`DELETE`.
**Depends on:** Phase 3
**Status:** 🔲

---

## Phase 5 — Agent, Context (`Properties + Markdown Body`), Flag, RBAC & Template APIs
**What:** Implement `/v1/agents/*`, `/v1/contexts/*`, `/v1/flags/*`, `/v1/rbac/*`, `/v1/templates`, and `/v1/models` endpoints (plus dev-user/group header support in `aiorg/auth.py` for testing all 4 RBAC levels).
**Why:** Powers the 5-tab node drawer, full-screen context/collection reader, live nodelet status readout, red-flag lifecycle, 4-level swimlane/node RBAC resolution, and template + chat co-editing without `/v1/nodes` or `/items` routes.
**Files:**
- `services/api/code/aiorg/auth.py`
- `services/api/code/aiorg/nodes.py`
- `services/api/code/handlers/nodes.py`
- `services/api/code/app.py`
- `services/api/code/tests/test_nodes.py`
**Testing Gate:**
- Run `docker exec aiorg-api-1 pytest /app/code/tests` (all new and existing backend tests must pass).
- Verify `POST /v1/agents`, `DELETE /v1/agents/{id}`, `POST /v1/contexts`, and `DELETE /v1/contexts/{id}` create custom graph nodes and cleanly detach edges on delete.
- Verify `GET /v1/contexts/{id}` returns upstream writer agents in `connections.inputs` and downstream reader agents in `connections.outputs` (and `GET /v1/agents/{id}` returns upstream contexts/agents in `inputs` and target contexts/agents in `outputs`).
- Verify RBAC resolver returns node-level permission over department swimlane permission (`minimum | view | edit | admin`).
- Verify template application and global chat co-editing (`POST /v1/agents/{id}/coedit`) return draft state and only create a new `agent_version` on `POST /v1/agents/{id}/versions`.
- Verify `GET /v1/agents/{id}/versions`, `GET /v1/agents/{id}/versions/{version_id}`, and `POST /v1/agents/{id}/versions/{version_id}/revert` list, inspect (with historical `inputs`/`outputs`), and roll back agent versions, and `PUT /v1/agents/{id}/connections` mints a new version.
- Verify `/v1/contexts/{id}`, `GET/POST /v1/contexts/{id}/versions`, `GET /v1/contexts/{id}/versions/{version_id}`, `POST /v1/contexts/{id}/versions/{version_id}/revert`, and `/v1/contexts/{collection_id}/children` read/write/revert `Properties + Markdown Body` across `document`, `guidance` (rejecting agent writers), `append_only` collections (rejecting child mutations), and `keyed` collections.
**Depends on:** Phase 3, Phase 4
**Status:** 🔲

---

## Phase 6 — Left-Nav `Connection Secrets` & `Users & Access` UI
**What:** Update the left rail in `app-shell.tsx` (`Connectors` → `Connection Secrets`, plus `Users & Access` above `Usage & Billing`) and build `ConnectionSecretsView` (provider-scoped add, in-place rotate, `used_by` badges, delete guard) and `UsersAccessView` (users, groups + swimlane permissions, Auth0 SSO status).
**Why:** Delivers the tenant-admin secret vault and RBAC group management views before wiring per-node drawers.
**Files:**
- `services/ui/code/src/components/app-shell.tsx`
- `services/ui/code/src/App.tsx`
- `services/ui/code/src/components/secrets/connection-secrets-view.tsx`
- `services/ui/code/src/components/access/users-access-view.tsx`
**Testing Gate:**
- Run `docker exec aiorg-ui-1 npm run lint` (`oxlint` + `check-tokens.mjs`) and `docker exec aiorg-ui-1 npm run build`.
- Verify in browser: create a provider-scoped secret, rotate it in place, verify delete is blocked when bound to a connector, and create/update a group's swimlane permission in `Users & Access`.
**Depends on:** Phase 4, Phase 5
**Status:** 🔲

---

## Phase 7 — 5-Tab Right-Hand `NodeDrawer` & Full-Screen `ContextExpandDialog`
**What:** Build the unified 5-tab right-hand `NodeDrawer` (`Configure | Status | Connections | Flags | Access` with pinned header) and the near-full-viewport `ContextExpandDialog` (`~90vw × 88vh` with left collection child navigator + property badges + markdown editor + version history), calling `/v1/agents/{id}` and `/v1/contexts/{id}`.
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
  - Pinned header (`name`, `description`, `type`, `on/off`) and all 5 tabs (`Configure`, `Status` nodelets, `Connections` with accurate upstream `inputs` and downstream `outputs`, `Flags` create/address, `Access` swimlane inheritance + node override)
  - Clicking **Expand** on a `document` and a `collection` (both from `Configure` and from a connected context row in `Connections`) opens `ContextExpandDialog` and returns to the active drawer on `Esc`.
**Depends on:** Phase 5, Phase 6
**Status:** 🔲
