# Thermo-Nuclear Code Quality Review — `26_12_29_async_chat`

**Verdict: CHANGES REQUESTED (DO NOT MERGE)**

The high-level AWS topology (fast `202 Accepted` → SQS → 15-minute `WorkerLambda` → CDK L2 `appsync.EventApi` + `PyJWT` + `aws-amplify/data`) is a sound, established serverless pattern for a Cursor-like chat UI on AWS. The **implementation**, however, fails the approval bar on multiple presumptive blockers: it pushes files past 1,000 lines by copy-pasting the entire turn engine, introduces severe production bugs (RDS Data API `500` on `409` conflicts, permanent UI deadlock when cancelling a queued turn, per-token TCP+TLS handshakes to AppSync, silent token loss on page reload, non-atomic completion racing `409`), and still hand-rolls transport/stream/state plumbing where standard libraries or a much simpler model delete hundreds of lines.

## Presumptive Blockers Triggered

| Blocker | Evidence |
|---|---|
| File pushed from `<1k` to `>1k` lines | `services/api/code/aiorg/chat/turn.py` (`700 → 1,360`), `services/api/code/tests/test_chat.py` (`929 → 1,828`) |
| Already-`>1k` files bloated further | `services/api/code/aiorg/llm.py` (`1,419 → 1,617`), `services/api/code/tests/test_devops_aws_runtime.py` (`1,291 → 1,882`) |
| Massive incidental complexity / missed code-judo | Copy-pasted 575-line turn engine; dual checkpoint + event-log state; 3 client transports + 2 duplicate hand-rolled SSE parsers |
| Production correctness & boundary failures | `psycopg.errors.UniqueViolation` never raised by RDS Data API; `'queued'` cancel deadlocks prod WebSocket; fail-open AppSync authorizer; non-atomic turn finalization; per-token TLS handshakes |

---

## Prioritized Findings

### 1. [Blocker · Structural Regression & >1k Lines] `turn.py` (`700 → 1,360` lines) copy-pastes the entire turn engine into a 575-line god function (`execute_queued_chat_turn`)

**Where:** `services/api/code/aiorg/chat/turn.py:786–1360` vs `121–569`

`execute_queued_chat_turn` is a 575-line monolith that duplicates nearly every step of `prepare_chat_turn`, `stream_chat_turn`, and `_persist_completed_turn`:
- Memory/config helpers: `_api_lambda_memory_gb` (`60–71`) vs `_worker_memory_gb` (`82–91`).
- Request metadata: `_request_metadata` (`186–198`) vs `_worker_request_metadata` (`747–760`).
- Usage snapshot calculation: `530–544` vs `_worker_usage_snapshot` (`763–783`).
- Thread/history/reference loading & prompt construction: `141–179` vs `908–963`.
- The full LLM + 12-tool MCP loop + `UiEffectsAccumulator` + `ui_card` emission: `395–528` vs `965–1143`.
- Assistant message insert, thread update, `usage_meter.record` + `record_compute`, and `message_dict`: `251–374` vs `1155–1285`.

The copy-paste has **already caused behavioral drift and bugs**:
1. **Title truncation mismatch:** `store.py:357` truncates titles to `[:80]`, while `turn.py:246` and `turn.py:1163` truncate to `[:60]`.
2. **Tool-preamble text leaks into the answer stream:** In `turn.py:993–995`, every `text_delta` from the model is emitted immediately as `type: "text_delta"`. If that iteration returns `resp.tool_calls`, `turn.py:1014–1025` retroactively appends the preamble to `thinking_steps`—after it has already rendered into `streamingText` on the client, prematurely auto-collapsed `ThinkingDisclosure` (`hasAnswerText = true`), and will now be concatenated directly onto the next iteration's real answer.
3. **Legacy `/messages` still doesn't stream:** `stream_chat_turn` (`403`) still calls blocking `invoke()` while `execute_queued_chat_turn` calls `_iter_provider_stream`.

