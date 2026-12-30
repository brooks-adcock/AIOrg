# Change PRD — Decoupled Async Chat Worker + AWS AppSync Events Streaming (`26_12_29_async_chat`)

## 1. Problem & Goal

In production (`https://app.aiorg.ceptionlabs.ai` → `https://api.aiorg.ceptionlabs.ai`), in-app chat turns execute synchronously inside `ApiLambda` (`services/api/code/lambda_handlers.py:46-60`) behind `ApiGatewayHttpApi` (`devops/prod/cdk/stacks/aiorg_stack.py:973-1002`). This architecture has three compounding defects that surface to users as `"TypeError: Failed to fetch"` on multi-step requests such as `"turn off all the nodes"`:

1. **Hard 30-second API Gateway HTTP API ceiling + non-CORS `504`:** API Gateway HTTP API (`v2`, `AWS_PROXY` payload `2.0`) enforces a non-configurable 30-second integration timeout. When a turn exceeds 30 seconds, API Gateway terminates the request and returns `504 Gateway Timeout` directly from the gateway without FastAPI `CORSMiddleware`'s `Access-Control-Allow-Origin` header. The browser blocks the cross-origin response and rejects `fetch()` with `TypeError: Failed to fetch`.
2. **No true response streaming through `Mangum` + API Gateway HTTP API:** `Mangum(app, lifespan="off")` buffers the entire `StreamingResponse` body in memory before returning a single JSON proxy payload, and synchronous `invoke()` buffers the full LLM response before emitting tokens. Users see zero incremental progress until the entire multi-tool loop completes.
3. **Unbounded single-iteration tool batches:** In `services/api/code/aiorg/chat/turn.py`, `CHAT_TURN_BUDGET_SECONDS=24` is only checked *between* tool-loop iterations when `iteration > 0`. When a single LLM response requests 30–40 `mutate_agent` tool calls (each running SME graph impact evaluation and RDS Data API round-trips), iteration 1 runs well past 30 seconds without ever reaching the budget check.

**Goal:** Replace synchronous in-request chat turn execution with **Recipe 2 (Decoupled Async Worker + Managed WebSockets via AWS AppSync Events)** built strictly on established AWS SDKs, libraries, and CDK constructs (direct `boto3` `converse` + `converse_stream`, `PyJWT`, `aws-amplify/data`, `@tanstack/react-query`, CDK L2 `appsync.EventApi` — zero `LiteLLM` bloat, hand-rolled tokens, WebSocket framing, local-only SSE shims, or L1 CloudFormation boilerplate):
- Starting a chat turn from the UI (`POST /v1/chat/threads/{thread_id}/turns`) validates auth, thread ownership, model, single-active-turn guard, and usage allowance, persists the user message and a `chat_turns` record, enqueues a `kind="chat_turn"` SQS job onto `aiorg-prod-agent-runs`, and returns `202 Accepted` in `<500ms`.
- `WorkerLambda` (15-minute timeout, 1024 MB) executes a single shared `_run_turn_loop` generator over `LlmProvider.invoke_stream` (backed by direct **`boto3`** `converse_stream` block reassembly in `BedrockConverseProvider` and `_default_invoke_stream` for `AnthropicProvider`, `GeminiProvider`, and `LocalDeterministicProvider`), coalesces adjacent token deltas within each 120ms flush window, persists ordered turn events in Postgres (`chat_turn_events` as the single source of truth for replay/catch-up), and publishes real-time events over **AWS AppSync Events** WebSockets (`/chat/{tenant_id}/{thread_id}`).
- The SPA (`services/ui`) subscribes via **`aws-amplify/data`** (`events.connect` / `channel.subscribe`) in production (`realtime.mode === "appsync_events"`) and shares a single **`/events?after_seq=N`** polling transport (`realtime.mode === "poll"` in local dev and catch-up/fallback in prod) with mid-turn cooperative **Stop / Cancel**.

---

## 2. User Experience & Functional Requirements

### 2.1 Fast Turn Acceptance (`202 Accepted`)
- Sending a message in the docked chat sidebar (`services/ui/code/src/components/chat/chat-sidebar.tsx`) calls `POST /v1/chat/threads/{thread_id}/turns`.
- The API validates:
  1. Caller authentication (`get_auth_context`, which enforces `403` on `read_only` PAT/OAuth tokens for `POST`) and thread ownership (`404` if thread does not exist or belongs to another user/tenant).
  2. Model validity (`400` if unsupported) and non-blank message content (`400`).
  3. No other `'queued'` or `'running'` turn is currently active on the same thread (`409 Conflict`, including under Aurora RDS Data API unique-constraint violations).
  4. Tenant billing/usage allowance via `usage_meter.require_allowance(conn, tenant_id)` (`402 Payment Required` before inserting any message or turn row).
