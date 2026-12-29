# Decision Log — `26_12_29_async_chat`

## D5. Architecture Review Refinements — Replace Hand-Rolled Components & Fix Runtime/CI Blockers (F1–F7)
- **Context:** Architecture review (`arch_review.md`) audited the groomed plan against our strict no-hand-rolling requirement, existing codebase conventions, and live AWS AppSync Events / Bedrock documentation.
- **Options considered & decisions:**
  1. **Channel tokens & authorizer (F1):** Replaced hand-rolled `aiorg_evt_<b64url>.<sig>` HMAC parsing and non-existent `get_secret()`/`MCP_TOKEN_SIGNING_SECRET` with installed **`PyJWT`** (`HS256`), registered `CHAT_EVENTS_SIGNING_SECRET` in `aiorg/platform_secrets.py:PLATFORM_SECRET_KEYS` with fail-closed prod enforcement in `lambda_handlers.assert_prod_runtime_config()`, and fixed `appsync_authorizer_handler` to use AWS AppSync Events' actual lowercase `requestContext.operation` and `handlerContext` (rejecting `EVENT_PUBLISH`).
  2. **Browser WebSocket client (F2):** Replaced hand-rolled `aws-appsync-event-ws` / `header-<base64url>` WebSocket framing in `chat-api.ts` with official **`aws-amplify`** (`aws-amplify/data` `events.connect` + `channel.subscribe` with `authMode: 'lambda', authToken`).
  3. **CDK constructs & least-privilege IAM (F7, F6):** Replaced L1 `CfnApi`/`CfnChannelNamespace` + manual Lambda/IAM grants with CDK L2 **`aws_appsync.EventApi`** (`add_channel_namespace("chat")`, `grant_publish(worker_role)`), already in `aws-cdk-lib==2.280.0`. Scoped `deployer-policy.json` to read-only `appsync:ListApis`/`GetApi` + `aiorg-chat-events-auth-lambda*` ARN rather than `appsync:*`.
  4. **Migration RLS, concurrency & orphan sweep (F3):** Fixed RLS to use the repo's `(select current_setting('app.current_tenant_id', true)::uuid)` (`tenant_isolation_policy`), added `tenants.status = 'active'` and partial unique `chat_turns_one_active_per_thread_idx` (`409 Conflict`), split `list_orphaned_queued_chat_turns` (read-only re-enqueue in `dispatch_due_work`) from `claim_ready_chat_turns` (eliminating the double-claim turn-drop race), and added `fail_stale_chat_turns` to fail (never re-run) stale `'running'` turns past 16m.
  5. **Local worker dependencies & `AuthContext` snapshot (F4):** Added `fastapi` + `PyJWT` to `services/worker/requirements.txt`, aligned `services/worker/code/main.py` to its real `ThreadPoolExecutor` + `WORKER_POLL_INTERVAL_SECONDS` loop, and added fail-closed `AuthContext.to_snapshot()`/`from_snapshot()` so `group_ids`, `token_scope`, and `can_manage_secrets=False` are never lost or escalated in worker execution.
  6. **Bedrock streaming signatures, event contract & prod fallback (F5):** Required `BedrockConverseProvider.invoke_stream` to reassemble `reasoningContent` (`text`, `signature`, `redactedContent`) into `resp.raw` for multi-turn extended thinking, kept canonical `ChatStreamEvent` fields (`tool_call_id`, `arguments`, `ok`, `summary`), and restricted `/stream` to local dev (`mode === "sse"`) with `/events?after_seq=N` polling as the prod fallback.
  7. **Test paths, runner & step gating (F6):** Retargeted tests to actual repo files (`test_devops_aws_runtime.py`, `test_cdk_stack_and_ci.py` updating 5→6 Lambdas), explicitly added `vitest` to `services/ui/code/package.json`, preserved `"tenant_purge"` in `aws_runtime.py`, added Milestone 1 `Test Delegee` (Task 1.2), and split Task 2.1 into 2.1A and 2.1B.
- **Consequences:** Zero hand-rolled wire protocols or token formats; all 6 blockers resolved; `touch_list` resynced to 12 created + 28 modified files across 9 tasks in 4 milestones.

---