**Code-Judo Remedy:**
- Collapse both paths onto **one** canonical streaming turn-loop generator (e.g., `run_turn_loop(prepared, *, max_iterations, budget_seconds, should_cancel)`) plus **one** persistence helper.
- Move async worker orchestration + a small `TurnEventSink` class into `services/api/code/aiorg/chat/worker_turn.py`, and move `confirm_draft` (`639–745`) out of `turn.py`.
- Buffer/tag pre-tool text or treat streamed text consistently across both paths.
- This deletes ~450 lines, eliminates sync/async drift, and brings `turn.py` comfortably under 500 lines.

---

### 2. [Blocker · Code-Judo Simplification & Data-Loss Bug] Dual source of truth (`chat_turns` checkpoint columns vs `chat_turn_events` log) drops streamed tokens on mid-turn reload

**Where:** `services/api/code/aiorg/chat/turn.py:826, 868, 993–995, 1009, 1130`; `services/api/code/aiorg/chat/store.py:542–598`; `services/ui/code/src/components/chat/chat-sidebar.tsx:147–166, 363–374`

The branch maintains **two** competing representations of in-flight turn state:
1. Append-only event rows in `chat_turn_events` (`seq = 1..N`).
2. Six mutable JSONB/text checkpoint columns on `chat_turns` (`thinking_steps`, `tool_calls`, `ui_cards`, `ui_effects`, `streamed_text`, `usage`), updated via dynamic f-string SQL on every flush (`store.py:581–598`).

Because they are separate, they are **already out of sync**:
- `streamed_text` is initialized at `turn.py:826`, written on every 120ms flush at `turn.py:868`, and **never updated until `turn.py:1130` after the LLM finishes streaming**.
- `thinking_steps` is likewise only appended at `turn.py:1009` after the LLM finishes streaming.
- Meanwhile `append_turn_events` advances `chat_turns.last_seq` on every 120ms flush.
- On page refresh mid-stream, `chat-sidebar.tsx:363–374` calls `hydrateActiveTurn(activeTurn)` (getting empty `streamed_text` and empty `thinking_steps`) and subscribes with `afterSeq = activeTurn.last_seq ?? 0`, **permanently skipping all `text_delta` and `thinking_delta` events emitted before the reload** until `done` arrives.

**Code-Judo Remedy:** Make `chat_turn_events` the **single source of truth** for in-flight turns.
- On thread reload when `active_turn` is `'queued'` or `'running'`, simply subscribe with `afterSeq = 0` and replay the ordered events through the **exact same** pure event reducer used for live streaming.
- Delete `hydrateActiveTurn`, `_CHECKPOINT_FIELDS`, the dynamic `UPDATE chat_turns SET ...` column loop in `store.py:579–598`, and the redundant mutable live-state columns on `chat_turns` (`thinking_steps`, `tool_calls`, `ui_cards`, `ui_effects`, `streamed_text`, `usage`) from `015_async_chat_turns.sql`. `chat_messages` already stores the finalized assistant message.

---

### 3. [Blocker · Non-Atomic Updates, Race Conditions & Blocking Per-Token I/O] Finalization runs 6–7 DB transactions, emits `done` before marking the turn complete, and opens a fresh TCP+TLS connection per token

**Where:** `services/api/code/aiorg/chat/turn.py:841–884, 1171–1316`; `services/api/code/aiorg/chat/events_bus.py:122–220`; `services/api/code/aiorg/chat/store.py:552–599`

Four compounding design smells live in the worker publish/persist path:

