# Notes — `26_12_16_supervisor`

## What's done
- Change branch `26_12_16_supervisor` initialized from `main` (`c36ae82`).
- Complete PRD (`prd.md`), Approach (`approach.md`), Build Plan (`plan.md`), Architecture Review (`arch_review.md`), Contract (`change_contract.json`), Decision Log (`decision_log.md`), Testing Plan (`testing_plan.md`), and Distillation (`distillation.md`) locked.
- Steps 1A, 1B, 2A, 2B, 3A, and post-review refactor (`6ea9019`) implemented and verified:
  - Backend pytest: 90/90 passed (`LLM_BACKEND=local_deterministic`), including all 9 `test_supervisor.py` integration/regression tests, updated `test_graph.py`, and `test_chat.py` (after `d1db6ef`).
  - Worker container imports (`aiorg.executor`, `aiorg.supervisor`) verified cleanly without `fastapi`.
  - UI lint (`oxlint` + `check-tokens.mjs`) and build (`tsc -b && vite build`): passed with 0 errors.
  - Playwright E2E (`e2e/supervisor-flags.spec.ts`): passed against the live stack (1/1 passed in 49.7s).
- Product & architecture docs synced across `docs/prd/prd.md`, `docs/prd/nodes.md`, `docs/architecture/api_contract.md`, `docs/architecture/agent_runtime.md`, and `docs/decisions.md`.

## What's next
—

## Gotchas
- **Wave-settled coalescing:** `Agent Supervisor` has zero rows in `agent_dependencies`. Do not enqueue `agent-supervisor` in `commit._mark_wave` while a downstream `llm` wave is active; instead, `commit._mark_wave` enqueues `agent-supervisor` only when `deduped_wave` is empty and `tenant_has_active_non_supervisor_runs` is `False`, and `executor._finalize_run_supervision` enqueues `agent-supervisor` once the last non-supervisor `agent_run` settles (advancing the watermark only on `status = 'succeeded'`).
- **Worker-safe package split:** `services/worker` does not install `fastapi`. Keep `aiorg/supervisor/telemetry.py` API-only (imported by `handlers/nodes.py`, never re-exported in `aiorg/supervisor/__init__.py`) and keep SME evaluation decoupled in `aiorg/sme.py`.
- **Target resolution for child items:** When `Agent Supervisor` flags a child item inside a collection (e.g., an individual call transcript or issue), resolve the flag's `context_id` to the root collection context (or attach to the root collection when `parent_context_id` is non-null) so the canvas node card's `openFlags` badge and drawer `Flags` tab surface the flag immediately.

## Open questions
—
