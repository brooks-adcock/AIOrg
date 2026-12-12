# Decision Log

**Branch:** `26_12_11_node_arch`
**Created:** `2026-12-11`

## Context

Agent, connector, specialist, and context nodes share a canvas and DAG. We need a parsimonious node architecture spec that covers every canvas node use case — universal node chrome, type-specific configuration, collection write semantics, red flags, group RBAC, best-practice templates with global chat co-editing, and the unified right-hand drawer UI — without changing the existing Agent↔MCP-Connector topology.

## Decisions Made

- **Universal Node Spine (All Canvas Nodes — Agents & Contexts):**
  - `name`, `description`, `type`, `inputs`, `outputs`
  - `is_enabled` (on/off toggle)
  - **Red Flags:** First-class concern records (`agent_id` or `context_id` FK, `concern`, `author`, `created_at`, `addressed`, `addressed_by`, `addressed_at`). Primarily authored by AI (`Agent Supervisor` reviewing prompts/runs/meetings), with human authoring also supported.
  - **API & Relational Model (No `/v1/nodes` or `(node_type, node_id)`):** Every canvas node is either an `agent` or a `context`. API routes stay under `/v1/agents/{agent_id}` and `/v1/contexts/{context_id}` (with no `/v1/nodes/{node_type}/{node_id}` or `/v1/contexts/{id}/items` routes — collection items are child `contexts` rows accessed via `/v1/contexts/{collection_id}/children` and `/v1/contexts/{child_id}`). `node_flags` and `rbac_node_permissions` use real foreign keys (`agent_id` / `context_id`) rather than untyped `(node_type, node_id)` columns. All `Agent → Context` and `Agent → Agent` edges live in `agent_version_outputs` (dropping `agents.output_context_id` and retiring `canvas_output_context_id*` and `canvas_source_agent_ids` JSONB hacks).
  - **Group RBAC (Swimlane + Node, More Specific Wins) & `Users & Access`:** Tenant groups can be assigned at the **department swimlane** level or on an individual **node** (node overrides swimlane). Four permission levels:
    - `minimum`: see that the node exists on the canvas (no internal detail)
    - `view`: inspect internal detail (content, prompt, status, flags)
    - `edit`: edit content, prompt/config, connections, and address flags
    - `admin`: manage node access/RBAC, on/off state, and lifecycle
    - **Left-nav `Users & Access` (above `Usage & Billing`) & Auth0 Boundary:** Auth0 Organizations (`org_id`) handles authentication, user invites, and tenant SSO connections, while AIOrg Postgres (`rbac_groups`, `rbac_group_members`) owns customer-defined groups and swimlane/node ACLs (with optional mapping from SSO IdP group claims), because Auth0's native Roles are global to the Auth0 tenant rather than customer-authored per Organization.
- **Agent (`llm`) Specifics:**
  - Platform-curated `model` dropdown + versioned `prompt`/instruction (append-only `agent_versions`).
  - `allow_internet_access` boolean toggle (enables web search/fetch on normal LLM agents such as `Competitive Researcher`).
- **Connector (`python_connector`) & `Connection Secrets` Specifics:**
  - Left-nav `Connectors` item is renamed to **`Connection Secrets`**, gated by `rbac_groups.can_manage_secrets` (or `is_tenant_admin`, which implies `can_manage_secrets`).
  - Users in a group with `can_manage_secrets` create a secret by naming it, selecting its `provider` (`salesforce`, `zendesk`, `gong`, `jira`, `notion`, `github`, `cursor`, `zoom`), and entering the provider-specific credential fields; values are write-only (masked hint stored in metadata, raw secret stored behind `secret_ref`).
  - `GET /v1/secrets` returns a permission-scoped payload: full metadata (`masked_hint`, `metadata`, `used_by`) for `can_manage_secrets` callers, and a minimal `{id, name, connector_type}` projection for standard users (`view`/`edit` on a Connector node) so they can bind an existing secret from the dropdown without seeing `masked_hint`, `metadata`, or cross-graph `used_by` inventory.
  - **Keep current MCP action-availability topology:** Connectors expose action sets to feeding agents or sync external systems; do not collapse updater + MCP boundary pairs into deterministic-only sync nodes.
