# Approach — `26_12_15_agents_work`

## Overview

Replace the single-purpose `coedit_agent` protocol in `services/api/code/aiorg/llm.py` with a general polymorphic `LlmProvider` (`list_models` + `invoke`), implement concrete providers for Anthropic (`httpx`), Gemini (`httpx`), AWS Bedrock Converse (`boto3`), and deterministic tests, and wire a shared DAG run executor (`services/api/code/aiorg/executor.py`) into `services/worker/code/main.py` so context commits and manual run triggers execute end-to-end across the graph.

## Where the Code Goes

- `services/api/code/aiorg/llm.py` (modify):
  - Define `ModelSpec`, `LlmRequest`, `LlmResponse`, and `LlmProvider(Protocol)` with `list_models()` and `invoke(request: LlmRequest) -> LlmResponse`.
  - Implement `AnthropicProvider` (`https://api.anthropic.com/v1/messages`, models `claude-sonnet-4-6`, `claude-opus-4-6`), `GeminiProvider` (`https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`, models `gemini-2.5-pro`, `gemini-2.5-flash`), `DirectApiRouterProvider` (`LLM_BACKEND=direct`), `BedrockConverseProvider` (`LLM_BACKEND=bedrock`), and `LocalDeterministicProvider` (`LLM_BACKEND=local_deterministic`).
  - Implement `coedit_agent()` as a domain function on top of `get_llm_provider().invoke(...)` while keeping backward-compatible shims (`get_llm_runtime`, `BedrockConverseLlmRuntime`, `LocalDeterministicLlmRuntime`) so existing callers and tests do not break.
- `services/api/code/aiorg/executor.py` (create):
  - `execute_agent_run(run: dict, *, provider: LlmProvider | None = None) -> dict[str, Any]`
  - Loads agent, active `agent_version`, `agent_version_sources`, and `agent_version_outputs`.
  - Reads upstream contexts: for `document`/`guidance`, fetches head blob and `current_version_id`; for `collection`, fetches all non-archived child contexts and their `current_version_id`s.
  - Invokes `provider.invoke(LlmRequest(...))` with a structured JSON/Markdown output harness (`properties`, `markdown`, `change_summary`, and optional `items` for collection targets), records input/output token `usage_events`, and commits downstream outputs (`commit_document`, `create_collection_child_document`, or `crm.patch_account` / `crm.patch_opportunity`).
- `services/worker/code/main.py` & `services/worker/requirements.txt` (modify):
  - Delegate `handle_run(run)` to `aiorg.executor.execute_agent_run(run)` and add `httpx==0.28.1` to worker dependencies.
- `services/api/code/aiorg/nodes.py` & `services/api/code/handlers/nodes.py` (modify):
  - Add `trigger_agent_run(conn, *, auth, agent_id)` and `POST /v1/agents/{agent_id}/run`.
  - Update `recompute_agent_dependencies()` so `python_connector` MCP nodes do not bridge inbound push edges (`Agent -> Connector`) to outbound pull edges (`Connector -> Agent`) as reactive dependencies.
- `services/api/code/aiorg/seed.py` & `services/api/code/handlers/health.py` (modify):
  - Seed starter `llm` agents with `is_enabled = true`, `trigger_mode = 'reactive'`, `debounce_seconds = 2`, and `triggers_run = true` on non-guidance upstream sources (preserving `triggers_run = false` on feedback-loop edges like `enablement -> inbound-sdr`), and call `recompute_agent_dependencies()`.
  - Support `{"reset": true}` on `POST /v1/seed/dogfood` to wipe non-seed runs/children and restore initial dogfood state before a percolation run.
- `devops/local/.env` & `services/docker-compose.dev.yml` (modify):
  - Configure `LLM_BACKEND=direct`, `ANTHROPIC_API_KEY=dl://4BEDCD48-9ADB-4422-8F39-0AB329B163E1/content`, and `GEMINI_API_KEY=dl://5B9E5A0F-4482-400C-B15F-1EAE9E926CDA/content` (Dashlane references only, resolved in memory by `devops/resolve_secrets.sh`), passing both to `api` and `worker`.
