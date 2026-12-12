# Approach: Parsimonious Node, Context & Connection Secrets Architecture

**Branch:** `26_12_11_node_arch`

## Overview

Unify AIOrg's canvas nodes (Agents, Connectors, Specialists, and Contexts) around one parsimonious model and one 5-tab right-hand drawer (`Configure | Status | Connections | Flags | Access`) with a near-full-viewport modal `Dialog` for expanding documents and collections:
1. **Relational Graph Edge Cleanup:** Retire `agents.output_context_id`, `agents_output_context_idx`, and the `canvas_output_context_id`, `canvas_output_context_ids`, and `canvas_source_agent_ids` JSONB hacks in `agent_versions.config`. Store all `Context → Agent` edges in `agent_version_sources` and all `Agent → Context` / `Agent → Agent` edges in `agent_version_outputs` (enforcing single-writer on `document` and zero-writer on `guidance`).
2. **Shared Node Spine (via `/v1/agents/{id}` & `/v1/contexts/{id}`):** Every canvas node is either an `agent` or a `context` and exposes `name`, `description`, `type`, `inputs`, `outputs`, `is_enabled` (on/off), first-class **Red Flags** (`node_flags` with `agent_id` / `context_id` FKs), and 4-level **Group RBAC** (`minimum | view | edit | admin`, `rbac_node_permissions` with `agent_id` / `context_id` FKs) assignable on a department swimlane or an individual node (**more specific wins**).
3. **Specialist Consolidation (7 → 2 Flavors) & Templates:** `inbound-sdr` and `in-app-ai-support` share the **Tavus Conversation** specialist shape (platform-shared Tavus key); `agent-supervisor` is a read-only specialist (`Configure` has no user-editable settings). The remaining 4 nodes (`competitive-researcher`, `support-agent`, `engineering-planning`, `engineering-manager`) become standard `llm` agents with an `allow_internet_access` toggle, **materialized best-practice templates** (`node_templates`), and iterative co-editing via the **global chat agent** (creating a new `agent_version` only when accepted).
4. **Universal Context Item Shape (`Properties + Markdown Body`) & Multi-Writer Collections:** Every `document`, `guidance` (`inputs = []`), and `collection` child `context` (`parent_context_id = collection.id`) is stored as typed header properties + markdown narrative. Single `document` nodes retain single-writer ownership; `collection` nodes allow multiple writers via `agent_version_outputs` and declare `collection_mode in ('append_only', 'keyed')`.
5. **Connection Secrets Vault:** Left-nav `Connectors` becomes tenant-admin-gated **`Connection Secrets`** (`connector_connections` + `SecretVault` local/AWS adapter), storing named, provider-scoped, write-only secrets with `masked_hint`, in-place rotation, and delete-blocking when in use; Connector node `Configure` tabs bind secrets via a provider-filtered dropdown.

## Where the Code Goes

### Docs (`docs/`)
- **Modified:** `docs/prd/nodes.md`, `docs/prd/prd.md`, `docs/architecture/data_architecture.md`, `docs/architecture/infrastructure.md`, `docs/decisions.md`
- **Created:** `docs/architecture/data_model.mmd`, `docs/architecture/data_dictionary.md`, `docs/architecture/api_contract.md`, `docs/architecture/auth.md` (Auth0 Organizations boundary, `Users & Access` menu, and 4-level swimlane/node RBAC resolution), and `docs/architecture/agent_runtime.md` (Bedrock Converse, Langfuse tracing & System Prompts vs. Postgres Tenant Prompts, and nodes as buckets of parallel nodelets)

### Devops & Compose (`devops/`, `services/`)
- **Modify:** `devops/local/.env`, `devops/prod/.env`, `services/docker-compose.dev.yml`
  - Declare explicit adapter mode variables (`AUTH_MODE=dev_bypass | auth0`, `SECRET_BACKEND=local_vault | aws_secrets_manager`, `LLM_BACKEND=local_deterministic | bedrock`, plus optional `AWS_SECRETS_PREFIX` and `LANGFUSE_*` in prod) and pass them to `api` and `worker` in `services/docker-compose.dev.yml`.

### Database (`services/db/`)
- **New (Phase 2 Cleanup):** `services/db/migrations/007_agent_version_outputs.sql`
  - Add `agent_version_outputs` (`target_context_id` or `target_agent_id`) with RLS, `app_user` grants, and a trigger enforcing single-writer on `document` and zero-writer on `guidance`.
  - Backfill `agent_version_outputs` from `agents.output_context_id`, `canvas_output_context_id`, `canvas_output_context_ids`, and `canvas_source_agent_ids`, strip those `canvas_*` keys from `agent_versions.config`, and drop `agents.output_context_id` and `agents_output_context_idx`.
