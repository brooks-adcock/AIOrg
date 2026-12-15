# Testing Plan

**Branch:** `26_12_15_agents_work`
**Created:** `2026-12-15`

## New Tests to Write

| Test File | Test Name | Description |
|-----------|-----------|-------------|
| `services/api/code/tests/test_llm_runtime.py` | `test_anthropic_and_gemini_providers_and_direct_router` | Verifies `AnthropicProvider`, `GeminiProvider`, and `DirectApiRouterProvider` model discovery, routing, and payload formatting over mocked `httpx` transports |
| `services/api/code/tests/test_llm_runtime.py` | `test_bedrock_converse_provider_invoke` | Verifies `BedrockConverseProvider.invoke()` maps canonical model IDs, passes system/user messages and tool config, and extracts token counts |
| `services/api/code/tests/test_llm_runtime.py` | `test_execute_agent_run_percolates_across_dag` | Resets dogfood seed, posts a synthetic customer conversation into `Account & Prospect Conversations`, drains ready `agent_runs` wave-by-wave via `execute_agent_run()`, and verifies percolation through `CX Ear`, `Product Ear`, and `Account Ear` into `CX Call Notes`, `Product Call Notes`, and `Account Call Notes`, and onward to downstream `document`, `keyed` collection (including `Bug Triage` → `Bugs`), `append_only` collection, and CRM contexts with new `context_versions` and `usage_events` |
| `services/api/code/tests/test_nodes.py` | `test_manual_agent_run_endpoint` | Verifies `POST /v1/agents/{agent_id}/run` enqueues an immediate `pending` run and coalesces duplicate pending runs |
| `services/api/code/tests/test_graph.py` | `test_graph_reflects_live_agent_run_status` | Verifies `GET /v1/graph` reports `status = 'running'` when an agent has an active `running` row in `agent_runs` and updates to terminal status once finished |
| `services/ui/code/e2e/highlighting.spec.ts` | `Display Mode switching, Off/On/Active styling, and card pill layout` | Verifies top-left Display Mode dropdown, session persistence, Off/On/Active card and outbound edge styles, and pills rendered below node title without header collision |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_secrets.py` | Verifies `get_llm_runtime()` / `assert_llm_config()` prod guardrails and Bedrock Converse co-edit |
| `services/api/code/tests/test_nodes.py` | Verifies `/v1/models`, `/v1/agents/{id}/coedit`, and agent/context CRUD |
| `services/api/code/tests/test_seed.py` | Verifies dogfood starter graph seeding, `triggers_run` invariants, and acyclicity |
| `services/api/code/tests/test_graph.py` | Verifies `/v1/graph` node and edge serialization |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| `APP_ENV=prod` rejects non-`bedrock` `LLM_BACKEND` | `test_secrets.py::test_prod_mode_rejects_local_adapters_and_resolves_aws_seams` |
| `Guidance` contexts enforce `inputs = []` and `Document` contexts enforce single-writer | `test_nodes.py` wiring validation tests |
| `agent_dependencies` remains acyclic across the starter graph | `test_seed.py` and `test_llm_runtime.py` |
| UI uses design tokens only | `npm run lint` (`scripts/check-tokens.mjs`) and `npm run build` |

## Edge Cases

- [ ] Only one local API key (`GEMINI_API_KEY` or `ANTHROPIC_API_KEY`) is configured in `LLM_BACKEND=direct`: `list_models()` advertises only that provider's models, and `invoke()` falls back cleanly if an agent version references a model from the unconfigured provider.
- [ ] Upstream `collection` context with multiple child documents: `execute_agent_run()` aggregates child snapshots and links all child `current_version_id`s in `version_sources`.
- [ ] Downstream `keyed` collection vs `append_only` collection vs CRM specialist collection (`crm/accounts`, `crm/opportunities`): `execute_agent_run()` commits the right target shape without violating `append_only` immutability or `document`-only constraints.
- [ ] Agent with only an unbound MCP `target_agent_id` output completes its run cleanly without crashing the wave.

## Manual Testing Checklist

- [ ] Run `./dev_start.sh` with Dashlane keys resolved (`LLM_BACKEND=direct`).
- [ ] Reset the dogfood DB (`POST /v1/seed/dogfood` with `{"reset": true}`), post the synthetic Zoom customer conversation to `Account & Prospect Conversations`, and watch the worker percolate updates through the graph.

## Test Commands

```bash
docker compose -f services/docker-compose.dev.yml exec -T api pytest -q
npm --prefix services/ui/code run lint
npm --prefix services/ui/code run build
```
