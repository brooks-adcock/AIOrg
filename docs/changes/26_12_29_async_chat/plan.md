# Implementation Plan — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## Work Breakdown & Delegation Structure

Per `.agents/skills/source-command-change-groom/SKILL.md`, implementation and test authoring are strictly separated between **Impl Delegee** and **Test Delegee** tasks, with each backend slice verified before dependent work builds on it.

---

### Milestone 1: Database Migration (`015_async_chat_turns.sql`), Secrets, `AuthContext` Snapshot & Turn Store / Event Bus

#### Task 1.1 (Impl Delegee) ✅ — Schema, Platform Secret, `AuthContext` Snapshot & Chat Store / Event Bus
- **Depends on:** none
- **Files:**
  - `services/db/migrations/015_async_chat_turns.sql`
  - `services/db/Dockerfile.dev`
  - `services/api/code/aiorg/platform_secrets.py`
  - `services/api/code/aiorg/auth.py`
  - `services/api/code/aiorg/chat/events_bus.py`
  - `services/api/code/aiorg/chat/store.py`
- **Scope:**
  - Author idempotent `015_async_chat_turns.sql` creating `chat_turns`, `chat_turn_events`, partial unique index `chat_turns_one_active_per_thread_idx`, RLS policies named `tenant_isolation_policy` using `(select current_setting('app.current_tenant_id', true)::uuid)` (`ENABLE` + `FORCE ROW LEVEL SECURITY`), table grants to `app_user`, and `SECURITY DEFINER` functions (`SET search_path = public`, `GRANT EXECUTE` only to `app_user`):
    - `claim_ready_chat_turns(p_limit integer, p_worker_id text)` (joining `tenants t` with `t.status = 'active'` and `FOR UPDATE OF ct SKIP LOCKED`)
    - `list_orphaned_queued_chat_turns(p_limit integer, p_min_age_seconds integer default 30)` (read-only orphan sweep; does NOT flip `status` to `'running'`)
    - `fail_stale_chat_turns(p_stale_minutes integer default 16)` (marks `'running'` turns past 16m as `'failed'` and appends a terminal `error` event)
  - Register `015_async_chat_turns.sql` in `services/db/Dockerfile.dev`.
  - Add `"CHAT_EVENTS_SIGNING_SECRET"` to `PLATFORM_SECRET_KEYS` in `services/api/code/aiorg/platform_secrets.py`.
  - Add `AuthContext.to_snapshot()` and `AuthContext.from_snapshot()` in `services/api/code/aiorg/auth.py` round-tripping all `AuthContext` fields with fail-closed defaults (`is_admin=False`, `can_manage_secrets=False`, `token_scope="read_only"`).
  - Create `services/api/code/aiorg/chat/events_bus.py` using installed **`PyJWT`** (`HS256`):
    - `mint_channel_token(tenant_id, user_id, thread_id, ttl_seconds=3600)` (fails closed in `APP_ENV=prod` when `CHAT_EVENTS_SIGNING_SECRET` is missing).
    - `verify_channel_token(token, expected_channel=None)` via `jwt.decode` with required claims and exact `channel` check.
    - `build_realtime_subscription(tenant_id, user_id, thread_id)` returning `mode: "appsync_events"` (with `http_domain`, `realtime_domain`, `region`, `channel`, `authorization_token`) when AppSync domains are set, or `mode: "sse"` locally.
    - `publish_turn_events(tenant_id, thread_id, events)` publishing 5-event batches to `https://{APPSYNC_EVENTS_HTTP_DOMAIN}/event` signed via `botocore.auth.SigV4Auth` (`service="appsync"`), guarding each serialized event under AppSync's 240 KB ceiling.
  - Extend `services/api/code/aiorg/chat/store.py` with `ChatTurnConflictError`, `create_queued_turn`, `get_chat_turn`, `claim_chat_turn_by_id`, `claim_ready_chat_turns_batch`, `list_orphaned_queued_turns_batch`, `fail_stale_turns_batch`, `append_turn_events`, `list_turn_events_after`, `request_cancel_turn`, `is_turn_cancel_requested`, `complete_chat_turn`, `fail_chat_turn`, and `active_turn`/`realtime` hydration on `get_thread`.
