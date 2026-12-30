# Technical Approach — Decoupled Async Chat Worker + AWS AppSync Events (`26_12_29_async_chat`)

## 1. End-to-End Architecture

```
Browser (services/ui ChatSidebar + useChatTurnStream + @tanstack/react-query)
  │
  ├── 1. POST /v1/chat/threads/{thread_id}/turns
  │      │
  │      ▼
  │   ApiLambda (aiorg-api-lambda, <500ms)
  │      ├── Validates AuthContext (403 on read_only token), thread ownership (404), model (400),
  │      │     no active turn on thread (409 via psycopg.errors.UniqueViolation on both psycopg & RDS Data API),
  │      │     usage_meter.require_allowance (402)
  │      ├── Inserts user `chat_messages` row + `'queued'` `chat_turns` row in Postgres, updates `chat_threads` (`TITLE_MAX_LEN = 80`)
  │      ├── Sends SQS envelope {schema_version: 1, kind: "chat_turn", tenant_id, thread_id, chat_turn_id} -> aiorg-prod-agent-runs
  │      └── Returns 202 Accepted {turn, user_message, realtime: {mode: "appsync_events" | "poll", ...}}
  │
  ├── 2. Real-Time Subscription (Prod: AWS AppSync Events via `aws-amplify/data`) + Unified `/events?after_seq=N` Catch-Up / Poll
  │      ├── Prod (`mode: "appsync_events"`): `events.connect(channel, { authMode: 'lambda', authToken })` + `channel.subscribe(...)`
  │      │     Authorized by `aiorg-chat-events-auth-lambda` (fail-closed `PyJWT` HS256 verify + exact channel match `/chat/{tenant_id}/{thread_id}`)
  │      │     Races `sub.ready` against bounded 3,000ms timeout + `AbortSignal`, then runs immediate `after_seq` catch-up
  │      └── Local Dev (`mode: "poll"`) & Prod Catch-up/Fallback: `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=<lastSeq>`
  │            (No local-only `/turns/{id}/stream` SSE endpoint or client SSE parser for async turns)
  │
  └── 3. Async Turn Execution
         │
         ▼
      WorkerLambda (aiorg-worker-lambda, 15m timeout, 1024 MB) / Local Worker Loop
         ├── Atomically claims `'queued'` -> `'running'` turn (`claim_chat_turn_by_id` in SQS worker, or `claim_ready_chat_turns` in local worker)
         ├── Runs shared `_run_turn_loop` over `LlmProvider.invoke_stream` (backed by direct `boto3` `converse_stream` block reassembly
         │     in `BedrockConverseProvider` and `_default_invoke_stream` in `AnthropicProvider` / `GeminiProvider` / `LocalDeterministicProvider`; up to 25 tool iterations)
         ├── Buffers text per iteration until tool-call presence is known (emitting `thinking_delta` on tool-call turns and `text_delta` on final answer)
         ├── Coalesces adjacent token deltas (`thinking_delta` / `text_delta`) into a single `pending_events` list (~120ms window) & flushes immediately on tool/card/terminal boundaries:
         │     ├── Validates every event via `_prepare_event_json` (<240 KB AppSync guard in ALL environments; compacts `done.message` safely)
         │     ├── Multi-row `INSERT INTO chat_turn_events` + `last_seq` update (single source of truth)
         │     └── Publishes 5-event batches over persistent `httpx.Client` + cached `botocore.session.Session` to AppSync Events
         ├── Atomically finalizes in ONE transaction: `chat_messages` insert + `chat_threads` update + final `chat_turn_events` + `complete_chat_turn`,
         │     publishing `[ui_effects, usage_snapshot, done]` via `db.after_commit`
         └── Records `usage_meter.record` + `usage_meter.record_compute` in a separate post-commit transaction (avoiding `tenants` lock-upgrade deadlock)
```

---

## 2. Database Schema (`015_async_chat_turns.sql`) — Single Source of Truth

`services/db/migrations/015_async_chat_turns.sql` (strictly idempotent with `IF NOT EXISTS` / `CREATE OR REPLACE` / `DROP COLUMN IF EXISTS`) defines:

