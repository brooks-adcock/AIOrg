# Notes — `26_12_16_supervisor`

## What's done
- Change branch `26_12_16_supervisor` initialized from `main` (`c36ae82`).
- Complete PRD (`prd.md`), Approach (`approach.md`), Build Plan (`plan.md`), Architecture Review (`arch_review.md`), Contract (`change_contract.json`), Decision Log (`decision_log.md`), Testing Plan (`testing_plan.md`), and Distillation (`distillation.md`) locked.
- Steps 1A, 1B, 2A, and 2B implemented and verified:
  - Backend pytest: 85/85 passed (`LLM_BACKEND=local_deterministic`), including all 4 new `test_supervisor.py` integration tests and updated `test_graph.py`.
  - UI lint (`oxlint` + `check-tokens.mjs`) and build (`tsc -b && vite build`): passed with 0 errors.
  - Playwright E2E (`e2e/supervisor-flags.spec.ts`): passed against the live stack (1/1 passed in 51.3s with real `worker-1` + Anthropic supervisor execution and token metering).
- Step 3A (product & architecture docs sync) completed across `docs/prd/prd.md`, `docs/prd/nodes.md`, `docs/architecture/api_contract.md`, `docs/architecture/agent_runtime.md`, and `docs/decisions.md`.
- Post-review code quality refactor applied on top of checkpoint `0da8ff1`: split `supervisor.py` into `aiorg/supervisor/{policy,flags,scheduler,runner,telemetry}.py`, extracted `aiorg/sme.py` (committed-state SME flag sync, removing `_skip_sme_flag`), fixed DB lock across `llm.invoke`, wave-settled concurrent/failed-watermark bugs, budgeted/batched snapshots, bracket-tag Tier-B dedupe, `llm.py`/`executor.py`/`seed.py` cleanup, and `RedFlagsView`/`NodeDrawer` UI cleanup.

## What's next
- Commit refactored changes on branch `26_12_16_supervisor` when requested.

## Gotchas
- **Wave-settled coalescing:** `Agent Supervisor` has zero rows in `agent_dependencies`. Do not enqueue `agent-supervisor` in `commit._mark_wave` while a downstream `llm` wave is active; instead, `commit._mark_wave` enqueues `agent-supervisor` only when `deduped_wave` is empty and no other runs are `pending`/`running`, and `executor.execute_agent_run` enqueues `agent-supervisor` once the last non-supervisor `agent_run` in the tenant settles.
- **Circular import avoidance:** `aiorg/mcp_tools.py` imports `aiorg/nodes.py`. Keep `evaluate_and_record_sme_flag` in `aiorg/supervisor.py` with a lazy import of `_evaluate_sme_assessment` from `aiorg.mcp_tools`.
- **Target resolution for child items:** When `Agent Supervisor` flags a child item inside a collection (e.g., an individual call transcript or issue), resolve the flag's `context_id` to the root collection context (or attach to the root collection when `parent_context_id` is non-null) so the canvas node card's `openFlags` badge and drawer `Flags` tab surface the flag immediately.

## Open questions
—