- **Test criteria:** Migration applies cleanly twice (idempotent) on Postgres 17; `app_user` RLS isolates `chat_turns` and `chat_turn_events`; `AuthContext` snapshot round-trip preserves `group_ids` and `can_manage_secrets=False`.

#### Task 1.2 (Test Delegee) ✅ — Migration, Store, `AuthContext` Snapshot & Event Bus Unit/Integration Tests
- **Depends on:** Task 1.1
- **Files:**
  - `services/api/code/tests/test_chat.py`
  - `services/api/code/tests/test_devops_aws_runtime.py`
- **Scope:**
  - In `test_chat.py`: verify `015_async_chat_turns.sql` RLS isolation, `create_queued_turn` single-active-turn uniqueness (`ChatTurnConflictError`), `claim_chat_turn_by_id` idempotency, `list_orphaned_queued_turns_batch` leaving status `'queued'`, `fail_stale_turns_batch` marking stale `'running'` turns `'failed'` with a terminal `error` event, and `AuthContext.to_snapshot()`/`from_snapshot()` failing closed on missing privilege fields.
  - In `test_devops_aws_runtime.py`: verify `PyJWT` `mint_channel_token`/`verify_channel_token` (valid, expired, tampered, wrong channel, fail-closed in `APP_ENV=prod` without `CHAT_EVENTS_SIGNING_SECRET`) and `publish_turn_events` SigV4 signing, 5-event batching, and >200 KB payload guard.
- **Test criteria:** `docker exec aiorg-api-1 pytest -q tests/test_chat.py tests/test_devops_aws_runtime.py` passes with 0 failures.

---

### Milestone 2: Streaming LLM Provider, Worker Turn Execution & Async Chat API Endpoints

#### Task 2.1A (Impl Delegee) ✅ — Streaming LLM (`converse_stream`) & Async Turn Runner
- **Depends on:** Task 1.2
- **Files:**
  - `services/api/code/aiorg/llm.py`
  - `services/api/code/aiorg/chat/turn.py`
  - `services/api/code/aiorg/chat/__init__.py`
- **Scope:**
  - Add `LlmStreamEvent` and `invoke_stream(request)` on `LlmProvider` and providers in `services/api/code/aiorg/llm.py`.
  - Implement `BedrockConverseProvider.invoke_stream()` using `client.converse_stream(**kwargs)` (falling back to `self.invoke()` only for test stubs without `converse_stream`), streaming `thinking_delta` and `text_delta` while reassembling `text`, `toolUse`, and full `reasoningContent` blocks (including `reasoningText.signature` and `redactedContent`) into `LlmResponse.raw["output"]["message"]["content"]` so multi-turn extended thinking works identically to `converse()`.
  - Implement `execute_queued_chat_turn(tenant_id, turn_id, worker_id="worker", *, already_claimed=False, provider=None)` in `services/api/code/aiorg/chat/turn.py`:
    - Supports `MAX_WORKER_TOOL_ITERATIONS = 25` and `CHAT_WORKER_TURN_BUDGET_SECONDS = 780`.
    - Restores caller permissions via `AuthContext.from_snapshot(turn["auth_snapshot"])`.
    - Emits canonical `ChatStreamEvent` frames (`tool_call_id`, `arguments`, `ok`, `summary`) with monotonic `seq` and `turn_id`, publishes via `publish_turn_events`, checkpoints to `chat_turn_events`/`chat_turns` (~120ms delta coalescing; immediate flush on tool/card/terminal), checks `is_turn_cancel_requested` before every LLM call and every tool call in a batch, and records `chat_turn` + `compute` `usage_events`.
  - Re-export new async turn functions in `services/api/code/aiorg/chat/__init__.py`.
- **Test criteria:** Multi-turn Bedrock `converse_stream` preserves `reasoningContent.signature` into iteration 2; `execute_queued_chat_turn` completes multi-tool batches and halts cooperatively on cancel.

