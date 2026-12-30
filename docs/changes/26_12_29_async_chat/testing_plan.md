# Testing Plan — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## 1. Automated Backend Tests (`pytest` — all files `<1,000` lines)
- **Command:** `docker exec -e PYTHONPATH=/app/code aiorg-api-1 pytest -q tests/test_chat.py tests/test_chat_async_turns.py tests/test_devops_aws_runtime.py tests/test_chat_events_and_streaming.py tests/test_llm_runtime.py tests/test_usage_meter.py`
- **Coverage:**
  1. **Migration, Single-Source `chat_turn_events` & Store (`test_chat_async_turns.py`):**
     - `015_async_chat_turns.sql` applies idempotently, enforces `app_user` RLS (`tenant_isolation_policy`) on `chat_turns` and `chat_turn_events`, and omits duplicate mutable checkpoint columns on `chat_turns`.
     - `create_queued_turn` enforces single active turn per thread (`ChatTurnConflictError` → `409 Conflict`), including when `RdsDataApiConnection._execute` translates AWS Data API unique-constraint `ClientError` (`SQLSTATE 23505`) to `psycopg.errors.UniqueViolation`.
     - `append_turn_events` inserts multi-event batches in a single multi-row SQL statement.
     - `claim_chat_turn_by_id` is idempotent on duplicate claims; `list_orphaned_queued_turns_batch` leaves `'queued'` status untouched; `fail_stale_turns_batch` marks stale `'running'` turns `'failed'`, appends a terminal `error` event, and publishes that `error` event to AppSync Events.
     - `AuthContext.to_snapshot()` / `from_snapshot()` preserves `group_ids`, `group_slugs`, `token_scope`, and `can_manage_secrets=False`, and fails closed when privilege fields are omitted.
  2. **Unified Turn Engine, Tool-Preamble Discipline, 120ms Delta Coalescing & Atomic Finalization (`test_chat_async_turns.py`):**
     - `POST /v1/chat/threads/{thread_id}/turns` returns `202 Accepted` with `turn` (`status="queued"`), `user_message`, and `realtime` metadata (`mode="poll"` locally, `mode="appsync_events"` when AppSync domains are set).
     - Text emitted during an LLM iteration that requests tool calls is emitted as `thinking_delta` (never leaked into `text_delta`), while final-answer iterations emit `text_delta`.
     - Rapid adjacent `thinking_delta` and `text_delta` chunks emitted within `_DELTA_CHECKPOINT_INTERVAL_SECONDS` (120ms) are coalesced into a single `thinking_delta` row and a single `text_delta` row in `chat_turn_events` and `events_bus.publish_turn_events` with exact concatenated text (no double-appending) and contiguous `seq` numbers.
     - `finalize_chat_turn_atomic` commits `chat_messages`, `chat_threads`, final `chat_turn_events`, and `complete_chat_turn` (`status='succeeded'`) in one transaction **before** `db.after_commit` publishes `done` to AppSync (so an immediate follow-up `POST /turns` never gets a stale `409 Conflict`), while `usage_meter.record` and `usage_meter.record_compute` run in a separate post-commit transaction.
     - Mid-turn reload (`GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=0`) replays all `thinking_delta`, `tool_call_start`, `tool_call_result`, `ui_card`, and `text_delta` events without loss.
  3. **Mid-Turn Cooperative Cancellation (`test_chat_async_turns.py`):**
     - Cancelling a `queued` turn via `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` immediately transitions it to `cancelled`, appends a terminal `done` (`status="cancelled"`) event to `chat_turn_events`, and publishes `done` to AppSync Events.
     - Cancelling a `running` turn mid-tool-loop stops subsequent tool executions, atomically persists completed tool calls and partial text, and transitions the turn to `cancelled`.
  4. **Isolation, RBAC & Billing Guards (`test_chat_async_turns.py` & `test_chat.py`):**
     - Cross-user and cross-tenant requests to `/turns`, `/turns/{turn_id}`, `/turns/{turn_id}/events`, and `/turns/{turn_id}/cancel` return `404`.
     - `read_only` PAT returns `403` on `POST /turns` and `POST .../cancel`.
     - Exhausted allowance returns `402 Payment Required` on `POST /v1/chat/threads/{thread_id}/turns` without creating orphan `chat_messages` or `chat_turns` rows.
  5. **AWS Runtime, `PyJWT` AppSync Events Authorizer & Direct `boto3` Converse Streaming (`test_chat_events_and_streaming.py` & `test_llm_runtime.py`):**
     - `build_queue_envelope` / `parse_queue_envelope` / `handle_sqs_message` / `dispatch_due_work` for `kind="chat_turn"` while preserving `"tenant_purge"`.
     - `mint_channel_token` / `verify_channel_token` (`PyJWT` HS256, fail-closed in `APP_ENV=prod` without `CHAT_EVENTS_SIGNING_SECRET`) and `appsync_authorizer_handler` calling `assert_prod_runtime_config()` and failing closed on missing/empty/unknown `requestContext.operation` as well as `"EVENT_PUBLISH"`.
     - `publish_turn_events` reusing a module-level `httpx.Client` and `botocore.session.Session`, SigV4 signing, 5-event batch chunking, and `_prepare_event_json` <240 KB payload guard preserving a valid `ChatMessage` schema when compacting oversized `done.message`.
     - `aiorg/llm/providers.py` (`BedrockConverseProvider` direct `boto3` `converse_stream` block reassembly across `contentBlockStart` and `contentBlockDelta`, `AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider`, `LocalDeterministicProvider`) streaming `thinking_delta`, `text_delta`, and `response` with full Bedrock `reasoningContent` (`text`, `signature`, `redactedContent`) preservation and zero `litellm` imports.

