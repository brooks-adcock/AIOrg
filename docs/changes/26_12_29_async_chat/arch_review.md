# Architecture Review — `26_12_29_async_chat`

**Reviewed:** 2026-12-29 · **Plan version:** 7 tasks across 4 milestones

## Verdict

The core Recipe 2 direction (fast `202 Accepted` turn creation → SQS `kind="chat_turn"` → 15-minute `WorkerLambda` → AWS AppSync Events WebSockets backed by a durable `chat_turn_events` log) is sound, **but the current plan is not ready for `/change_build`**. It violates the no-hand-rolling requirement in three places (bespoke HMAC token format instead of installed `PyJWT`, hand-rolled AppSync Events WebSocket framing instead of `aws-amplify/data`, and L1 `CfnApi` boilerplate instead of CDK L2 `appsync.EventApi`), and contains multiple blockers that will fail at migration, startup, multi-turn Bedrock execution, or CI/deploy time (`current_tenant_id()` does not exist, AppSync Event API Lambda authorizer payload keys are wrong, `services/worker` lacks `fastapi`/`PyJWT`, `auth_snapshot` escalates `can_manage_secrets`, `dispatch_due_work` double-claims turns, `invoke_stream` omits Bedrock `reasoningContent.signature`, and three test paths/runners in the plan do not exist in this repo).

## What already exists

Reuse directly — do not rebuild:
- **JWT signing & verification:** `PyJWT[crypto]==2.15.1` in `services/api/requirements.txt:8` and shared helpers in `services/api/code/aiorg/jwt_verify.py`.
- **Platform secrets loader:** `PLATFORM_SECRET_KEYS` + `load_platform_secrets_from_aws()` in `services/api/code/aiorg/platform_secrets.py:9-106`, invoked at Lambda cold start in `services/api/code/lambda_handlers.py:37-43`.
- **CDK L2 AppSync Events constructs:** `aws_appsync.EventApi`, `ChannelNamespace`, `AppSyncAuthProvider`, `AppSyncLambdaAuthorizerConfig`, `api.grant_publish(...)`, `api.http_dns`, `api.realtime_dns` in `aws-cdk-lib==2.280.0` (`devops/prod/cdk/.venv`).
- **SQS `SendMessage` on `api_role`:** Already granted on `self.run_queue.queue_arn` in `devops/prod/cdk/stacks/aiorg_stack.py:571-576`.
- **RLS & `SKIP LOCKED` SQL pattern:** `tenant_isolation_policy` using `(select current_setting('app.current_tenant_id', true)::uuid)` across `services/db/migrations/001..013`, and `claim_ready_agent_runs` in `services/db/migrations/011_usage_and_billing.sql:228-272` (including `t.status = 'active'`).
- **Bedrock multi-turn reasoning preservation:** `_extract_provider_reasoning_blocks()` in `services/api/code/aiorg/chat/turn.py:157-173` and `_encode_bedrock_messages()` in `services/api/code/aiorg/llm.py:457-459` (just fixed in commit `e21c7f3`).
- **Canonical chat stream event contract:** `ChatStreamEvent` in `services/ui/code/src/components/chat/chat-types.ts:120-129` and event yields in `services/api/code/aiorg/chat/turn.py:403-446` (`tool_call_id`, `arguments`, `ok`, `summary`).
- **Existing AWS runtime & CDK test suites:** `services/api/code/tests/test_devops_aws_runtime.py` and `services/api/code/tests/test_cdk_stack_and_ci.py` (with Playwright E2E in `services/ui/code/e2e/mcp-and-chat.spec.ts`).

## Findings

### F1 — Hand-rolled channel token, broken secret lookup, and wrong AppSync Events authorizer contract · Blocker
**Where:** `approach.md` §3.1 (lines 94–102); `plan.md` Task 1.1 (lines 21–22) & Task 2.1 (line 55); `decision_log.md` D2
**Quote:**
> `approach.md:95-102`: "Token format: `aiorg_evt_<payload_b64url>.<sig_b64url>` ... Signed with HMAC-SHA256 using `get_secret("CHAT_EVENTS_SIGNING_SECRET") or get_secret("MCP_TOKEN_SIGNING_SECRET") or "dev-chat-events-signing-secret"` ... Handles AppSync Events `AWS_LAMBDA` authorization payload (`{"authorizationToken": "aiorg_evt_...", "requestContext": {"apiId": "...", "Operation": "EVENT_CONNECT" | "EVENT_SUBSCRIBE", "channel": "/chat/..."}}`). Returns `{"isAuthorized": True, "resolverContext": ...}`"