## D1. Architecture Pattern: Decoupled Async Worker + AWS AppSync Events (Recipe 2)
- **Decision:** Decouple chat turn execution from `ApiLambda` (`30s` API Gateway HTTP API ceiling) by persisting a `chat_turns` row on `POST /v1/chat/threads/{thread_id}/turns` (`202 Accepted`), dispatching `kind="chat_turn"` over SQS (`aiorg-prod-agent-runs`) to `WorkerLambda` (`15m` timeout), and pushing real-time turn events over **AWS AppSync Events** WebSockets (`/chat/{tenant_id}/{thread_id}`) backed by a durable `chat_turn_events` table in Postgres.
- **Why:**
  - Completely eliminates API Gateway's 30-second timeout and non-CORS `504 Gateway Timeout` (`TypeError: Failed to fetch`) on long multi-tool turns such as `"turn off all the nodes"`.
  - Runs the LLM + tool loop in the existing 15-minute `WorkerLambda` alongside agent runs.
  - Provides native token-by-token (`converse_stream`) and tool-by-tool real-time UI updates over managed serverless WebSockets (`aws-amplify/data`) plus durable Postgres checkpointing so page refreshes and network drops never lose an in-flight turn.
- **Alternatives rejected:**
  - *Recipe 1 (Direct HTTP SSE via REST API / Lambda Function URL + Lambda Web Adapter):* Still ties the browser's open HTTP request lifecycle to Lambda execution; if the user refreshes or closes the tab mid-turn, the stream breaks, and API Gateway HTTP API (`v2`) does not support response streaming natively.
  - *Recipe 3 (Polling only without AppSync Events):* Higher latency and repeated HTTP polling overhead in production compared to managed AppSync Events WebSockets.

## D2. AppSync Events Channel Authorization via Short-Lived `PyJWT` HS256 Channel Token
- **Decision:** Configure the AppSync Event API (`aiorg-prod-chat-events`) via CDK L2 `appsync.EventApi` with `AWS_IAM` for publishing (`WorkerLambda` -> `appsync:EventPublish`) and `AWS_LAMBDA` (`aiorg-chat-events-auth-lambda`) for `EVENT_CONNECT` and `EVENT_SUBSCRIBE`. When the authenticated API creates or returns an active turn (`POST /v1/chat/threads/{id}/turns` or `GET /v1/chat/threads/{id}`), it mints a standard **`PyJWT`** HS256 JWT containing `{iss, sub, tenant_id, thread_id, channel: "/chat/<tenant_id>/<thread_id>", iat, exp}` (1-hour TTL) signed with `CHAT_EVENTS_SIGNING_SECRET` (loaded via `platform_secrets.py`, fail-closed in prod).
- **Why:**
  - Auth0 JWTs do not carry per-thread ownership and Auth0 `sub` values contain `|` (disallowed in AppSync channel segments), whereas `ApiLambda` has already authenticated the caller and verified thread ownership in Postgres before minting the channel JWT.
  - `ChatEventsAuthLambda` verifies the `PyJWT` signature, expiry, and exact `requestContext.channel == claims["channel"]` on lowercase `requestContext.operation == "EVENT_SUBSCRIBE"` (returning `handlerContext`) in `<1ms` with zero DB or network calls, while keeping the CloudFormation graph strictly acyclic.

## D3. Dual Persistence + Event Bus (`chat_turn_events` + AppSync Events) for Zero-Gap Reconnect and Local Dev Parity
- **Decision:** Every turn event emitted by the worker is assigned a monotonic per-turn `seq` (`1, 2, ...`), published immediately to AppSync Events (when `APPSYNC_EVENTS_HTTP_DOMAIN` is configured, enforcing the 240 KB per-event limit), and persisted to `chat_turn_events` (with token deltas coalesced into ~120ms flush intervals to keep RDS Data API queries low, and immediate flushes on tool calls, UI cards, and terminal states).
- **Why:**
  - Eliminates the WebSocket race condition where `WorkerLambda` emits early events before the browser subscribes: on connect (and reconnect), the UI calls `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=<lastSeq>` and deduplicates by `seq`, and falls back to `/events` short-polling if WebSocket fails in prod.
  - Provides 100% functional parity in local Docker (`./dev_start.sh`) and Playwright E2E tests where AWS AppSync Events does not run locally: when `APPSYNC_EVENTS_HTTP_DOMAIN` is unset, `realtime.mode` is `"sse"`, and the UI streams from `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream?after_seq=<lastSeq>`.

## D4. Additive API Evolution (`POST /v1/chat/threads/{thread_id}/turns` + Preserved `/messages`)
- **Decision:** Introduce `POST /v1/chat/threads/{thread_id}/turns`, `GET /v1/chat/threads/{thread_id}/turns/{turn_id}`, `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events`, `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream`, and `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` while preserving `POST /v1/chat/threads/{thread_id}/messages` (`stream: false` and `stream: true`) unchanged.
- **Why:**
  - Complies strictly with `docs/devops_plan.md` §7.5 (additive `/v1` API changes for zero-downtime rolling deployments and backward compatibility with existing tests and REST clients).