1. **Per-token TCP+TLS handshake to AppSync (`turn.py:879` + `events_bus.py:174–219`):** `emit()` calls `events_bus.publish_turn_events(tenant_id, thread_id, [ev])` with a **batch of 1** on every single `thinking_delta` and `text_delta`. Inside `publish_turn_events`, each call constructs a brand-new `botocore.session.get_session()`, fetches credentials, constructs a brand-new `httpx.Client(timeout=5.0)`, performs a full TCP+TLS handshake + synchronous HTTP POST, and closes the client. A 400-chunk Bedrock stream incurs **400 blocking TLS handshakes** (~15–40s of pure stall) and completely defeats `APPSYNC_MAX_EVENTS_PER_BATCH = 5`.
2. **N+1 RDS Data API round-trips on DB flush (`store.py:564–577`):** `append_turn_events` loops `for ev in events: cur.execute("insert into chat_turn_events ...")`. Coalescing 120ms of tokens into 15 event dicts still fires **15 separate RDS Data API HTTP requests**!
3. **Non-atomic completion & `409 Conflict` race (`turn.py:1171–1316`):** Turn completion opens **6–7 separate `db.connect()` transactions** (~30+ RDS Data API HTTP calls):
   - Transaction 1 (`1171`): insert `chat_messages` (`assistant`) + update `chat_threads`.
   - Transaction 2 (`1228`): `usage_meter.record` + `record_compute`.
   - Transaction 3 (`1266`): `flush_events(force=True)`.
   - Transactions 4–6 (`1287–1299`): three separate `emit(..., flush_db=True)` calls (`ui_effects`, `usage_snapshot`, `done`).
   - Transaction 7 (`1301`): `complete_chat_turn` finally changes `chat_turns.status` from `'running'` → `'succeeded'`.
   Because `done` is pushed over AppSync **before** Transaction 7 commits, a fast follow-up message from the UI hits `chat_turns_one_active_per_thread_idx` and fails with `409 Conflict`. And if Transactions 2–7 raise, the `except` block runs `fail_chat_turn`, leaving a committed `assistant` message alongside a `'failed'` turn and an `error` event.
4. **Payload truncation corrupts the `done` contract (`events_bus.py:122–154` + `chat-sidebar.tsx:293–299`):** If a `done` event exceeds 200 KB (e.g., 30 tool calls), `_prepare_event_json` replaces `event["message"]` with `{"_truncated": True, "keys": [...]}`. `ChatSidebar` (`293–299`) blindly appends that object into `messages[]` as a `ChatMessage`.

**Remedy:**
- **Coalesce adjacent `text_delta` / `thinking_delta` chunks into a single merged event** inside `TurnEventSink` on a ~100ms timer **before** both DB persistence and AppSync publish (15 token chunks → 1 DB row + 1 AppSync event), and use multi-row `INSERT` / `unnest` when flushing multiple events.
- Reuse a persistent `httpx.Client` and cached `botocore` session in `events_bus.py` so TLS connections stay pooled across a turn and Lambda warm invocations.
- Finalize `chat_messages` + `chat_threads` + `usage_meter` + final `chat_turn_events` + `complete_chat_turn` in **one atomic `db.connect()` transaction**, and publish the final `[ui_effects, usage_snapshot, done]` batch in a single AppSync HTTP call via the repo's existing `db.after_commit` hook (`services/api/code/aiorg/db.py:29`).
- Never replace `done.message` with a fake `{"_truncated": True}` dict. If a `done` payload exceeds 200 KB, publish `{type: "done", seq, turn_id, status, truncated: true}` without `message`/`thread`, and have the UI refetch the thread when `done.message` is absent.

---

### 4. [Blocker · Production Boundary & Security Bugs] RDS Data API `500` on `409` conflicts, `'queued'` cancel deadlocks prod UI, and fail-open AppSync authorizer

**Where:** `services/api/code/aiorg/chat/store.py:423, 658–691`; `services/api/code/aiorg/rds_data_api.py:490–493`; `services/api/code/lambda_handlers.py:64–98`; `services/api/code/aiorg/aws_runtime.py:242`; `services/ui/code/src/components/chat/chat-sidebar.tsx:563–572`