- **Specialist Consolidation (7 Starter Nodes → 2 Specialist Flavors):**
  - **Tavus Conversation (`inbound-sdr`, `in-app-ai-support`):** Identical specialist node type backed by a platform-shared Tavus API key (not customer secret). Both use the same config shape (embed surface, `max_duration_sec`, weighted variants with face replica, speech speed, greeting, and prompt); `Connections` determines which upstream context is read (`SDR Enablement` vs. `Product Documentation`) and which target collection receives transcripts (`Account & Prospect Conversations`).
  - **Agent Supervisor (`agent-supervisor`):** Read-only specialist with **no user-editable `Configure` settings**; inspects prompts, runs, and meetings to raise red flags and suggest best-practice templates.
  - **Reclassified to Standard `llm` Agents:** `competitive-researcher` (uses `allow_internet_access`), `support-agent`, `engineering-planning`, and `engineering-manager`.
- **Materialized Node Templates + Global Chat Co-Editing:**
  - Creating or wiring a node (e.g., `Engineering Manager → Cursor` vs. `Engineering Manager → Claude`) populates a draft from a materialized best-practice template.
  - The user edits directly or iterates with a **global chat agent** (which also surfaces `Agent Supervisor` recommendations), and commits a new `agent_version` only when the user **accepts** the solution.
- **Context Write Cardinality, Collection Modes & Universal Item Shape (`Properties + Markdown Body`):**
  - Every context item — whether a standalone `document`, a `guidance` doc, or a child item inside a `collection` — is unified as **Structured Properties (schema-typed header fields) + Markdown Body (versioned narrative)**, with append-only version history (`context_versions` + `version_sources` + `version_citations`).
  - `guidance` is a standalone `document` with `inputs = []` (human-owned, no upstream agent writers).
  - Single `document` (and `guidance`) contexts enforce the single-writer rule (at most one owning producer agent).
  - `collection` contexts allow **multiple writer nodes** (replacing the `canvas_output_context_id` JSON workaround) and declare an item schema (`schema_ref`) plus `collection_mode: 'append_only' | 'keyed'`:
    - `append_only` (Event/Transcript streams — e.g., `Account & Prospect Conversations`, `Meeting Transcripts`, `Release Notes`, `Closed-Won Handoffs`): runs insert new immutable child items with event properties (`account`, `source`, `recorded_at`, `duration`) + markdown body.
    - `keyed` (Work Items & CRM Entities — e.g., `PRDs`, `Bugs`, `Stories`, `Customer Issues`, `Escalations`, `Account Actions`, `Accounts`, `Opportunities`): runs upsert/version child items by key/ID with workflow or CRM properties (`status`, `priority`, `owner`, or commercial/operational fields mirrored to SQL projections when needed for report math) + markdown body.
  - One Collection UI pattern (left item navigator with property badges/filters + right property header + markdown editor) renders `Transcripts`, `Stories`, `PRDs`, and `Opportunities` alike.
- **Unified Right-Hand Node Drawer & Full-Screen Expand UI:**
  - Clicking any canvas node opens a right-side `Sheet` with a pinned header (`name`, `description`, `type` badge, `on/off` toggle) and five shared top tabs: `Configure` | `Status` | `Connections` | `Flags` | `Access`.
  - **`Status` Tab:** Live readout of active work and parallel execution units under the node's umbrella (concurrent Tavus sessions, parallel per-item workers over a collection, recent runs).
  - **`Configure` Tab Dispatch:** Dispatches by `handler_ref` / `schema_ref` when registered, falling back to the kind default (`agent-llm`, `connector`, `agent-specialist`, `document`/`collection`/`guidance`).
  - **Context `Configure` & Full-Screen Expand:** Inline markdown/version view (`document`/`guidance`) or child list + preview (`collection`), plus an **Expand** button (also on connected context rows in `Connections`) that opens a near-full-viewport modal `Dialog` (~90vw × 88vh, with a left child navigator for collections) and returns to the active drawer on `Esc`.
