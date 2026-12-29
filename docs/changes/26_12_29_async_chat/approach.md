# Technical Approach — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## 1. End-to-End Architecture

```
Browser (services/ui ChatSidebar)
  │
  ├── 1. POST /v1/chat/threads/{thread_id}/turns
  │      │
  │      ▼
  │   ApiLambda (aiorg-api-lambda, <500ms)
  │      ├── Validates AuthContext (403 on read_only token), thread ownership (404), model (400),
  │      │     no active turn on thread (409), usage_meter.require_allowance (402)
  │      ├── Inserts user `chat_messages` row + `'queued'` `chat_turns` row in Postgres (Aurora Data API / psycopg)
  │      ├── Sends SQS envelope {schema_version: 1, kind: "chat_turn", tenant_id, thread_id, chat_turn_id} -> aiorg-prod-agent-runs
  │      └── Returns 202 Accepted {turn, user_message, realtime: {mode, http_domain, realtime_domain, region, channel, authorization_token}}
  │
  ├── 2. WebSocket Subscribe (Prod: AWS AppSync Events via `aws-amplify/data`) / SSE or Poll Fallback
  │      ├── Prod: `events.connect(channel, { authMode: 'lambda', authToken })` + `channel.subscribe(...)`
  │      │     Authorized by `aiorg-chat-events-auth-lambda` (<1ms `PyJWT` HS256 verify + channel match `/chat/{tenant_id}/{thread_id}`)
  │      ├── Catch-up & Prod Fallback: `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=<lastSeq>`
  │      └── Local Dev (`mode: "sse"`): `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream?after_seq=<lastSeq>`
  │
  └── 3. Async Turn Execution
         │
         ▼
      WorkerLambda (aiorg-worker-lambda, 15m timeout, 1024 MB) / Local Worker Loop
         ├── Atomically claims `'queued'` -> `'running'` turn (by `chat_turn_id` in SQS worker, or `claim_ready_chat_turns` in local worker)
         ├── Runs multi-iteration LLM (`converse_stream` on Bedrock, preserving full `reasoningContent` + `signature`) + 12-tool MCP loop (up to 25 iterations)
         ├── Checks `cancel_requested` before each LLM call and before each tool call in a batch
         ├── Emits monotonic `seq` events (`thinking_delta`, `tool_call_start`, `tool_call_result`, `ui_card`, `text_delta`, `ui_effects`, `usage_snapshot`, `done`, `error`):
         │     ├── Publishes immediately to AppSync Events HTTP endpoint (`POST https://<http_domain>/event` via SigV4 `appsync:EventPublish`, enforcing 240 KB per-event limit)
         │     └── Checkpoints to `chat_turn_events` & `chat_turns` in Postgres (coalescing rapid token deltas ~120ms; immediate flush on tool/card/terminal events)
         └── Persists final assistant `chat_messages` row, updates `chat_threads`, and records `usage_events` (`chat_turn` + `compute`)