**What the plan does:**
1. Hand-rolls a custom base64url + JSON + HMAC-SHA256 + `exp` token parser/signer.
2. Calls a non-existent `get_secret(...)` helper for a non-existent `MCP_TOKEN_SIGNING_SECRET`, falling back to a hardcoded string `"dev-chat-events-signing-secret"` in all environments.
3. Reads `requestContext.Operation` (capital `O`) and returns `resolverContext` (GraphQL AppSync shape, not Event API shape).

**Why it's a problem:**
- **Reinvention:** `PyJWT[crypto]==2.15.1` is already installed and used in `aiorg/jwt_verify.py`.
- **Concrete security harm & runtime crash:** Neither `get_secret()` nor `MCP_TOKEN_SIGNING_SECRET` exists in `services/api/code/aiorg/`. Worse, falling back to `"dev-chat-events-signing-secret"` when `APP_ENV=prod` lets anyone with repo access forge valid channel tokens for any tenant and thread.
- **Silent production auth failure:** Per AWS AppSync Events docs (`configure-event-api-auth.html`), the Event API Lambda authorizer receives lowercase **`requestContext.operation`** (`"EVENT_CONNECT"` | `"EVENT_SUBSCRIBE"` | `"EVENT_PUBLISH"`) and accepts **`handlerContext`** (not `resolverContext`). Reading `requestContext.get("Operation")` returns `None` on every live request, causing either total subscribe failure or bypassed channel enforcement.

**Well-trodden alternative:**
1. Use **`PyJWT`** (`jwt.encode(..., key, algorithm="HS256")` / `jwt.decode(..., key, algorithms=["HS256"], options={"require": ["exp", "sub", "tenant_id", "thread_id", "channel"]})`). If a non-JWT prefix is ever desired, strip/prepend `aiorg_evt_` around the standard JWT rather than hand-rolling serialization/signing/expiry.
2. Register `"CHAT_EVENTS_SIGNING_SECRET"` in `services/api/code/aiorg/platform_secrets.py:PLATFORM_SECRET_KEYS`, read `os.environ.get("CHAT_EVENTS_SIGNING_SECRET")`, allow a dev default **only** when `APP_ENV != prod`, and fail closed in `lambda_handlers.assert_prod_runtime_config()` (and when minting/verifying in prod).
3. In `appsync_authorizer_handler`, read lowercase `requestContext.get("operation")`, explicitly reject `"EVENT_PUBLISH"` (clients never publish), verify `channel == claims["channel"]` on `"EVENT_SUBSCRIBE"`, and return `{"isAuthorized": True, "handlerContext": {...}}`.

**Precedent:** `services/api/code/aiorg/jwt_verify.py:59-77`, `services/api/code/aiorg/platform_secrets.py:9-20`, `services/api/code/lambda_handlers.py:16-35`, and AWS AppSync Events `AWS_LAMBDA` authorization documentation.
**Cost of changing:** Updates `approach.md` §3.1, `decision_log.md` D2, `plan.md` Task 1.1 & 2.1, `change_contract.json` (adds `services/api/code/aiorg/platform_secrets.py` to `modify`).
**Status:** ✅ applied

---

### F2 — Hand-rolled AppSync Events WebSocket protocol client in `chat-api.ts` · Blocker
**Where:** `approach.md` §1 (lines 18–20) & §5 (line 190); `plan.md` Task 4.1 (line 125) & Task 4.2 (line 133); `testing_plan.md` §3 (line 34)
**Quote:**
> `plan.md:125`: "`subscribeChatTurnEvents` (native AppSync Events WebSocket `aws-appsync-event-ws` + `after_seq` catch-up + local SSE/poll fallback + `seq` deduplication)"
> `plan.md:133`: "testing AppSync Events WebSocket subprotocol header encoding (`header-<base64url>`)"

**What the plan does:** Hand-rolls the `aws-appsync-event-ws` WebSocket subprotocol encoder (`header-<base64url>`), `connection_init`/`connection_ack` handshake, `ka` keepalive timer, `subscribe`/`subscribe_success`/`data` frame parsing, and reconnect logic directly on raw `WebSocket` in `chat-api.ts`.