- The API atomically inserts the `'user'` `chat_messages` row and a `'queued'` `chat_turns` row (capturing a complete `AuthContext` snapshot), updates `chat_threads.title` (truncating consistently via `TITLE_MAX_LEN = 80` if `'New chat'`) and `updated_at`, dispatches a `kind="chat_turn"` SQS envelope when `AGENT_RUNS_QUEUE_URL` is configured, and returns `202 Accepted` with the created `turn`, `user_message`, and `realtime` channel credentials.

### 2.2 Real-Time Streaming via AWS AppSync Events + Single-Source-of-Truth `chat_turn_events` Log
- During turn execution in `WorkerLambda` (prod) or the local `worker` container (dev), the worker emits ordered events preserving the `ChatStreamEvent` contract plus monotonically increasing per-turn `seq` (`1, 2, ...`) and `turn_id`:
  - `thinking_delta` (`{"type": "thinking_delta", "seq": N, "turn_id": "...", "text": "..."}`)
  - `tool_call_start` (`{"type": "tool_call_start", "seq": N, "turn_id": "...", "tool_call_id": "...", "name": "...", "arguments": {...}}`)
  - `tool_call_result` (`{"type": "tool_call_result", "seq": N, "turn_id": "...", "tool_call_id": "...", "name": "...", "ok": true|false, "summary": "..."}`)
  - `ui_card` (`{"type": "ui_card", "seq": N, "turn_id": "...", "card": {...}}`)
  - `text_delta` (`{"type": "text_delta", "seq": N, "turn_id": "...", "text": "..."}`)
  - `ui_effects` (`{"type": "ui_effects", "seq": N, "turn_id": "...", "effects": {...}}`)
  - `usage_snapshot` (`{"type": "usage_snapshot", "seq": N, "turn_id": "...", "usage": {...}}`)
  - `done` (`{"type": "done", "seq": N, "turn_id": "...", "status": "succeeded" | "cancelled", "message": {...}, "thread": {...}, "ui_effects": {...}, "usage": {...}}`)
  - `error` (`{"type": "error", "seq": N, "turn_id": "...", "detail": "...", "message": {...}}`)
- **Tool-preamble discipline:** Text buffered during an LLM turn that ends with tool calls (`resp.tool_calls` non-empty) is emitted as `thinking_delta` (never leaked into `text_delta` before tool execution); only final-answer iterations without tool calls stream `text_delta`.
- **Single source of truth (`chat_turn_events`) & 120ms delta coalescing:** `chat_turns` stores only turn metadata, lifecycle state, and `last_seq` (no duplicate mutable checkpoint columns). Every event is:
  1. Validated/compacted through `_prepare_event_json` (<240 KB AppSync payload guard in **all** environments, preserving a valid `ChatMessage` schema on oversized `done.message` by compacting `tool_calls`/`ui_cards` rather than replacing `message` with `{"_truncated": True}`).
  2. Coalesced (~120ms for adjacent `thinking_delta` or `text_delta` chunks into a single `seq` entry in `pending_events`; immediate flush on tool boundaries, UI cards, and terminal states) into a single multi-row `INSERT INTO chat_turn_events` + `last_seq` update and published as a 5-event batch over a persistent `httpx.Client` to AWS AppSync Events (`POST https://<APPSYNC_EVENTS_HTTP_DOMAIN>/event` with SigV4 `appsync:EventPublish`).
  3. Finalized atomically: `chat_messages` insert + `chat_threads` update + final `chat_turn_events` flush + `complete_chat_turn` commit in **one** transaction before `db.after_commit` publishes `done` to AppSync, with `usage_meter.record` / `record_compute` running in a separate post-commit transaction so `tenants` `FOR KEY SHARE` -> `FOR UPDATE` lock upgrades never deadlock concurrent turns.