```

---

## 2. Database Schema (`015_async_chat_turns.sql`)

Create `services/db/migrations/015_async_chat_turns.sql` (strictly idempotent with `IF NOT EXISTS` / `CREATE OR REPLACE`) and register it in `services/db/Dockerfile.dev`:

1. **`chat_turns` table (tenant-scoped with RLS):**
   - `id uuid primary key` (UUIDv7)
   - `tenant_id uuid not null references tenants(id) on delete cascade`
   - `thread_id uuid not null references chat_threads(id) on delete cascade`
   - `user_id text not null`
   - `user_message_id uuid not null references chat_messages(id) on delete cascade`
   - `assistant_message_id uuid references chat_messages(id) on delete set null`
   - `model text not null`
   - `status text not null check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled'))`
   - `cancel_requested boolean not null default false`
   - `auth_snapshot jsonb not null default '{}'::jsonb` (full serialized `AuthContext` via `AuthContext.to_snapshot()` covering `tenant_id`, `actor_id`, `tenant_slug`, `mode`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`, `email`, `display_name`)
   - `ui_context jsonb not null default '{}'::jsonb`
   - `referenced_thread_ids uuid[] not null default '{}'`
   - `deterministic boolean not null default false`
   - `simulate_saturation boolean not null default false`
   - `thinking_steps jsonb not null default '[]'::jsonb`
   - `tool_calls jsonb not null default '[]'::jsonb`
   - `ui_cards jsonb not null default '[]'::jsonb`
   - `ui_effects jsonb not null default '{}'::jsonb`
   - `streamed_text text not null default ''`
   - `usage jsonb not null default '{}'::jsonb`
   - `error_detail text`
   - `last_seq integer not null default 0`
   - `worker_id text`
   - `started_at timestamptz`
   - `completed_at timestamptz`
   - `created_at timestamptz not null default now()`
   - `updated_at timestamptz not null default now()`
   - Indexes:
     - `chat_turns_tenant_thread_created_idx` on `(tenant_id, thread_id, created_at desc)`
     - `chat_turns_status_created_idx` partial index on `(status, created_at asc) where status in ('queued', 'running')`
     - `chat_turns_one_active_per_thread_idx` **unique** partial index on `(tenant_id, thread_id) where status in ('queued', 'running')` (enforces at most one active turn per thread, matching `agent_runs_one_running_per_agent_idx`; `POST /turns` maps violations to `409 Conflict`).
   - RLS (exact repo pattern from `010_mcp_api_access_and_chat.sql:170-179`):
     - `ALTER TABLE chat_turns ENABLE ROW LEVEL SECURITY; ALTER TABLE chat_turns FORCE ROW LEVEL SECURITY;`
     - `DROP POLICY IF EXISTS tenant_isolation_policy ON chat_turns; CREATE POLICY tenant_isolation_policy ON chat_turns FOR ALL USING (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid)) WITH CHECK (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));`
     - `GRANT SELECT, INSERT, UPDATE, DELETE ON chat_turns TO app_user;`

2. **`chat_turn_events` table (tenant-scoped with RLS):**
   - `turn_id uuid not null references chat_turns(id) on delete cascade`
   - `tenant_id uuid not null references tenants(id) on delete cascade`
   - `seq integer not null`
   - `event_type text not null`
   - `payload jsonb not null`
   - `created_at timestamptz not null default now()`
   - `PRIMARY KEY (turn_id, seq)`
   - RLS: same `tenant_isolation_policy` using `(select current_setting('app.current_tenant_id', true)::uuid)` + `GRANT SELECT, INSERT, UPDATE, DELETE ON chat_turn_events TO app_user`.

3. **Worker & Dispatcher `SECURITY DEFINER` Functions (`SET search_path = public`, matching `claim_ready_agent_runs` in `011_usage_and_billing.sql:228-272`):**
   - `claim_ready_chat_turns(p_limit integer, p_worker_id text)` (used by the local Docker polling worker):
     - Joins `tenants t on t.id = ct.tenant_id` requiring `t.status = 'active'` and `ct.status = 'queued'`.
     - Orders by `ct.created_at asc`, locks with `FOR UPDATE OF ct SKIP LOCKED`, transitions to `status = 'running'`, `worker_id = p_worker_id`, `started_at = coalesce(ct.started_at, now())`, `updated_at = now()`, and returns `(turn_id, tenant_id, thread_id)`.
   - `list_orphaned_queued_chat_turns(p_limit integer, p_min_age_seconds integer default 30)` (used by `dispatch_due_work` in AWS):
     - Selects `ct.id as turn_id, ct.tenant_id, ct.thread_id` for `ct.status = 'queued'`, `t.status = 'active'`, and `ct.created_at < now() - make_interval(secs => greatest(p_min_age_seconds, 1))`, ordered by `ct.created_at asc`, **without** transitioning `status` to `'running'`. This lets `dispatch_due_work` safely re-enqueue turns whose initial SQS send failed without racing `POST /turns` or causing `WorkerLambda` to skip an already-`'running'` row.
   - `fail_stale_chat_turns(p_stale_minutes integer default 16)` (called by `dispatch_due_work` and local worker):
     - Finds `'running'` turns with `updated_at < now() - make_interval(mins => greatest(p_stale_minutes, 1))` using `FOR UPDATE SKIP LOCKED`, marks them `status = 'failed'`, `error_detail = 'Chat turn timed out before completing'`, `completed_at = now()`, `last_seq = last_seq + 1`, and inserts a terminal `error` row into `chat_turn_events` so waiting clients terminate cleanly (never blindly re-running mid-mutation tool loops).
   - `REVOKE ALL ON FUNCTION ... FROM PUBLIC; GRANT EXECUTE ON FUNCTION ... TO app_user;` for all three functions.

---

## 3. Backend Components (`services/api` & `services/worker`)

### 3.1 Platform Secret, `PyJWT` Channel Token & AppSync Events Publisher (`platform_secrets.py` & `aiorg/chat/events_bus.py`)
- **Platform Secret (`services/api/code/aiorg/platform_secrets.py` & `lambda_handlers.py`):**
  - Add `"CHAT_EVENTS_SIGNING_SECRET"` to `PLATFORM_SECRET_KEYS` so `load_platform_secrets_from_aws()` loads it from AWS Secrets Manager into `os.environ`.
  - In `lambda_handlers.assert_prod_runtime_config()` and `_signing_secret()` in `events_bus.py`: require a non-empty `CHAT_EVENTS_SIGNING_SECRET` when `APP_ENV in {"prod", "production"}` (fail closed with `RuntimeError`; never fall back to a hardcoded secret in prod). Allow an ephemeral/dev default only when `APP_ENV` is non-prod.
- **Signed Channel Token via `PyJWT` (`mint_channel_token` / `verify_channel_token`):**
  - Use installed **`PyJWT`** (`jwt.encode` / `jwt.decode` with `algorithm="HS256"`), never hand-rolled base64url/HMAC parsing.
  - Claims: `{"iss": "aiorg-chat-events", "sub": user_id, "tenant_id": str(tenant_id), "thread_id": str(thread_id), "channel": f"/chat/{tenant_id}/{thread_id}", "iat": now, "exp": now + ttl_seconds}` (default TTL `3600s`).
  - `verify_channel_token(token, expected_channel=None)` validates via `jwt.decode(..., algorithms=["HS256"], issuer="aiorg-chat-events", options={"require": ["exp", "sub", "tenant_id", "thread_id", "channel"]})` and checks exact `claims["channel"] == expected_channel` when `expected_channel` is supplied.
- **AppSync Events Authorizer (`lambda_handlers.appsync_authorizer_handler`):**
  - Implements the exact AWS AppSync Events `AWS_LAMBDA` authorizer contract (`configure-event-api-auth.html`):
    - Reads `token = event.get("authorizationToken")` and lowercase `operation = (event.get("requestContext") or {}).get("operation")` and `channel = (event.get("requestContext") or {}).get("channel")`.
    - Rejects `"EVENT_PUBLISH"` unconditionally (`{"isAuthorized": False}` — browser clients never publish).
    - On `"EVENT_CONNECT"`, verifies `token` (`expected_channel=None`).
    - On `"EVENT_SUBSCRIBE"`, requires non-empty `channel` and verifies `token` with `expected_channel=channel`.
    - Returns `{"isAuthorized": True, "handlerContext": {"tenant_id": ..., "user_id": ..., "thread_id": ...}}` (using Event API's `handlerContext`, not GraphQL's `resolverContext`) or `{"isAuthorized": False}`.
- **AppSync Events Publisher (`publish_turn_events`):**
  - When `APPSYNC_EVENTS_HTTP_DOMAIN` is set, signs `POST https://{APPSYNC_EVENTS_HTTP_DOMAIN}/event` using `botocore.awsrequest.AWSRequest` + `botocore.auth.SigV4Auth` (`service="appsync"`, `region=AWS_REGION`) via `httpx` (since `boto3` exposes no AppSync Events data-plane client), sending up to 5 serialized JSON events per batch.
  - Enforces AppSync Events' 240 KB per-event limit (soft cap 200 KB) by truncating/omitting oversized `summary`/payload fields on the push bus with a `"truncated": true` flag (the authoritative full record remains in `chat_turn_events` / `chat_messages`).
  - Non-fatal on transient publish error because all events are durably persisted in `chat_turn_events` and recoverable via `after_seq`.