**Why it's a problem:**
- Directly violates the explicit project requirement prohibiting hand-rolling well-established protocols.
- Already contains a spec bug in `approach.md:19`: AWS AppSync Events WebSocket protocol (`event-api-websocket-protocol.html`) requires lowercase `authorization` in subscribe authorization objects, whereas `approach.md` specifies `Authorization`. Hand-rolled clients routinely miss `connectionTimeoutMs` keepalive watchdogs, `subscribe_error` handling, and clean reconnect/unsubscribe sequencing.

**Well-trodden alternative:** Add **`aws-amplify`** (v6, with `@aws-amplify/api-graphql >= 4.7.13`, which supports per-connect `authMode: 'lambda'` + `authToken`) to `services/ui/code/package.json` and use **`events.connect` / `channel.subscribe`** from `aws-amplify/data`:
```ts
Amplify.configure({
  API: {
    Events: {
      endpoint: `https://${realtime.http_domain}/event`,
      region: realtime.region ?? 'us-east-1',
      defaultAuthMode: 'lambda',
    },
  },
})
const channel = await events.connect(realtime.channel, {
  authMode: 'lambda',
  authToken: realtime.authorization_token,
})
const sub = channel.subscribe({ next: ..., error: ... })
```
Keep only the thin application-level `seq` deduplication + `after_seq` catch-up (`GET .../events?after_seq=N`) on subscribe/reconnect and local-dev SSE/poll fallback.

**Precedent:** Official AWS Amplify Gen 2 AppSync Events JavaScript client (`docs.amplify.aws/javascript/frontend/data/connect-event-api/`) and `aws-amplify/amplify-js` PR #14278.
**Cost of changing:** Updates `approach.md` §1 & §5, `plan.md` Task 4.1 & 4.2, `testing_plan.md` §3, and adds `services/ui/code/package.json` (+ `package-lock.json`) to `change_contract.json`.
**Status:** ✅ applied

---

### F3 — Migration `015` uses non-existent `current_tenant_id()`, misses concurrency/tenant guards, and `dispatch_due_work` double-claims turns · Blocker
**Where:** `approach.md` §2 (lines 72, 82, 84–88) & §3.4 (lines 136–137); `plan.md` Task 1.1 (line 18) & Task 2.1 (line 54)
**Quote:**
> `approach.md:72`: "RLS: `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, policy `tenant_isolation_chat_turns USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id())`"
> `approach.md:85-87`: "Follows the exact pattern of `claim_ready_agent_runs` in `006_worker_skip_locked.sql`: Also recovers stale `'running'` turns whose `updated_at < now() - interval '16 minutes'` ... transitions them to `status = 'running'`"
> `approach.md:136`: "In `dispatch_due_work`, also call `claim_ready_chat_turns` to enqueue any orphaned `'queued'` chat turns whose initial SQS send failed."

**What the plan does:**
1. References `current_tenant_id()` in both RLS policies and cites a non-existent `006_worker_skip_locked.sql`.
2. Omits `tenants.status = 'active'` in `claim_ready_chat_turns` and leaves concurrent `POST /turns` on the same thread unspecified.
3. Calls `claim_ready_chat_turns` (which flips `status` from `'queued'` → `'running'`) inside `dispatch_due_work`, and then passes the `turn_id` via SQS to `execute_queued_chat_turn`, which only claims `'queued'` → `'running'`.
4. Proposes recovering stale `'running'` turns (>16m) inside `claim_ready_chat_turns` without distinguishing safe failure from re-execution.

**Why it's a problem:**
- **Migration crashes immediately:** No `current_tenant_id()` function exists in Postgres; every migration (`001`–`013`) uses `(select current_setting('app.current_tenant_id', true)::uuid)` and policy name `tenant_isolation_policy`.
- **Silent production turn drop:** When `dispatch_due_work` calls `claim_ready_chat_turns`, it sets `status = 'running'`. When `WorkerLambda` then receives the SQS message and calls `execute_queued_chat_turn`, `claim_chat_turn_by_id` sees `status = 'running'` (not `'queued'`) and no-ops — the turn hangs forever until the 16-minute stale timeout. Worse, EventBridge runs `dispatch_due_work` every minute and can race with `POST /turns`'s immediate SQS send.
- **Duplicate non-idempotent mutations:** Re-running a stale `'running'` turn that crashed mid-tool-loop would re-execute `mutate_agent` / `mutate_context` / `mutate_crm`.
- **Concurrent-turn race:** Two rapid `POST /turns` on one thread would interleave streaming events on the same `/chat/{tenant_id}/{thread_id}` channel.

