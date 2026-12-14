# Decision Log

**Branch:** `26_12_14_node_wizard`
**Created:** `2026-12-14`

## Context

The initial `NewNodeDialog` in `org-graph.tsx` mirrored raw database tables (`Agent / Connector` vs `Context`), exposed internal fields like `slug` and `path`, omitted specialist/template/secret/wiring setup, and could not express directional external integrations cleanly. We want an intuitive, extensible Node Creation Wizard that stays lean to reach a functional system quickly while establishing the right taxonomy and framework.

## Decisions Made

- **Step 1 Taxonomy — Three Top-Level Sections:**
  - **Agent:** `Basic Agent`, `Specialist Agent`
  - **Context:** `Guidance`, `Document` (kept as `Document`, not renamed), `Collection`
  - **Connector:** `Connector` (own top-level section rather than nested under Agent or Context; storage remains `agents.executor_kind = 'python_connector'`)
- **Templates Everywhere (With Blank Escape Hatch):**
  - `Basic Agent` offers best-practice agent templates + **Blank / None of these**.
  - `Context` (`Guidance`, `Document`, `Collection`) offers kind-filtered context templates + **Blank**.
  - Templates carry opinionated recommended Context wiring (`recommended_input_paths`, `recommended_output_paths`); if a recommended Context already exists on the graph, the wizard auto-selects it. If it does not exist yet, the wizard leaves the slot unwired rather than creating a 3rd Context node inline (keeps v1 simple).
- **Specialist Agent Scope & Extensibility:**
  - `Agent Supervisor` is a singleton platform-managed node and is **excluded** from user creation.
  - Keep a dedicated Specialist picker step so the UI framework is ready for future specialists, with **Tavus Conversation** as the only selectable specialist for now (offering presets such as *Inbound SDR*, *In-App AI Support*, and *Blank Tavus*).
- **Directional Connectors (`Pull` / `Push`) & Provider-Driven Node Shape:**
  - Connector Step 1 stays a single **Connector** choice; provider + direction (`Pull` or `Push`) determines the resulting node shape so users think in terms of the tool they want, not internal node mechanics.
  - Connector search shows only the **8 implemented providers** (`Salesforce`, `Zendesk`, `Gong`, `Jira`, `Notion`, `GitHub`, `Cursor`, `Zoom`), defaulting to providers already present in the project until search filters the list.
  - Deterministic **Specialist Connectors** (`Gong Pull`, `Zoom Pull`, `Salesforce Pull`) configure as a single `python_connector` node with bespoke provider options.
  - MCP Connectors (`GitHub`, `Zendesk`, `Jira`, `Notion`, `Cursor`, `Salesforce Push`) show directional agent templates + **Blank agent** and create a wired **2-node pair** (`Connector → Agent` for Pull, `Agent → Connector` for Push).
- **Unbound Connector Guardrail:**
  - Users may create a Connector without binding a Connection Secret, but the node is forced `is_enabled = false` (`Off`) with a clear warning until a secret is bound. Enforced in both the wizard UI and backend API (`POST /v1/agents` and `PATCH /v1/agents/{id}`).
- **Reduced Form Noise & Auto-Open Drawer:**
  - Department is pre-filled from the swimlane where the user right-clicked and presented as an editable dropdown.
  - `slug` (agents/connectors) and `path` (contexts) are hidden and auto-derived from name/title + department (with collision disambiguation).
  - Prompt co-editing stays in the right-hand `NodeDrawer` (`Configure` tab), not inside the wizard.
  - On Create, auto-open the right-hand `NodeDrawer` (Connector drawer if secret-unbound so the warning is immediate; otherwise the created/paired Agent or Context drawer).
- **Push/Pull Naming Standardization:**
  - Retire `* Sync` and external `* Updater` terminology in favor of explicit `Pull` / `Push` across the 9 external starter nodes:
    - `Gong Sync` → `Gong Pull`
    - `Zoom Sync` → `Zoom Pull`
    - `Salesforce Sync` → `Salesforce Pull`
    - `Zendesk Sync` → `Zendesk Pull`
    - `Salesforce Account Updater` → `Salesforce Account Push`
    - `Salesforce Opportunity Updater` → `Salesforce Opportunity Push`
    - `Zendesk Updater` → `Zendesk Push`
    - `Notion Updater` → `Notion Push`
    - `Jira Updater` → `Jira Push`
  - Keep internal AIOrg CRM agents (`Account Updater`, `Opportunity Updater`) unchanged because they update AIOrg's own CRM contexts rather than pushing to external systems.
- **Connection Secrets Provider Alignment:**
  - Align `ConnectionSecretsView`'s provider list with the backend's 8 supported user-facing connector types (`salesforce`, `zendesk`, `gong`, `jira`, `notion`, `github`, `cursor`, `zoom`).

## Assumptions

- `26_12_14_node_wizard` branches from `26_12_11_node_arch` and builds on Migrations `007` and `008`.
- When creating a 2-node Connector + Agent pair, executing two sequential `POST /v1/agents` calls with client-side cleanup (`DELETE` step-1 node if step-2 fails) is sufficient for v1 without introducing a new composite API route.
- Renaming starter slugs in Migration `009` before `seed_dogfood()` runs prevents duplicate starter nodes on existing local databases.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| Where does Connector belong in Step 1? | Own top-level section alongside Agent and Context |
| Should Basic Agent offer templates? | Yes, with "None of these" / Blank |
| Rename Document to Basic Context? | No, keep Document |
| Include Agent Supervisor in Specialist Agent? | No; Tavus Conversation only for now, keeping the Specialist picker step for framework extensibility |
| Can Context also pick from a template? | Yes (kind-filtered + Blank) |
| Connector direction & paired agent? | Connectors are directional (Pull / Push); MCP connectors show directional agent templates (+ Blank) and create 2 wired nodes; deterministic pulls (`Gong`, `Zoom`, `Salesforce`) are single-node Specialist Connectors |
| Auto-fill Department and hide slug/path? | Yes—Department pre-selected as an editable dropdown; slug/path hidden |
| Unbound Connection Secret behavior? | Allow creating unbound, forced Off with a clear warning until a secret is bound |
| Connector search scope? | Implemented providers only (8 providers), defaulting to ones already in the project |
| Inline creation of missing recommended Contexts? | Defer for simplicity; auto-select if on graph, otherwise wire in drawer |
| Prompt co-editing in wizard vs drawer? | Keep in drawer; auto-open right-hand drawer after Create |
| Rename Sync / external Updater nodes to Pull / Push? | Yes, standardize all 9 external starter nodes on Pull / Push |

## References

- `docs/decisions.md`
- `docs/prd/nodes.md`
- `docs/changes/26_12_11_node_arch/decision_log.md`
- `docs/architecture/api_contract.md`
- `docs/architecture/data_dictionary.md`