#### Task 2.1B (Impl Delegee) ✅ — Queue Dispatcher, AppSync Authorizer, FastAPI Routes & Local Worker
- **Depends on:** Task 2.1A
- **Files:**
  - `services/api/code/aiorg/aws_runtime.py`
  - `services/api/code/lambda_handlers.py`
  - `services/api/code/handlers/chat.py`
  - `services/worker/requirements.txt`
  - `services/worker/code/main.py`
  - `services/docker-compose.dev.yml`
  - `devops/local/.env`
- **Scope:**
  - Extend `services/api/code/aiorg/aws_runtime.py`: preserve existing `"agent_run"` and `"tenant_purge"` kinds and plain-dict envelopes; add `"chat_turn"` kind with `chat_turn_id` / `thread_id`; add `enqueue_chat_turn`; in `dispatch_due_work`, call `fail_stale_turns_batch()` and `list_orphaned_queued_turns_batch()` (re-enqueueing without flipping `'queued' -> 'running'`); in `handle_sqs_message`, route `kind == "chat_turn"` to `execute_queued_chat_turn`.
  - In `services/api/code/lambda_handlers.py`:
    - Enforce `CHAT_EVENTS_SIGNING_SECRET` presence in `assert_prod_runtime_config()` when `APPSYNC_EVENTS_HTTP_DOMAIN` is configured.
    - Add `appsync_authorizer_handler` reading lowercase `requestContext.operation` and `requestContext.channel`, rejecting `EVENT_PUBLISH`, validating `PyJWT` token + exact channel on `EVENT_SUBSCRIBE`, and returning `handlerContext`.
  - Add async turn endpoints in `services/api/code/handlers/chat.py`:
    - `POST /v1/chat/threads/{thread_id}/turns` (`202 Accepted`; `409 Conflict` on active turn; `402` on exhausted allowance; `403` on `read_only` token via `get_auth_context`; `404` on foreign thread)
    - `GET /v1/chat/threads/{thread_id}/turns/{turn_id}` (`200 OK`)
    - `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events` (`200 OK`, `?after_seq=N`)
    - `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream` (`text/event-stream`, local dev SSE)
    - `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` (`200 OK`)
    - Keep `POST /v1/chat/threads/{thread_id}/messages` unchanged.
  - Add `fastapi==0.162.5` and `PyJWT[crypto]==2.15.1` to `services/worker/requirements.txt`.
  - Update `services/worker/code/main.py` (`ThreadPoolExecutor` loop) to run `fail_stale_turns_batch`, claim ready chat turns via `claim_ready_chat_turns_batch`, and execute them via `execute_queued_chat_turn(..., already_claimed=True)`.
  - Set `WORKER_POLL_INTERVAL_SECONDS=0.5` in `devops/local/.env` for responsive local chat turn pickup.
- **Test criteria:** Local `worker` container builds and starts without import errors; `POST /turns` returns `202` and local worker executes turns end-to-end.

#### Task 2.2 (Test Delegee) ✅ — Backend Integration, Streaming, Cancellation & Authorizer Tests
- **Depends on:** Task 2.1B
- **Files:**
  - `services/api/code/tests/test_chat.py`
  - `services/api/code/tests/test_devops_aws_runtime.py`
- **Scope:**
  - In `test_chat.py`:
    1. Full async turn lifecycle (`POST /turns` `202`, worker execution, ordered `seq` events via `/events?after_seq=N` and `/stream`, canonical `tool_call_id`/`arguments`/`ok`/`summary` fields, `active_turn` hydration on `GET /threads/{id}`).
    2. Multi-tool batch turn (`mutate_agent` across multiple nodes) completing cleanly through the async worker path with `ui_effects` and `usage_events`.
    3. Cooperative mid-turn cancellation (`POST .../cancel`) while `'queued'` and mid-multi-tool batch while `'running'`.
    4. Concurrent second `POST /turns` returning `409 Conflict`, cross-user/cross-tenant `404`, `read_only` PAT `403`, and depleted allowance `402`.
    5. Non-admin `can_manage_secrets=False` preserved through `auth_snapshot` in worker execution.
  - In `test_devops_aws_runtime.py`:
    1. `kind="chat_turn"` SQS envelope round-trip (preserving `"tenant_purge"`), `dispatch_due_work` orphan sweep (without flipping `'queued' -> 'running'`), stale-turn failure, and `handle_sqs_message`.
    2. `appsync_authorizer_handler` for lowercase `requestContext.operation` (`EVENT_CONNECT`, `EVENT_SUBSCRIBE` matching vs. mismatched channel, `EVENT_PUBLISH` denied, expired/tampered token, `handlerContext` shape).
    3. `BedrockConverseProvider.invoke_stream` multi-chunk reassembly of `reasoningContent` (`text` + `signature` + `redactedContent`), `text`, `toolUse` JSON deltas, and `usage`, verified with `_extract_provider_reasoning_blocks()`.
