# Distillation

**Branch:** `26_12_16_supervisor`

## Goal

Implement the omnipotent `Agent Supervisor` (`specialist.agent_supervisor`) using a Two-Tier Hybrid architecture, make it an edge-free non-deletable singleton on the org graph, meter all supervision token burn to `usage_events` (`metadata.category = "supervision"`), and wire the left-nav `Red Flags` view with a live `Agent Supervisor` status, control, and token-burn header.

## Settled Design

1. **Omniscient Singleton (`agent-supervisor` / `specialist.agent_supervisor`):**
   - Lives in the `Operations` swimlane with **zero explicit graph connections** (`source_keys = []`) and `is_enabled = true`, `trigger_mode = 'reactive'`, `debounce_seconds = 2`.
   - **Non-deletable:** `DELETE /v1/agents/{id}` and MCP `mutate_agent(action='delete')` reject deletion of `agent-supervisor` with `400` / `NodeValidationError`; `NodeDrawer` hides `Delete node` on `Agent Supervisor`.
   - **Connection-locked & read-only config:** `PUT /v1/agents/{id}/connections` rejects explicit wiring on `agent-supervisor`; `NodeDrawer` `Configure` and `Connections` tabs render read-only notices, while `Status` (and the `Red Flags` page header) exposes `Run now` and `Stop`.

2. **Tier A — Synchronous 0-Token Hooks (`aiorg/supervisor.py`):**
   - **SME Assessment Flagging:** Whenever an agent or context mutation is committed (via MCP/chat `force: true` or REST drawer endpoints `create_agent`, `create_agent_version`, `put_agent_connections`, `create_context`, `create_context_version`, `upsert_collection_child`), `_evaluate_sme_assessment` evaluates the change:
     - If `assessment in ('worried', 'terrified')`, `record_sme_assessment_flag` upserts an open deduplicated `node_flags` row (`author_type = 'agent'`, `author_id = 'agent-supervisor'`, `concern = "[SME WORRIED|TERRIFIED] ..."`, `suggested_template_ref`).
     - If `assessment in ('solid', 'good', 'neutral')`, any open `[SME ...]` supervisor flags on that node are auto-addressed.
   - **Runtime Failure Flagging:** When an `agent_run` fails permanently (`status = 'failed'`) or transitions to `blocked_upstream`, `record_run_health_flag` upserts an open `[Runtime]` red flag on that agent; when a subsequent run succeeds, open `[Runtime]` supervisor flags on that agent are auto-addressed.

3. **Tier B — Omniscient Reactive & Manual Worker Execution (`aiorg/supervisor.py` + `aiorg/executor.py` + `aiorg/commit.py`):**
   - **Wave-Settled Reactive Trigger:** When a watched context or child item commits (`Account & Prospect Conversations`, `CX/Product/Account Call Notes`, `Customer Issues`, `Escalations`, `Meeting Transcripts`, `Accounts`, `Opportunities`, `PRDs`, `Stories`, `Bugs`, `SDR/AE Enablement`, or any `guidance` context), `commit._mark_wave` enqueues `agent-supervisor` immediately only when `deduped_wave` is empty and no other `agent_runs` are `pending`/`running`; when a DAG wave is active, `executor.execute_agent_run` enqueues a single coalesced `agent-supervisor` run once the last non-supervisor run settles.
   - **Manual Trigger:** `POST /v1/agents/{supervisor_id}/run` enqueues an immediate `manual` run for `agent-supervisor`.
   - **Execution & Metering:** `executor.execute_agent_run` dispatches `specialist.agent_supervisor` to `supervisor.execute_supervisor_run`, which loads recent watched context items, `Guidance` docs, CRM projections, graph nodes, and open `node_flags`, invokes `LlmProvider` with `SUPERVISOR_OUTPUT_SCHEMA`, records `usage_events` (`source_type = 'agent_run'`, `agent_id = supervisor_id`, `metadata = {"category": "supervision", "agent_slug": "agent-supervisor"}`), and upserts/auto-addresses `node_flags` across the graph.

4. **`Red Flags` Left-Nav View (`services/ui/code/src/components/flags/red-flags-view.tsx`):**
   - `GET /v1/flags` returns `{"flags": [...], "supervisor": {...}}` with live supervisor status, latest run summary, and cumulative supervision token/cost burn.
   - Clicking `Red Flags` in the left nav opens `RedFlagsView`, featuring a top **Agent Supervisor** status, control (`Turn on/off`, `Run now`, `Stop`, `Inspect in Drawer`), and token/cost telemetry card above the filterable org-wide flags list (`Open | Addressed | All`, department filter, author filter, `Mark addressed`, and `Open Node` drawer deep-link).
