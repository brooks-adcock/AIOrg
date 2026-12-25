# Change PRD — `26_12_16_supervisor`

## Problem Statement

AIOrg seeds an `Agent Supervisor` node (`slug = 'agent-supervisor'`, `executor_kind = 'specialist'`, `handler_ref = 'specialist.agent_supervisor'`) and a `node_flags` table, but:
1. `executor.execute_agent_run()` skips all non-`llm` agents as `skipped_noop`, so `Agent Supervisor` never actually runs or raises red flags.
2. `Agent Supervisor` is currently seeded with a single arbitrary input edge from `Meeting Transcripts` (`source_keys = ["meetings"]`) and `is_enabled = false`, whereas product intent is that it is an omniscient, always-available supervisor watching the entire organization without spaghetti canvas connections, and cannot be deleted.
3. Bad prompt/configuration/wiring commits (`worried` or `terrified` SME assessments, via MCP `force: true` or REST drawer saves) and runtime agent failures (`failed` / `blocked_upstream` runs) do not automatically raise or auto-resolve `node_flags`.
4. The left-nav `Red Flags` button in `services/ui/code/src/components/app-shell.tsx` is unwired (`view` is undefined), leaving operators with no organization-wide Red Flags triage view or live `Agent Supervisor` status/telemetry surface.

## Goals

1. **Two-Tier Hybrid Supervision Engine (`services/api/code/aiorg/supervisor.py`):**
   - **Tier A — Synchronous 0-Token Hooks:**
     - **SME Assessment Flagging:** Whenever an agent or context mutation is committed (via MCP/chat `force: true` or REST endpoints `create_agent`, `create_agent_version`, `put_agent_connections`, `create_context`, `create_context_version`, `upsert_collection_child`) with a `worried` or `terrified` SME assessment, automatically upsert a deduplicated open `node_flags` row (`author_type = 'agent'`, `author_id = 'agent-supervisor'`, `concern = "[SME WORRIED|TERRIFIED] ..."`, plus `suggested_template_ref` when matched). When a subsequent version/wiring commit on that node achieves `solid`, `good`, or `neutral`, automatically mark open `[SME ...]` supervisor flags on that node as addressed (`addressed = true`, `addressed_by = 'agent-supervisor'`).
     - **Runtime Health Flagging:** When an `agent_run` exhausts retries into `failed` (or transitions to `blocked_upstream`), automatically upsert an open `[Runtime]` red flag on that agent; when a subsequent run on that agent finishes `succeeded`, automatically mark open `[Runtime]` supervisor flags on that agent as addressed.
   - **Tier B — Omniscient Reactive & Manual Specialist Execution (`specialist.agent_supervisor`):**
     - Trigger `agent-supervisor` reactively when watched contexts commit (`Account & Prospect Conversations`, `CX/Product/Account Call Notes`, `Customer Issues`, `Escalations`, `Meeting Transcripts`, `Accounts`, `Opportunities`, `PRDs`, `Stories`, `SDR/AE Enablement`, or any `guidance` context)—coalescing wave percolation so `agent-supervisor` runs once after downstream `llm` wave runs settle rather than firing repeatedly mid-wave—or immediately when triggered manually via `POST /v1/agents/{supervisor_id}/run`.
     - Inspect an omniscient snapshot (recent watched context items, `Guidance` docs, CRM `Accounts`/`Opportunities` projections, graph nodes, and open `node_flags`) via `LlmProvider` using `SUPERVISOR_OUTPUT_SCHEMA` to raise deduplicated `node_flags` and resolve obsolete ones across:
       1. Customer churn, cancellation, or competitor threats in calls/notes/tickets.
       2. Off-script sales/support commitments contradicting `Pricing & Packaging` or `Product Documentation`.
       3. Strategic/guidance drift (`Meeting Transcripts`, `PRDs`, or `Enablement` out of sync with `Product Strategy`, `Pricing & Packaging`, or `Positioning & Tone`).
       4. Unaddressed 30/60/90-day renewal risk or `Stories` missing verification criteria.
2. **Supervision Token & Cost Metering (`usage_events`):**
   - Record every `specialist.agent_supervisor` LLM invocation's input and output tokens and USD cost in `usage_events` with `source_type = 'agent_run'`, `agent_id = supervisor_id`, `agent_version_id = supervisor_version_id`, and `metadata = {"category": "supervision", "agent_slug": "agent-supervisor"}`.
   - Expose cumulative supervision usage (`run_count`, `input_tokens`, `output_tokens`, `total_tokens`, `total_cost_usd`) and live supervisor status in `GET /v1/flags` (`supervisor` key).
3. **Edge-Free, Non-Deletable Singleton Guardrails:**
   - Seed `agent-supervisor` in `operations` with `source_keys = []` (zero `agent_version_sources` / `agent_dependencies` edges), `is_enabled = true`, `trigger_mode = 'reactive'`, `debounce_seconds = 2`, and clean up any legacy `agent_version_sources` rows on `agent-supervisor` during `seed_dogfood()`.
   - Reject `DELETE /v1/agents/{supervisor_id}` and MCP `mutate_agent(action='delete')` on `agent-supervisor` with `400` / `NodeValidationError`.
   - Reject explicit wiring (`PUT /v1/agents/{supervisor_id}/connections` or `PUT /v1/contexts/{id}/connections` referencing `agent-supervisor`) with `400` / `NodeValidationError`.
   - In `NodeDrawer`, hide `Delete node` on `Agent Supervisor`, render a read-only omniscient supervision notice in `Connections`, and enable `Run now` / `Stop` in `Status`.
4. **Left-Nav `Red Flags` View (`services/ui/code/src/components/flags/red-flags-view.tsx`):**
   - Wire `{ icon: FlagIcon, label: 'Red Flags', view: 'flags' }` in `AppShell` and `App.tsx`.
   - Render a top **Agent Supervisor** status, control (`Turn on/off`, `Run now`, `Stop`, `Inspect in Drawer`), and token-burn telemetry card (`data-testid="supervisor-status-card"`) above a filterable org-wide `Red Flags` list (`Open | Addressed | All`, department filter, author filter, `Mark addressed`, and `Open on Map` deep link).

## Non-Goals

- Adding a new database migration (existing `node_flags`, `agent_runs`, and `usage_events` schemas support all requirements).
- Building the standalone `Usage & Billing` left-nav page.
- Drawing visual canvas edges from every watched context into `Agent Supervisor`.

## Blast Radius

- **Backend:** `services/api/code/aiorg/supervisor.py` (new), `services/api/code/aiorg/seed.py`, `services/api/code/aiorg/commit.py`, `services/api/code/aiorg/executor.py`, `services/api/code/aiorg/llm.py`, `services/api/code/aiorg/nodes.py`, `services/api/code/aiorg/mcp_tools.py`, `services/api/code/handlers/nodes.py`.
- **Frontend:** `services/ui/code/src/components/flags/red-flags-view.tsx` (new), `services/ui/code/src/components/app-shell.tsx`, `services/ui/code/src/App.tsx`, `services/ui/code/src/components/graph/node-drawer.tsx`.
- **Tests:** `services/api/code/tests/test_supervisor.py` (new), `services/ui/code/e2e/supervisor-flags.spec.ts` (new).
- **Docs:** `docs/prd/prd.md`, `docs/prd/nodes.md`, `docs/architecture/api_contract.md`, `docs/architecture/agent_runtime.md`, `docs/decisions.md`.
