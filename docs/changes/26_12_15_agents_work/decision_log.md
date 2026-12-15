# Decision Log

**Branch:** `26_12_15_agents_work`
**Created:** `2026-12-15`

## Context

We need our LLM agents to actually execute work both in local development (using Anthropic and Gemini API keys stored in Dashlane) and in production (using AWS Bedrock Converse), and we want to be able to reset the dogfood database, drop a synthetic customer conversation into `Account & Prospect Conversations`, and watch it percolate across the organization graph.

## Decisions Made

- **Polymorphic `LlmProvider` (`list_models` + `invoke`) over `httpx` and `boto3`:**
  - Pull domain logic (`coedit_agent`, DAG execution) out of the provider interface so every provider only implements `list_models() -> list[dict[str, str]]` and `invoke(request: LlmRequest) -> LlmResponse`.
  - In local mode (`LLM_BACKEND=direct`), `DirectApiRouterProvider` composes `AnthropicProvider` (enabled when `ANTHROPIC_API_KEY` is present) and `GeminiProvider` (enabled when `GEMINI_API_KEY` is present) via `httpx`.
  - In production mode (`LLM_BACKEND=bedrock`), `BedrockConverseProvider` uses `boto3` `bedrock-runtime` Converse and maps canonical model IDs (`claude-sonnet-4-6`, `claude-opus-4-6`) to Bedrock model/inference profile IDs.
  - Keep `LocalDeterministicProvider` (`LLM_BACKEND=local_deterministic`) for fast offline unit tests while forbidding non-`bedrock` backends when `APP_ENV=prod`.
- **Curated Model Catalog:**
  - Drop `gpt-5.4` (no OpenAI key locally and not hosted on Bedrock).
  - Support `claude-sonnet-4-6` and `claude-opus-4-6` (`AnthropicProvider` + `BedrockConverseProvider`) and `gemini-2.5-pro` and `gemini-2.5-flash` (`GeminiProvider`).
- **End-to-End Scope (Provider + Worker Executor + Reactive Seed + Manual Trigger):**
  - Build `services/api/code/aiorg/executor.py` and wire `services/worker/code/main.py` so `agent_runs` execute against upstream `document`, `guidance`, and `collection` contexts and commit outputs to downstream `document`, `append_only` collection, `keyed` collection, and CRM specialist (`crm/accounts`, `crm/opportunities`) contexts.
  - Seed starter `llm` agents with `is_enabled = true`, `trigger_mode = 'reactive'`, `debounce_seconds = 2`, `triggers_run = true` on operational inputs, and recomputed `agent_dependencies` so a conversation posted to `Account & Prospect Conversations` (`raw/prospect-calls`) automatically percolates down the DAG.
  - Add `POST /v1/agents/{agent_id}/run` and a **Run now** button in `NodeDrawer`'s `Status` tab.
- **Graph Display Mode (`Color by Node Type` vs. `Color by Status`) & Unified `off` Status:**
  - Consolidate `'off'` into `RunStatus` and `StatusBadge` (`--status-off` token), replacing the separate header `Off` badge when `is_enabled === false`.
  - Keep `Color by Node Type` as the default construction mode using `--node-*` tokens and animated edges.
  - Add `Color by Status` for operational monitoring reusing the status palette: **Off** (`--status-off` muted gray card + solid gray non-animated outbound edges), **On** (steady `--status-succeeded` border + solid non-animated outbound edges), and **Active** (`status === 'running'`, slow pulsing `--status-running` border/ring via `motion-safe:animate-pulse` + animated `--status-running` outbound edges), while keeping context nodes visually neutral.
  - Back `GET /v1/graph` with `is_enabled` and live `agent_runs` status queries (and poll `/v1/graph` while in `Color by Status` mode) so the canvas reflects real in-flight worker execution.

## Assumptions

- When an agent's configured model belongs to a provider whose API key is not present in `LLM_BACKEND=direct`, `DirectApiRouterProvider` can fall back to the first available enabled provider model rather than failing the run.
- External MCP `python_connector` nodes (`zendesk`, `jira`, `notion`, `cursor`, `salesforce`) do not propagate reactive waves back into the graph within the same run wave.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| Scope of `26_12_15_agents_work`? | Full end-to-end: `LlmProvider` layer + Worker LLM execution + manual Run endpoint/button + reactive seed percolation |
| Which models remain in the catalog? | Drop `gpt-5.4`; advertise `claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, and `gemini-2.5-flash` |
| How should the mock Zoom conversation enter the graph? | Post via API into `Account & Prospect Conversations` (`raw/prospect-calls`) after resetting dogfood state |
| Should starter `llm` agents be seeded as reactive? | Yes (`is_enabled=true`, `trigger_mode='reactive'`, `debounce_seconds=2`, `triggers_run=true`, with `agent_dependencies` recomputed) |

## References

- `docs/architecture/agent_runtime.md`
- `docs/architecture/data_architecture.md`
- `docs/architecture/api_contract.md`
- `services/api/code/aiorg/llm.py`
- `services/worker/code/main.py`
