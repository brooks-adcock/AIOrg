# Plan — `26_12_16_supervisor`

**Goal:** Implement the omnipotent `Agent Supervisor` (`specialist.agent_supervisor`) using a Two-Tier Hybrid architecture (0-token synchronous SME/runtime hooks + omniscient reactive/manual worker execution with supervision token metering in `usage_events`), remove explicit canvas edges from `Agent Supervisor` while making it non-deletable, and wire the left-nav `Red Flags` view with a live `Agent Supervisor` status, control, and token-burn header.

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify the implementation.

---

## Step 1A (Impl Delegee) — Backend Supervision Engine, Guardrails, Hooks & Metering
**What:** Create `services/api/code/aiorg/supervisor.py` (Tier A synchronous SME/runtime flag hooks using `matched_templates[0].get("template_ref")`, Tier B wave-settled reactive enqueue + `execute_supervisor_run` with `SUPERVISOR_OUTPUT_SCHEMA` and `usage_events` metering under `metadata.category = 'supervision'`, deduplicated flag upsert/auto-address helpers, and `get_supervisor_status_summary`); update `seed.py` so `agent-supervisor` seeds enabled (`is_enabled = True` on insert and when `populate_sample_data = True`, preserving user-disabled state on idempotent refresh; `trigger_mode = 'reactive'`, `debounce_seconds = 2`) with `source_keys = []` and cleans up any legacy `agent_version_sources` / `agent_version_outputs` / `agent_dependencies` edges; enforce non-deletability (`DELETE /v1/agents/{id}` and MCP `mutate_agent` delete), read-only versions (`create_agent_version` / `revert_agent_version`), and no-explicit-wiring (`PUT /v1/agents/{supervisor_id}/connections`, `PUT /v1/contexts/{id}/connections`, and `_validate_and_write_agent_wiring` `target_agent_id == supervisor_id`) on `agent-supervisor`; allow `POST /v1/agents/{supervisor_id}/run` and update `nodes._run_status_message` to fall back to `error_message` on `succeeded` runs when `change_summary` is empty; wire Tier A SME hooks into both MCP (`_handle_mutate_agent`, `_handle_mutate_context` in `mcp_tools.py`) and REST mutations (`nodes.py`, normalized to `_evaluate_sme_assessment` argument shape and guarded against double-recording when called from MCP); wire Tier A runtime hooks (`failed`, `blocked_upstream` via `_block_downstream_pending ... returning r.agent_id`, and `succeeded`) plus Tier B wave-settled enqueue into `commit.py` and `executor.py`; add deterministic supervisor output handling to `LocalDeterministicProvider` in `llm.py`; and include `"supervisor"` summary in `GET /v1/flags` (`handlers/nodes.py`).
**Why:** Satisfies backend acceptance checks 1–6 (zero-edge non-deletable `Agent Supervisor`, Tier A SME/runtime flags + auto-resolution, Tier B reactive/manual execution + `usage_events` supervision metering, and `GET /v1/flags` supervisor telemetry).
**Files:**
- `services/api/code/aiorg/supervisor.py` (create)
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/aiorg/commit.py` (modify)
- `services/api/code/aiorg/executor.py` (modify)
- `services/api/code/aiorg/llm.py` (modify)
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/aiorg/mcp_tools.py` (modify)
- `services/api/code/handlers/nodes.py` (modify)
**Test criteria:**
- `seed_dogfood()` seeds `agent-supervisor` in `operations` with `is_enabled = True` (preserving `False` across idempotent refresh), `trigger_mode = 'reactive'`, and 0 rows in `agent_version_sources` / `agent_version_outputs` / `agent_dependencies`.
- `DELETE /v1/agents/{supervisor_id}`, `POST /v1/agents/{supervisor_id}/versions`, and MCP `mutate_agent(action='delete')` on `agent-supervisor` are rejected with `400` / `terrified` / `NodeValidationError`.
- `PUT /v1/agents/{supervisor_id}/connections`, `PUT /v1/contexts/{id}/connections` referencing `agent-supervisor`, and any other agent targeting `target_agent_id = supervisor_id` return `400`.
- Committing a `worried` or `terrified` change (via MCP `force=True` or REST `POST /v1/agents`, `POST /v1/agents/{id}/versions`, `PUT /v1/agents/{id}/connections`, `POST /v1/contexts`, `POST /v1/contexts/{id}/versions`, `POST /v1/contexts/{id}/children`) creates/updates a single deduplicated open `[SME ...]` flag on that node (`author_id = 'agent-supervisor'`) without double-evaluation on MCP paths, and committing a `solid`/`good`/`neutral` version auto-addresses open `[SME ...]` flags on that node.
- A permanently failed `agent_run` creates an open `[Runtime]` flag on that agent (and on any downstream agent transitioned to `blocked_upstream`), and a subsequent `succeeded` run auto-addresses it.
- Committing a churn/cancellation call or calling `POST /v1/agents/{supervisor_id}/run` executes `specialist.agent_supervisor`, creates deduplicated semantic `node_flags`, exposes the audit summary via `status_message` on the succeeded run, and records `usage_events` rows with `source_type = 'agent_run'`, `agent_id = supervisor_id`, and `metadata.category = 'supervision'`.
- `GET /v1/flags` returns `{"flags": [...], "supervisor": {...}}` with accurate status, latest run summary, and supervision token/cost totals.
- Existing backend pytest suites (`test_seed.py`, `test_nodes.py`, `test_llm_runtime.py`, `test_mcp_tools_and_server.py`, `test_chat.py`) pass without regression; `test_graph.py` fails only on the legacy `(Meeting Transcripts, Agent Supervisor) in edges` assertion at line 303, which Step 1B updates. Do not write or edit test files in this step.
**Depends on:** —
**Status:** ✅