- **New (Phase 3 Node Arch & Secrets):** `services/db/migrations/008_node_arch_and_secrets.sql`
  - `contexts`: add `description`, `is_enabled`, `collection_mode` (`append_only | keyed`).
  - `agents` / `agent_versions`: add `agents.description`, `agent_versions.allow_internet_access`, `agent_versions.template_ref`.
  - `connector_connections`: add `masked_hint`; add local `secret_vault_entries` backing `SecretVault` (`vault:<id>`) alongside `env:<VAR>` and AWS Secrets Manager ARNs.
  - New tables: `node_templates`, `node_flags` (`agent_id` / `context_id` FKs), `rbac_groups` (`is_tenant_admin`, `can_manage_secrets`), `rbac_group_members`, `rbac_swimlane_permissions`, `rbac_node_permissions` (`agent_id` / `context_id` FKs) with forced RLS (`tenant_isolation_policy`) and `app_user` grants.
  - `agent_runs`: add `langfuse_trace_id`, `nodelet_count`, `completed_nodelet_count`.
- **Modify:** `services/db/Dockerfile.dev` — copy `007_agent_version_outputs.sql` and `008_node_arch_and_secrets.sql` into `/docker-entrypoint-initdb.d/`.

### API / Domain (`services/api/code/`)
- **New / Updated Infrastructure Adapters (`services/api/code/aiorg/{auth.py,secrets.py,llm.py}`):**
  - **`IdentityProvider` (`aiorg/auth.py`):** `Protocol` with `DevBypassIdentityProvider` (`X-Dev-User-Id`, `X-Dev-Group-Slug`) and `Auth0IdentityProvider` (`AUTH_MODE=auth0`), resolving `is_admin` / `is_tenant_admin` and `can_manage_secrets` from `rbac_groups`.
  - **`SecretVault` (`aiorg/secrets.py`) & `services/api/code/handlers/secrets.py`:** `Protocol` with `LocalPostgresSecretVault` (`SECRET_BACKEND=local_vault`, `secret_vault_entries`, `vault:<uuid>`) and `AwsSecretsManagerVault` (`SECRET_BACKEND=aws_secrets_manager`, `boto3.client("secretsmanager")`, `arn:aws:secretsmanager:...`), plus `/v1/secrets` write-only creation, in-place rotation, `used_by` connector lookup, `409 Conflict` delete guard when referenced by any connector, and `can_manage_secrets` RBAC enforcement.
  - **`LlmRuntime` (`aiorg/llm.py`):** `Protocol` with `LocalDeterministicLlmRuntime` (`LLM_BACKEND=local_deterministic`) and `BedrockConverseLlmRuntime` (`LLM_BACKEND=bedrock`, `boto3.client("bedrock-runtime").converse(...)` + optional Langfuse trace hook) backing `/v1/agents/{agent_id}/coedit` and model catalog resolution.
  - **Fail-Closed Production Guard:** All three adapter factories raise `RuntimeError` if `APP_ENV=prod` is combined with any dev/local adapter mode.
