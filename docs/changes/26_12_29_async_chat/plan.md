# Implementation Plan — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## Work Breakdown & Delegation Structure

Per `.agents/skills/source-command-change-groom/SKILL.md`, implementation and test authoring are strictly separated between **Impl Delegee** and **Test Delegee** tasks, with each backend slice verified before dependent work builds on it. All source and test files must remain strictly `<1,000` lines.

---

### Milestone 1–4: Initial Implementation (`e7ca313`, Completed)
- **Task 1.1 & 1.2:** Initial `015_async_chat_turns.sql`, `platform_secrets.py`, `AuthContext` snapshot, `events_bus.py`, `store.py`, and initial unit tests.
- **Task 2.1A, 2.1B & 2.2:** Initial `invoke_stream`, `execute_queued_chat_turn`, `aws_runtime.py` `kind="chat_turn"`, `appsync_authorizer_handler`, `/turns` endpoints, and local worker integration.
- **Task 3.1 & 3.2:** CDK L2 `appsync.EventApi` (`aiorg-prod-chat-events`), `aiorg-chat-events-auth-lambda`, IAM policies, `deploy.sh`/`verify.sh`, and `test_cdk_stack_and_ci.py`.
- **Task 4.1 & 4.2:** Initial `aws-amplify/data` client in `chat-api.ts`, `chat-sidebar.tsx` async turn wiring + Stop button, `chat-api.test.ts`, and `e2e/mcp-and-chat.spec.ts`.

---

### Milestone 5: Backend Remediation — `LiteLLM` Package, Single-Source `chat_turn_events`, Unified `_run_turn_loop` & AWS Boundary Fixes

#### Task 5.1 (Impl Delegee) ✅ — Decompose `aiorg/llm/` with `LiteLLM` & Lambda Bundling Pruning
- **Depends on:** Milestone 4
- **Files:**
  - `services/api/requirements.txt`
  - `services/worker/requirements.txt`
  - `services/api/code/aiorg/llm/__init__.py` (create)
  - `services/api/code/aiorg/llm/models.py` (create)
  - `services/api/code/aiorg/llm/litellm_provider.py` (create)
  - `services/api/code/aiorg/llm/deterministic.py` (create)
  - `services/api/code/aiorg/llm.py` (delete, replaced by `aiorg/llm/` package)
  - `devops/prod/cdk/stacks/lambda_bundling.py`
- **Scope:**
  - Add `litellm==1.91.5` to `services/api/requirements.txt` and `services/worker/requirements.txt`.
  - Replace the 1,617-line `services/api/code/aiorg/llm.py` with the `services/api/code/aiorg/llm/` package (each module `<500` lines):
    - `models.py`: `MODEL_CATALOG`, `BEDROCK_MODEL_IDS`, `LlmRequest`, `LlmResponse`, `LlmStreamEvent`, `LlmToolCall`, `LlmToolSpec`, cost computation, and schema/message helpers.
    - `litellm_provider.py`: `BedrockConverseProvider`, `AnthropicProvider`, `GeminiProvider`, and `DirectApiRouterProvider` backed by `litellm.completion(..., stream=True)` + `litellm.stream_chunk_builder(chunks)` for real token-by-token streaming across Bedrock and direct APIs, while preserving existing constructor signatures (`client=...`), Bedrock `reasoningContent` (`text`, `signature`, `redactedContent`) round-tripping, and Langfuse trace metadata.
    - `deterministic.py`: `LocalDeterministicProvider` (including multi-chunk `invoke_stream` support and optional cancellation test delay hook) + structured output handlers.
    - `__init__.py`: Re-export all public symbols expected by existing callers and tests.
  - Update `devops/prod/cdk/stacks/lambda_bundling.py` to strip unused `litellm/proxy` static UI assets during Lambda bundling so the unzipped asset stays well below AWS Lambda's 250 MB limit.
- **Test criteria:** All existing `test_llm_runtime.py`, `test_supervisor.py`, and `test_secrets.py` suites pass; every file in `aiorg/llm/` is `<600` lines.

#### Task 5.2 (Impl Delegee) ✅ — Single-Source `chat_turn_events`, Split `turns_store.py`, Unified `_run_turn_loop` & Hardened Event Bus / Authorizer
- **Depends on:** Task 5.1
- **Files:**
  - `services/db/migrations/015_async_chat_turns.sql`
  - `services/api/code/aiorg/rds_data_api.py`
  - `services/api/code/aiorg/chat/events_bus.py`
  - `services/api/code/aiorg/chat/turns_store.py` (create)
  - `services/api/code/aiorg/chat/store.py`
  - `services/api/code/aiorg/chat/turn.py`
  - `services/api/code/aiorg/chat/__init__.py`
  - `services/api/code/aiorg/aws_runtime.py`
  - `services/api/code/lambda_handlers.py`
  - `services/api/code/handlers/chat.py`
