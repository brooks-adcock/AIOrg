# Approach: Guided Node Creation Wizard & Push/Pull Standardization

**Branch:** `26_12_14_node_wizard`

## Overview

Replace the flat 2-tab `NewNodeDialog` with a guided, multi-step **Node Creation Wizard** that separates UX taxonomy from storage internals, introduces context + directional connector templates, enforces safe unbound-connector defaults in both UI and API, auto-opens the right-hand `NodeDrawer` after creation, and standardizes external starter nodes on `Pull` / `Push` terminology:

1. **Unified Template Catalog & Starter Slug Migration (`009_node_wizard_templates.sql`):**
   - Extend `node_templates` to store both `agent` templates (Basic Agents, Tavus Specialist presets, Specialist Pull Connectors, directional MCP Pull/Push Agent templates) and `context` templates (`guidance`, `document`, `collection`) with `direction`, `handler_ref`, and opinionated `recommended_input_paths` / `recommended_output_paths`.
   - Migrate existing dogfood starter agent slugs/names (`*-sync` → `*-pull`, external `*-updater` → `*-push`) in place so `seed_dogfood()` stays idempotent without duplicating starter nodes.
2. **Backend Validation, Template Filters & Auto-Slug/Path Support (`services/api`):**
   - Enforce the unbound-connector invariant in `aiorg/nodes.py`: `create_agent` forces `is_enabled = False` when `executor_kind == 'python_connector'` and `connection_id is None`, and `patch_agent` rejects `is_enabled = True` with `400` (`NodeValidationError`) while the active version has no `connection_id`.
   - Ensure `create_agent` derives a clean default `handler_ref` (and stores `connector_type` in `config` when needed) so newly created `python_connector` and Tavus `specialist` nodes immediately render their proper `NodeDrawer` views and provider-filtered secrets dropdown.
   - Allow `POST /v1/agents` and `POST /v1/contexts` to auto-generate unique `slug` / `path` values when omitted (while remaining backward-compatible when explicitly passed).
   - Extend `GET /v1/templates` with optional filters (`target_type`, `executor_kind`, `context_node_kind`, `target_connector_type`, `direction`).
3. **Provider Catalog & Connection Secrets Alignment (`services/ui`):**
   - Add `src/lib/connector-catalog.ts` defining the 8 implemented providers (`Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`), their supported directions (`pull`, `push`), which `(provider, direction)` pairs are single-node deterministic **Specialist Connectors** (`gong:pull`, `zoom:pull`, `salesforce:pull`) vs. 2-node MCP Connector + Agent pairs, and each provider's bespoke setup fields.
   - Align `ConnectionSecretsView` (`CONNECTOR_TYPES` / `CONNECTOR_LABEL`) to those exact 8 providers so secrets created in the vault always match the wizard and drawer.
4. **Guided Multi-Step `NodeWizardDialog` & Auto-Open Drawer (`services/ui`):**
   - Compute the clicked department swimlane in `org-graph.tsx` from `computeDepartmentLanes(nodes, laneExtra)` and `flowY`, passing `initialDepartment` into `NodeWizardDialog`.
   - Build `src/components/graph/node-wizard-dialog.tsx` with clean step indicators, Back/Next navigation, and 4 specialized paths (Basic Agent, Specialist Agent [Tavus only], Context [Guidance/Document/Collection], and Connector [search → Pull/Push → 1-node Specialist or 2-node MCP pair]).
   - For 2-node Connector + Agent creation, place the two nodes side-by-side (`Connector` on the left for Pull, `Agent` on the left for Push, spaced `280px` horizontally snapped to the `20px` grid), wire `Connector → Agent` or `Agent → Connector` plus any matching recommended Context, and roll back the first node if the second `POST /v1/agents` fails.
   - Update `onCreated` to return the target `SelectedGraphNode` (the Connector if `connection_id` is unbound so the warning is visible immediately; otherwise the created/paired Agent or Context) so `App.tsx` refreshes the graph and opens `NodeDrawer` directly on that node.
   - Surface the unbound-secret warning banner and disabled `is_enabled` switch in `NodeDrawer` for any connector lacking a `connection_id`.

