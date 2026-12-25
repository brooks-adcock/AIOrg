# Architecture Review — `26_12_16_supervisor`

**Reviewed:** 2026-12-16 · **Plan version:** 5 steps (Phase 1A/1B, Phase 2A/2B, Phase 3A)

## Verdict

The Two-Tier Hybrid plan is sound and fits cleanly into AIOrg's existing `node_flags`, `agent_runs`, `usage_events`, and `LlmProvider` primitives with zero database migrations. One substantive execution-ordering finding (**F1 — Wave-Settlement Coalescing**) and one REST-to-SME circular-import seam finding (**F2**) were identified and applied directly to `approach.md`, `plan.md`, and `decision_log.md`. No blockers remain.

## Findings

### F1 — Naive per-commit supervisor enqueue during DAG wave percolation · Should-fix
**Where:** Step 1A / `approach.md` §1 (`commit._mark_wave` & `executor.py`)
**What the plan did:** Enqueued `agent-supervisor` inside `commit._mark_wave` on every watched context commit unconditionally.
**Why it's a problem:** Because `agent-supervisor` has zero `agent_dependencies` edges, `claim_ready_agent_runs` would claim and run `agent-supervisor` immediately while upstream wave agents (`cx-ear`, `product-ear`, `account-ear`, `account-updater`, etc.) are still `pending`/`running`, and then re-enqueue `agent-supervisor` on each downstream commit in the same wave—burning multiple LLM calls per wave and inspecting half-updated intermediate state.
**Well-trodden alternative:**
1. In `commit._mark_wave`: only enqueue `agent-supervisor` immediately when the commit's downstream reactive `deduped_wave` is empty **and** no other non-supervisor `agent_runs` are currently `pending` or `running` for the tenant (e.g., direct commits to `Meeting Transcripts` `raw/meetings` or human edits to `guidance` docs).
2. In `executor.execute_agent_run`: when a non-supervisor run finishes (`succeeded` or `skipped_noop` after wave percolation) and zero other `pending`/`running` `agent_runs` remain for the tenant, check if any watched context version was committed since `agent-supervisor`'s last run (`started_at`) and enqueue a single coalesced `pending` `agent_run` for `agent-supervisor` (`trigger_reason = 'commit'`).
**Precedent:** Mirrors existing wave-coalescing semantics in `commit._mark_wave` and `tests/test_llm_runtime.py` (`test_execute_agent_run_percolates_across_dag`).
**Cost of changing:** Zero extra files; cleaner logic in `aiorg/supervisor.py`, `aiorg/commit.py`, and `aiorg/executor.py`.
**Status:** ✅ applied

### F2 — Avoid circular import between `aiorg/nodes.py` and `aiorg/mcp_tools.py` for REST SME hooks · Should-fix
**Where:** Step 1A / `services/api/code/aiorg/nodes.py` & `services/api/code/aiorg/supervisor.py`
**What the plan did:** Had `aiorg/nodes.py` import `_evaluate_sme_assessment` from `aiorg/mcp_tools.py` while `aiorg/mcp_tools.py` already imports `from aiorg import nodes`.
**Why it's a problem:** Top-level cross-imports between `nodes.py` and `mcp_tools.py` create a circular import at module load time.
**Well-trodden alternative:** Expose a helper in `aiorg/supervisor.py` (e.g., `evaluate_and_record_sme_flag(conn, *, auth, tool_name, arguments, agent_id=None, context_id=None)`) that lazily imports `_evaluate_sme_assessment` from `aiorg.mcp_tools` inside the function body (or moves the pure SME evaluation helper into `aiorg/supervisor.py` and re-exports it in `mcp_tools.py`).
**Precedent:** Standard Python domain-layer decoupling in `services/api/code/aiorg/`.
**Cost of changing:** Zero extra files; documented explicitly in `approach.md` and `plan.md`.
**Status:** ✅ applied

## Accepted as-is

- **Recording supervision token burn under `source_type = 'agent_run'` with `metadata.category = 'supervision'`:** Avoids an unnecessary Postgres `ALTER TABLE usage_events DROP/ADD CONSTRAINT` migration while keeping `agent_id = supervisor_id` and `metadata->>'category' = 'supervision'` queryable in one SQL predicate for both the `Red Flags` header and future `Usage & Billing` rollups.
- **Keeping `GET /v1/flags` response shape backward-compatible (`{"flags": [...], "supervisor": {...}}`):** Existing tests and MCP callers that read `res["flags"]` continue working untouched while `RedFlagsView` fetches both flags and supervisor status in a single round-trip.