### 3.2 Streaming LLM Support (`services/api/code/aiorg/llm.py`)
- Add `LlmStreamEvent` dataclass (`kind: Literal["thinking_delta", "text_delta", "response"]`, `text: str = ""`, `response: LlmResponse | None = None`) and `invoke_stream(request: LlmRequest) -> Iterator[LlmStreamEvent]` on `LlmProvider`:
  - Default implementation on base/non-streaming providers (`AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider`, `LocalDeterministicProvider`) delegates to `self.invoke(request)` and yields `thinking_delta`, `text_delta`, and final `LlmStreamEvent(kind="response", response=resp)`.
  - `BedrockConverseProvider.invoke_stream()` calls `client.converse_stream(**kwargs)` (falling back to `self.invoke(request)` only if a test stub lacks `converse_stream`):
    - Yields live `thinking_delta` (`contentBlockDelta.delta.reasoningContent.text`) and `text_delta` (`contentBlockDelta.delta.text`) chunks as tokens arrive.
    - Reassembles **every** `contentBlockIndex` into canonical Bedrock Converse blocks:
      - `text` blocks
      - `toolUse` blocks (`contentBlockStart.start.toolUse` + `contentBlockDelta.delta.toolUse.input` JSON chunks)
      - `reasoningContent` blocks preserving **`reasoningText.text`**, **`reasoningText.signature`**, and **`redactedContent`** so `LlmResponse.raw` has the exact `{"output": {"message": {"content": [...]}}}` shape required by `_extract_provider_reasoning_blocks()` (`turn.py:157-173`) for multi-turn extended-thinking tool loops.

