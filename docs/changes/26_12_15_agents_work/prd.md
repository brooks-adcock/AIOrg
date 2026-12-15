# Change PRD — `26_12_15_agents_work`

## Problem Statement

AIOrg's canvas nodes, versioning, and DAG wave queue (`agent_runs` + `claim_ready_agent_runs`) are in place, but agents cannot actually execute work:

1. `services/api/code/aiorg/llm.py` couples the domain-specific `coedit_agent()` workflow into the backend seam (`LlmRuntime`) instead of exposing a general polymorphic provider interface (`list_models()` + `invoke()`), and has no direct provider adapters for local development (`AnthropicProvider`, `GeminiProvider`).
2. `services/worker/code/main.py` is stubbed to fail every non-noop `agent_run` with `'LLM executor not implemented yet'`.
3. `services/api/code/aiorg/seed.py` seeds starter `llm` agents with `is_enabled = false`, `trigger_mode = 'manual'`, `triggers_run = false`, and an empty `agent_dependencies` table, preventing a conversation committed to `Account & Prospect Conversations` (`raw/prospect-calls`) from percolating through the organization graph.

## Goals

1. **Polymorphic `LlmProvider` layer (`services/api/code/aiorg/llm.py`):**
   - `list_models()` and `invoke(request: LlmRequest) -> LlmResponse` on `LlmProvider`.
   - `AnthropicProvider` (`claude-sonnet-4-6`, `claude-opus-4-6`) and `GeminiProvider` (`gemini-2.5-pro`, `gemini-2.5-flash`) over `httpx`, composed behind `DirectApiRouterProvider` (`LLM_BACKEND=direct`) for local mode based on configured Dashlane API keys (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`).
   - `BedrockConverseProvider` (`LLM_BACKEND=bedrock`) over `boto3` for production mode.
   - `LocalDeterministicProvider` (`LLM_BACKEND=local_deterministic`, forbidden in `APP_ENV=prod`) for fast offline unit tests.
2. **End-to-end Worker LLM Execution (`services/api/code/aiorg/executor.py` + `services/worker/code/main.py`):**
   - Resolve upstream `agent_version_sources` (both single `document`/`guidance` contexts and `collection` child documents) with causal `source_version_ids`.
   - Dispatch to `LlmProvider.invoke()`, record `usage_events`, and commit structured `Properties + Markdown Body` outputs to downstream `document` contexts, `append_only` collections, `keyed` collections, and CRM specialist collections (`crm/accounts`, `crm/opportunities`).
3. **Reactive DAG Percolation & Manual Trigger:**
   - Seed starter `llm` agents as enabled, reactive (`debounce_seconds = 2`), with `triggers_run = true` on upstream operational contexts and populated `agent_dependencies` (with clean reset support on `POST /v1/seed/dogfood`).
   - Add `POST /v1/agents/{agent_id}/run` (and a **Run now** button in `NodeDrawer`'s `Status` tab) to trigger an immediate agent run on demand.
4. **Graph Display Mode (`Color by Node Type` / `Color by Status`):**
   - Add an upper-left `Display Mode` selector on the org graph canvas (`Color by Node Type` default for construction; `Color by Status` for live execution monitoring).
   - In `Color by Status` mode, style nodes and their outbound edges as **Off** (de-emphasized gray card, solid gray non-animated outbound edges), **On** (steady `--status-on` accent card and solid non-animated outbound edges), or **Active** (`status === 'running'`, slow pulsing `--status-running` border/ring and matching animated outbound edges), backed by live `agent_runs` status from `GET /v1/graph`.

## Non-Goals

- External SaaS MCP tool execution against live third-party sandboxes (Jira, Zendesk, Salesforce Push, Notion, Cursor, GitHub).
- Changing the database schema (existing `agent_runs`, `context_versions`, `version_sources`, and `usage_events` tables already have all required columns).
- Rewriting Tavus specialist webhook handling (`specialist.tavus_sdr`).

## Constraints

- `APP_ENV=prod` must reject `LLM_BACKEND` values other than `bedrock`.
- All secrets in `devops/local/.env` must use Dashlane `dl://` references (no raw keys committed).
- `services/worker` and `services/api` share `services/api/code/aiorg/` without duplicating provider or commit logic.
- UI changes must strictly use design tokens (`npm run lint` and `npm run build` must pass).

## Acceptance Checks

1. `get_llm_runtime()` / `get_llm_provider()` returns `DirectApiRouterProvider` when `LLM_BACKEND=direct`, `BedrockConverseProvider` when `LLM_BACKEND=bedrock`, and `LocalDeterministicProvider` when `LLM_BACKEND=local_deterministic` (raising `RuntimeError` if `APP_ENV=prod` and `LLM_BACKEND != 'bedrock'`).
2. `DirectApiRouterProvider.list_models()` returns the union of models from enabled local providers (`AnthropicProvider` when `ANTHROPIC_API_KEY` is set; `GeminiProvider` when `GEMINI_API_KEY` is set), drops `gpt-5.4`, and routes `invoke()` to the matching provider.
3. `BedrockConverseProvider.invoke()` dispatches `converse` calls via `boto3` with system instructions, messages, token usage extraction, and canonical-to-Bedrock model ID mapping.
4. `executor.execute_agent_run()` reads upstream `document`, `guidance`, and `collection` contexts, invokes `LlmProvider`, records `usage_events`, commits new `context_versions` (for `document`, `append_only` collection, `keyed` collection, and CRM specialist contexts) with `version_sources` lineage, and marks the `agent_run` `succeeded`.
5. `POST /v1/agents/{agent_id}/run` enqueues an immediate `pending` run (`trigger_reason = 'manual'`, `has_direct_change = true`), and `NodeDrawer` exposes a **Run now** action in the `Status` tab.
6. After `POST /v1/seed/dogfood` (with `{"reset": true}`), posting a new conversation child to `Account & Prospect Conversations` (`POST /v1/contexts/{id}/children`) enqueues and percolates reactive runs across the downstream DAG without cycles.
7. `GET /v1/graph` derives agent `status` from live `agent_runs` (preferring any active `running` run, then latest run status), and the UI canvas provides an upper-left `Display Mode` dropdown switching between `Color by Node Type` and `Color by Status` (`Off`, `On`, `Active` node and outbound edge treatments using design tokens).