### 2.3 Multi-Tool Turn Execution Without 30-Second Timeout
- `WorkerLambda` has a 15-minute (`900s`) timeout. Multi-step operations such as `"turn off all the nodes"` (30–40 `mutate_agent` calls with SME impact checks) run to completion without hitting API Gateway's 30-second limit.
- `MAX_WORKER_TOOL_ITERATIONS` is raised to `25` for worker-executed turns, and the 24-second `CHAT_TURN_BUDGET_SECONDS` cutoff applies only to synchronous `/messages`; async worker turns are bounded by `CHAT_WORKER_TURN_BUDGET_SECONDS` (default `780` seconds, leaving a 2-minute buffer before Lambda's 900s hard timeout).

### 2.4 Mid-Turn Cooperative Cancellation ("Stop" Button)
- While a turn is in `'queued'` or `'running'` state, the chat composer renders a **Stop** button (`data-testid="chat-stop-btn"`).
- Clicking **Stop** calls `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel`:
  - If the turn is still `'queued'`, the API immediately transitions it to `'cancelled'`, appends a terminal `done` (`status: "cancelled"`) event to `chat_turn_events`, **publishes that `done` event to AppSync Events**, and returns the terminal turn (`status: "cancelled"`), which the UI handles immediately without waiting on WebSocket delivery.
  - If the turn is `'running'`, `cancel_requested = true` is set; the worker checks `cancel_requested` before each LLM invocation and before each tool call inside a multi-tool batch, halts further calls, atomically persists the partial assistant message + `done` (`status: "cancelled"`), and records usage incurred so far.

### 2.5 Reconnect, Tab Refresh & AWS-Shaped Local Dev Parity (`appsync_events` + `poll`)
- `GET /v1/chat/threads/{thread_id}` includes `active_turn` (and its `realtime` connection metadata) whenever the thread has a `'queued'` or `'running'` turn.
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=N` returns all persisted events with `seq > N` plus current turn status, serving as:
  1. Gapless replay from `after_seq=0` on mid-turn page reload (rebuilding thinking, tool calls, UI cards, and streamed text from `chat_turn_events`).
  2. Catch-up and short-poll fallback in production (`realtime.mode === "appsync_events"`).
  3. The primary transport in local Docker (`realtime.mode === "poll"` when `APPSYNC_EVENTS_HTTP_DOMAIN` is unset), eliminating any local-only `/turns/{id}/stream` SSE shim.
- Existing `POST /v1/chat/threads/{thread_id}/messages` (`stream: false` and `stream: true`) remains intact and backward-compatible (`docs/devops_plan.md` §7.5), sharing the same `_run_turn_loop` core.

---

## 3. Non-Goals

- Changing the 12 MCP tools, SME gate logic (`solid`/`good`/`neutral`/`worried`/`terrified`), or `POST /v1/chat/threads/{thread_id}/confirm-draft` semantics.
- Replacing API Gateway HTTP API for regular REST or `/mcp` endpoints.
- Introducing a third-party WebSocket broker (Pusher, Ably, Socket.IO) or self-hosted WebSocket containers in AWS.
- Modifying agent node background execution (`kind="agent_run"` on `aiorg-prod-agent-runs`), other than sharing the SQS queue envelope dispatcher cleanly.

---

## 4. Acceptance Criteria

1. **Fast `202 Accepted` turn creation:** `POST /v1/chat/threads/{thread_id}/turns` persists the user message and `chat_turns` row, enqueues `kind="chat_turn"` when `AGENT_RUNS_QUEUE_URL` is set, and returns `202` with `turn` + `realtime` metadata; returns `404` on cross-user/cross-tenant access, `409` when another turn is active on the thread (including via RDS Data API `UniqueViolation` translation), and `402` when usage allowance is exhausted.
2. **Unified streaming turn loop & direct `boto3` Converse streaming:** A single `_run_turn_loop` powers both `/messages` and `execute_queued_chat_turn` over `LlmProvider.invoke_stream` (backed by direct `boto3` `converse_stream` in `aiorg/llm/providers.py` with zero `litellm` dependency), never leaks tool-preamble text into `text_delta`, preserves Bedrock `reasoningContent` (`text`, `signature`, `redactedContent`) across iterations, coalesces adjacent token deltas within each 120ms flush window, and completes multi-tool batch turns without timing out at 30 seconds.
3. **AppSync Events security & channel isolation:** `appsync_authorizer_handler` runs `assert_prod_runtime_config()`, validates `PyJWT` HS256 channel tokens (failing closed if `CHAT_EVENTS_SIGNING_SECRET` is unset in prod or if `requestContext.operation` is missing/unknown), enforces expiration, rejects `EVENT_PUBLISH`, and restricts `EVENT_SUBSCRIBE` strictly to `/chat/{tenant_id}/{thread_id}`.
4. **Atomic finalization, mid-turn cancellation & orphan safety:** Turn completion commits `chat_messages`, `chat_threads`, final `chat_turn_events`, and `complete_chat_turn` in one transaction before publishing `done` via `db.after_commit` (with `usage_meter` in a separate post-commit transaction); cancelling a `'queued'` turn or failing stale `'running'` turns past 16 minutes publishes terminal AppSync events so clients never hang.
5. **UI live streaming, replay & E2E verification:** `ChatSidebar` (`<400` lines, using `@tanstack/react-query` + `useChatTurnStream` + `ChatHeader`/`ChatMessageList`/`ChatComposer`) streams turns via `aws-amplify/data` (`realtime.mode === "appsync_events"`) and `/events?after_seq=N` (`realtime.mode === "poll"` and catch-up/fallback), replays `after_seq=0` across reloads without dropping tokens, supports mid-turn Stop, and passes all backend pytest suites, CDK synth tests, UI Vitest/lint/build checks, and Playwright E2E chat tests with every file `<1,000` lines.
