# Approach: Parsimonious Node, Context & Connection Secrets Architecture

**Branch:** `26_12_11_node_arch`

## Overview

Unify AIOrg's canvas nodes (Agents, Connectors, Specialists, and Contexts) around one parsimonious model and one 5-tab right-hand drawer (`Configure | Status | Connections | Flags | Access`) with a near-full-viewport modal `Dialog` for expanding documents and collections:
1. **Shared Node Spine:** Every node exposes `name`, `description`, `type`, `inputs`, `outputs`, `is_enabled` (on/off), first-class **Red Flags** (`node_flags`), and 4-level **Group RBAC** (`minimum | view | edit | admin`) assignable on a department swimlane or an individual node (**more specific wins**).
2. **Specialist Consolidation (7 → 2 Flavors) & Templates:** `inbound-sdr` and `in-app-ai-support` share the **Tavus Conversation** specialist shape (platform-shared Tavus key); `agent-supervisor` is a read-only specialist (`Configure` has no user-editable settings). The remaining 4 nodes (`competitive-researcher`, `support-agent`, `engineering-planning`, `engineering-manager`) become standard `llm` agents with an `allow_internet_access` toggle, **materialized best-practice templates** (`node_templates`), and iterative co-editing via the **global chat agent** (creating a new `agent_version` only when accepted).
3. **Universal Context Item Shape (`Properties + Markdown Body`) & Multi-Writer Collections:** Every `document`, `guidance` (`inputs = []`), and `collection` child item is stored as typed header properties + markdown narrative. Single `document` nodes retain single-writer ownership; `collection` nodes allow multiple writers via `agent_version_outputs` and declare `collection_mode in ('append_only', 'keyed')`.
4. **Connection Secrets Vault:** Left-nav `Connectors` becomes tenant-admin-gated **`Connection Secrets`** (`connector_connections` + `SecretVault` local/AWS adapter), storing named, provider-scoped, write-only secrets with `masked_hint`, in-place rotation, and delete-blocking when in use; Connector node `Configure` tabs bind secrets via a provider-filtered dropdown.

## Where the Code Goes

### Docs (`docs/`) — *Updated in this planning pass*
- **Modified:** `docs/prd/nodes.md`, `docs/prd/prd.md`, `docs/architecture/data_architecture.md`, `docs/decisions.md`
- **Created:** `docs/architecture/auth.md` (Auth0 Organizations boundary, `Users & Access` menu, and 4-level swimlane/node RBAC resolution) and `docs/architecture/agent_runtime.md` (Bedrock Converse, Langfuse tracing & System Prompts vs. Postgres Tenant Prompts, and nodes as buckets of parallel nodelets)

### Database (`services/db/`)
- **New:** `services/db/migrations/007_node_arch_and_secrets.sql`
  - `contexts`: add `description`, `is_enabled`, `collection_mode` (`append_only | keyed`); relax `current_version_id` check to allow `guidance` (`node_kind in ('document', 'guidance') or current_version_id is null`).
  - `agents` / `agent_versions`: add `agents.description`, `agent_versions.allow_internet_access`, `agent_versions.template_ref`; drop blanket `agents_output_context_idx` in favor of single-writer enforcement on `document`/`guidance` only; add `agent_version_outputs` for multi-writer collections and MCP-connector targets.
  - `connector_connections`: add `masked_hint`; add local encrypted/table vault backing `SecretVault` (`vault:<id>`) alongside `env:<VAR>` and AWS Secrets Manager ARNs.
  - New tables: `node_templates`, `node_flags`, `rbac_groups`, `rbac_swimlane_permissions`, `rbac_node_permissions` with forced RLS (`tenant_isolation_policy`) and `app_user` grants.
- **Modify:** `services/db/Dockerfile.dev` — copy `007_node_arch_and_secrets.sql` into `/docker-entrypoint-initdb.d/`.

### API / Domain (`services/api/code/`)
- **New:** `services/api/code/aiorg/secrets.py` & `services/api/code/handlers/secrets.py`
  - `SecretVault` adapter (local DB/MinIO vault vs. AWS Secrets Manager ARN), write-only secret creation, in-place rotation, `used_by` connector lookup, `409 Conflict` delete guard when referenced by any connector, and tenant-admin RBAC enforcement.
