# Decision Log — `26_12_29_async_chat`

## D7. Remove `LiteLLM` in Favor of Direct `boto3` `converse_stream` & Coalesce 120ms Token Deltas (`arch_review.md` F1–F4)
- **Context:** In Milestone 5 (Task 5.1), `litellm` was introduced behind `LlmProvider` on the assumption that `litellm.completion(..., stream=True)` + `litellm.stream_chunk_builder` would shrink `aiorg/llm/` from ~900 lines to ~120 lines. In production (`0cfac93`), that premise failed:
  1. Production only runs `LLM_BACKEND=bedrock` (`assert_llm_config()`), where `boto3` already provides the unified `converse` + `converse_stream` API.
  2. Because `LiteLLM`'s `AWSEventStreamDecoder` drops Bedrock's `reasoningContent.signature` and `redactedContent` unless shimmed, `BedrockConverseProvider` still called `boto3` `converse_stream` directly and required ~220 lines of custom `LiteLLM` workarounds in `deterministic.py`.
  3. `litellm` and its transitive dependencies (`tokenizers`, `tiktoken`, `hf_xet`, `openai`, `aiohttp`, `jinja2`) bloated the unzipped Lambda asset from `~57 MiB` to `~202 MiB`, added ~2s of cold-start import latency, triggered `CVE-2026-35030`, and caused production chat turns to fail with `ModuleNotFoundError: No module named 'litellm.proxy'` (`ref 01a2c47c-e908-79cc-a261-8dfeed462450`) when `lambda_bundling.py` pruned `litellm/proxy`.
  4. Additionally, `execute_queued_chat_turn` allocated a new `seq` row in `chat_turn_events` for every individual streaming token chunk rather than coalescing adjacent `thinking_delta` or `text_delta` chunks within the 120ms flush window.