## Where the Code Goes

### Docs (`docs/`)
- **Create:** `docs/changes/26_12_14_node_wizard/{change_contract.json,decision_log.md,distillation.md,approach.md,plan.md,testing_plan.md,notes.md}`
- **Modify:** `docs/prd/nodes.md`, `docs/prd/prd.md`, `docs/architecture/data_architecture.md`, `docs/architecture/data_model.mmd`, `docs/architecture/data_dictionary.md`, `docs/architecture/api_contract.md` (Push/Pull starter naming, extended `node_templates` schema, unbound connector enablement rule, and Node Creation Wizard flow).

### Database (`services/db/`)
- **Create:** `services/db/migrations/009_node_wizard_templates.sql`
  - Alter `node_templates`:
    - Add `target_type text not null default 'agent' check (target_type in ('agent', 'context'))`
    - Drop `not null` on `executor_kind` and add `context_node_kind text check (context_node_kind is null or context_node_kind in ('document', 'collection', 'guidance'))`
    - Add check enforcing `(target_type = 'agent' and executor_kind is not null and context_node_kind is null) or (target_type = 'context' and context_node_kind is not null and executor_kind is null)`
    - Add `direction text check (direction is null or direction in ('pull', 'push'))`, `handler_ref text`, `default_collection_mode text check (default_collection_mode is null or default_collection_mode in ('append_only', 'keyed'))`, `default_schema_ref text`, `default_markdown text`, `default_properties jsonb not null default '{}'::jsonb`, `recommended_input_paths text[] not null default '{}'`, `recommended_output_paths text[] not null default '{}'`
  - Rename existing starter dogfood slugs/names in `agents` (and `node_flags.suggested_template_ref` / `agent_versions.template_ref` if referenced) from `* Sync` / external `* Updater` to `* Pull` / `* Push`.
- **Modify:** `services/db/Dockerfile.dev` — copy `009_node_wizard_templates.sql` into `/docker-entrypoint-initdb.d/`.

### API / Domain (`services/api/code/`)
- **Modify:** `services/api/code/aiorg/nodes.py` & `services/api/code/handlers/nodes.py`
  - `list_templates`: accept optional `target_type`, `executor_kind`, `context_node_kind`, `target_connector_type`, `direction` filters and return the extended template fields.
  - `create_agent`:
    - Auto-derive unique `slug` from `name` when `slug` is omitted or empty.
    - Force `is_enabled = False` when `executor_kind == 'python_connector'` and `connection_id is None`.
    - Populate `handler_ref` from template or default (`connector.<provider>` / `specialist.tavus_sdr`) and ensure `config.connector_type` is stored when creating a `python_connector`.
    - Support Tavus specialist defaults (preset config / surface creation if needed) so created Tavus nodes open cleanly in `NodeDrawer`.
  - `patch_agent`: reject `is_enabled = True` with `400` (`NodeValidationError`) when the agent's active version has `executor_kind == 'python_connector'` and `connection_id is None`.
  - `create_context`: auto-derive unique `path` from `department` + `title` when `path` is omitted or empty; support `template_ref` to seed `default_collection_mode`, `default_schema_ref`, `default_properties`, and `default_markdown`.
- **Modify:** `services/api/code/aiorg/seed.py`
  - Rename the 9 external starter nodes (`gong-pull`, `zoom-pull`, `salesforce-pull`, `zendesk-pull`, `salesforce-account-push`, `salesforce-opportunity-push`, `zendesk-push`, `notion-push`, `jira-push`) and update their labels/subtitles.
  - Seed the expanded `node_templates` catalog:
    - Basic Agent templates (existing 5 + general drafting/research templates with `recommended_input_paths` / `recommended_output_paths`)
    - Tavus Specialist presets (`tavus-inbound-sdr`, `tavus-in-app-support`)
    - Context templates across `guidance` (*Product Strategy*, *Positioning & Tone*, *Architecture Standards*), `document` (*Enablement Brief*, *Battlecard*, *Product Documentation*), and `collection` (*Transcript Stream*, *Work Items / PRDs*, *Customer Issues / Bugs*, *CRM Accounts*)
    - Directional Connector & paired Agent templates (`pull` and `push` across the 8 implemented providers, flagging `gong:pull`, `zoom:pull`, `salesforce:pull` as deterministic `python_connector` Specialist Connectors).