- **Test criteria:** `docker exec aiorg-api-1 pytest -q tests/test_chat.py tests/test_devops_aws_runtime.py tests/test_usage_meter.py` passes with 0 failures.

---

### Milestone 3: AWS CDK AppSync Events Infrastructure & IAM Policies

#### Task 3.1 (Impl Delegee) ✅ — CDK L2 `EventApi`, Authorizer Lambda, IAM Policies & Deploy/Verify Scripts
- **Depends on:** Task 2.2
- **Files:**
  - `devops/prod/cdk/stacks/aiorg_stack.py`
  - `devops/prod/iam/permissions-boundary.json`
  - `devops/prod/iam/provisioner-policy.json`
  - `devops/prod/iam/deployer-policy.json`
  - `devops/prod/deploy.sh`
  - `devops/prod/verify.sh`
- **Scope:**
  - In `devops/prod/cdk/stacks/aiorg_stack.py`:
    - Provision `ChatEventsAuthLambda` (`aiorg-chat-events-auth-lambda`, retained `BootstrapVersion` + `:live` alias via `_add_bootstrap_live_alias`) before `ChatEventsApi`.
    - Provision `ChatEventsApi` using CDK L2 **`aws_appsync.EventApi`** (`api_name="aiorg-prod-chat-events"`, `IAM` + `LAMBDA` auth providers pointing to `chat_events_auth_live` with 300s cache TTL, `LAMBDA` connect/subscribe, `IAM` publish) and `chat_events_api.add_channel_namespace("chat")`.
    - Grant least-privilege publish only to `worker_role` via `chat_events_api.grant_publish(worker_role)` (do not grant `api_role` AppSync actions; `api_role` already has `sqs:SendMessage` at lines 571–576).
    - Pass `APPSYNC_EVENTS_HTTP_DOMAIN = chat_events_api.http_dns` and `APPSYNC_EVENTS_REALTIME_DOMAIN = chat_events_api.realtime_dns` into `common_lambda_env` for `ApiLambda` and `WorkerLambda`.
    - Add `CfnOutput`s `ChatEventsHttpDomain` and `ChatEventsRealtimeDomain`.
  - Update IAM policies:
    - `provisioner-policy.json`: add `appsync:*` under `ProvisionAiorgInfra`.
    - `permissions-boundary.json`: add `appsync:ListApis`, `appsync:GetApi` under `AllowUntaggedSupportReads`.
    - `deployer-policy.json`: add `arn:aws:lambda:us-east-1:371544405947:function:aiorg-chat-events-auth-lambda*` to `PublishLambdaVersionsAndShiftLiveAliases`, add read-only `appsync:ListApis`/`appsync:GetApi` to `AllowDeployAndVerifySupportReads`, and add `appsync:Create*`/`appsync:Delete*`/`appsync:Update*` to `DenyInfraProvisioning`.
  - Update `devops/prod/deploy.sh` (`run_backend_shift`) to shift `aiorg-chat-events-auth-lambda` `:live` atomically, and `devops/prod/verify.sh` to verify `aiorg-chat-events-auth-lambda` (not in VPC) and `aiorg-prod-chat-events`.
- **Test criteria:** `cdk synth --no-lookups --quiet` succeeds with zero circular dependencies and `bash -n` passes on `deploy.sh` / `verify.sh`.

#### Task 3.2 (Test Delegee) ✅ — CDK Synthesis & IAM Policy Assertions
- **Depends on:** Task 3.1
- **Files:**
  - `services/api/code/tests/test_cdk_stack_and_ci.py`