**Well-trodden alternative:**
1. Copy the repo's exact RLS syntax from `010_mcp_api_access_and_chat.sql:170-179`: `create policy tenant_isolation_policy on ... using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid)) with check (...)`.
2. Add a partial unique index `chat_turns_one_active_per_thread_idx on chat_turns (tenant_id, thread_id) where status in ('queued', 'running')` (matching `agent_runs_one_running_per_agent_idx`) and return `409 Conflict` if a turn is already active on that thread.
3. Join `tenants t on t.id = ct.tenant_id` with `t.status = 'active'` in `claim_ready_chat_turns`.
4. Separate **orphan sweep** from **worker claim**:
   - `fail_stale_chat_turns()` (called by `dispatch_due_work` and local worker) transitions `'running'` rows with `updated_at < now() - interval '16 minutes'` to `status = 'failed'`, `completed_at = now()`, and appends a terminal `error` event (never re-runs mid-mutation turns).
   - `list_orphaned_queued_chat_turns(p_limit, p_min_age_seconds := 30)` returns `'queued'` rows older than 30s **without flipping them to `'running'`** so `dispatch_due_work` can re-enqueue them onto SQS safely; `execute_queued_chat_turn` remains the sole actor transitioning `'queued'` → `'running'` via atomic `UPDATE ... WHERE id = %s AND status = 'queued' RETURNING *` (making duplicate SQS deliveries idempotent).
   - Local `services/worker` continues to use `claim_ready_chat_turns` (`'queued'` → `'running'` with `FOR UPDATE SKIP LOCKED`) and passes `already_claimed=True` into `execute_queued_chat_turn`.

**Precedent:** `services/db/migrations/010_mcp_api_access_and_chat.sql:170-179`, `services/db/migrations/011_usage_and_billing.sql:228-272`, `services/db/migrations/001_initial_schema.sql` (`agent_runs_one_running_per_agent_idx`).
**Cost of changing:** Updates `approach.md` §2 & §3.3–3.4, `plan.md` Task 1.1 & 2.1, `testing_plan.md` §1.
**Status:** ✅ applied

---

### F4 — Local `services/worker` cannot import `aiorg.chat.turn` and `auth_snapshot` escalates `can_manage_secrets` · Blocker
**Where:** `approach.md` §2 (line 53) & §3.4 (lines 138–140); `plan.md` Task 1.1 & Task 2.1 (line 47, 56); `services/worker/requirements.txt:1-4`; `services/worker/code/main.py:55-86`; `services/api/code/aiorg/auth.py:21-35`
**Quote:**
> `approach.md:53`: "`auth_snapshot jsonb not null default '{}'::jsonb` (serialized caller `user_id`, `group_slug`, `is_admin`, `auth_method` so the worker executes MCP tools with the exact user permissions)"
> `approach.md:139-140`: "In `run_once`, after claiming ready agent runs, claim ready chat turns ... Reduce default `WORKER_IDLE_SLEEP_Seconds` ... configurable via `WORKER_POLL_SECONDS`"

**What the plan does:**
1. Has `services/worker/code/main.py` import and execute `execute_queued_chat_turn` (which imports `aiorg.auth` and `aiorg.mcp_tools` → `aiorg.access_tokens`) without updating `services/worker/requirements.txt`.
2. Targets non-existent `run_once`, `WORKER_IDLE_SLEEP_Seconds`, and `WORKER_POLL_SECONDS` in `services/worker/code/main.py`.
3. Serializes only `user_id`, `group_slug`, `is_admin`, `auth_method` into `chat_turns.auth_snapshot`.

