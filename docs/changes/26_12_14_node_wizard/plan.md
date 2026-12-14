# Plan — `26_12_14_node_wizard`

**Goal:** Build a guided, multi-step Node Creation Wizard across three categories (**Agent**, **Context**, **Connector**) with agent/context/directional-connector templates, Tavus-only Specialist creation, provider/direction-driven Connector flows (1-node Specialist Connectors vs. 2-node MCP Connector + Agent pairs), forced-off unbound connectors in UI and API, auto-opened `NodeDrawer`, aligned 8-provider `Connection Secrets`, and `Pull`/`Push` naming standardization.

Every phase has an explicit **Testing Gate** that must pass before advancing to the next phase.

---

## Phase 1 — Schema Migration (`009_node_wizard_templates.sql`) & Push/Pull Starter Graph Rename
**What:** Add `services/db/migrations/009_node_wizard_templates.sql` (extending `node_templates` with `target_type`, `context_node_kind`, `direction`, `handler_ref`, `default_collection_mode`, `default_schema_ref`, `default_markdown`, `default_properties`, `recommended_input_paths`, and `recommended_output_paths`, and migrating existing starter dogfood `* Sync` / external `* Updater` slugs and names to `* Pull` / `* Push`), wire it into `services/db/Dockerfile.dev`, and update `services/api/code/aiorg/seed.py` with the renamed 9 external starter nodes plus seeded agent, Tavus specialist, context, and directional connector templates.
**Why:** Establishes the unified template catalog and Push/Pull naming baseline without duplicating starter nodes on existing databases.
**Files:**
- `services/db/migrations/009_node_wizard_templates.sql`
- `services/db/Dockerfile.dev`
- `services/api/code/aiorg/seed.py`
- `services/api/code/tests/test_graph.py`
- `services/api/code/tests/test_secrets.py`
**Testing Gate:**
- Apply `009_node_wizard_templates.sql` and run `docker exec aiorg-api-1 pytest /app/code/tests/test_seed.py /app/code/tests/test_graph.py /app/code/tests/test_secrets.py`.
- Verify `seed_dogfood()` is idempotent and yields the 9 renamed Push/Pull external nodes (`Gong Pull`, `Zoom Pull`, `Salesforce Pull`, `Zendesk Pull`, `Salesforce Account Push`, `Salesforce Opportunity Push`, `Zendesk Push`, `Notion Push`, `Jira Push`) with zero duplicate old slugs and `Account Updater` / `Opportunity Updater` intact.
- Verify `node_templates` check constraint enforces valid agent vs. context template rows and seeds all template categories cleanly.
**Depends on:** —
**Status:** ⬜

---

## Phase 2 — Backend Wizard Support, Template Filters & Unbound Connector Guardrails
**What:** Update `services/api/code/aiorg/nodes.py` and `services/api/code/handlers/nodes.py` to:
1. Filter `GET /v1/templates` by `target_type`, `executor_kind`, `context_node_kind`, `target_connector_type`, and `direction`, returning the extended fields (`recommended_input_paths`, `recommended_output_paths`, `handler_ref`, context defaults).
2. Auto-derive unique `slug` (on `POST /v1/agents`) and `path` (on `POST /v1/contexts`) when omitted, and accept `template_ref` on `POST /v1/contexts` to seed context defaults.
3. Populate `handler_ref` and `config.connector_type` cleanly on `POST /v1/agents` for `python_connector` and Tavus `specialist` nodes (ensuring newly created Tavus nodes initialize an embed surface and default variant config).
4. Enforce the unbound-connector invariant: `POST /v1/agents` forces `is_enabled = False` when `executor_kind == 'python_connector'` and `connection_id is None`, and `PATCH /v1/agents/{id}` returns `400` if a caller tries to set `is_enabled = True` while the active version has no `connection_id`.
**Why:** Guarantees safe creation semantics, hidden slug/path derivation, and API-level enforcement of unbound connector rules before wiring the UI.
**Files:**
- `services/api/code/aiorg/nodes.py`
- `services/api/code/handlers/nodes.py`
- `services/api/code/tests/test_nodes.py`
**Testing Gate:**
- Run `docker exec aiorg-api-1 pytest /app/code/tests` (all existing and new backend tests pass).
- Verify creating a `python_connector` without `connection_id` persists `is_enabled = false`, attempting `PATCH /v1/agents/{id}` with `{"is_enabled": true}` returns `400`, and binding a secret then enabling succeeds.
- Verify `POST /v1/agents` (Basic Agent, Tavus Specialist, Specialist Connector, and 2-node MCP Connector + paired Agent) and `POST /v1/contexts` (with `template_ref` and omitted `path`) succeed and auto-disambiguate duplicate names.
**Depends on:** Phase 1
**Status:** ⬜

---