1. **`chat_turns` table (tenant-scoped with RLS — metadata & lifecycle only):**
   - `id uuid primary key` (UUIDv7)
   - `tenant_id uuid not null references tenants(id) on delete cascade`
   - `thread_id uuid not null references chat_threads(id) on delete cascade`
   - `user_id text not null`
   - `user_message_id uuid not null references chat_messages(id) on delete cascade`
   - `assistant_message_id uuid references chat_messages(id) on delete set null`
   - `model text not null`
   - `status text not null check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled'))`
   - `cancel_requested boolean not null default false`
   - `auth_snapshot jsonb not null default '{}'::jsonb` (full serialized `AuthContext` via `AuthContext.to_snapshot()`)
   - `ui_context jsonb not null default '{}'::jsonb`
   - `referenced_thread_ids uuid[] not null default '{}'`
   - `deterministic boolean not null default false`
   - `simulate_saturation boolean not null default false`
   - `error_detail text`
   - `last_seq integer not null default 0`
   - `worker_id text`
   - `started_at timestamptz`
   - `completed_at timestamptz`
   - `created_at timestamptz not null default now()`
   - `updated_at timestamptz not null default now()`
   - **No duplicate mutable checkpoint columns** (`thinking_steps`, `tool_calls`, `ui_cards`, `ui_effects`, `streamed_text`, `usage` are omitted/dropped so `chat_turn_events` is the single source of truth during streaming and `chat_messages` is the single source of truth after completion).
   - Indexes & RLS:
     - `chat_turns_tenant_thread_created_idx` on `(tenant_id, thread_id, created_at desc)`
     - `chat_turns_status_created_idx` partial index on `(status, created_at asc) where status in ('queued', 'running')`
     - `chat_turns_one_active_per_thread_idx` **unique** partial index on `(tenant_id, thread_id) where status in ('queued', 'running')`
     - `ENABLE` + `FORCE ROW LEVEL SECURITY` with `tenant_isolation_policy` using `(select current_setting('app.current_tenant_id', true)::uuid)` and `GRANT SELECT, INSERT, UPDATE, DELETE ON chat_turns TO app_user`.

2. **`chat_turn_events` table (tenant-scoped with RLS — canonical ordered event log):**
   - `turn_id uuid not null references chat_turns(id) on delete cascade`
   - `tenant_id uuid not null references tenants(id) on delete cascade`
   - `seq integer not null`
   - `event_type text not null`
   - `payload jsonb not null`
   - `created_at timestamptz not null default now()`
   - `PRIMARY KEY (turn_id, seq)`
   - RLS: `tenant_isolation_policy` + `GRANT SELECT, INSERT, UPDATE, DELETE ON chat_turn_events TO app_user`.

3. **Worker & Dispatcher `SECURITY DEFINER` Functions (`SET search_path = public`):**
   - `claim_ready_chat_turns(p_limit integer, p_worker_id text)`
   - `list_orphaned_queued_chat_turns(p_limit integer, p_min_age_seconds integer default 30)`
   - `fail_stale_chat_turns(p_stale_minutes integer default 16)` (returns `(turn_id, tenant_id, thread_id, seq, error_detail)` so the caller can also publish the terminal `error` event to AppSync Events).

---

## 3. Backend Components (`services/api` & `services/worker`)