- **Scope:**
  - Update `_EXPECTED_LAMBDAS`, `_EXPECTED_ALIAS_LOGICAL_IDS`, and 5→6 Lambda/alias/BootstrapVersion assertions for `aiorg-chat-events-auth-lambda`.
  - Add synthesis assertions for `AWS::AppSync::Api` (`aiorg-prod-chat-events`), `AWS::AppSync::ChannelNamespace` (`chat`), `appsync.amazonaws.com` `AWS::Lambda::Permission` on `ChatEventsAuthLambda:live`, `APPSYNC_EVENTS_HTTP_DOMAIN` / `APPSYNC_EVENTS_REALTIME_DOMAIN` env vars on `ApiLambda` and `WorkerLambda`, `appsync:EventPublish` on `worker_role` (and NOT on `api_role`), and `deployer-policy.json` allowing `aiorg-chat-events-auth-lambda*` + read-only `appsync:ListApis` while denying `appsync:Create*`.
- **Test criteria:** `pytest -q services/api/code/tests/test_cdk_stack_and_ci.py` passes with 0 failures.

---

### Milestone 4: SPA AppSync Events Client (`aws-amplify`), Catch-Up & Stop Button

#### Task 4.1 (Impl Delegee) ✅ — `aws-amplify` Events Client, Chat API & Sidebar UI
- **Depends on:** Task 2.2
- **Files:**
  - `services/ui/code/package.json`
  - `services/ui/code/package-lock.json`
  - `services/ui/code/src/components/chat/chat-types.ts`
  - `services/ui/code/src/components/chat/chat-api.ts`
  - `services/ui/code/src/components/chat/chat-sidebar.tsx`
- **Scope:**
  - Add `aws-amplify` (v6, `@aws-amplify/api-graphql >= 4.7.13`) and `vitest` (`"test": "vitest run"`) to `services/ui/code/package.json` and update `package-lock.json`.
  - Update `chat-types.ts` with `ChatTurnRecord`, `ChatRealtimeSubscription`, `StartChatTurnResponse`, `active_turn` / `realtime` on `ChatThreadDetail`, and additive `seq` / `turn_id` on `ChatStreamEvent`.
  - Update `chat-api.ts` with `startChatTurn`, `fetchChatTurnEvents`, `cancelChatTurn`, and `subscribeChatTurnEvents` using **`aws-amplify/data` (`events.connect` + `channel.subscribe` with `authMode: 'lambda', authToken`)** when `realtime.mode === 'appsync_events'`, immediate `after_seq` catch-up + `seq` deduplication, `/events?after_seq=N` short-poll fallback in prod (never `/stream` in prod), and `/stream?after_seq=N` SSE in local dev (`mode === 'sse'`).
  - Update `chat-sidebar.tsx` to use `startChatTurn` + `subscribeChatTurnEvents`, hydrate & reconnect `active_turn` on thread load, and render the **Stop** button (`data-testid="chat-stop-btn"`) while streaming.
- **Test criteria:** `npm --prefix services/ui/code run lint && npm --prefix services/ui/code run build` passes with 0 errors and 0 token violations.

#### Task 4.2 (Test Delegee) ✅ — Frontend Unit Tests (`vitest`) & Playwright E2E Tests
- **Depends on:** Task 4.1
- **Files:**
  - `services/ui/code/src/components/chat/chat-api.test.ts`
  - `services/ui/code/e2e/mcp-and-chat.spec.ts`
- **Scope:**
  - Add Vitest unit tests in `chat-api.test.ts` mocking `aws-amplify/data` `events.connect` to verify Lambda `authMode`/`authToken` configuration, `seq` deduplication across live events + `after_seq` catch-up, prod fallback to `/events?after_seq=N` polling (not `/stream`), and local `mode === 'sse'` streaming.
  - Update `e2e/mcp-and-chat.spec.ts` (`installChatDeterministicRoute` to match both `/turns` and `/messages`) and add E2E coverage for async worker turn execution and the Stop button.
- **Test criteria:** `npm --prefix services/ui/code test && npx --prefix services/ui/code playwright test e2e/mcp-and-chat.spec.ts` passes cleanly against the running Docker stack.
