# Decision Log

**Branch:** `26_12_16_supervisor`
**Created:** `2026-12-16`

## Context

Management wants red flags (`node_flags`) when things are going or have the potential to go off the rails—such as bad prompts/configurations (including SME assessment states like `worried` / `terrified`), customer calls indicating churn/cancellation risk, strategic/guidance drift, or execution/governance anomalies—authored by the omnipotent `Agent Supervisor` (`specialist.agent_supervisor`).

## Decisions Made (Newest First)

- **Post-Review Structural Refactor (Committed-State SME, `aiorg/supervisor/` Package, Non-Blocking `llm.invoke`):**
  - *Context:* A strict code quality audit surfaced five defects in the initial checkpoint (`0da8ff1`): (1) `execute_supervisor_run` held an open Postgres transaction and `agent_runs` row lock across `llm.invoke(...)`, hiding live progress and blocking `POST /v1/agents/{id}/stop`; (2) partial-argument SME evaluation via `_skip_sme_flag` auto-addressed unrelated `[SME ...]` flags (e.g., saving connections wiped an active prompt-secret flag); (3) `enqueue_supervisor_if_wave_settled` skipped follow-up enqueues while supervisor was `running` and advanced its watermark on `failed` runs; (4) `_build_supervisor_snapshot` risked 60KB tail truncation and ran N+1 DB queries; and (5) `supervisor.py` crossed 1,201 lines while scattering singleton conditionals across 6 files.
  - *Decision:* Decomposed `supervisor.py` into `aiorg/supervisor/{policy,flags,scheduler,runner,telemetry}.py` (worker-safe package init, API-only `telemetry.py`); extracted `aiorg/sme.py` with full committed-state `sync_agent_sme_flag` / `sync_context_sme_flag` (deleting all `_skip_sme_flag` params and MCP post-hooks); closed the DB connection before `llm.invoke` and shared `executor.record_run_llm_usage` + `SPECIALIST_RUNNERS`; moved deterministic supervisor payload registration out of `llm.py`; fixed wave-settled active-run exclusion, `status = 'succeeded'` watermark, budgeted/batched snapshots, and bracket-tag Tier-B dedupe; and cleaned up `RedFlagsView` (Stop RBAC, unified `runAction`, `Promise.all`, shared `src/lib/api.ts`) and `NodeDrawer` (`isSupervisorAgent`).
- **Keep Worker-Executed `aiorg/` Modules Free of `fastapi` & `specialist_agents` Imports:**
  - *Context:* `services/worker` mounts only `services/api/code/aiorg` and does not install `fastapi` or mount `specialist_agents/`. Commit `dab323c` added top-level `nodes` and `AuthContext` imports to `aiorg/crm.py`, breaking `worker-1` startup (`ModuleNotFoundError: No module named 'fastapi'`), and `aiorg/supervisor.py` runs inside `worker-1`.
  - *Decision:* Keep `from aiorg.auth import AuthContext` under `if TYPE_CHECKING:` in both `crm.py` and `supervisor.py`, lazily import `aiorg.nodes` inside API-only functions (`crm.require_crm_permission`, `supervisor.get_supervisor_status_summary`), and serialize flags locally in `supervisor.py` so `worker` never imports `aiorg.nodes` or `fastapi`.
- **Wave-Settled Reactive Coalescing (from `arch_review.md` F1):**
  - *Context:* Enqueueing `agent-supervisor` unconditionally on every commit in `commit._mark_wave` would cause `claim_ready_agent_runs` to run `agent-supervisor` mid-wave (since it has 0 `agent_dependencies` edges) and re-trigger it on every downstream wave commit.
  - *Decision:* `commit._mark_wave` enqueues `agent-supervisor` immediately only when the commit's downstream reactive `deduped_wave` is empty and no other `agent_runs` are `pending`/`running` (e.g., direct commits to `Meeting Transcripts` or `guidance`); when a DAG wave is active, `executor.execute_agent_run` enqueues a single coalesced `agent-supervisor` run once the last `llm` run in the wave finishes.
- **Avoid Circular Import on REST SME Hook (`arch_review.md` F2):**
  - *Decision:* Expose `evaluate_and_record_sme_flag` in `aiorg/supervisor.py` (lazily importing `_evaluate_sme_assessment` from `aiorg.mcp_tools`) so both `aiorg/nodes.py` (REST drawer saves) and `aiorg/mcp_tools.py` (MCP/chat mutations) share one Tier-A SME flagging path without circular module imports.
- **Pattern 1 — Two-Tier Hybrid Supervision:**
  - **Tier A (0-token synchronous hooks):** Deterministically upsert open `node_flags` (`author_id = 'agent-supervisor'`) when `worried`/`terrified` SME assessments are committed (across both MCP/chat `force: true` and REST drawer saves) or when `agent_runs` fail/block; auto-address those flags when a subsequent clean version is committed or a run succeeds.
  - **Tier B (Omniscient reactive + manual `specialist.agent_supervisor` run):** Trigger `agent-supervisor` reactively on watched context updates or manually via `POST /v1/agents/{id}/run`.