- **Bedrock, Langfuse, System vs. Tenant Prompts & Parallel Nodelets (`docs/architecture/agent_runtime.md`):**
  - **AWS Bedrock (`bedrock-runtime` Converse API)** executes LLM runs and backs the curated `model` dropdown.
  - **System Prompts vs. Tenant Prompts:** Customer-editable **Tenant Prompts** live in `agent_versions.prompt` in Postgres; platform-owned **System Prompts** (for `Agent Supervisor`, the Global Chat Co-Editor, and the runtime output/citation harness) are managed by the platform in code/Langfuse.
  - **Langfuse** serves as the trace/observability sink (`agent_runs.langfuse_trace_id`) and platform System Prompt store, while Postgres (`usage_events`) remains authoritative for tenant billing.
  - **Nodes as Buckets of Executables (Nodelets):** Each agent node is a logical bucket of executables; whether it processes collection changes serialized or spins up parallel **nodelets** is a scaling/performance/cost strategy inside the parent `agent_runs` wave bucket, surfaced live in the drawer's `Status` tab.
- **Dev vs. Prod Infrastructure Abstraction (`docs/architecture/infrastructure.md`):**
  - Isolate all environment-dependent infrastructure behind three factory-resolved `Protocol` adapters configured in `devops/local/.env` and `devops/prod/.env`:
    - `IdentityProvider` (`aiorg/auth.py`, `AUTH_MODE=dev_bypass | auth0`)
    - `SecretVault` (`aiorg/secrets.py`, `SECRET_BACKEND=local_vault | aws_secrets_manager`)
    - `LlmRuntime` (`aiorg/llm.py`, `LLM_BACKEND=local_deterministic | bedrock`)
  - Route handlers and domain services never branch on `APP_ENV`, and `APP_ENV=prod` fails closed with `RuntimeError` if any dev adapter mode is configured.

## Assumptions

- Auth0 / production identity remains behind the existing `get_auth_context` seam; RBAC group evaluation plugs into that seam.
- Existing `docs/decisions.md` invariants remain in force and are refined (not reversed) by reclassifying the 4 non-Tavus/non-Supervisor starter nodes to `llm` and relaxing single-writer uniqueness on `collection` contexts.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| Red flags: human notes vs automated signals? | Both; AI-authored (`Agent Supervisor`) is primary; humans can also flag; shared record shape with address lifecycle |
| Connector one-trick ponies / collapse MCP shells? | Keep current MCP action-availability model |
| Secret storage | Tenant secret pool + `secret_ref` (platform-shared key for Tavus) |
| Drawer layout for shared vs custom node fields | Right-hand `Sheet` with pinned header + `Configure \| Status \| Connections \| Flags \| Access` top tabs |
| Full-screen document/collection reader UX | Near-full-viewport modal `Dialog` (~90vw × 88vh) with left navigator rail for collections |
| Which starter nodes are truly `specialist`? | Only Tavus Conversation (`inbound-sdr`, `in-app-ai-support`) and `agent-supervisor`; the other 4 (`competitive-researcher`, `support-agent`, `engineering-planning`, `engineering-manager`) are standard `llm` agents |
| How do templates & chat co-editing version? | Template populates a draft; user iterates with global chat agent; accepting creates a new `agent_version` |
| Collection multi-writer & write modes | Drop single-writer limit on `collection` (keep on `document`); tag collections `append_only` vs `keyed` |
| RBAC hierarchy & levels | Groups assignable on department swimlane or node (more specific wins); 4 levels: `minimum \| view \| edit \| admin` |

## References

- `docs/architecture/data_architecture.md`
- `docs/architecture/ui_framework.md`
- `docs/prd/nodes.md`
- `docs/decisions.md`
