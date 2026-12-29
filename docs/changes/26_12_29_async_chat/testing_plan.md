# Testing Plan — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## 1. Automated Backend Tests (`pytest`)
- **Command:** `docker exec aiorg-api-1 pytest -q tests/test_chat.py tests/test_devops_aws_runtime.py tests/test_usage_meter.py`
- **Coverage:**
  1. **Migration, Store & `AuthContext` Snapshot (`test_chat.py`):**
     - `015_async_chat_turns.sql` applies idempotently and enforces `app_user` RLS (`tenant_isolation_policy`) on `chat_turns` and `chat_turn_events`.
     - `create_queued_turn` enforces single active turn per thread (`ChatTurnConflictError` → `409 Conflict`).
     - `claim_chat_turn_by_id` is idempotent on duplicate claims; `list_orphaned_queued_turns_batch` leaves `'queued'` status untouched; `fail_stale_turns_batch` marks stale `'running'` turns `'failed'` and appends a terminal `error` event.
     - `AuthContext.to_snapshot()` / `from_snapshot()` preserves `group_ids`, `group_slugs`, `token_scope`, and `can_manage_secrets=False`, and fails closed when privilege fields are omitted.
  2. **Async Turn Lifecycle (`test_chat.py`):**
     - `POST /v1/chat/threads/{thread_id}/turns` returns `202 Accepted` with `turn` (`status="queued"`), `user_message`, and `realtime` metadata.
     - Worker execution (`execute_queued_chat_turn` and `claim_ready_chat_turns_batch`) transitions turn `queued -> running -> succeeded`, populates `chat_turn_events` with strictly monotonic `seq` (`1..N`) and canonical `ChatStreamEvent` keys (`tool_call_id`, `arguments`, `ok`, `summary`), and persists the final assistant `chat_messages` row and `chat_turn` + `compute` `usage_events`.
     - `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=K` returns only events with `seq > K`.
     - `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream?after_seq=0` streams local SSE events until terminal state.
     - `GET /v1/chat/threads/{thread_id}` includes `active_turn` + `realtime` while a turn is `queued` or `running`, and `active_turn = null` once terminal.
  3. **Multi-Tool Batch Execution (`test_chat.py`):**
     - Simulates a turn requesting multiple sequential `mutate_agent` tool calls (e.g., turning off multiple agent nodes) and verifies all tool calls execute, SME checks run, `ui_effects` invalidation is emitted, and the turn succeeds.
  4. **Mid-Turn Cooperative Cancellation (`test_chat.py`):**
     - Cancelling a `queued` turn via `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` immediately transitions it to `cancelled` and emits a terminal `done` (`status="cancelled"`) event.
     - Cancelling a `running` turn mid-tool-loop stops subsequent tool executions, persists completed tool calls and partial text, and transitions the turn to `cancelled`.
  5. **Isolation, RBAC & Billing Guards (`test_chat.py`):**
     - Cross-user and cross-tenant requests to `/turns`, `/turns/{turn_id}`, `/turns/{turn_id}/events`, `/turns/{turn_id}/stream`, and `/turns/{turn_id}/cancel` return `404`.
     - `read_only` PAT returns `403` on `POST /turns` and `POST .../cancel`.
     - Concurrent `POST /turns` while a turn is active returns `409 Conflict`.
     - Exhausted allowance returns `402 Payment Required` on `POST /v1/chat/threads/{thread_id}/turns` without creating orphan `chat_messages` or `chat_turns` rows.
  6. **AWS Runtime, `PyJWT` AppSync Events Authorizer & Bedrock Streaming (`test_devops_aws_runtime.py`):**
     - `build_queue_envelope` / `parse_queue_envelope` / `handle_sqs_message` / `dispatch_due_work` for `kind="chat_turn"` while preserving `"tenant_purge"`; verifies `dispatch_due_work` re-enqueues stale `'queued'` turns without flipping them to `'running'`.
     - `mint_channel_token` / `verify_channel_token` (`PyJWT` HS256, fail-closed in `APP_ENV=prod` without `CHAT_EVENTS_SIGNING_SECRET`) and `appsync_authorizer_handler` using lowercase `requestContext.operation` (`EVENT_CONNECT`, `EVENT_SUBSCRIBE` matching vs. mismatched channel, `EVENT_PUBLISH` rejected, expired/tampered token, `handlerContext` response shape).
     - `publish_turn_events` SigV4 signing, 5-event batch chunking, and >200 KB payload guard against `APPSYNC_EVENTS_HTTP_DOMAIN`.
     - `BedrockConverseProvider.invoke_stream` reassembly of `converse_stream` `reasoningContent` (`text`, `signature`, `redactedContent`), `text`, `toolUse` JSON deltas, and `usage`, verified through `_extract_provider_reasoning_blocks()`.

## 2. CDK Infrastructure Synthesis & IAM Policy Tests (`pytest`)
- **Command:** `pytest -q services/api/code/tests/test_cdk_stack_and_ci.py` (with `devops/prod/cdk/.venv` installed)
- **Coverage:**
  - Verifies 6 Lambdas / 6 `:live` aliases / 6 retained `BootstrapVersion`s (including `aiorg-chat-events-auth-lambda`).
  - Verifies L2-synthesized `AWS::AppSync::Api` (`aiorg-prod-chat-events`), `AWS::AppSync::ChannelNamespace` (`chat`), `appsync.amazonaws.com` `AWS::Lambda::Permission` on `ChatEventsAuthLambda:live`, `APPSYNC_EVENTS_HTTP_DOMAIN` / `APPSYNC_EVENTS_REALTIME_DOMAIN` env vars on `ApiLambda` and `WorkerLambda`, `sqs:SendMessage` on `api_role`, and `appsync:EventPublish` on `worker_role` (and NOT on `api_role`).
  - Verifies `provisioner-policy.json`, `permissions-boundary.json`, and `deployer-policy.json` (`aiorg-chat-events-auth-lambda*`, read-only `appsync:ListApis`/`GetApi`, and denied AppSync mutations).

## 3. Frontend Unit Tests, Lint & Build (`vitest` + `oxlint`/`check-tokens` + `tsc` + `vite build`)
- **Command:** `npm --prefix services/ui/code test && npm --prefix services/ui/code run lint && npm --prefix services/ui/code run build`
- **Coverage:**
  - `chat-api.test.ts`: mocks `aws-amplify/data` `events.connect` to verify Lambda `authMode`/`authToken` wiring, `seq` deduplication between live AppSync Events and `after_seq` catch-up responses, prod fallback to `/events?after_seq=N` polling (never `/stream`), and local `mode === 'sse'` streaming.

## 4. End-to-End Browser Verification (`Playwright`)
- **Command:** `npx --prefix services/ui/code playwright test e2e/mcp-and-chat.spec.ts`
- **Coverage:**
  - Full docked chat sidebar flow (`⌘J`, non-overlapping `NodeDrawer`, live thinking/tool disclosure, SME `worried` draft review + `Commit Anyway (Force)`, `@`-thread references, context saturation banner, async worker turn execution, and Stop button) against the live local Docker stack.