- **Scope:**
  - **Migration (`015_async_chat_turns.sql`):** Remove the 6 duplicate mutable checkpoint columns (`thinking_steps`, `tool_calls`, `ui_cards`, `ui_effects`, `streamed_text`, `usage`) from `chat_turns` (with `ALTER TABLE chat_turns DROP COLUMN IF EXISTS ...` for idempotency on already-migrated dev DBs). Update `fail_stale_chat_turns` so it returns `(turn_id, tenant_id, thread_id, seq, error_detail)` for every failed turn.
  - **RDS Data API (`rds_data_api.py`):** Translate `ClientError` with SQLSTATE `23505` / `"duplicate key value violates unique constraint"` into `psycopg.errors.UniqueViolation` in `RdsDataApiConnection._execute`.
  - **Event Bus (`events_bus.py`):** Reuse `is_prod_env()` from `aiorg.platform_secrets`; cache module-level `botocore.session.Session` and `httpx.Client(timeout=5.0)`; return `mode: "poll"` when AppSync domains are unset (remove `mode: "sse"`); run `_prepare_event_json` on every event in all environments and compact oversized `done.message` (`tool_calls`/`ui_cards`) without breaking the `ChatMessage` schema.
  - **Store split (`store.py` + `turns_store.py`):**
    - Move turn & event CRUD into `aiorg/chat/turns_store.py` (`<400` lines), re-exported from `store.py` (`<350` lines).
    - Export `TITLE_MAX_LEN = 80` and use it consistently everywhere.
    - Replace N+1 `append_turn_events` loop with a single multi-row `INSERT INTO chat_turn_events ... VALUES ...` + `UPDATE chat_turns SET last_seq = ...`.
    - Add ` finalize_chat_turn_atomic(...)` executing `chat_messages` insert + `chat_threads` update + final `chat_turn_events` insert + `complete_chat_turn` in one `db.connect()` transaction with `db.after_commit` publishing `[ui_effects, usage_snapshot, done]`.
    - In `cancel_turn_and_notify` (when a `'queued'` turn is cancelled immediately) and `fail_stale_turns_batch` (when `'running'` turns time out), publish the terminal `done`/`error` event to AppSync Events.
  - **Unified Turn Engine (`turn.py`, `<750` lines):**
    - Unify `stream_chat_turn`, `run_chat_turn`, and `execute_queued_chat_turn` around a single `_run_turn_loop` generator.
    - Buffer iteration text until `resp.tool_calls` is known: emit `thinking_delta` when `resp.tool_calls` is non-empty, and emit `text_delta` only on final-answer iterations.
    - Run `usage_meter.record` and `usage_meter.record_compute` in a separate post-commit transaction after `finalize_chat_turn_atomic` (catching/logging unexpected metering errors so a completed turn is never flipped to `'failed'`).
  - **Authorizer & Routes (`lambda_handlers.py`, `handlers/chat.py`):**
    - Call `assert_prod_runtime_config()` in `appsync_authorizer_handler`, fail closed on missing/empty/unknown `operation`, and log unexpected exceptions.
    - Delete `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream` from `handlers/chat.py`, eliminate redundant `get_thread` queries in `POST /turns`, and share request validation helpers.
- **Test criteria:** `turn.py`, `store.py`, `turns_store.py`, `events_bus.py`, and `handlers/chat.py` are all well under 1,000 lines; `/turns/{id}/stream` is gone; atomic finalization + post-commit metering works cleanly.

#### Task 5.3 (Test Delegee) ✅ — Split & Expand Backend Test Suites (`<1,000` lines per file)
- **Depends on:** Task 5.2
- **Files:**
  - `services/api/code/tests/test_chat.py` (keep `<950` lines: sync `/messages`, threads, MCP tools, SME gates, `@`-references, saturation)
  - `services/api/code/tests/test_chat_async_turns.py` (create, `<900` lines: async `/turns`, single-source `chat_turn_events` replay, tool-preamble `thinking_delta` vs `text_delta`, atomic completion before `done`, RDS Data API `UniqueViolation` -> `409`, queued cancel & stale-turn AppSync publish, oversized `done.message` compaction)
  - `services/api/code/tests/test_devops_aws_runtime.py` (keep `<950` lines: core AWS runtime, RDS Data API, Secrets Manager, SQS `agent_run`/`tenant_purge`, migrations)
  - `services/api/code/tests/test_chat_events_and_streaming.py` (create, `<900` lines: `PyJWT` channel tokens, fail-closed `appsync_authorizer_handler` on missing/unknown `operation`, persistent-client `publish_turn_events`, `chat_turn` SQS dispatch, `LiteLLM`-backed `invoke_stream` across Bedrock/Anthropic/Gemini)
  - `services/api/code/tests/test_llm_runtime.py`
  - `services/api/code/tests/test_cdk_stack_and_ci.py`