1. **RDS Data API breaks `409 Conflict` in production (`store.py:423`):** `create_queued_turn` catches `psycopg.errors.UniqueViolation`. In production AWS, `db.connect()` uses `RdsDataApiConnection`, which raises `botocore.exceptions.ClientError`—never `psycopg.errors.UniqueViolation`. Concurrent `POST /turns` will return `500` in prod. **Canonical fix:** translate PostgreSQL SQLSTATE `23505` / unique-constraint errors to `psycopg.errors.UniqueViolation` inside `RdsDataApiConnection._execute` (`rds_data_api.py`) so the adapter actually honors its docstring (*"matching the psycopg connection/cursor surface"*) for `store.py` and every other caller in the repo.
2. **Stop deadlocks forever on `'queued'` turns in production (`store.py:658–691` + `handlers/chat.py:382–398` + `chat-sidebar.tsx:563–572`):** When the user clicks Stop before `WorkerLambda` claims the turn, `request_cancel_turn` sets `status = 'cancelled'` and inserts a `done` row into `chat_turn_events`, but `ApiLambda` neither publishes to AppSync (`api_role` has no `EventPublish`) nor does `handleStopTurn` inspect the returned `turn` (`await cancelChatTurn(...)` ignores it). The connected WebSocket never receives `done`, `WorkerLambda` no-ops on the already-cancelled row, and `ChatSidebar` stays stuck in `streaming=true, cancelling=true` indefinitely. The exact same hang occurs when `fail_stale_turns_batch()` (`aws_runtime.py:242`) marks a timed-out `'running'` turn `'failed'` without publishing an `error` event to AppSync.
   - **Fix:** In `handleStopTurn`, if the returned `turn.status` is already terminal (`'cancelled' | 'succeeded' | 'failed'`), abort the local subscription and settle UI state immediately; in `dispatch_due_work`, publish the terminal `error` event for any row returned by `fail_stale_turns_batch()` (and grant `appsync:EventPublish` to `dispatcher` if it runs on `worker_role`, which it already does at `aiorg_stack.py:749`).
3. **Fail-open AppSync authorizer (`lambda_handlers.py:64–98`):**
   - Line `82`: `elif operation == "EVENT_CONNECT" or not operation:` **authorizes requests with a missing/empty `operation` without checking `channel`**. Missing or unknown `operation` must return `{"isAuthorized": False}`.
   - `appsync_authorizer_handler` skips `assert_prod_runtime_config()` (called by every other Lambda handler) and silently swallows all exceptions at line `97` with zero logging—leaving zero CloudWatch trace if `CHAT_EVENTS_SIGNING_SECRET` is missing or broken in prod.

---

### 5. [Blocker · Code-Judo & Anti-Hand-Rolling] Three competing client transports, two duplicate hand-rolled SSE parsers, a 50ms `setInterval` busy-wait, and a threadpool-pinning sync SSE route

**Where:** `services/ui/code/src/components/chat/chat-api.ts:118–497`; `services/api/code/handlers/chat.py:311–379`