- **Options Considered:**
  1. Keep `litellm` and stop pruning `litellm/proxy` (leaves the Lambda bundle near AWS's 250 MiB ceiling, keeps `CVE-2026-35030`, and retains ~220 lines of `LiteLLM` decoder shims).
  2. Remove `litellm` completely, restore direct `boto3` `converse_stream` block accumulation in `aiorg/llm/providers.py` (deleting `litellm_provider.py`), delegate `AnthropicProvider.invoke_stream()` and `GeminiProvider.invoke_stream()` to `_default_invoke_stream()`, and coalesce adjacent same-type token deltas within a single `pending_events` buffer across the 120ms flush window in `execute_queued_chat_turn`.
- **Decision & Why:** Option 2. Direct `boto3` `converse_stream` block accumulation by `contentBlockIndex` (handling `contentBlockStart` and `contentBlockDelta` for `text`, `toolUse`, and `reasoningContent`) is ~85 lines of standard `boto3` code with zero external dependencies beyond `boto3`, drops the unzipped Lambda bundle back to `~57 MiB`, and eliminates both the production `ModuleNotFoundError` and `CVE-2026-35030`. Replacing `pending_db_events` + `pending_publish_events` with a single `pending_events` list and coalescing adjacent `thinking_delta`/`text_delta` chunks in place (while still invoking `flush_events(force=False)` so every 120ms window flushes on schedule) prevents dict-aliasing double mutation and cuts DB/AppSync write volume by an order of magnitude during streaming bursts.
- **Consequences:** `services/api/code/aiorg/llm/litellm_provider.py` is replaced by `services/api/code/aiorg/llm/providers.py`; `litellm` is removed from `services/api/requirements.txt`, `services/worker/requirements.txt`, and `devops/prod/cdk/stacks/lambda_bundling.py`; Milestone 7 (Task 7.1 `Impl Delegee` and Task 7.2 `Test Delegee`) executes and verifies this remediation.

---

## D6. Thermo-Nuclear Code Review Resolutions (`code_review.md` Objections #1–#3 & 7 Architectural Refinements)
- **Context:** Following the initial implementation (`e7ca313`), a thermo-nuclear code review (`./code_review.md`) identified 6 blockers and 3 modularity/file-size issues (`turn.py` 1,360 lines, `llm.py` 1,617 lines, `test_chat.py` 1,828 lines, `test_devops_aws_runtime.py` 1,882 lines). Three author objections were evaluated and settled with the user:
  1. **Turn Finalization vs. `usage_meter` Deadlock (Objection #1 — Settled):**
     - **Decision:** Combine `chat_messages` (`assistant` insert), `chat_threads` update, final `chat_turn_events` flush, and `complete_chat_turn` (`status = 'succeeded' | 'cancelled'`) into **one atomic `db.connect()` transaction**, with `db.after_commit` publishing the final `[ui_effects, usage_snapshot, done]` AppSync batch. Keep `usage_meter.record` and `usage_meter.record_compute` in a **separate post-commit transaction** (catching/logging metering errors so a completed turn is never flipped to `'failed'`).
     - **Why:** `chat_messages` has a foreign key `tenant_id REFERENCES tenants(id)` (acquiring `FOR KEY SHARE` on `tenants`), while `apply_tenant_token_delta` (`011_usage_and_billing.sql:375`) acquires `FOR UPDATE` on the same `tenants` row. Combining both in one transaction causes a lock-upgrade `DeadlockDetected` under concurrent tenant work.
  2. **LLM Provider Package & UI Decomposition (Objection #2 — Superseded on `LiteLLM` by D7):**
     - **Decision:** Decompose `aiorg/llm.py` into `aiorg/llm/` (`__init__.py`, `models.py`, `providers.py`, `deterministic.py`) and decompose `ChatSidebar` into `useChatTurnStream` + `@tanstack/react-query` (`useQuery` / `useQueryClient`) + subcomponents (`ChatHeader`, `ChatMessageList`, `ChatComposer`). (The `LiteLLM` portion of D6 was reverted in D7 in favor of direct `boto3` `converse_stream`.)
  3. **Transport Recipe: Strictly AWS-Shaped (`appsync_events` + `mode: "poll"`, Delete `mode: "sse"` and `/turns/{id}/stream`) (Objection #3 — Settled):**
     - **Decision:** Delete `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream`, delete `mode: "sse"`, and delete all hand-rolled SSE parsers (`streamTurnSse`, dead `streamChatTurn`, `parseSseBlock`) in `chat-api.ts`. Local dev (`when APPSYNC_EVENTS_HTTP_DOMAIN is unset`) returns `mode: "poll"` and exercises the exact same `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=N` catch-up/polling path used in production. Always run `_prepare_event_json()`'s 240 KB AppSync payload guard in all environments.
     - **Why:** A synchronous `while True: time.sleep(0.15)` SSE loop inside FastAPI cannot run behind AWS API Gateway HTTP API + `Mangum` and hides bugs that only surface on `/events?after_seq=N`.
  4. **Single Source of Truth (`chat_turn_events`):** Dropped the 6 duplicate mutable checkpoint columns (`thinking_steps`, `tool_calls`, `ui_cards`, `ui_effects`, `streamed_text`, `usage`) from `chat_turns`; mid-turn reload replays `GET .../events?after_seq=0` so streamed tokens and thinking steps are never lost on refresh.
  5. **Production AWS Boundary Fixes:** Added SQLSTATE `23505` / unique-constraint translation to `psycopg.errors.UniqueViolation` in `RdsDataApiConnection._execute`; published terminal AppSync events when cancelling `'queued'` turns or failing stale `'running'` turns; hardened `appsync_authorizer_handler` to call `assert_prod_runtime_config()` and fail closed on missing/unknown `operation`.

---

## D5. Architecture Review Refinements — Replace Hand-Rolled Components & Fix Runtime/CI Blockers (F1–F7)
- **Context:** Architecture review (`arch_review.md`) audited the groomed plan against our strict no-hand-rolling requirement, existing codebase conventions, and live AWS AppSync Events / Bedrock documentation.
- **Decisions:**
  1. **Channel tokens & authorizer (F1):** Used installed **`PyJWT`** (`HS256`), registered `CHAT_EVENTS_SIGNING_SECRET` in `aiorg/platform_secrets.py:PLATFORM_SECRET_KEYS` with fail-closed prod enforcement in `lambda_handlers.assert_prod_runtime_config()`, and used AWS AppSync Events' `requestContext.operation` and `handlerContext` (rejecting `EVENT_PUBLISH`).
  2. **Browser WebSocket client (F2):** Used official **`aws-amplify`** (`aws-amplify/data` `events.connect` + `channel.subscribe` with `authMode: 'lambda', authToken`).
  3. **CDK constructs & least-privilege IAM (F7, F6):** Used CDK L2 **`aws_appsync.EventApi`** (`add_channel_namespace("chat")`, `grant_publish(worker_role)`). Scoped `deployer-policy.json` to read-only `appsync:ListApis`/`GetApi` + `aiorg-chat-events-auth-lambda*` ARN.
  4. **Migration RLS, concurrency & orphan sweep (F3):** Enforced `tenant_isolation_policy` RLS, `tenants.status = 'active'`, partial unique `chat_turns_one_active_per_thread_idx` (`409 Conflict`), read-only `list_orphaned_queued_chat_turns`, and `fail_stale_chat_turns`.
  5. **Local worker dependencies & `AuthContext` snapshot (F4):** Added `fastapi` and `PyJWT` to `services/worker/requirements.txt` and fail-closed `AuthContext.to_snapshot()`/`from_snapshot()`.

---

## D1. Architecture Pattern: Decoupled Async Worker + AWS AppSync Events (Recipe 2)
- **Decision:** Decouple chat turn execution from `ApiLambda` (`30s` API Gateway HTTP API ceiling) by persisting a `chat_turns` row on `POST /v1/chat/threads/{thread_id}/turns` (`202 Accepted`), dispatching `kind="chat_turn"` over SQS (`aiorg-prod-agent-runs`) to `WorkerLambda` (`15m` timeout), and pushing real-time turn events over **AWS AppSync Events** WebSockets (`/chat/{tenant_id}/{thread_id}`) backed by a durable `chat_turn_events` table in Postgres.

## D2. AppSync Events Channel Authorization via Short-Lived `PyJWT` HS256 Channel Token
- **Decision:** Configure the AppSync Event API (`aiorg-prod-chat-events`) via CDK L2 `appsync.EventApi` with `AWS_IAM` for publishing (`WorkerLambda` -> `appsync:EventPublish`) and `AWS_LAMBDA` (`aiorg-chat-events-auth-lambda`) for `EVENT_CONNECT` and `EVENT_SUBSCRIBE`.

## D3. Dual Persistence + Event Bus (`chat_turn_events` + AppSync Events) for Zero-Gap Reconnect and Local Dev Parity
- **Decision:** Every turn event emitted by the worker is assigned a monotonic per-turn `seq` (`1, 2, ...`), validated against the 240 KB AppSync payload guard, persisted to `chat_turn_events` (single source of truth for in-flight state), and published to AppSync Events when configured.

## D4. Additive API Evolution (`POST /v1/chat/threads/{thread_id}/turns` + Preserved `/messages`)
- **Decision:** Introduce `POST /v1/chat/threads/{thread_id}/turns`, `GET /v1/chat/threads/{thread_id}/turns/{turn_id}`, `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events`, and `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` while preserving `POST /v1/chat/threads/{thread_id}/messages` (`stream: false` and `stream: true`) unchanged.