- **New / Updated:** `services/api/code/aiorg/nodes.py`, `services/api/code/handlers/nodes.py`, & `services/api/code/aiorg/commit.py` (implementing `docs/architecture/api_contract.md` — exposing `/v1/agents/*`, `/v1/contexts/*`, `/v1/flags/*`, `/v1/rbac/*`, `/v1/templates`, `/v1/models` with no `/v1/nodes` or `/items` routes):
  - **Agents (`/v1/agents`, `/v1/agents/{agent_id}`):**
    - `POST /v1/agents` (create a new agent/connector/specialist node with initial `agent_version` v1) and `DELETE /v1/agents/{agent_id}` (remove agent node and detach active edges)
    - `GET/PATCH /v1/agents/{agent_id}` (shared spine `name`, `description`, `is_enabled`, plus `configure`, `status`, `connections`, `flags`, `access`)
    - `GET/PUT /v1/agents/{agent_id}/connections` (`PUT` mints and activates a new `agent_version` with updated `inputs` / `outputs` so wiring history remains immutable and roll-backable)
    - `POST /v1/agents/{agent_id}/coedit` (draft suggestion / template application; no version created)
    - `GET/POST /v1/agents/{agent_id}/versions`, `GET /v1/agents/{agent_id}/versions/{version_id}`, and `POST /v1/agents/{agent_id}/versions/{version_id}/revert`
    - `GET/PUT /v1/agents/{agent_id}/access`
  - **Contexts (`/v1/contexts`, `/v1/contexts/{context_id}`):**
    - `POST /v1/contexts` (create a new `document`, `collection`, or `guidance` context node) and `DELETE /v1/contexts/{context_id}` (archive context and detach active agent edges)
    - `GET/PATCH /v1/contexts/{context_id}` (shared spine `name`/`title`, `description`, `is_enabled`, `properties`, `markdown`, `versions`, `status`, `connections`, `flags`, `access`)
    - `GET/POST /v1/contexts/{context_id}/versions`, `GET /v1/contexts/{context_id}/versions/{version_id}`, and `POST /v1/contexts/{context_id}/versions/{version_id}/revert`
    - `GET/PUT /v1/contexts/{context_id}/connections` (`PUT` rewires upstream writers / downstream readers by minting new `agent_versions` on affected agents; rejects agent writers on `guidance` and duplicate writers on `document`)
    - `GET/POST /v1/contexts/{collection_id}/children` (list or create/upsert child `document` contexts inside a collection under `append_only` or `keyed` mode)
    - `GET/PUT /v1/contexts/{context_id}/access`
  - **Shared Catalogs, Flags & RBAC:**
    - `GET /v1/models`, `GET /v1/templates`
    - `GET/POST /v1/flags` and `PATCH /v1/flags/{flag_id}` (mark addressed with `addressed_by`/`addressed_at`)
    - `GET /v1/rbac/me`, `GET/POST /v1/rbac/groups`, `PATCH/DELETE /v1/rbac/groups/{group_id}` (effective permission resolver: node overrides swimlane across `minimum | view | edit | admin`).
- **Modify:** `services/api/code/aiorg/seed.py`, `services/api/code/handlers/graph.py`, `services/api/code/handlers/embed.py`, `services/api/code/specialist_agents/tavus_sdr.py`, `services/api/code/app.py`
  - Populate `agent_version_outputs` for all `Agent → Context` and `Agent → Agent` edges and remove `canvas_*` JSONB edge keys.
  - Reclassify `competitive-researcher` (`allow_internet_access = true`), `support-agent`, `engineering-planning`, and `engineering-manager` to `executor_kind = 'llm'`.
  - Share the Tavus Conversation config shape across `inbound-sdr` and `in-app-ai-support`.
  - Populate `contexts.collection_mode` (`append_only` vs. `keyed`), starter `node_templates`, starter `rbac_groups`, sample `node_flags`, and provider-scoped `connector_connections`.

### UI (`services/ui/code/`)
- **Modify:** `services/ui/code/src/components/app-shell.tsx` & `services/ui/code/src/App.tsx`
  - Rename left-nav `Connectors` to **`Connection Secrets`** (`view: 'secrets'`, gated by tenant-admin access) and wire every graph node click (`onSelectNode`) to the unified right-hand `NodeDrawer`.
- **New:** `services/ui/code/src/components/secrets/connection-secrets-view.tsx` & `services/ui/code/src/components/access/users-access-view.tsx`
  - Provider-scoped secret table (`name`, `provider`, `masked_hint`, `used_by` badges, last updated), "Add Secret" dialog, in-place "Rotate Secret" modal, and delete guard when `used_by.length > 0`.
  - `Users & Access` view above `Usage & Billing` for users, RBAC groups + default department swimlane permissions, and Auth0 SSO status.
- **New:** `services/ui/code/src/components/graph/node-drawer.tsx` & `services/ui/code/src/components/graph/context-expand-dialog.tsx`
  - Calls `/v1/agents/{id}` or `/v1/contexts/{id}` directly based on the clicked node's type; renders pinned header (`name`, `description`, `type` badge, `on/off` switch) + 5 top tabs (`Configure | Status | Connections | Flags | Access`).
  - Near-full-viewport `ContextExpandDialog` (`~90vw × 88vh`) backed by `/v1/contexts/{id}` and `/v1/contexts/{collection_id}/children`.

## Patterns Followed
- Uses existing `agents`/`agent_versions` and `contexts`/`context_versions` tables and `/v1/agents/{id}` + `/v1/contexts/{id}` routes without introducing parallel `nodes` or `items` resources.
- Enforces real foreign keys (`agent_id` / `context_id`), Postgres RLS (`tenant_isolation_policy`), and `app_user` grants on all new tables.
- Uses vendored shadcn primitives and semantic CSS tokens in `src/index.css` (`npm run lint` token check passes; zero new dependencies).