### 3.3 Full `AuthContext` Snapshot, Async Turn Store & Execution (`auth.py`, `chat/store.py`, `chat/turn.py`)
- **`auth.py` additions:**
  - `AuthContext.to_snapshot() -> dict[str, Any]` and `AuthContext.from_snapshot(data: dict[str, Any]) -> AuthContext` serializing and restoring **all** fields (`tenant_id`, `actor_id`, `tenant_slug`, `mode`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`, `email`, `display_name`) with fail-closed defaults (`is_admin=False`, `can_manage_secrets=False`, `token_scope="read_only"`).
- **`store.py` additions:**
  - `create_queued_turn(...) -> tuple[dict[str, Any], dict[str, Any]]`: atomically inserts the `'user'` `chat_messages` row and `'queued'` `chat_turns` row (catching `UniqueViolation` on `chat_turns_one_active_per_thread_idx` into a `ChatTurnConflictError` → `409 Conflict`), updates `chat_threads.title` / `updated_at`, and returns `(turn_dict, user_message_dict)`.
  - `claim_chat_turn_by_id(conn, tenant_id, turn_id, worker_id)` (`UPDATE chat_turns SET status='running', worker_id=%s, started_at=coalesce(started_at, now()), updated_at=now() WHERE id=%s AND tenant_id=%s AND status='queued' RETURNING *`) and `claim_ready_chat_turns_batch(limit, worker_id)`.
  - `list_orphaned_queued_turns_batch(limit, min_age_seconds)` and `fail_stale_turns_batch(stale_minutes)`.
  - `append_turn_events(...)`, `list_turn_events_after(...)`, `request_cancel_turn(...)`, `is_turn_cancel_requested(...)`, `complete_chat_turn(...)`, `fail_chat_turn(...)`.
  - `get_thread(...)` attaches `active_turn` (latest `'queued'` or `'running'` turn, if any) and `realtime` descriptor so page refreshes mid-turn hydrate and reconnect.
- **`turn.py` additions:**
  - `execute_queued_chat_turn(tenant_id: UUID, turn_id: UUID, worker_id: str = "worker", *, already_claimed: bool = False, provider: llm.LlmProvider | None = None) -> dict[str, Any]`:
    - When `already_claimed=False` (SQS path), atomically claims `'queued' -> 'running'` via `claim_chat_turn_by_id` (returning `{"status": "noop"}` if already claimed or terminal).
    - Reconstructs full `AuthContext` via `AuthContext.from_snapshot(turn["auth_snapshot"])`.
    - Runs up to `MAX_WORKER_TOOL_ITERATIONS = 25` iterations with `CHAT_WORKER_TURN_BUDGET_SECONDS = 780`.
    - Preserves canonical `ChatStreamEvent` keys (`tool_call_id`, `arguments`, `ok`, `summary`, plus additive `seq`, `turn_id`, and `done.status`).
    - Streams via `provider.invoke_stream(...)`, checks `is_turn_cancel_requested` before each LLM call and before each tool call in a batch, flushes immediately to AppSync Events, coalesces token delta DB checkpoints (~120ms) with immediate flushes on tool/card/terminal events, and records `usage_events` (`source_type="chat_turn"` + `source_type="compute"` with worker memory GB).

### 3.4 SQS Queue Envelope & Local Worker (`aws_runtime.py`, `services/worker/requirements.txt`, `services/worker/code/main.py`)
- Extend `services/api/code/aiorg/aws_runtime.py` (preserving plain-dict envelopes and existing `"tenant_purge"` kind):
  - Widen supported kinds from `{"agent_run", "tenant_purge"}` to `{"agent_run", "tenant_purge", "chat_turn"}`.
  - Add optional `chat_turn_id` and `thread_id` fields to `build_queue_envelope` / `parse_queue_envelope` (keeping `schema_version = 1`).
  - Add `enqueue_chat_turn(tenant_id: UUID, thread_id: UUID, turn_id: UUID) -> bool` sending `kind="chat_turn"` to `AGENT_RUNS_QUEUE_URL` when configured.
  - In `dispatch_due_work`:
    1. Run `fail_stale_chat_turns()` to terminate orphaned `'running'` turns past 16 minutes.
    2. Call `list_orphaned_queued_chat_turns(limit, min_age_seconds=30)` and re-enqueue onto SQS without flipping `status` to `'running'`.
  - In `handle_sqs_message`, handle `env["kind"] == "chat_turn"` by calling `execute_queued_chat_turn(UUID(env["tenant_id"]), UUID(env["chat_turn_id"]))`.
- Update `services/worker/requirements.txt` to include `fastapi==0.162.5` and `PyJWT[crypto]==2.15.1` (matching `services/api/requirements.txt`) so `services/worker` can cleanly import `aiorg.chat.turn` and `aiorg.mcp_tools`.
- Extend `services/worker/code/main.py` inside its existing `ThreadPoolExecutor` loop:
  - Periodically call `fail_stale_chat_turns()`, claim ready chat turns (`claim_ready_chat_turns_batch`) alongside `claim_ready_runs`, and submit `execute_queued_chat_turn(..., already_claimed=True)` to the pool.
  - Use existing `WORKER_POLL_INTERVAL_SECONDS` (defaulting to `0.5` in `devops/local/.env` so local Docker chat turns start near-instantly).

### 3.5 HTTP Endpoints (`services/api/code/handlers/chat.py`)
- `POST /v1/chat/threads/{thread_id}/turns` -> `202 Accepted`:
  - Uses existing `get_auth_context` (which already rejects `read_only` tokens on `POST` with `403`), verifies thread ownership (`404`), model (`400`), non-blank message (`400`), single active turn (`409`), and `usage_meter.require_allowance` (`402`).
  - Inserts user message + `'queued'` turn, enqueues SQS `kind="chat_turn"` when `AGENT_RUNS_QUEUE_URL` is configured, and returns `202` with `{"turn", "user_message", "realtime"}`.
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}` -> `200 OK`
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=0` -> `200 OK` (`{"turn", "events"}` for `seq > after_seq`; primary catch-up and production fallback endpoint).
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream?after_seq=0` -> `200 OK` (`text/event-stream`, used only in local dev when `realtime.mode === "sse"`).
- `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` -> `200 OK`
- Preserve `POST /v1/chat/threads/{thread_id}/messages` (`stream: false` and `stream: true`) unchanged.

---

## 4. Infrastructure & IAM (`devops/prod/`)

### 4.1 CDK Stack (`devops/prod/cdk/stacks/aiorg_stack.py`) — L2 `appsync.EventApi`
1. **`ChatEventsAuthLambda` (`aiorg-chat-events-auth-lambda`):**
   - Defined **before** `ChatEventsApi` (keeping CloudFormation strictly acyclic).
   - Python 3.12, handler `lambda_handlers.appsync_authorizer_handler`, memory `256 MB`, timeout `10s`, role `api_role`, retained `BootstrapVersion` + `:live` alias (`_add_bootstrap_live_alias`).
2. **`ChatEventsApi` (`aws_appsync.EventApi`, name `aiorg-prod-chat-events`) & `chat` `ChannelNamespace`:**
   - Use CDK L2 `appsync.EventApi` (available in `aws-cdk-lib==2.280.0`):
     - `auth_providers`: `AppSyncAuthorizationType.IAM` + `AppSyncAuthorizationType.LAMBDA` (`AppSyncLambdaAuthorizerConfig(handler=chat_events_auth_live, results_cache_ttl=Duration.seconds(300))` — CDK automatically wires `appsync.amazonaws.com` `lambda:InvokeFunction` permission on `chat_events_auth_live`).
     - `connection_auth_mode_types`: `[AppSyncAuthorizationType.LAMBDA]`
     - `default_publish_auth_mode_types`: `[AppSyncAuthorizationType.IAM]`
     - `default_subscribe_auth_mode_types`: `[AppSyncAuthorizationType.LAMBDA]`
   - Call `chat_events_api.add_channel_namespace("chat")`.
   - Grant least-privilege publish only to `worker_role` via `chat_events_api.grant_publish(worker_role)` (do **not** grant `EventConnect`/`EventSubscribe` or `api_role` publish).
   - Note: `api_role` **already** has `sqs:SendMessage` on `self.run_queue.queue_arn` (`aiorg_stack.py:571-576`).
   - Inject `APPSYNC_EVENTS_HTTP_DOMAIN = chat_events_api.http_dns` and `APPSYNC_EVENTS_REALTIME_DOMAIN = chat_events_api.realtime_dns` into `common_lambda_env` for `ApiLambda` and `WorkerLambda`.
   - Emit `CfnOutput`s `ChatEventsHttpDomain` and `ChatEventsRealtimeDomain`.

### 4.2 IAM Policies & Deploy/Verify Scripts (`devops/prod/`)
- **`provisioner-policy.json`:** Add `"appsync:*"` to `ProvisionAiorgInfra` (under `aws:RequestTag/Project=aiorg`) and add any untagged AppSync creation/read actions if required by CloudFormation.
- **`permissions-boundary.json`:** Add `"appsync:ListApis"`, `"appsync:GetApi"` to `AllowUntaggedSupportReads` (tagged AppSync resources are already allowed by `AllowTaggedAiorgResources`).
- **`deployer-policy.json`:**
  - Add `"arn:aws:lambda:us-east-1:371544405947:function:aiorg-chat-events-auth-lambda*"` to `PublishLambdaVersionsAndShiftLiveAliases` so `deploy.sh` can publish versions and update `:live`.
  - Add **read-only** `"appsync:ListApis"` and `"appsync:GetApi"` to `AllowDeployAndVerifySupportReads` for `verify.sh`, and explicitly deny AppSync mutations (`appsync:Create*`, `appsync:Delete*`, `appsync:Update*`) in `DenyInfraProvisioning`.
- **`deploy.sh`:** Update `run_backend_shift` to call `shift_lambda_live "aiorg-chat-events-auth-lambda" atomic` alongside `aiorg-dispatcher-lambda`.
- **`verify.sh`:** Add `aiorg-chat-events-auth-lambda` to the non-VPC Lambda check and verify `aiorg-prod-chat-events` exists via `aws appsync list-apis`.

---

## 5. Frontend SPA (`services/ui/code/`)

- **`package.json`:**
  - Add **`aws-amplify`** (v6, ensuring `@aws-amplify/api-graphql >= 4.7.13` for per-connect `authMode: 'lambda'` + `authToken`).
  - Add **`vitest`** (devDependency) and `"test": "vitest run"` script so unit tests run cleanly via `npm --prefix services/ui/code test`.
- **`chat-types.ts`:**
  - Add `ChatTurnRecord`, `ChatRealtimeSubscription`, `StartChatTurnResponse`, `active_turn?: ChatTurnRecord | null` and `realtime?: ChatRealtimeSubscription | null` on `ChatThreadDetail`, and additive `seq?: number` / `turn_id?: string` on `ChatStreamEvent` (preserving existing `tool_call_id`, `arguments`, `ok`, `summary` keys).
- **`chat-api.ts`:**
  - Add `startChatTurn`, `fetchChatTurnEvents`, `cancelChatTurn`, and `subscribeChatTurnEvents`:
    - When `realtime.mode === 'appsync_events'`: configures `Amplify.configure({ API: { Events: { endpoint: 'https://' + realtime.http_domain + '/event', region: realtime.region ?? 'us-east-1', defaultAuthMode: 'lambda' } } })` and connects via `events.connect(realtime.channel, { authMode: 'lambda', authToken: realtime.authorization_token })` + `channel.subscribe(...)` (zero hand-rolled WebSocket framing), performs immediate `after_seq` catch-up via `fetchChatTurnEvents`, deduplicates by `seq`, and on WebSocket error falls back directly to `fetchChatTurnEvents` short-polling (500ms–1s; never `/stream` in prod).
    - When `realtime.mode === 'sse'` (local dev): streams from `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream?after_seq=...` with `fetchChatTurnEvents` polling fallback and `seq` deduplication.
- **`chat-sidebar.tsx`:**
  - Switch `sendMessage` to use `startChatTurn` + `subscribeChatTurnEvents`.
  - On `loadThread` when `active_turn` is `'queued'` or `'running'`, hydrate live state from `active_turn` and attach `subscribeChatTurnEvents` starting from `active_turn.last_seq`.
  - Render a **Stop** button (`data-testid="chat-stop-btn"`) while `streaming` is active that calls `cancelChatTurn` and stops the local subscription cleanly once cancelled.
- **`e2e/mcp-and-chat.spec.ts`:**
  - Update `installChatDeterministicRoute` to inject `X-Chat-Deterministic: 1` on both `**/v1/chat/threads/*/messages` and `**/v1/chat/threads/*/turns`.