## 2. CDK Infrastructure Synthesis & IAM Policy Tests (`pytest`)
- **Command:** `devops/prod/cdk/.venv/bin/pytest -q services/api/code/tests/test_cdk_stack_and_ci.py`
- **Coverage:**
  - Verifies 6 Lambdas / 6 `:live` aliases / 6 retained `BootstrapVersion`s (including `aiorg-chat-events-auth-lambda`), L2 `AWS::AppSync::Api` (`aiorg-prod-chat-events`), `AWS::AppSync::ChannelNamespace` (`chat`), IAM policies, `LocalApiLambdaBundling`, and confirms `litellm` is absent from `services/api/requirements.txt`, `services/worker/requirements.txt`, and `devops/prod/cdk/stacks/lambda_bundling.py`.

## 3. Frontend Unit Tests, Lint & Build (`vitest` + `oxlint`/`check-tokens` + `tsc` + `vite build`)
- **Command:** `npm --prefix services/ui/code test && npm --prefix services/ui/code run lint && npm --prefix services/ui/code run build`
- **Coverage:**
  - `chat-api.test.ts`: mocks `aws-amplify/data` `events.connect` to verify `sub.ready` timeout/abort handling, Lambda `authMode`/`authToken` wiring, `seq` deduplication between live AppSync Events and `after_seq` catch-up responses, `mode: "poll"` and WebSocket error fallback to `/events?after_seq=N` polling, and terminal error surfacing after consecutive poll failures.

## 4. End-to-End Browser Verification (`Playwright`)
- **Command:** `npx --prefix services/ui/code playwright test e2e/mcp-and-chat.spec.ts`
- **Coverage:**
  - Full docked chat sidebar flow (`⌘J`, non-overlapping `NodeDrawer`, live thinking/tool disclosure, SME `worried` draft review + `Commit Anyway (Force)`, `@`-thread references, context saturation banner, async worker turn execution over `mode: "poll"`, mid-turn reload replay from `after_seq=0`, and real mid-turn cooperative Stop cancellation) against the live local Docker stack.