- **New:** `services/api/code/aiorg/nodes.py` & `services/api/code/handlers/nodes.py`
  - Unified node inspector/editor endpoints for agents, connectors, specialists, and contexts:
    - `GET/PATCH /v1/nodes/{node_type}/{node_id}` (`name`, `description`, `is_enabled`, `Configure` payload, `Status` live runs/sessions, `Connections` inputs/outputs)
    - `GET/POST /v1/nodes/{node_type}/{node_id}/flags` and `PATCH /v1/flags/{flag_id}` (mark addressed with `addressed_by`/`addressed_at`)
    - `GET/PUT /v1/rbac/groups`, `GET/PUT /v1/rbac/swimlanes/{department}`, `GET/PUT /v1/nodes/{node_type}/{node_id}/access` (effective permission resolver: node overrides swimlane across `minimum | view | edit | admin`)
    - `GET /v1/templates` and `POST /v1/nodes/agent/{agent_id}/coedit` (draft suggestion / chat iteration; committing a new `agent_version` only on `POST /v1/nodes/agent/{agent_id}/versions` accept)
    - `GET/POST/PATCH /v1/contexts/{context_id}/items` (universal `Properties + Markdown Body` reader/writer for `document`, `guidance`, and `append_only` / `keyed` `collection` children + version history).
- **Modify:** `services/api/code/aiorg/seed.py`, `services/api/code/handlers/graph.py`, `services/api/code/app.py`
  - Reclassify `competitive-researcher` (`allow_internet_access = true`), `support-agent`, `engineering-planning`, and `engineering-manager` to `executor_kind = 'llm'`.
  - Share the Tavus Conversation config shape across `inbound-sdr` and `in-app-ai-support`.
  - Populate `contexts.collection_mode` (`append_only` vs. `keyed`), `agent_version_outputs` (replacing `canvas_output_context_id` workarounds), starter `node_templates` (`Engineering Manager → Cursor`, `Engineering Manager → Claude`, etc.), starter `rbac_groups`, sample `node_flags`, and provider-scoped `connector_connections`.

### UI (`services/ui/code/`)
- **Modify:** `services/ui/code/src/components/app-shell.tsx` & `services/ui/code/src/App.tsx`
  - Rename left-nav `Connectors` to **`Connection Secrets`** (`view: 'secrets'`, gated by tenant-admin access) and wire every graph node click (`onSelectNode`) to the unified right-hand `NodeDrawer`.
- **New:** `services/ui/code/src/components/secrets/connection-secrets-view.tsx` & `services/ui/code/src/components/access/users-access-view.tsx`
  - Provider-scoped secret table (`name`, `provider`, `masked_hint`, `used_by` badges, last updated), "Add Secret" dialog (provider-specific credential fields), in-place "Rotate Secret" modal, and delete button disabled/guarded when `used_by.length > 0`.
  - `Users & Access` view above `Usage & Billing` for users, RBAC groups + default department swimlane permissions, and Auth0 SSO status.
- **New:** `services/ui/code/src/components/graph/node-drawer.tsx` & `services/ui/code/src/components/graph/context-expand-dialog.tsx`
  - Pinned header (`name`, `description`, `type` badge, `on/off` switch) + 5 top tabs (`Configure | Status | Connections | Flags | Access`).
  - `Configure` dispatches to:
    - Tavus Conversation editor for `inbound-sdr` and `in-app-ai-support` (generalized from `sdr-inspector.tsx`)
    - Read-only supervisor summary for `agent-supervisor`
    - Default `llm` editor (`model` dropdown, versioned `prompt`, `allow_internet_access` toggle, template picker + global chat co-editor draft bar, "Accept & Save Version")
    - Default `connector` editor (provider-filtered `Connection Secrets` dropdown + handler config)
    - Default `context` editor (`Properties + Markdown Body` inline editor + version history for `document`/`guidance`; child list + preview for `collection`, with **Expand** button).
  - Near-full-viewport `ContextExpandDialog` (`~90vw × 88vh`) triggered from either a Context drawer's `Configure` tab or any connected context row in `Connections` (with left item-navigator rail and property badges/filters for collections).

## Patterns Followed
- Extends existing `agents`/`agent_versions` and `contexts`/`context_versions` tables without introducing a parallel `graph_nodes` table.
- Enforces Postgres RLS (`tenant_isolation_policy`) and `app_user` grants on all new tables.
- Uses vendored shadcn primitives and semantic CSS tokens in `src/index.css` (`npm run lint` token check passes; zero new dependencies).
