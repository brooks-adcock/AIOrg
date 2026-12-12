# Distillation

**Branch:** `26_12_11_node_arch`

## Goal

Establish a parsimonious node architecture spec covering all canvas nodes (contexts, LLM agents, connectors, specialists), shared chrome, red flags, swimlane-inherited group RBAC, collection write semantics, best-practice templates with global chat co-editing, and the unified right-hand drawer UI.

## Settled Node Architecture Spec

### 1. All Canvas Nodes (Agents & Contexts)
- **Identity & Wiring:** `name`, `description`, `type`, `inputs`, `outputs`
- **Enablement:** `is_enabled` (on/off toggle on both agents and contexts)
- **Red Flags:** `{ id, agent_id?, context_id?, concern, author_type, author_id, created_at, addressed, addressed_by?, addressed_at? }` — authored primarily by `Agent Supervisor` (AI) and optionally by humans, linked via real foreign keys (`agent_id` or `context_id`).
- **RBAC (`Access`) & `Users & Access` Menu:** Tenant groups assigned on a **department swimlane** or an individual **node** (**more specific wins**). Four levels:
  - `minimum` — see that the node exists on the graph canvas; no internal detail
  - `view` — read internal detail (content, prompt, status, flags)
  - `edit` — edit content/prompt/config/connections and mark flags addressed
  - `admin` — manage node RBAC, on/off state, and lifecycle
  - **Left-nav `Users & Access` (just above `Usage & Billing`):** Home for managing users, groups + group membership, and Auth0 SSO. Auth0 Organizations (`org_id`) owns auth, invites, and SSO connections; AIOrg Postgres (`rbac_groups`, `rbac_group_members`) owns tenant-created groups and swimlane/node ACLs (optionally mapped from SSO IdP group claims).

### 2. Node Kinds & `Configure` Payloads
- **Standard Agent (`llm`):**
  - Curated `model` dropdown + versioned `prompt` (`agent_versions`)
  - `allow_internet_access` boolean toggle (covers `Competitive Researcher`)
  - Reclassified from `specialist` → `llm`: `competitive-researcher`, `support-agent`, `engineering-planning`, `engineering-manager`
- **Connector (`python_connector`) & `Connection Secrets`:**
  - Left-nav `Connectors` becomes **`Connection Secrets`**, gated to groups with `can_manage_secrets` (or `is_tenant_admin`).
  - Each secret record (`connector_connections`) is named and scoped to a `provider` (`connector_type`), storing write-only credentials behind `secret_ref` plus a `masked_hint` and non-secret provider metadata.
  - `GET /v1/secrets` returns full metadata (`masked_hint`, `metadata`, `used_by`) for `can_manage_secrets` callers and minimal `{id, name, connector_type}` for standard users binding a Connector node (`Configure` dropdown).
  - Preserves current MCP action-availability and inbound/outbound sync topology.
- **Specialist (`specialist`) — Only 2 Flavors:**
  - **Tavus Conversation (`inbound-sdr`, `in-app-ai-support`):** Same node type & config shape (`max_duration_sec`, embed surface, weighted variants with face replica, speech speed, greeting, prompt), backed by a platform-shared Tavus API key; `Connections` sets input context and target transcript collection
  - **Agent Supervisor (`agent-supervisor`):** No user-editable `Configure` settings; inspects meetings/prompts/runs to raise red flags and suggest templates
- **Context (`document` | `guidance` | `collection`) — Universal `Properties + Markdown Body` Shape:**
  - Every context item (standalone `document`/`guidance` or child item inside a `collection`) shares one primitive shape: **Structured Properties (typed header fields) + Markdown Body (versioned narrative)**, plus append-only version history (`context_versions`).
  - `guidance` = a standalone `document` with `inputs = []` (human-authored only; no upstream agent writers).
  - `document` = single-writer rule (at most 1 producer agent); inline property header + markdown editor + version history in drawer.
  - `collection` = multi-writer allowed (replaces `canvas_output_context_id` config hack); defines item property schema (`schema_ref`) and `collection_mode: 'append_only' | 'keyed'`:
    - `append_only` (`Conversations`, `Meeting Transcripts`, `Release Notes`, `Closed-Won Handoffs`): runs insert immutable child items (event properties + markdown body).
    - `keyed` (`PRDs`, `Bugs`, `Stories`, `Customer Issues`, `Escalations`, `Account Actions`, `Accounts`, `Opportunities`): runs upsert/version child items in place by key/ID (workflow or CRM properties + markdown body, with SQL projections for domains needing deterministic report math).
  - One Collection UI (left item navigator with property filters/badges + right property header + markdown body editor) serves all collections.

### 3. Templates & Global Chat Co-Editing
- Materialized **Best-Practice Templates** prefill draft settings for node + target pairings (e.g., `Engineering Manager → Cursor` vs. `Engineering Manager → Claude`).
- Users iterate on drafts manually or with the **global chat agent** (which also surfaces `Agent Supervisor` suggestions); accepting the draft commits a new `agent_version`.

### 4. Unified Right-Hand Drawer & Expand Modal
- Clicking any canvas node opens a right-side `Sheet`:
  - **Pinned header:** `name`, `description`, `type` badge, `on/off` toggle
  - **Top tabs:** `Configure` | `Status` | `Connections` | `Flags` | `Access`
  - **`Status` tab:** Live readout of active **nodelets** (parallel execution units inside the node's bucket), queue depth, and recent runs
  - **`Connections` tab:** Free Context wiring on `llm` agents; slot-constrained wiring on `specialist` and `python_connector` nodes
  - **Expand modal:** Clicking **Expand** in a Context drawer or on a connected context row in `Connections` opens a near-full-viewport `Dialog` (~90vw × 88vh, with a left child navigator rail for collections and version history), returning to the drawer on `Esc`

### 5. Runtime: Bedrock, Langfuse, System vs. Tenant Prompts & Nodelets (`docs/architecture/agent_runtime.md`)
- **Bedrock Converse:** Unified LLM execution & curated `model` list.
- **Tenant Prompts vs. System Prompts:** Tenant Prompts live in `agent_versions.prompt` (Postgres); System Prompts govern `Agent Supervisor`, the Global Chat Co-Editor, and the runtime harness (code/Langfuse).
- **Langfuse:** Trace sink (`agent_runs.langfuse_trace_id`) + System Prompt management; billing stays in Postgres `usage_events`.
- **Nodelets:** A node is a bucket of executables; serialized vs. parallel nodelets over collection changes is a scaling/cost strategy inside the node's wave run.

## Read also
- `docs/decisions.md`
- `docs/changes/26_12_11_node_arch/decision_log.md`
- `docs/changes/26_12_11_node_arch/change_contract.json`