- **Modify:** `services/api/code/tests/test_nodes.py`, `services/api/code/tests/test_graph.py`, `services/api/code/tests/test_secrets.py`.

### UI (`services/ui/code/`)
- **Create:** `services/ui/code/src/lib/connector-catalog.ts`
  - Shared single source of truth for the 8 implemented providers, labels, descriptions, supported `Pull`/`Push` directions, Specialist Connector flags (`gong:pull`, `zoom:pull`, `salesforce:pull`), and bespoke provider setup field definitions.
- **Create:** `services/ui/code/src/components/graph/node-wizard-dialog.tsx`
  - Guided multi-step `Dialog` replacing `NewNodeDialog`:
    - **Step 1 (Type):** 3 sections — **Agent** (`Basic Agent`, `Specialist Agent`), **Context** (`Guidance`, `Document`, `Collection`), **Connector** (`Connector`).
    - **Step 2 (Choose):**
      - Basic Agent → Agent template cards + *Blank / None of these*.
      - Specialist Agent → Specialist picker (**Tavus Conversation** only) → Tavus preset (*Inbound SDR*, *In-App AI Support*, *Blank*).
      - Context → Kind-filtered context templates + *Blank*.
      - Connector → Search input defaulted to providers already active on the canvas (derived from current graph nodes), filtering the 8 implemented providers → **Pull** / **Push** toggle → for MCP connectors, directional Agent templates + *Blank agent*.
    - **Step 3 (Configure & Create):**
      - Name/Title, Description, Department dropdown (pre-filled from clicked swimlane; `slug`/`path` hidden).
      - Kind-specific minimal fields (model/internet/prompt for Basic Agent; Tavus duration/greeting/prompt for Tavus; collection mode + starter markdown for Context; bespoke provider options + provider-filtered Connection Secret dropdown + paired Agent name/prompt for Connectors).
      - Unbound secret warning banner explaining the Connector will be created **Off** until a secret is bound.
      - Recommended Context selector (auto-selected when the template's recommended path exists on the graph; editable dropdown of compatible existing contexts or "Leave unwired").
- **Modify:** `services/ui/code/src/components/graph/org-graph.tsx` & `services/ui/code/src/App.tsx`
  - Remove inline `NewNodeDialog` and mount `NodeWizardDialog`.
  - Pass clicked swimlane `initialDepartment`, existing graph nodes (for default project connector list & recommended context matching), and `onCreated(selectedNode)` to auto-open `NodeDrawer`.
- **Modify:** `services/ui/code/src/components/graph/node-drawer.tsx`
  - Show a clear warning and disable the header `on/off` toggle for `python_connector` nodes with no bound `connection_id` until a secret is bound.
- **Modify:** `services/ui/code/src/components/secrets/connection-secrets-view.tsx`
  - Import the 8 canonical providers from `src/lib/connector-catalog.ts` so `Connection Secrets` and the wizard share one provider list.

## Patterns Followed
- Preserves `/v1/agents` and `/v1/contexts` resource boundaries and existing RLS / RBAC permission checks.
- Reuses vendored shadcn `Dialog`, `Button`, `Input`, `Textarea`, `Badge`, `Card`, `Label` primitives and semantic CSS tokens in `src/index.css` (zero new dependencies; passes `npm run lint` token checks).
- Keeps wizard creation lean by delegating deep co-editing, version history, and complex multi-edge wiring to the auto-opened `NodeDrawer`.