- `services/ui/code/src/components/graph/node-drawer.tsx` (modify):
  - Add a **Run now** button in the `Status` tab for agent nodes (`POST /v1/agents/{agent_id}/run`).
- `services/api/code/handlers/graph.py` & `services/api/code/aiorg/nodes.py` (modify):
  - Derive live agent `status` in `GET /v1/graph` (and `summary_status` in `get_agent_detail`): `'off'` when `is_enabled` is `false`, else from `agent_runs` (preferring any `running` run, then the latest run status mapped to UI `RunStatus`, falling back to `config.get("canvas_status")` only when no runs exist and mapping any static `'running'` placeholder to `'succeeded'`).
  - Update `product-researcher`'s seeded fallback `status` in `services/api/code/aiorg/seed.py` from `"running"` to `"succeeded"` so an idle reset graph has no false running indicator.
- `services/ui/code/src/index.css`, `services/ui/code/src/lib/graph-types.ts`, `services/ui/code/src/components/graph/graph-node.tsx`, `services/ui/code/src/components/graph/status-badge.stories.tsx`, `services/ui/code/src/components/graph/routed-step-edge.tsx`, `services/ui/code/src/components/graph/org-graph.tsx`, & `services/ui/code/src/components/graph/graph-node.stories.tsx` (modify):
  - Consolidate `'off'` into `RunStatus` / `StatusBadge` with `--status-off` / `--color-status-off` tokens in `src/index.css`, removing the duplicate header `Off` badge on `GraphNodeCard`, and reuse `--status-succeeded` for **On** and `--status-running` for **Active**.
  - Move card pills (`openFlags`, `collectionMode`, `Structured`, `Restricted`, and `StatusBadge`) out of the header bar into a wrapping flex row below the node title/subtitle in `graph-node.tsx` so they never collide with the header kind label.
  - Add `@media (prefers-reduced-motion: reduce)` edge-animation rule in `src/index.css`.
  - Add `GraphDisplayMode` (`'node_type' | 'status'`), `StatusHighlightState` (`'off' | 'on' | 'active' | 'neutral'`), complete class literal map `STATUS_HIGHLIGHT_CLASS`, and `resolveStatusHighlightState()` in `src/lib/graph-types.ts`.
  - Render an upper-left `Display Mode` dropdown (`Color by Node Type` / `Color by Status`) inside `<Panel position="top-left">` in `org-graph.tsx` (persisted in `sessionStorage`), poll `GET /v1/graph` every `2000ms` while in `status` mode (running `/v1/seed/dogfood` only once per session), and drive node chrome (`graph-node.tsx`) and outbound edge `animated` + `stroke` + arrowhead marker color (`routed-step-edge.tsx`) from the source node's state.

## Interface Changes

- `POST /v1/agents/{agent_id}/run` (new, requires `edit` permission): Enqueues or refreshes an immediate `pending` run on `agent_id` and returns `{ "run_id": "...", "status": "pending" }`.
- `POST /v1/seed/dogfood` (non-breaking optional body `{"reset": true}`): Clears prior `agent_runs` and non-seed collection children before re-seeding the initial dogfood state.
- `GET /v1/models`: Returns the active `LlmProvider.list_models()` catalog (`claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, `gemini-2.5-flash` when both local keys are present; drops `gpt-5.4`).

## Patterns Followed

- `Protocol`-based runtime adapter selection (`get_llm_provider()` / `assert_llm_config()`) matching `SecretVault` (`aiorg/secrets.py`) and `IdentityProvider` (`aiorg/auth.py`).
- Single ACID commit + wave propagation via `aiorg/commit.py` (`commit_document` and `create_collection_child_document`).
- Token metering through `aiorg/metering.py` (`usage_meter.record`).
