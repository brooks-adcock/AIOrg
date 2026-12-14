# Distillation

**Branch:** `26_12_14_node_wizard`

## Goal

Replace the flat `NewNodeDialog` with a guided, multi-step **Node Creation Wizard** organized into three categories (**Agent**, **Context**, **Connector**), backed by agent + context + directional connector templates, Tavus-only Specialist creation, provider/direction-driven Connector flows (1-node Specialist Connectors vs. 2-node MCP Connector + Agent pairs), enforced-off unbound connectors, auto-opened `NodeDrawer`, aligned 8-provider `Connection Secrets`, and `Pull`/`Push` naming standardization.

## Key Context (from `26_12_11_node_arch` + `26_12_14_node_wizard` Decisions)

### 1. Underlying Data & API Model (Unchanged Invariants)
- Every canvas node is either an `agent` (`/v1/agents`) or a `context` (`/v1/contexts`). No `/v1/nodes` routes.
- `agents` + `agent_versions` hold `executor_kind in ('llm', 'python_connector', 'specialist')`.
- `contexts` hold `node_kind in ('document', 'guidance', 'collection')` with `collection_mode in ('append_only', 'keyed')` and universal `Properties + Markdown Body` storage.
- All `Context → Agent` edges live in `agent_version_sources`; all `Agent → Context` and `Agent → Agent` edges live in `agent_version_outputs` (DB triggers enforce zero writers on `guidance` and single writer on `document`).
- `connector_connections` stores named, provider-scoped, write-only secrets (`secret_ref`, `masked_hint`), bound via `agent_versions.connection_id`.

### 2. Wizard Taxonomy & Flows
- **Step 1 — Pick Node Type (3 sections):**
  - **Agent:** `Basic Agent` · `Specialist Agent`
  - **Context:** `Guidance` · `Document` · `Collection`
  - **Connector:** `Connector`
- **Common UX rules:**
  - Department is pre-filled from the right-clicked swimlane (`computeDepartmentLanes` hit-test on `flowY`) and remains an editable dropdown.
  - `slug` (agents/connectors) and `path` (contexts) are hidden and auto-derived (with unique suffixing on collision).
  - Every template list includes a **Blank / None of these** option.
  - Template recommended contexts (`recommended_input_paths`, `recommended_output_paths`) are auto-selected when matching contexts already exist on the graph; missing contexts are NOT created inline in v1.
  - After Create, auto-open the right-hand `NodeDrawer` (Connector drawer if secret-unbound, otherwise the created/paired Agent or Context drawer).
- **Flow A — Basic Agent:** Step 1 → Step 2 (Agent template + Blank) → Step 3 (Quick setup: name, description, department, model, internet access, starter prompt, recommended context wiring) → Create.
- **Flow B — Specialist Agent:** Step 1 → Step 2 (Specialist picker: **Tavus Conversation** only; `Agent Supervisor` excluded) → Step 3 (Tavus preset: *Inbound SDR*, *In-App AI Support*, *Blank Tavus* + bespoke Tavus fields + recommended knowledge/transcript contexts) → Create.
- **Flow C — Context (`Guidance` | `Document` | `Collection`):** Step 1 → Step 2 (Kind-filtered context template + Blank) → Step 3 (Title, description, department, Collection mode if `collection`, starter properties/markdown) → Create.
- **Flow D — Connector:** Step 1 → Step 2 (Search over the 8 implemented providers, defaulted to providers already in the project: `Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`) → Step 3 (Direction: **Pull** or **Push**; for MCP connectors, also pick directional Agent template + Blank) → Step 4 (Bespoke provider setup + Connection Secret dropdown + paired agent basics & recommended Context when 2-node) → Create.
  - Deterministic **Specialist Connectors** (`Gong Pull`, `Zoom Pull`, `Salesforce Pull`) create **1 node** (`python_connector`) wired directly to the recommended/selected Context.
  - MCP Connectors (`GitHub`, `Zendesk`, `Jira`, `Notion`, `Cursor`, `Salesforce Push`) create **2 wired nodes** placed side-by-side (`Connector → Agent` for Pull, `Agent → Connector` for Push).
  - If no Connection Secret is selected, the Connector is created with `is_enabled = false` and a clear warning banner; API enforces that unbound connectors cannot be enabled (`400`).

### 3. Template Catalog (`009_node_wizard_templates.sql`)
- Extends `node_templates` with `target_type ('agent' | 'context')`, `context_node_kind`, `default_collection_mode`, `default_schema_ref`, `default_markdown`, `default_properties`, `direction ('pull' | 'push')`, `handler_ref`, `recommended_input_paths`, `recommended_output_paths`.
- Served via `GET /v1/templates` with optional query filters.

### 4. Push/Pull Naming Standardization & Provider Alignment
- Rename the 9 external starter nodes in Migration `009`, `seed.py`, docs, and tests: `Gong Pull`, `Zoom Pull`, `Salesforce Pull`, `Zendesk Pull`, `Salesforce Account Push`, `Salesforce Opportunity Push`, `Zendesk Push`, `Notion Push`, `Jira Push` (leaving internal `Account Updater` and `Opportunity Updater` unchanged).
- Align `services/ui/code/src/components/secrets/connection-secrets-view.tsx` provider options to the backend's 8 user-facing providers (`salesforce`, `zendesk`, `gong`, `jira`, `notion`, `github`, `cursor`, `zoom`).

## Read also
- `docs/decisions.md`
- `docs/changes/26_12_14_node_wizard/decision_log.md`
- `docs/changes/26_12_14_node_wizard/change_contract.json`
- `docs/changes/26_12_14_node_wizard/plan.md`
