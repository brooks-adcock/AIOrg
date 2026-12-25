# Testing Plan

**Branch:** `26_12_16_supervisor`
**Created:** `2026-12-16`

## New Tests to Write

| Test File | Test Name | Status | Description |
|-----------|-----------|--------|-------------|
| `services/api/code/tests/test_supervisor.py` | `test_supervisor_seed_has_zero_edges_and_is_non_deletable` | ✓ | Verifies `agent-supervisor` seeds enabled with 0 `agent_version_sources` / `agent_dependencies` edges, rejects `DELETE /v1/agents/{id}` and MCP `mutate_agent(action='delete')`, and rejects `PUT /v1/agents/{id}/connections` |
| `services/api/code/tests/test_supervisor.py` | `test_tier_a_sme_assessment_flags_and_auto_resolution` | ✓ | Verifies forced `worried`/`terrified` MCP mutations and REST version/connection saves create deduplicated `[SME ...]` `node_flags` (`author_id = 'agent-supervisor'`) and subsequent `solid`/`good` saves auto-address them |
| `services/api/code/tests/test_supervisor.py` | `test_tier_a_runtime_failure_flag_and_recovery` | ✓ | Verifies a failed `agent_run` creates an open `[Runtime]` red flag on the failing agent and a subsequent `succeeded` run auto-addresses it |
| `services/api/code/tests/test_supervisor.py` | `test_tier_b_reactive_and_manual_supervisor_run_and_metering` | ✓ | Verifies committing a churn/cancellation call or triggering `POST /v1/agents/{supervisor_id}/run` runs `specialist.agent_supervisor`, raises deduplicated semantic flags, records `usage_events` (`metadata.category = 'supervision'`), and surfaces `supervisor` telemetry in `GET /v1/flags` |
| `services/api/code/tests/test_supervisor.py` | `test_sme_flags_persist_across_unrelated_mutations` | ✓ | Verifies committed-state SME sync keeps prompt/secret flags open across connection saves and vice versa, plus REST `put_context_connections` and `revert_agent_version` parity |
| `services/api/code/tests/test_supervisor.py` | `test_supervisor_wave_scheduling_concurrent_and_failed_watermark` | ✓ | Verifies wave-settled enqueue still queues follow-up while supervisor is `running` and failed supervisor runs do not advance the watermark |
| `services/api/code/tests/test_supervisor.py` | `test_supervisor_run_releases_db_lock_during_llm_invoke` | ✓ | Verifies `"Auditing..."` is committed before `llm.invoke` and `POST /v1/agents/{id}/stop` succeeds without waiting on a row lock |
| `services/api/code/tests/test_supervisor.py` | `test_supervisor_tier_b_deduplicates_rephrased_category_flags` | ✓ | Verifies leading bracketed category tags (e.g. `[Churn Risk]`) deduplicate rephrased Tier-B flags on the same node |
| `services/api/code/tests/test_supervisor.py` | `test_supervisor_snapshot_preserves_high_signal_sections` | ✓ | Verifies per-subsection budgets preserve CRM accounts/opportunities, guidance, and watched heads under heavy flag/content volume |
| `services/ui/code/e2e/supervisor-flags.spec.ts` | `supervisor-flags E2E suite` | ✓ | Verifies `Agent Supervisor` zero-edge card + non-deletable `NodeDrawer`, `Red Flags` left-nav view with supervisor status/controls/token-burn header, `Run now` execution, `Open on Map` deep link, and `Mark addressed` lifecycle |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_nodes.py` | Verifies `node_flags` create/address lifecycle and `Agent Supervisor` read-only configuration |
| `services/api/code/tests/test_graph.py` | Updated in Step 1B (line 303) to assert `Agent Supervisor` has zero incoming/outgoing edges instead of `Meeting Transcripts → Agent Supervisor` |
| `services/api/code/tests/test_seed.py` | Verifies seeded `agent-supervisor` node, idempotent refresh `is_enabled` preservation, and `node_flags` constraints |
| `services/api/code/tests/test_mcp_tools_and_server.py` | Verifies SME `assessment` (`solid` \| `good` \| `neutral` \| `worried` \| `terrified`) and `manage_flags` tool |
| `services/api/code/tests/test_llm_runtime.py` | Verifies worker `execute_agent_run` and `usage_events` recording |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| `Agent Supervisor` cannot be deleted or wired | Tested via REST `DELETE /v1/agents/{id}`, MCP `mutate_agent(action='delete')`, `PUT /v1/agents/{id}/connections`, and Playwright E2E `NodeDrawer` actions menu assertion |
| Supervision LLM runs always record `usage_events` | Tested in `test_tier_b_reactive_and_manual_supervisor_run_and_metering` asserting `usage_events` rows and `GET /v1/flags` `supervisor.usage` rollups |
| Open supervisor flags do not duplicate on repeated runs | Tested by running `Agent Supervisor` and SME hooks twice on the same concern and asserting open flag count remains 1 |

## Edge Cases

- [ ] Legacy database that previously had `Meeting Transcripts → Agent Supervisor` wired drops that edge on `seed_dogfood()`
- [ ] Repeated `worried`/`terrified` edits on the same node update the open `[SME ...]` flag in place rather than inserting duplicate open flags
- [ ] Fixing a bad prompt (`solid`/`good` assessment) auto-addresses the open `[SME ...]` flag while leaving unrelated human or semantic flags untouched
- [ ] `GET /v1/flags` remains backward-compatible for callers reading `res.json()["flags"]` while adding `res.json()["supervisor"]`

## Manual Testing Checklist

- [ ] Open `Operational Map` and verify `Agent Supervisor` in `Operations` has no incoming/outgoing edges and no `Delete node` option in its drawer
- [ ] Open `Red Flags` from the left nav and verify the `Agent Supervisor` status header, `Run now` button, token/cost burn counters, flag filters, `Open on Map`, and `Mark addressed`

## Test Commands

```bash
docker compose -f services/docker-compose.dev.yml exec -T api pytest
npm --prefix services/ui/code run lint
npm --prefix services/ui/code run build
npx --prefix services/ui/code playwright test e2e/supervisor-flags.spec.ts
```