- **Visual Placement & Non-Deletable Singleton:**
  - Keep `Agent Supervisor` in the `Operations` swimlane on the `Operational Map` with **zero canvas edges** (`source_keys = []`) because it implicitly watches the entire organization.
  - `Agent Supervisor` cannot be deleted (enforced in UI `NodeDrawer`, REST `DELETE /v1/agents/{id}`, and MCP `mutate_agent` delete) and cannot have explicit graph connections wired to it.
  - Wire the left-nav **`Red Flags`** page (`view = 'flags'`) with a top **Agent Supervisor** status, control (`Turn on/off`, `Run now`, `Stop`, `Inspect in Drawer`), and token-burn header above the filterable org-wide flags list.
- **Supervision Billing Classification (`usage_events`):**
  - Record all `specialist.agent_supervisor` LLM input/output tokens in `usage_events` with `source_type = 'agent_run'`, `agent_id = supervisor_id`, and `metadata = {"category": "supervision", "agent_slug": "agent-supervisor"}` (requiring zero schema migrations while enabling a dedicated Supervision line item and live telemetry on the `Red Flags` page).

## Catalog of Red-Flag Scenarios (Brainstormed; Subset Implemented in v1)

### 1. Prompt, Configuration & Graph Hygiene
- **Forced bad edits (`worried` / `terrified` assessments) [v1 Tier A]:** User commits a prompt or context change with a `worried` or `terrified` SME assessment (via MCP/chat `force: true` or manual REST drawer save)—such as a vague/contradictory prompt, raw conversations bypassing `Ear` agents, or raw credentials in text.
- **Runtime degradation [v1 Tier A]:** An agent enters `failed` or `blocked_upstream` state.
- **Future:** Sudden spike in token cost/latency after a version bump, or unexpected `skipped_noop` streaks.

### 2. Customer Churn & Commercial Risk
- **Explicit churn or competitive threat [v1 Tier B]:** A call transcript (`Account & Prospect Conversations` / `CX Call Notes` / `Account Call Notes`) or support ticket (`Customer Issues`) captures a customer threatening to cancel, requesting a data export, naming a competitor in an active evaluation, or losing their internal champion.
- **Off-script sales commitments [v1 Tier B]:** A rep or Tavus `Inbound SDR` promises an unapproved discount, custom SLA, or unscheduled feature on a call that contradicts `Pricing & Packaging`, `Product Documentation`, or active `PRDs`.
- **Unaddressed renewal risk [v1 Tier B]:** An account in `Accounts` is inside the 30/60/90-day `renewal_date` window while carrying a low `health_score`, open `Escalations`, or unresolved `Bugs` tied to its ARR.
- **Future:** Silent usage churn once Customer Metering lands.

### 3. Strategic & Guidance Drift
- **Meetings / PRDs / Enablement out of sync with Guidance [v1 Tier B]:** Leadership decisions in `Meeting Transcripts`, proposed `PRDs`, or `SDR/AE Enablement` contradict or drift from `Product Strategy`, `Positioning & Tone`, or `Pricing & Packaging`.

### 4. Product, Support & Engineering Execution
- **Unverified engineering handoffs [v1 Tier B]:** `Stories` or `Bugs` are queued for `Engineering Manager` without acceptance criteria or test verification gates.
- **Future:** Compounding support escalations without a linked `Bug`; shipped `GitHub` PRs with stale `Product Documentation`.

### 5. Security, Governance & Spend
- **Secret exposure [v1 Tier A]:** Raw API keys or secret tokens pasted into a `context` or `agent_version.prompt` instead of `Connection Secrets`.
- **Future:** Overly broad RBAC changes or tenant token budget exhaustion alerts.

## Assumptions

- Existing `node_flags`, `agent_runs`, and `usage_events` tables in Postgres need no schema migration.

## Open Questions

| Question | Raised in | Status |
|----------|-----------|--------|

## Open Questions Resolved

| Question | Answer | Resolved in |
|----------|--------|-------------|
| Supervision architecture pattern | Pattern 1: Two-Tier Hybrid (0-token deterministic write/run gates + omniscient reactive/manual `specialist.agent_supervisor` worker run) | `prd.md` |
| Canvas edges & placement | Keep `Agent Supervisor` in `Operations` with zero edges (`source_keys = []`) + show live supervisor status/controls header at the top of the left-nav `Red Flags` page | `prd.md` |
| Deletability | `Agent Supervisor` is a non-deletable singleton across UI, REST, and MCP | `prd.md` |
| Token metering | Meter to `usage_events` with `source_type = 'agent_run'`, `agent_id = supervisor_id`, and `metadata.category = 'supervision'` | `approach.md` |
| Wave-settled execution | Coalesce reactive supervisor runs to fire once after active DAG wave runs finish (or immediately when a commit has no downstream wave) | `arch_review.md` |

## References

- `docs/prd/prd.md`
- `docs/prd/nodes.md`
- `docs/architecture/data_architecture.md`
- `docs/architecture/agent_runtime.md`