`chat-api.ts` grew from `136 → 497` lines by piling on three separate transports and hand-rolled control flow:
1. **Dead code + duplicated hand-rolled SSE parser:** `streamChatTurn` (`448–497`) has **zero callers** in `services/ui/code/src`, yet duplicates the entire `TextDecoder` / `buffer.indexOf('\n\n')` / `parseSseBlock` loop from `streamTurnSse` (`277–327`).
2. **Threadpool-exhausting local-only SSE endpoint (`handlers/chat.py:311–379`):** `stream_chat_turn_route` is a synchronous `def` returning `StreamingResponse` over a sync generator that calls `time.sleep(0.15)` and opens a new `db.connect()` (2 queries) every 150ms for up to **900 seconds** (~400 DB connections/minute per tab, pinning AnyIO worker threads). Worse, this route is still mounted in production where API Gateway HTTP API + `Mangum` buffers it and `504`s at 30s. It also always runs one wasted extra 150ms sleep + 2 queries after yielding terminal events because `if turn["status"] in TERMINAL_TURN_STATUSES and not events:` is false on the iteration that yielded `done`.
3. **Hand-rolled 50ms busy-wait (`chat-api.ts:260–275`):** `waitForFinished` polls `finished` with `setInterval(..., 50)` instead of resolving a standard Promise directly from `deliver()` and `AbortSignal`.
4. **Incorrect `aws-amplify/data` lifecycle & casts (`chat-api.ts:340–415`):**
   - Calls global `Amplify.configure(...)` on every single turn instead of once per endpoint.
   - Hand-rolls a local `type EventsChannel = { ... }` + `as EventsChannel` cast instead of importing the library's `EventsChannel` type.
   - Does **not** await `subscription.ready` (exposed on `aws-amplify/data`'s `EventsSubscription`) before running `fetchChatTurnEvents` catch-up, leaving a race window where events emitted between catch-up and `subscribe_success` are missed.
   - Swallows `pollUntilDone()` errors inside `startPollFallback` (`368–370`: `.catch(() => { finished = true })`), silently clearing the stream with no error shown to the user.

**Code-Judo Remedy (deletes ~220 lines & eliminates local/prod transport divergence):**
- **Delete `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream`**, delete `streamTurnSse`, delete dead `streamChatTurn`, and delete `parseSseBlock`.
- Use **two** clean paths, not three:
  1. **Production (`mode === 'appsync_events'`):** `aws-amplify/data` (`events.connect` → `channel.subscribe` → await `sub.ready` → `fetchChatTurnEvents` catch-up) with `/events?after_seq=N` polling fallback on error.
  2. **Local Docker (`mode === 'poll'`):** reuse the **exact same** `/events?after_seq=N` poller (e.g., 200ms interval)—exercising the production catch-up/fallback path continuously in local dev and Playwright E2E with zero SSE boilerplate and zero threadpool-pinning generators. (If real local push is ever wanted, use FastAPI `async def` + Postgres `LISTEN/NOTIFY` or a standard library like `eventsource-parser`, never sync `time.sleep` DB polling + manual `\n\n` slicing.)
- Replace `waitForFinished`'s `setInterval` with a proper Promise resolved by `deliver()`/`abort` and propagate fallback poll errors to the caller.

---

### 6. [Blocker · Standard Libraries vs Hand-Rolling & File Size >1k] `llm.py` (`1,419 → 1,617` lines) adds 140 lines of manual Bedrock stream reassembly and fake streaming on direct providers

**Where:** `services/api/code/aiorg/llm.py:629–630, 744–745, 806–824, 974–1113`; `services/api/code/aiorg/chat/turn.py:94–102`

- `llm.py` was already past 1,000 lines and grew by another +198 lines to **1,617 lines**.
- `AnthropicProvider.invoke_stream` (`629–630`) and `GeminiProvider.invoke_stream` (`744–745`) are thin no-op wrappers calling `_default_invoke_stream` (blocking `invoke()`), so local dogfooding (`LLM_BACKEND=direct`) does **not** actually stream tokens.
- `BedrockConverseProvider.invoke_stream` (`974–1113`) adds 140 lines of hand-rolled `contentBlockIndex` dict stitching (and line `1047` overwrites `blocks[index]["redacted_content"]` instead of handling chunked/bytes payloads safely).
- `DirectApiRouterProvider.invoke_stream` (`806–824`) manually copies all 9 `LlmRequest` fields (duplicating `invoke()`) instead of using Python stdlib `dataclasses.replace(request, model=model_id)`.
- `turn.py:94–102` duplicates the `getattr(provider, "invoke_stream", None)` fallback from `llm.py:820–824` and reaches across module boundaries into private `llm._default_invoke_stream`.

**Remedy:**
- Decompose `services/api/code/aiorg/llm.py` into a `services/api/code/aiorg/llm/` package (`types.py`, `bedrock.py`, `anthropic.py`, `gemini.py`, `deterministic.py`, `router.py`) while preserving the settled `LlmProvider` seam (`docs/decisions.md`).
- Replace the hand-rolled raw `httpx` JSON/streaming code across providers with standard libraries—either **official SDKs** (`anthropic`, `google-genai`, `boto3` Bedrock) or **`litellm`** (or **Strands Agents / PydanticAI** if ready to replace the bespoke tool loop in `turn.py` as well)—so streaming, tool-call delta reassembly, and reasoning signatures are maintained by an upstream library rather than hand-rolled dicts.
- Use `dataclasses.replace` in `DirectApiRouterProvider` and expose one public `llm.iter_stream(provider, request)` helper (or require `invoke_stream` on the `LlmProvider` protocol).

---

### 7. [Should-Fix · Layering, Query Bloat & Spaghetti] Handler business logic, triple `SELECT` on `POST /turns`, and `store.py` (`287 → 811` lines) sprawl

**Where:** `services/api/code/handlers/chat.py:36–83, 197–264`; `services/api/code/aiorg/chat/store.py:57, 328–428`; `services/api/code/aiorg/chat/events_bus.py:32`; `services/api/code/aiorg/aws_runtime.py:45–52, 96–102, 242–260`

- **Triple `SELECT` on `POST /turns`:** `handlers/chat.py:223` calls `fetch_thread_row`, then `store.py:340` calls `fetch_thread_row` again and discards the result, then `store.py:346` runs a third `SELECT title FROM chat_threads` on the exact same row. And `store.py:377–395` branches into two nearly identical `UPDATE chat_threads` statements instead of `set title = coalesce(%s, title), model = %s, updated_at = now()`.
- **Domain logic leaking into HTTP handler (`handlers/chat.py:197–264`):** `create_chat_turn_route` orchestrates model resolution, `usage_meter.require_allowance`, `create_queued_turn`, `enqueue_chat_turn`, and `build_realtime_subscription` inline—unlike `post_thread_message_route` which delegates to `aiorg.chat`. It also duplicates `ChatMessageBody`/`ChatTurnCreateBody` (extract one shared base model) and duplicates `_optional_deterministic_provider` (`75–83` vs `208–219`).
- **Canonical helper duplication & dead code:** `events_bus.py:32` reimplements `_is_prod_env()` instead of reusing `aiorg.auth.app_env()`. `store.py:57` defines unused `turn_event_dict`.
- **Module decomposition:** `store.py` nearly tripled (`287 → 811` lines); split turn/event persistence into `aiorg/chat/turns_store.py`.
- **`aws_runtime.py` envelope & orphan-sweep smells:** `build_queue_envelope` (`45–52`) has a redundant outer `if` wrapping two inner `if`s and unconditionally injects `agent_run_id: None, nodelet_id: None` onto `chat_turn` envelopes while conditionally omitting `chat_turn_id`/`thread_id` from `agent_run` envelopes. Also, `dispatch_due_work` (`244–259`) re-enqueues every `'queued'` turn older than 30s on every 1-minute tick with no backoff or cap.

---

### 8. [Should-Fix · Frontend Modularity & Near-1k File] `chat-sidebar.tsx` (`850 → 939` lines) packs stream state, event reduction, data fetching, and UI into one monolith

**Where:** `services/ui/code/src/components/chat/chat-sidebar.tsx`

- At **939 lines**, `ChatSidebar` is one feature away from crossing 1,000 lines and mixes thread CRUD, model fetching, `@`-reference state, optimistic rollback, a 75-line inline `handleStreamEvent` switch, turn hydration, cancel lifecycle, and all sidebar JSX.
- The SPA's canonical state/fetching layer is `@tanstack/react-query` (`services/ui/AGENTS.md`), yet `chat-sidebar.tsx` hand-rolls `useState` + `useEffect` + `AbortController` fetching for threads, models, and thread details.

**Remedy:**
- Extract a pure `chatStreamReducer` + `useChatTurnStream` hook (shared by live turns and reload replay from `afterSeq = 0`) and decompose the sidebar into `ChatHeader`, `ChatMessageList`, and `ChatComposer` so `chat-sidebar.tsx` stays under ~300 lines.
- For Cursor-like UX going forward (message editing/branching, rich tool parts, abort/regenerate, streaming markdown), consider adopting **`@ai-sdk/react` (`useChat` with a custom `ChatTransport`)** backed by our `POST /turns` + AppSync Events stream rather than continuing to hand-roll chat state transitions inside React components.

---

### 9. [Should-Fix · Test Suite Sprawl (>1k Lines) & Weak Stop E2E Assertion]

**Where:** `services/api/code/tests/test_chat.py` (`929 → 1,828` lines); `services/api/code/tests/test_devops_aws_runtime.py` (`1,291 → 1,882` lines); `services/ui/code/e2e/mcp-and-chat.spec.ts:660–712`

- Both backend test files blew far past 1,000 lines. Split new tests into `tests/test_chat_turns.py`, `tests/test_chat_events_bus.py`, and `tests/test_llm_streaming.py`.
- The new Playwright Stop test (`mcp-and-chat.spec.ts:660–712`) pauses browser `/events` and `/stream` responses while the local worker runs freely in the background, clicks Stop, releases the responses, and asserts `/get_org_graph|Graph|org/i` is visible. Because the deterministic turn finishes quickly in the worker, this passes even when `/cancel` hits an already-`succeeded` turn and never proves mid-turn cancellation.

---

## Summary of Standard-Library & Architectural Alignment (Cursor-Like Chat on AWS)

| Layer | Keep (Well-Established) | Replace / Simplify (Anti-Hand-Rolling) |
|---|---|---|
| **AWS Async Topology** | API `202` → SQS → 15m `WorkerLambda` → CDK L2 `appsync.EventApi` (`grant_publish`, `PyJWT` HS256) | Fix fail-open authorizer, translate RDS Data API `UniqueViolation` in `rds_data_api.py`, make finalization 1 atomic transaction + `db.after_commit` publish |
| **Realtime Transport** | `aws-amplify/data` (`events.connect` / `channel.subscribe` + `sub.ready`) + `/events?after_seq=N` catch-up/fallback | Delete `GET /turns/{id}/stream` sync DB-polling loop, both hand-rolled SSE parsers, dead `streamChatTurn`, and 50ms `setInterval` busy-wait; coalesce deltas + pool `httpx.Client` in `events_bus.py` |
| **Turn State Model** | Append-only `chat_turn_events` log + finalized `chat_messages` | Delete redundant mutable live-state checkpoint columns on `chat_turns` and `hydrateActiveTurn`; replay from `afterSeq = 0` through one pure reducer |
| **LLM & Agent Loop** | Unified `LlmProvider` seam (`docs/decisions.md`) | Unify sync/async turn loop into one engine (`turn.py` + `worker_turn.py`); split `llm/` package and use official SDKs (`anthropic`, `google-genai`, `boto3`) or `litellm` / Strands Agents instead of hand-rolling multi-provider streaming reassembly |
| **Chat UI State** | Tailwind v4 + shadcn/ui + `@tanstack/react-query` | Decompose `chat-sidebar.tsx` into hooks/subcomponents; use TanStack Query for thread/model queries and evaluate `@ai-sdk/react` (`useChat` + custom transport) as Cursor-like chat features grow |

---

## Author Response & Objections

Agreed on all verified production bugs, transport/state simplifications, and file decompositions above, with three adjustments/objections to the proposed remedies:

1. **Finding #3 — Keep `usage_meter` outside the turn-finalization transaction (Postgres `tenants` deadlock):**
   Combining `chat_messages` / `chat_threads` / final `chat_turn_events` / `complete_chat_turn` into **one** atomic transaction with `db.after_commit` for the final AppSync publish is the right fix for the `409` race and split-brain failure state. Putting `usage_meter.record` inside that same transaction, however, reintroduces a verified `psycopg.errors.DeadlockDetected` on `tenants` observed during local worker testing (`chat_messages` FK acquires `FOR KEY SHARE` on `tenants`, then `apply_tenant_token_delta` upgrades to `FOR UPDATE` on `tenants`, deadlocking under concurrent tenant work). `usage_meter.record` / `record_compute` should run in a separate post-commit connection (or `db.after_commit`), not inside the message-insert transaction.
2. **Findings #6 & #8 — Defer third-party LLM/chat framework swaps (`litellm`, Strands Agents, `@ai-sdk/react`):**
   Decomposing `llm.py` into an `llm/` package, using `dataclasses.replace`, and extracting `useChatTurnStream` + subcomponents from `chat-sidebar.tsx` are in scope and warranted. Introducing `litellm`, Strands Agents, or `@ai-sdk/react` adds unrequested dependencies and conflicts with the settled `LlmProvider` seam and UI stack decisions in `docs/decisions.md`; those should be evaluated separately rather than bundled into this change.
3. **Finding #5 — Removing `GET /turns/{id}/stream` requires updating change docs (`approach.md`, `plan.md`, `change_contract.json`) and bounding `sub.ready`:**
   Replacing local SSE with `/events?after_seq=N` polling (`mode: "poll"`) is a good simplification that exercises the prod catch-up/fallback path locally, provided we update `approach.md`, `plan.md`, and `change_contract.json` accordingly. Also note that `@aws-amplify/api-graphql`'s `EventsSubscription.ready` explicitly documents having no built-in timeout, so awaiting it must race a bounded timeout before falling back to `/events` polling.

---

## Settled Resolution

1. **Objection #1 (Accepted) — Turn finalization atomicity vs. `usage_meter` lock ordering:**
   - Combine `chat_messages` (`assistant` insert), `chat_threads` update, final `chat_turn_events` flush, and `complete_chat_turn` into **one atomic `db.connect()` transaction**, with `db.after_commit` publishing the final `[ui_effects, usage_snapshot, done]` AppSync batch.
   - Run `usage_meter.record` and `usage_meter.record_compute` in a separate post-commit connection (isolated so metering errors log/alert without flipping a completed turn to `'failed'`), avoiding the `FOR KEY SHARE` → `FOR UPDATE` deadlock on `tenants` in `apply_tenant_token_delta`.
2. **Objection #2 (Resolved: Use `LiteLLM` behind `LlmProvider` + `@tanstack/react-query` in UI):**
   - **Backend LLM layer (Finding #6):** Keep `LlmProvider` (`list_models`, `invoke`, `invoke_stream`) and `LocalDeterministicProvider` as AIOrg's environment/metering seam, and replace the hand-rolled `BedrockConverseProvider` / `AnthropicProvider` / `GeminiProvider` HTTP + stream-stitching code with **`litellm`** (`litellm.completion(..., stream=True)` + `litellm.stream_chunk_builder(chunks)`). This deletes ~900 lines of custom message/tool encoders and manual `converse_stream` block/signature reassembly while giving real token streaming in both `LLM_BACKEND=direct` (local Anthropic/Gemini keys) and `LLM_BACKEND=bedrock` (prod AWS IAM).
   - **Frontend chat state (Finding #8):** Decompose `chat-sidebar.tsx` into `useChatTurnStream` (pure event reducer replaying from `afterSeq = 0`) + `ChatHeader` / `ChatMessageList` / `ChatComposer`, and use the already-installed `@tanstack/react-query` for thread/model queries rather than adding `@ai-sdk/react`.
3. **Objection #3 (Accepted: Option 1) — AWS-only transport (`appsync_events` + `mode: "poll"`), 240 KB guard in all environments & bounded `sub.ready`:**
   - Remove `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream`, `mode: "sse"`, and the duplicate hand-rolled SSE parsers in favor of `/events?after_seq=N` polling (`mode: "poll"`) in local dev, and update `approach.md`, `plan.md`, `decision_log.md`, and `change_contract.json` to match.
   - Run `_prepare_event_json()` (the 240 KB AppSync Events payload-size validation/truncation guard) on every emitted event in all environments—even when `APPSYNC_EVENTS_HTTP_DOMAIN` is unset locally—so AppSync payload limits are enforced in local dev and E2E tests.
   - Race `EventsSubscription.ready` against a bounded timeout (e.g., 5s) + `AbortSignal` before running catch-up or falling back to `/events` polling.


