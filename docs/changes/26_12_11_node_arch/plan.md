# Plan — `26_12_11_node_arch`

**Goal:** Establish a parsimonious node architecture spec across all canvas nodes (contexts, LLM agents, connectors, specialists): universal node chrome (`name`, `description`, `type`, `inputs`, `outputs`, `on/off`, `red flags`, 4-level swimlane/node RBAC), consolidated specialist kinds (Tavus Conversation + Agent Supervisor), `allow_internet_access` on LLM agents, multi-writer `append_only` vs `keyed` collections with universal `Properties + Markdown Body` items, materialized best-practice templates with global chat co-editing, tenant-admin `Connection Secrets` + `Users & Access`, and the unified 5-tab right-hand drawer UI with full-screen context expand.

Every phase has an explicit **Testing Gate** that must pass before advancing to the next phase.

---

## Phase 1 — Architecture & PRD Specification Update
**What:** Update PRD, data architecture, auth architecture, agent runtime architecture, and decision records to lock the unified node/context/secrets/RBAC specification.
**Why:** Establishes the authoritative spec and schema contract before code changes.
**Files:**
- `docs/prd/nodes.md`
- `docs/prd/prd.md`
- `docs/architecture/data_architecture.md`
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

## Phase 2 — Migration 007 & Starter Graph Seed Reclassification
**What:** Add `007_node_arch_and_secrets.sql` (node descriptions, `allow_internet_access`, `collection_mode`, `agent_version_outputs`, `node_templates`, `node_flags`, 4-level RBAC tables, `connector_connections.masked_hint` + local secret vault, and `agent_runs` nodelet/Langfuse columns) and update `seed.py` + `handlers/graph.py` to reclassify `competitive-researcher`, `support-agent`, `engineering-planning`, and `engineering-manager` to `llm`, share Tavus config on `in-app-ai-support`, and seed `collection_mode`, templates, RBAC groups, and flags.
**Why:** Establishes the database schema, RLS policies, and updated starter graph data foundation.
**Files:**
- `services/db/migrations/007_node_arch_and_secrets.sql`
- `services/db/Dockerfile.dev`
- `services/api/code/aiorg/seed.py`
- `services/api/code/handlers/graph.py`
- `services/api/code/tests/test_seed.py`
- `services/api/code/tests/test_graph.py`
**Testing Gate:**
- Apply migration and run `docker compose -f services/docker-compose.dev.yml exec api pytest /app/code/tests/test_seed.py /app/code/tests/test_graph.py`.
- Verify all new tables enforce `tenant_isolation_policy` RLS under `app_user`.
- Verify `/v1/graph` returns only `inbound-sdr`, `in-app-ai-support`, and `agent-supervisor` as `agent-specialist`, returns the 4 reclassified nodes as `agent-llm`, and preserves multi-writer collection edges without cycles.
**Depends on:** Phase 1
**Status:** 🔲

---

## Phase 3 — `Connection Secrets` Vault & API
**What:** Implement `SecretVault` (local vault + AWS Secrets Manager seam) and `/v1/secrets` CRUD/rotation endpoints with provider scoping, `masked_hint`, `used_by` connector lookup, `409 Conflict` delete-protection when in use, and tenant-admin guard.
**Why:** Separates write-only credential storage/rotation from connector configuration before wiring the node drawer.
**Files:**
- `services/api/code/aiorg/secrets.py`
- `services/api/code/handlers/secrets.py`
- `services/api/code/app.py`
- `services/api/code/tests/test_secrets.py`
**Testing Gate:**
- Run `docker compose -f services/docker-compose.dev.yml exec api pytest /app/code/tests/test_secrets.py`.
- Verify secret creation stores write-only values and returns only `masked_hint`, in-place rotation updates the secret without changing `id`, deleting an in-use secret returns `409 Conflict`, and non-admin callers receive `403 Forbidden`.
**Depends on:** Phase 2
**Status:** 🔲

---