---

## Step 1B (Test Delegee) — Spec-Driven Backend Unit & Integration Tests (`test_supervisor.py` & `test_graph.py`)
**What:** Write `services/api/code/tests/test_supervisor.py` directly from the PRD, approach, and contract to test seed edge cleanup (including idempotent refresh preserving `is_enabled`), non-deletable/read-only/unwired guardrails (REST + MCP, including `target_agent_id` from other agents and `POST /v1/agents/{supervisor_id}/versions`), Tier A SME assessment red flags (MCP `force=True` + REST drawer saves + deduplication + auto-address on clean save), Tier A runtime failure + `blocked_upstream` red flags (+ auto-address on recovery), Tier B reactive commit enqueue + wave-settled execution + manual `POST /v1/agents/{supervisor_id}/run` over churn/cancellation calls and guidance drift, `usage_events` supervision token/cost metering, and `GET /v1/flags` supervisor summary; and update `services/api/code/tests/test_graph.py:303` to assert `Agent Supervisor` has zero incoming/outgoing edges instead of the legacy `Meeting Transcripts → Agent Supervisor` edge.
**Why:** Objectively verifies Step 1A against all backend acceptance checks and invariants and aligns graph edge assertions with the zero-edge singleton contract.
**Files:**
- `services/api/code/tests/test_supervisor.py` (create)
- `services/api/code/tests/test_graph.py` (modify)
**Test criteria:** `docker compose -f services/docker-compose.dev.yml exec -T api pytest services/api/code/tests/test_supervisor.py services/api/code/tests/test_graph.py` and the full backend `pytest` suite pass with zero failures.
**Depends on:** Step 1A
**Status:** ✅

---