## Phase 3 — Shared Connector Catalog & `Connection Secrets` Provider Alignment
**What:** Create `services/ui/code/src/lib/connector-catalog.ts` holding the canonical 8 implemented providers (`Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`), their supported `Pull`/`Push` directions, Specialist Connector flags (`gong:pull`, `zoom:pull`, `salesforce:pull`), and bespoke provider setup fields; update `services/ui/code/src/components/secrets/connection-secrets-view.tsx` to consume this shared catalog; and update `services/ui/code/src/components/graph/node-drawer.tsx` to display the unbound-secret warning and disable the header `on/off` toggle for connectors with `connection_id == null`.
**Why:** Eliminates provider drift between `Connection Secrets`, the wizard, and the drawer, and makes the unbound-connector state unmistakable in the drawer.
**Files:**
- `services/ui/code/src/lib/connector-catalog.ts`
- `services/ui/code/src/components/secrets/connection-secrets-view.tsx`
- `services/ui/code/src/components/graph/node-drawer.tsx`
**Testing Gate:**
- Run `docker exec aiorg-ui-1 npm run lint` and `docker exec aiorg-ui-1 npm run build`.
- Verify `Connection Secrets` Add Secret dropdown lists the exact 8 backend-supported providers and an unbound Connector drawer shows the warning and disables enabling until a secret is saved.
**Depends on:** Phase 2
**Status:** ⬜

---

## Phase 4 — Guided Multi-Step `NodeWizardDialog` & Canvas Integration
**What:** Build `services/ui/code/src/components/graph/node-wizard-dialog.tsx` implementing the 3-section Step 1 (**Agent**: Basic / Specialist; **Context**: Guidance / Document / Collection; **Connector**: Connector) and all 4 guided branch flows:
- **Basic Agent:** Template picker (+ Blank) → Quick setup + recommended Context auto-selection → Create.
- **Specialist Agent:** Specialist picker (**Tavus Conversation** only; `Agent Supervisor` excluded) → Tavus preset (*Inbound SDR*, *In-App AI Support*, *Blank*) + bespoke Tavus fields + slot-constrained Context selectors → Create.
- **Context:** Kind-filtered template picker (+ Blank) → Quick setup (Collection mode for Collections, starter markdown/properties) → Create.
- **Connector:** Provider search (defaulted to providers already present on the canvas, limited to the 8 implemented providers) → **Pull** / **Push** → single-node bespoke setup for Specialist Connectors (`Gong Pull`, `Zoom Pull`, `Salesforce Pull`) OR directional Agent template (+ Blank) + 2-node side-by-side creation for MCP Connectors (`Connector → Agent` or `Agent → Connector`, with rollback if step 2 fails).
Wire `org-graph.tsx` and `App.tsx` to replace `NewNodeDialog`, detect `initialDepartment` from the right-clicked swimlane (`computeDepartmentLanes`), hide `slug`/`path`, and auto-open `NodeDrawer` on the newly created node (Connector drawer if secret-unbound, otherwise Agent/Context drawer).
**Why:** Delivers the complete intuitive, extensible node creation flow end-to-end.
**Files:**
- `services/ui/code/src/components/graph/node-wizard-dialog.tsx`
- `services/ui/code/src/components/graph/org-graph.tsx`
- `services/ui/code/src/App.tsx`
**Testing Gate:**
- Run `docker exec aiorg-ui-1 npm run lint` (`oxlint` + `check-tokens.mjs`) and `docker exec aiorg-ui-1 npm run build`.
- Verify in browser:
  - Right-click inside a department lane → wizard opens with that department pre-selected in the dropdown and `slug`/`path` hidden.
  - Create a Basic Agent (from template and from Blank) → recommended Context auto-selected if on graph → drawer auto-opens on the new agent.
  - Create a Specialist Agent → only Tavus Conversation is listed (`Agent Supervisor` absent) → creates Tavus node and opens Tavus drawer.
  - Create Guidance, Document, and Collection nodes (from template and from Blank) → opens Context drawer.
  - Create a Specialist Connector (`Gong Pull`) unbound → forced `Off` with warning → opens Connector drawer with warning visible.
  - Create an MCP Connector pair (e.g., `GitHub` Pull or `Jira` Push with template + Blank) → creates 2 wired nodes side-by-side in the lane and opens the appropriate drawer.
**Depends on:** Phase 3
**Status:** ⬜

---

## Phase 5 — PRD & Architecture Documentation Sync
**What:** Update `docs/prd/nodes.md`, `docs/prd/prd.md`, `docs/architecture/data_architecture.md`, `docs/architecture/data_model.mmd`, `docs/architecture/data_dictionary.md`, and `docs/architecture/api_contract.md` to document the Push/Pull starter naming, extended `node_templates` schema and query filters, auto-derived `slug`/`path`, unbound connector enablement rule, and Node Creation Wizard flow.
**Why:** Keeps authoritative docs in sync with the implemented schema, API, and UI.
**Files:**
- `docs/prd/nodes.md`
- `docs/prd/prd.md`
- `docs/architecture/data_architecture.md`
- `docs/architecture/data_model.mmd`
- `docs/architecture/data_dictionary.md`
- `docs/architecture/api_contract.md`
**Testing Gate:**
- Run full backend `docker exec aiorg-api-1 pytest /app/code/tests` plus UI `docker exec aiorg-ui-1 npm run lint` and `docker exec aiorg-ui-1 npm run build`.
- Confirm zero stale references to the renamed `* Sync` / external `* Updater` starter nodes in updated PRD/architecture docs.
**Depends on:** Phase 4
**Status:** ⬜