## Phase 4 — Unified Node, Context Item (`Properties + Markdown Body`), Flag, RBAC & Template APIs
**What:** Implement `/v1/nodes/*`, `/v1/contexts/*`, `/v1/flags/*`, `/v1/rbac/*`, and `/v1/templates` endpoints (plus dev-user/group header support in `aiorg/auth.py` for testing all 4 RBAC levels).
**Why:** Powers the 5-tab node drawer, full-screen context/collection reader, live nodelet status readout, red-flag lifecycle, 4-level swimlane/node RBAC resolution, and template + chat co-editing.
**Files:**
- `services/api/code/aiorg/auth.py`
- `services/api/code/aiorg/nodes.py`
- `services/api/code/handlers/nodes.py`
- `services/api/code/app.py`
- `services/api/code/tests/test_nodes.py`
**Testing Gate:**
- Run `docker compose -f services/docker-compose.dev.yml exec api pytest /app/code/tests` (all new and existing backend tests must pass).
- Verify RBAC resolver returns node-level permission over department swimlane permission (`minimum | view | edit | admin`).
- Verify template application and global chat co-editing return draft state and only create a new `agent_version` on explicit accept.
- Verify context item endpoints read/write `Properties + Markdown Body` across `document`, `guidance` (rejecting agent writers), `append_only` collections, and `keyed` collections.
**Depends on:** Phase 2, Phase 3
**Status:** 🔲

---

## Phase 5 — Left-Nav `Connection Secrets` & `Users & Access` UI
**What:** Update the left rail in `app-shell.tsx` (`Connectors` → `Connection Secrets`, plus `Users & Access` above `Usage & Billing`) and build `ConnectionSecretsView` (provider-scoped add, in-place rotate, `used_by` badges, delete guard) and `UsersAccessView` (users, groups + swimlane permissions, Auth0 SSO status).
**Why:** Delivers the tenant-admin secret vault and RBAC group management views before wiring per-node drawers.
**Files:**
- `services/ui/code/src/components/app-shell.tsx`
- `services/ui/code/src/App.tsx`
- `services/ui/code/src/components/secrets/connection-secrets-view.tsx`
- `services/ui/code/src/components/access/users-access-view.tsx`
**Testing Gate:**
- Run `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build`.
- Verify in browser: create a provider-scoped secret, rotate it in place, verify delete is blocked when bound to a connector, and create/update a group's swimlane permission in `Users & Access`.
**Depends on:** Phase 3, Phase 4
**Status:** 🔲

---

## Phase 6 — 5-Tab Right-Hand `NodeDrawer` & Full-Screen `ContextExpandDialog`
**What:** Build the unified 5-tab right-hand `NodeDrawer` (`Configure | Status | Connections | Flags | Access` with pinned header) and the near-full-viewport `ContextExpandDialog` (`~90vw × 88vh` with left collection item navigator + property badges + markdown editor + version history), and wire every canvas node click on `Operational Map`.
**Why:** Completes the interactive node architecture UX across all agent, connector, specialist, and context nodes.
**Files:**
- `services/ui/code/src/lib/graph-types.ts`
- `services/ui/code/src/components/graph/org-graph.tsx`
- `services/ui/code/src/components/graph/sdr-inspector.tsx`
- `services/ui/code/src/components/graph/node-drawer.tsx`
- `services/ui/code/src/components/graph/context-expand-dialog.tsx`
- `services/ui/code/src/App.tsx`
**Testing Gate:**
- Run `npm --prefix services/ui/code run lint` and `npm --prefix services/ui/code run build`, plus full backend `docker compose -f services/docker-compose.dev.yml exec api pytest /app/code/tests`.
- Verify in browser across all node kinds (`llm`, Tavus `specialist`, `agent-supervisor`, `connector`, `document`, `guidance`, `collection`):
  - Pinned header (`name`, `description`, `type`, `on/off`) and all 5 tabs (`Configure`, `Status` nodelets, `Connections`, `Flags` create/address, `Access` swimlane inheritance + node override)
  - Clicking **Expand** on a `document` and a `collection` (both from `Configure` and from a connected context row in `Connections`) opens `ContextExpandDialog` and returns to the active drawer on `Esc`.
**Depends on:** Phase 4, Phase 5
**Status:** 🔲