## Step 2A (Impl Delegee) — Frontend `RedFlagsView`, Left-Nav Wiring & `NodeDrawer` Guardrails
**What:** Create `services/ui/code/src/components/flags/red-flags-view.tsx` with the top `Agent Supervisor` status, control (`Run now`, `Stop`, `Turn on/off`, `Inspect in Drawer`), and supervision token/cost telemetry card (`data-testid="supervisor-status-card"`) above the filterable org-wide `Red Flags` list (`Open | Addressed | All`, department filter, author filter, `Open on Map` deep link, and `Mark addressed` / `Reopen`); wire `view: 'flags'` into `services/ui/code/src/components/app-shell.tsx` and `services/ui/code/src/App.tsx`; and update `services/ui/code/src/components/graph/node-drawer.tsx` to omit `Delete node` on `Agent Supervisor`, enable `Run now` / `Stop` in `AgentStatusTab` for `Agent Supervisor`, and render a read-only omniscient supervision notice in `<TabsContent value="connections">`.
**Why:** Delivers the user-facing `Red Flags` page, live `Agent Supervisor` status/telemetry header, and non-deletable/unwired `NodeDrawer` UX using strict design tokens.
**Files:**
- `services/ui/code/src/components/flags/red-flags-view.tsx` (create)
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/App.tsx` (modify)
- `services/ui/code/src/components/graph/node-drawer.tsx` (modify)
**Test criteria:** `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build` pass with zero errors; clicking `Red Flags` in the left nav renders `RedFlagsView` with `supervisor-status-card` and `red-flag-card` items; `NodeDrawer` on `Agent Supervisor` hides `Delete node`, shows the read-only `Connections` notice, and exposes `Run now`. Do not write test files in this step.
**Depends on:** Step 1A
**Status:** ✅

---

## Step 2B (Test Delegee) — Spec-Driven Playwright E2E Verification (`supervisor-flags.spec.ts`)
**What:** Write `services/ui/code/e2e/supervisor-flags.spec.ts` to verify end-to-end in Chromium against the running stack:
1. On `Operational Map`, `Agent Supervisor` has zero connected edges; opening its `NodeDrawer` shows no `Delete node` option in `node-drawer-actions-btn`, shows the read-only notice in `Connections`, and exposes `Run now` in `Status`.
2. Clicking `Red Flags` in the left nav opens `RedFlagsView`, displaying `supervisor-status-card` (live status, token burn, cost) and open red flags.
3. Posting a customer churn call (or forcing a bad prompt edit) and clicking `Run now` on `RedFlagsView` executes `Agent Supervisor`, increments supervision token burn (`supervisor-total-tokens`), surfaces the newly raised red flag card, navigates to the flagged node on `Operational Map` via `Open on Map` (`flag-open-node-btn`), and marks the flag addressed (`flag-toggle-addressed-btn`).
**Why:** Objectively verifies all UI acceptance checks in a real browser.
**Files:**
- `services/ui/code/e2e/supervisor-flags.spec.ts` (create)
**Test criteria:** `npx --prefix services/ui/code playwright test e2e/supervisor-flags.spec.ts` passes cleanly.
**Depends on:** Step 1B, Step 2A
**Status:** ✅

---

## Step 3A (Impl Delegee) — Product & Architecture Documentation Sync
**What:** Update `docs/prd/prd.md`, `docs/prd/nodes.md`, `docs/architecture/api_contract.md`, `docs/architecture/agent_runtime.md`, and `docs/decisions.md` to document the Two-Tier Hybrid `Agent Supervisor` architecture, zero-edge non-deletable singleton behavior, `usage_events` supervision token metering (`metadata.category = 'supervision'`), `GET /v1/flags` `supervisor` summary contract, and the left-nav `Red Flags` view.
**Why:** Keeps `./docs` synchronized as the authoritative source of truth.
**Files:**
- `docs/prd/prd.md` (modify)
- `docs/prd/nodes.md` (modify)
- `docs/architecture/api_contract.md` (modify)
- `docs/architecture/agent_runtime.md` (modify)
- `docs/decisions.md` (modify)
**Test criteria:** All five documentation files accurately reflect the shipped implementation and contract.
**Depends on:** Step 2B
**Status:** ✅