### 3.1 Modular `aiorg/llm/` Package Backed by Direct `boto3` Converse & `httpx` (`<1,000` lines per file, Zero `LiteLLM`)
Replace the 1,617-line `services/api/code/aiorg/llm.py` monolith with a clean `services/api/code/aiorg/llm/` package without `litellm`:
- `aiorg/llm/__init__.py`: Public facade re-exporting `MODEL_CATALOG`, `BEDROCK_MODEL_IDS`, `LlmRequest`, `LlmResponse`, `LlmStreamEvent`, `LlmToolCall`, `LlmProvider`, `AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider`, `BedrockConverseProvider`, `LocalDeterministicProvider`, `assert_llm_config`, `get_llm_provider`, `get_llm_runtime`, `register_deterministic_structured_handler`.
- `aiorg/llm/models.py`: Catalog constants, pricing table, `LlmRequest`, `LlmResponse`, `LlmStreamEvent`, `LlmToolCall`, and cost/schema/message-encoding helpers.
- `aiorg/llm/providers.py` (replacing `litellm_provider.py`):
  - `BedrockConverseProvider`: Uses `boto3` `converse` (`invoke`) and `converse_stream` (`invoke_stream`), accumulating content blocks by `contentBlockIndex` across `contentBlockStart` (`toolUse` and `reasoningContent` including `redactedContent`) and `contentBlockDelta` (`text`, `toolUse.input` JSON chunks, and `reasoningContent` `text`/`signature`/`redactedContent`), yielding live `LlmStreamEvent(kind="thinking_delta" | "text_delta")` events and passing the reconstructed Converse `raw` payload (`output.message.content`, `stopReason`, `usage`) to `self._response_from_converse_payload(request, raw)`.
  - `AnthropicProvider` & `GeminiProvider`: Direct `httpx` `invoke()` and delegation of `invoke_stream()` to `_default_invoke_stream(self, request)`.
- `aiorg/llm/deterministic.py`: `LocalDeterministicProvider` and deterministic structured-output handlers (~330 lines, with all `LiteLLM` stream-decoder shims deleted).
- `services/api/requirements.txt`, `services/worker/requirements.txt`, & `devops/prod/cdk/stacks/lambda_bundling.py`: Remove `litellm` and the `litellm/proxy` + `hf_xet` bundling hacks so the unzipped Lambda bundle returns to `~57 MiB` with zero `litellm` cold-start or CVE overhead.

### 3.2 Shared Turn Engine (`aiorg/chat/turn.py`) & Split Store (`aiorg/chat/store.py` + `aiorg/chat/turns_store.py`)
- **`aiorg/chat/store.py` (`~320` lines) & `aiorg/chat/turns_store.py` (`~340` lines):**
  - `store.py` owns thread & message CRUD (`TITLE_MAX_LEN = 80` used everywhere) and re-exports `turns_store.py` symbols for callers.
  - `turns_store.py` owns `ChatTurnConflictError`, `create_queued_turn` (accepting an already-loaded `thread` or checking existence in one query), single-statement multi-row `append_turn_events` (`INSERT INTO chat_turn_events ... VALUES (...), (...)`), `list_turn_events_after`, `request_cancel_turn` (publishing to AppSync via `db.after_commit` when a `'queued'` turn transitions to `'cancelled'`), `fail_stale_turns_batch` (publishing terminal `error` events to AppSync for each timed-out turn), and `finalize_chat_turn_atomic` (combining `chat_messages` insert + `chat_threads` update + final `chat_turn_events` flush + `complete_chat_turn` in one `db.connect()` transaction).
- **`aiorg/rds_data_api.py`:**
  - In `RdsDataApiConnection._execute`, inspect `botocore.exceptions.ClientError` (`DatabaseErrorException` / `BadRequestException` with SQLSTATE `23505` or `"duplicate key value violates unique constraint"`) and raise `psycopg.errors.UniqueViolation` so `create_queued_turn` returns `409 Conflict` (not `500`) in AWS production.
- **`aiorg/chat/turn.py` (`<750` lines):**
  - Extract a single shared generator `_run_turn_loop` used by `stream_chat_turn`, `run_chat_turn`, and `execute_queued_chat_turn`.
  - **Fix tool-preamble leak:** Buffer text chunks per LLM iteration; if `resp.tool_calls` is non-empty, emit buffered text as `thinking_delta` and append to `thinking_steps` before `tool_call_start`; only emit `text_delta` when `resp.tool_calls` is empty (final answer iteration).
  - **Coalesced single-buffer event sink + atomic completion + post-commit metering:** `execute_queued_chat_turn` maintains a single `pending_events: list[dict[str, Any]]` buffer. In `emit(event, *, flush_db=True)`, when `not flush_db` and `event.get("type") in {"thinking_delta", "text_delta"}` and `pending_events` ends with an unflushed event of the same `type`, `emit` appends `str(event.get("text") or "")` onto `pending_events[-1]["text"]` in place without incrementing `seq`, and still calls `flush_events(force=False)` so every 120ms (`_DELTA_CHECKPOINT_INTERVAL_SECONDS`) window flushes a coalesced multi-token event to `chat_turn_events` and AppSync Events. Turn completion commits atomically via `finalize_chat_turn_atomic` with `db.after_commit` publishing `[ui_effects, usage_snapshot, done]`, and records `usage_meter.record` + `usage_meter.record_compute` in a separate post-commit transaction (catching/logging metering errors without flipping a completed turn to `'failed'`).