**Why it's a problem:**
- **Local Docker worker crash on boot:** `services/worker/requirements.txt` installs only `httpx`, `psycopg[binary]`, `boto3`, and `zstandard`. Both `aiorg/auth.py:11-13` and `aiorg/access_tokens.py:14` import `fastapi` and `jwt` (`PyJWT`) at module import time. Starting `aiorg-worker-1` will immediately raise `ModuleNotFoundError`.
- **Concrete RBAC / privilege-escalation bug:** `AuthContext` (`aiorg/auth.py:21-35`) has `group_ids: tuple[UUID, ...]`, `group_slugs: tuple[str, ...]`, `is_admin`, `can_manage_secrets: bool = True` (defaults to `True`!), `token_scope`, `auth_channel`, `tenant_slug`, `mode`, `email`, `display_name`. Dropping `group_ids` breaks 4-level node/swimlane RBAC lookups in `aiorg/nodes.py`; omitting `can_manage_secrets` silently resets it to `True` for non-admin callers, letting them invoke `manage_secrets` inside the worker; omitting `token_scope` drops `read_only` PAT/OAuth clamping.
- **Wrong local worker symbols:** `services/worker/code/main.py` uses `WORKER_POLL_INTERVAL_SECONDS` (set in `devops/local/.env:52` and `services/docker-compose.dev.yml:127`) inside `main()`'s `ThreadPoolExecutor` loop, with no `run_once`.