- **Scope:**
  - Split `test_chat.py` and `test_devops_aws_runtime.py` so every test file is strictly `<1,000` lines.
  - Add targeted regression tests for every review finding:
    1. Tool-preamble text on tool-call iterations emits `thinking_delta` (never `text_delta`).
    2. Mid-turn reload reconstructs full thinking/tools/cards/text from `GET .../events?after_seq=0` with zero checkpoint columns on `chat_turns`.
    3. `RdsDataApiConnection._execute` translates unique-constraint `ClientError` (`23505`) to `psycopg.errors.UniqueViolation` -> `409 Conflict` on `POST /turns`.
    4. Cancelling a `'queued'` turn and `fail_stale_turns_batch` both publish terminal events to AppSync Events.
    5. `appsync_authorizer_handler` rejects `operation=""` / missing `operation` and calls `assert_prod_runtime_config()`.
    6. Oversized `done.message` (>200 KB) preserves a valid `ChatMessage` dict with `"truncated": True`.
    7. `publish_turn_events` reuses a module-level `httpx.Client` across multiple batches.
- **Test criteria:** `docker exec aiorg-api-1 pytest -q` and `pytest -q services/api/code/tests/test_cdk_stack_and_ci.py` pass with 0 failures, and `wc -l services/api/code/tests/*.py` shows all files `<1,000` lines.

---

### Milestone 6: Frontend Remediation — AWS-Shaped Transport (`appsync_events` + `poll`) & `ChatSidebar` Decomposition

#### Task 6.1 (Impl Delegee) ✅ — Simplify `chat-api.ts` & Decompose `ChatSidebar` (`useChatTurnStream` + `@tanstack/react-query` + Subcomponents)
- **Depends on:** Task 5.2
- **Files:**
  - `services/ui/code/src/components/chat/chat-types.ts`
  - `services/ui/code/src/components/chat/chat-api.ts`
  - `services/ui/code/src/components/chat/use-chat-turn-stream.ts` (create)
  - `services/ui/code/src/components/chat/chat-header.tsx` (create)
  - `services/ui/code/src/components/chat/chat-message-list.tsx` (create)
  - `services/ui/code/src/components/chat/chat-composer.tsx` (create)
  - `services/ui/code/src/components/chat/chat-sidebar.tsx`
- **Scope:**
  - Update `chat-types.ts`: narrow `ChatRealtimeSubscription.mode` to `'appsync_events' | 'poll'` and remove dropped checkpoint fields from `ChatTurnRecord`.
  - Simplify `chat-api.ts` (`<260` lines):
    - Delete `streamTurnSse`, dead `streamChatTurn`, `parseSseBlock`, and `waitForFinished` (`setInterval(..., 50)`).
    - Keep only `subscribeViaAppSync` (racing `sub.ready` against a 3,000ms timeout + `AbortSignal`, then running `fetchChatTurnEvents` catch-up) and `pollTurnEvents` (`GET .../events?after_seq=N`, surfacing a terminal `error` event after 5 consecutive failures).
  - Create `use-chat-turn-stream.ts` (`<320` lines):
    - Encapsulate active turn streaming state (`streaming`, `cancelling`, `activeTurnId`, `thinkingSteps`, `streamingToolCalls`, `streamingCards`, `streamingText`, `contextUsage`), `applyStreamEvent` reducer, mid-turn reload replay from `after_seq=0`, and `stopTurn` (which immediately transitions UI state when `cancelChatTurn` returns `turn.status === 'cancelled'`).
  - Extract `chat-header.tsx`, `chat-message-list.tsx`, and `chat-composer.tsx`, and refactor `chat-sidebar.tsx` (`<400` lines) to use `@tanstack/react-query` (`useQuery` / `useQueryClient`) for models, threads, and active thread detail.
- **Test criteria:** `npm --prefix services/ui/code run lint && npm --prefix services/ui/code run build` passes with 0 errors and 0 token violations; `chat-sidebar.tsx` is `<400` lines and `chat-api.ts` is `<260` lines.

#### Task 6.2 (Test Delegee) ✅ — Frontend Unit Tests (`vitest`) & Real Mid-Turn Cancellation Playwright E2E Test
- **Depends on:** Task 5.3, Task 6.1
- **Files:**
  - `services/ui/code/src/components/chat/chat-api.test.ts`
  - `services/ui/code/e2e/mcp-and-chat.spec.ts`
- **Scope:**
  - Update `chat-api.test.ts` to test:
    1. `mode: "appsync_events"` awaiting `sub.ready` (and proceeding to catch-up if `sub.ready` times out), deduplicating `seq` across live WebSocket events and `after_seq` catch-up.
    2. `mode: "poll"` (and AppSync WebSocket fallback) polling `GET .../events?after_seq=N` until terminal `done`/`error`.
    3. Consecutive poll failures surfacing a terminal `error` event rather than hanging forever.
  - Update `e2e/mcp-and-chat.spec.ts` (`<1,000` lines) so the async worker + Stop button test exercises **real cooperative mid-turn cancellation** (`status === 'cancelled'`) and verifies mid-turn reload replay from `after_seq=0`.
- **Test criteria:** `npm --prefix services/ui/code test && npx --prefix services/ui/code playwright test e2e/mcp-and-chat.spec.ts` passes with 0 failures.