### 3.3 Hardened AppSync Events Bus & Authorizer (`aiorg/chat/events_bus.py` & `lambda_handlers.py`)
- **`events_bus.py`:**
  - Uses `is_prod_env()` from `aiorg.platform_secrets`.
  - Caches a module-level `botocore.session.Session` and `httpx.Client(timeout=5.0)` across `publish_turn_events` calls so worker turns reuse TCP+TLS connections.
  - Returns `mode: "appsync_events"` when `APPSYNC_EVENTS_HTTP_DOMAIN` and `APPSYNC_EVENTS_REALTIME_DOMAIN` are set, and `mode: "poll"` otherwise (`mode: "sse"` is removed).
  - Runs `_prepare_event_json` on every emitted event in **all** environments; when `done.message` exceeds 200 KB, compacts `message["tool_calls"]` / `message["ui_cards"]` while keeping a valid `ChatMessage` schema (`id`, `role`, `content`, `model`, `created_at`, `"truncated": True`).
- **`lambda_handlers.appsync_authorizer_handler`:**
  - Calls `assert_prod_runtime_config()` on entry.
  - Fails closed (`{"isAuthorized": False}`) when `requestContext.operation` is missing, empty, `"EVENT_PUBLISH"`, or anything other than `"EVENT_CONNECT"` or `"EVENT_SUBSCRIBE"`.
  - Logs unexpected exceptions via `logger.warning` before returning `{"isAuthorized": False}`.

### 3.4 HTTP Endpoints (`services/api/code/handlers/chat.py`)
- `POST /v1/chat/threads/{thread_id}/turns` -> `202 Accepted` (single thread lookup, no redundant queries)
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}` -> `200 OK`
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=0` -> `200 OK` (single catch-up & polling endpoint for both prod and local dev)
- `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` -> `200 OK`
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream` is **deleted**.
- Preserve `POST /v1/chat/threads/{thread_id}/messages` (`stream: false` and `stream: true`) unchanged.

---

## 4. Frontend SPA (`services/ui/code/`)

- **`chat-types.ts`:**
  - `ChatRealtimeSubscription.mode` is `'appsync_events' | 'poll'`.
  - `ChatTurnRecord` contains lifecycle/metadata fields (`id`, `thread_id`, `user_message_id`, `assistant_message_id`, `model`, `status`, `cancel_requested`, `error_detail`, `last_seq`, `created_at`, `started_at`, `completed_at`).
- **`chat-api.ts` (`<260` lines):**
  - Two transports only: `subscribeViaAppSync` (`aws-amplify/data` `events.connect` + `channel.subscribe`, racing `sub.ready` against a 3,000ms timeout + `AbortSignal`) and `pollTurnEvents` (`GET .../events?after_seq=N`, surfacing a terminal `error` after 5 consecutive poll failures).
  - Deletes `streamTurnSse`, dead `streamChatTurn`, `parseSseBlock`, and the 50ms `setInterval` busy-wait.
- **`use-chat-turn-stream.ts` + `chat-sidebar.tsx` (`<400` lines) + Subcomponents:**
  - `use-chat-turn-stream.ts`: Pure reducer hook managing active turn streaming state (`streaming`, `cancelling`, `activeTurnId`, `thinkingSteps`, `streamingTools`, `streamingCards`, `streamingText`, `streamUsage`), replay from `after_seq=0` on mid-turn reload, and immediate terminal handling when `cancelChatTurn` returns `status === 'cancelled'`.
  - `chat-sidebar.tsx`: Uses `@tanstack/react-query` (`useQuery` / `useQueryClient`) for models, threads, and thread detail queries, and composes `ChatHeader` (`chat-header.tsx`), `ChatMessageList` (`chat-message-list.tsx`), and `ChatComposer` (`chat-composer.tsx`).