**Well-trodden alternative:**
1. Add `fastapi==0.162.5` and `PyJWT[crypto]==2.15.1` to `services/worker/requirements.txt` (matching `services/api/requirements.txt` and `WorkerLambda`'s bundle, which already installs `services/api/requirements.txt`).
2. Add explicit `AuthContext.to_snapshot() -> dict[str, Any]` and `AuthContext.from_snapshot(data: dict[str, Any]) -> AuthContext` methods in `aiorg/auth.py` that round-trip **every** `AuthContext` field with fail-closed defaults (`is_admin=False`, `can_manage_secrets=False`, `token_scope="read_only"` if absent).
3. Update `services/worker/code/main.py` using its existing `ThreadPoolExecutor` loop and `WORKER_POLL_INTERVAL_SECONDS` (updating `devops/local/.env` default or using `WORKER_POLL_INTERVAL_SECONDS` with a fast `0.5s` default when unset).

**Precedent:** `services/api/requirements.txt`, `services/api/code/aiorg/auth.py:21-35`, `services/worker/code/main.py:55-86`.
**Cost of changing:** Adds `services/worker/requirements.txt` and `services/api/code/aiorg/auth.py` to `plan.md` Task 2.1 and `change_contract.json`; updates `approach.md` §2 & §3.4.
**Status:** ✅ applied

---

### F5 — `invoke_stream` drops Bedrock `reasoningContent.signature`, and plan drifts from `ChatStreamEvent` & Mangum buffering limits · Blocker
**Where:** `approach.md` §3.2 (line 110), §3.5 (lines 152–153), §5 (line 190); `prd.md` §2.2 (lines 31–32); `services/api/code/aiorg/chat/turn.py:157-173, 403-446`; `services/ui/code/src/components/chat/chat-types.ts:120-129`
**Quote:**
> `approach.md:110`: "`BedrockConverseProvider.invoke_stream()` uses `client.converse_stream(**kwargs)` ... yielding live `thinking_delta` (`contentBlockDelta.delta.reasoningContent.text`) and `text_delta` ... while reassembling tool-use input JSON blocks ... into the final `LlmResponse`."
> `prd.md:31-32`: "`tool_call_start` (`{..., "tool_use_id": "...", "name": "...", "input": {...}}`), `tool_call_result` (`{..., "tool_use_id": "...", "name": "...", "status": "...", "result": {...}}`)"
> `approach.md:153,190`: "Tails `chat_turn_events` ... as SSE ... until terminal status or 20s poll window ... falls back to `GET .../stream?after_seq=...` + `fetchChatTurnEvents` polling in local dev or if WebSocket connection fails"

**What the plan does:**
1. Reassembles `reasoningContent.text` and `toolUse` from `converse_stream`, omitting `reasoningContent.signature` and `reasoningContent.redactedContent` (and `resp.raw["output"]["message"]["content"]`).
2. Specifies new field names (`tool_use_id`, `input`, `status`, `result`) on `tool_call_start` / `tool_call_result` in `prd.md` §2.2 instead of the existing `ChatStreamEvent` schema.
3. Falls back to `GET .../stream` (a 20-second `StreamingResponse`) when WebSocket fails in production behind `ApiGatewayHttpApi` + `Mangum`.

**Why it's a problem:**
- **Every multi-turn Bedrock tool loop fails on iteration 2:** Commit `e21c7f3` specifically fixed Bedrock extended thinking by forwarding full `reasoningContent` blocks (including `reasoningText.signature` and `redactedContent`) from `resp.raw` via `_extract_provider_reasoning_blocks()`. Per AWS Bedrock Converse API docs, omitting `signature` on a subsequent tool-result turn raises `ValidationException`.
- **Broken UI tool rendering:** `chat-types.ts:120-129`, `chat-sidebar.tsx:377-400`, and `turn.py:403-446` all use `tool_call_id`, `arguments`, `ok`, `summary`. Emitting `tool_use_id`/`input`/`status`/`result` breaks live tool disclosures and violates additive `/v1` contract discipline.
- **20-second production stalls on WebSocket fallback:** Because `Mangum` + API Gateway HTTP API buffers the full `StreamingResponse` body until the generator exits, falling back to `GET .../stream` in production freezes event delivery for 20s per poll instead of delivering events immediately.

**Well-trodden alternative:**
1. In `BedrockConverseProvider.invoke_stream()`, reassemble each `contentBlockIndex` into canonical Bedrock Converse content blocks (`text`, `toolUse`, and `reasoningContent` preserving `reasoningText.text`, `reasoningText.signature`, and `redactedContent`) and attach `raw={"output": {"message": {"content": content_blocks}}, "stopReason": ..., "usage": ...}` so `_extract_provider_reasoning_blocks()` works identically across `converse` and `converse_stream`. Add a unit test with multi-chunk `reasoningContent` (`text` + `signature`) and `toolUse` input JSON deltas.
2. Keep the exact existing `ChatStreamEvent` payload keys (`tool_call_id`, `arguments`, `ok`, `summary`), adding only optional additive `seq` and `turn_id` (plus `status` on `done`).
3. Use `GET .../events?after_seq=N` short-polling (e.g. 500ms–1s) as the **only** production fallback when AppSync Events WebSocket is unavailable; reserve `GET .../stream` strictly for `realtime.mode === "sse"` (local uvicorn).

**Precedent:** Commit `e21c7f3`, `services/api/code/aiorg/chat/turn.py:157-173, 403-446`, `services/ui/code/src/components/chat/chat-types.ts:120-129`, AWS Bedrock Converse `ReasoningContentBlockDelta` docs.
**Cost of changing:** Updates `prd.md` §2.2, `approach.md` §3.2, §3.5, & §5, `plan.md` Task 2.1, 2.2, & 4.1, `testing_plan.md` §1.
**Status:** ✅ applied

---

### F6 — Non-existent test files/runners, broken CI assertions, IAM gaps, and inaccurate `aws_runtime.py` contract · Blocker
**Where:** `plan.md` Task 2.1 (line 54), Task 2.2 (lines 67–68), Task 3.1 (lines 89–90), Task 3.2 (line 105), Task 4.2 (lines 130–133); `approach.md` §3.4 (lines 133–134) & §4.2 (line 178); `testing_plan.md` §1–§3; `change_contract.json` `touch_list`
**Quote:**
> `change_contract.json:49,51` (under `"modify"`): `"services/api/code/tests/test_aws_runtime.py"`, `"devops/prod/cdk/tests/test_synth.py"`
> `testing_plan.md:32`: "`npm --prefix services/ui/code test -- --run && npm --prefix services/ui/code run build`"
> `approach.md:133`: "`VALID_QUEUE_KINDS = frozenset({"agent_run", "connector_sync", "audit_agent", "chat_turn"})`"
> `plan.md:101`: "Update `devops/prod/iam/{permissions-boundary,provisioner-policy,deployer-policy}.json` with `appsync:*` permissions."

**What the plan does:**
1. Lists two non-existent files (`test_aws_runtime.py`, `devops/prod/cdk/tests/test_synth.py`) under `"modify"` and omits the actual test files (`test_devops_aws_runtime.py`, `test_cdk_stack_and_ci.py`).
2. Schedules Vitest unit tests (`chat-api.test.ts` + `npm test -- --run`) in `services/ui/code`, which has **no `vitest` dependency and no `test` script** in `package.json`.
3. Ignores that `test_cdk_stack_and_ci.py:38-53, 245-287` hard-asserts exactly **5** Lambdas, **5** `:live` aliases, and **5** `BootstrapVersion`s — adding a 6th Lambda breaks CI unless updated.
4. Grants overly broad `appsync:*` to `deployer-policy.json` (violating `DenyInfraProvisioning` separation) while **forgetting** to add `arn:aws:lambda:us-east-1:371544405947:function:aiorg-chat-events-auth-lambda*` to `deployer-policy.json:35-39` (`PublishLambdaVersionsAndShiftLiveAliases`), which will cause `deploy.sh` Step 4 to fail with `AccessDenied`.
5. Misstates `aws_runtime.py:62` (`{"agent_run", "tenant_purge"}`, plain dicts) as `{"agent_run", "connector_sync", "audit_agent", "chat_turn"}` + `QueueEnvelope` — dropping `"tenant_purge"` would break scheduled tenant purges.
6. Also note step sizing/gating: Milestone 1 has no `Test Delegee` step before Milestone 2 builds on the schema/store, and Task 2.1 bundles 7 files across 4 domains (`llm.py`, `chat/turn.py`, `aws_runtime.py`/`lambda_handlers.py`, `handlers/chat.py`, `worker/main.py`).

**Well-trodden alternative:**
1. Target the real test files: `services/api/code/tests/test_devops_aws_runtime.py` and `services/api/code/tests/test_cdk_stack_and_ci.py` (updating `_EXPECTED_LAMBDAS`, `_EXPECTED_ALIAS_LOGICAL_IDS`, and 5→6 counts alongside the new AppSync assertions).
2. For `services/ui/code`: either explicitly add `vitest` + `"test": "vitest run"` to `services/ui/code/package.json` in Task 4.2 (and `touch_list`), or cover `after_seq` catch-up / dedupe / stop-button flows via Playwright in `e2e/mcp-and-chat.spec.ts` (matching existing repo convention — zero `.test.ts` files currently exist in `services/ui/code`).
3. In IAM policies: grant `appsync:*` only to `provisioner-policy.json` (under `ProvisionAiorgInfra` with `Project=aiorg` tag condition, plus any untagged create/read actions needed in `permissions-boundary.json`); in `deployer-policy.json`, add **only** read-only `appsync:ListApis` / `appsync:GetApi` (under `AllowDeployAndVerifySupportReads`) + `arn:aws:lambda:us-east-1:371544405947:function:aiorg-chat-events-auth-lambda*` (under `PublishLambdaVersionsAndShiftLiveAliases`) + `appsync:Create*`/`Delete*`/`Update*` in `DenyInfraProvisioning`.
4. In `aws_runtime.py`, keep plain-dict envelopes and widen `{"agent_run", "tenant_purge"}` additively to `{"agent_run", "tenant_purge", "chat_turn"}` (plus optional `chat_turn_id` / `thread_id`).
5. Add Task 1.2 (`Test Delegee` for migration + store + `events_bus`) and split Task 2.1 cleanly into **2.1A** (`llm.py` + `chat/turn.py` + `chat/__init__.py` + `auth.py`) and **2.1B** (`aws_runtime.py` + `lambda_handlers.py` + `handlers/chat.py` + `worker/main.py` + `worker/requirements.txt`).

**Precedent:** `services/api/code/tests/test_cdk_stack_and_ci.py:38-53, 232-288`, `services/api/code/tests/test_devops_aws_runtime.py`, `devops/prod/iam/deployer-policy.json:35-39, 100-139`, `services/api/code/aiorg/aws_runtime.py:28-79`.
**Cost of changing:** Updates `plan.md` Milestones 1–4, `approach.md` §3.4 & §4.2, `testing_plan.md`, and resyncs `change_contract.json`.
**Status:** ✅ applied

---

### F7 — Hand-rolled CDK L1 `CfnApi` / `CfnChannelNamespace` & over-broad AppSync IAM grants · Should-fix
**Where:** `approach.md` §4.1 (lines 165–176); `plan.md` Task 3.1 (lines 95–100)
**Quote:**
> `plan.md:95-98`: "Provision `ChatEventsApi` (`aws_appsync.CfnApi`, `name="aiorg-prod-chat-events"`) and `ChatEventsNamespace` (`aws_appsync.CfnChannelNamespace`, `name="chat"`). Grant `appsync.amazonaws.com` `lambda:InvokeFunction` on `ChatEventsAuthLambda` (`:live` and function). Grant `appsync:EventPublish`, `appsync:EventConnect`, `appsync:EventSubscribe` to `worker_role` and `api_role`. Grant `sqs:SendMessage` on `self.run_queue.queue_arn` to `api_role`."

**What the plan does:**
1. Uses raw CloudFormation L1 `CfnApi` + `CfnChannelNamespace` and manually creates `lambda:InvokeFunction` permissions and wildcard `appsync:Event*` IAM statements.
2. Grants `appsync:EventConnect`, `appsync:EventSubscribe`, and `appsync:EventPublish` to both `worker_role` and `api_role` on `f"{attr_api_arn}/*"`.
3. Plans to add `sqs:SendMessage` to `api_role` even though it is already present in `aiorg_stack.py:571-576`.

**Why it's a problem:**
- `aws-cdk-lib==2.280.0` (already installed in `devops/prod/cdk/.venv`) ships first-class L2 **`appsync.EventApi`** and **`appsync.ChannelNamespace`** constructs. Hand-wiring L1 `CfnApi` duplicates CDK's built-in authorizer permission wiring and ARN helpers.
- `api_role` never publishes or subscribes to AppSync Events (only `worker_role` publishes), and neither role subscribes over WebSockets — granting `EventConnect`/`EventSubscribe` to both roles violates least privilege (and AWS docs require the API ARN without `/*` for `EventConnect`).

**Well-trodden alternative:** Use CDK L2 **`appsync.EventApi`**:
```python
chat_events_api = appsync.EventApi(
    self,
    "ChatEventsApi",
    api_name="aiorg-prod-chat-events",
    authorization_config=appsync.EventApiAuthConfig(
        auth_providers=[
            appsync.AppSyncAuthProvider(
                authorization_type=appsync.AppSyncAuthorizationType.IAM,
            ),
            appsync.AppSyncAuthProvider(
                authorization_type=appsync.AppSyncAuthorizationType.LAMBDA,
                lambda_authorizer_config=appsync.AppSyncLambdaAuthorizerConfig(
                    handler=chat_events_auth_live,
                    results_cache_ttl=Duration.seconds(300),
                ),
            ),
        ],
        connection_auth_mode_types=[appsync.AppSyncAuthorizationType.LAMBDA],
        default_publish_auth_mode_types=[appsync.AppSyncAuthorizationType.IAM],
        default_subscribe_auth_mode_types=[appsync.AppSyncAuthorizationType.LAMBDA],
    ),
)
chat_events_api.add_channel_namespace("chat")
chat_events_api.grant_publish(worker_role)
```
Pass `chat_events_api.http_dns` and `chat_events_api.realtime_dns` into `common_lambda_env`, and remove the redundant `sqs:SendMessage` task item (already at `aiorg_stack.py:571-576`, keep asserting it in tests).

**Precedent:** `aws_cdk.aws_appsync.EventApi` in `aws-cdk-lib==2.280.0` and `devops/prod/cdk/stacks/aiorg_stack.py` (which uses L2 constructs wherever CDK provides them: `s3.Bucket`, `sqs.Queue`, `lambda_.Function`, `codedeploy.LambdaDeploymentGroup`).
**Cost of changing:** Simplifies `approach.md` §4.1 and `plan.md` Task 3.1; fewer lines in `aiorg_stack.py`.
**Status:** ✅ applied

## Accepted as-is

- **Recipe 2 topology (SQS + `WorkerLambda` + AWS AppSync Events + durable `chat_turn_events` log):** Settled in `decision_log.md` D1 & D3; cleanly solves API Gateway HTTP API's 30s timeout and non-CORS 504 while preserving scale-to-zero posture and local dev parity.
- **Dedicated `ChatEventsAuthLambda` with `AWS_LAMBDA` auth mode (instead of AppSync `OPENID_CONNECT` alone):** Settled in `decision_log.md` D2. Auth0 JWTs do not carry per-thread ownership and Auth0 `sub` values contain `|` (disallowed in AppSync channel segments), so an `AWS_LAMBDA` authorizer verifying a short-lived signed token (via `PyJWT` per F1) is the right pattern and keeps the CloudFormation graph acyclic.
- **Publishing to AppSync Events via `botocore.auth.SigV4Auth` + `httpx`:** Verified against `boto3==1.40.45` — AWS provides only the control-plane `appsync` client in `boto3` and no data-plane `publish_events` API, so SigV4-signed HTTP `POST https://{http_domain}/event` (5-event batches) is the official AWS Python pattern. *Implementation note:* guard each serialized event against AppSync Events' 240 KB per-event limit (events > 240 KB are silently dropped by AppSync); omit/truncate oversized `result` payloads on the push bus since full state lives in `chat_turn_events` / `chat_messages`.
- **Additive `/turns` API alongside preserved `/messages`:** Settled in `decision_log.md` D4 and required by `docs/devops_plan.md` §7.5 for zero-downtime rolling deploys.
