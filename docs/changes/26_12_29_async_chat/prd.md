# Change PRD — Decoupled Async Chat Worker + AWS AppSync Events Streaming (`26_12_29_async_chat`)

## 1. Problem & Goal

In production (`https://app.aiorg.ceptionlabs.ai` → `https://api.aiorg.ceptionlabs.ai`), in-app chat turns execute synchronously inside `ApiLambda` (`services/api/code/lambda_handlers.py:46-60`) behind `ApiGatewayHttpApi` (`devops/prod/cdk/stacks/aiorg_stack.py:973-1002`). This architecture has three compounding defects that surface to users as `"TypeError: Failed to fetch"` on multi-step requests such as `"turn off all the nodes"`:

1. **Hard 30-second API Gateway HTTP API ceiling + non-CORS `504`:** API Gateway HTTP API (`v2`, `AWS_PROXY` payload `2.0`) enforces a non-configurable 30-second integration timeout. When a turn exceeds 30 seconds, API Gateway terminates the request and returns `504 Gateway Timeout` directly from the gateway without FastAPI `CORSMiddleware`'s `Access-Control-Allow-Origin` header. The browser blocks the cross-origin response and rejects `fetch()` with `TypeError: Failed to fetch`.
2. **No true response streaming through `Mangum` + API Gateway HTTP API:** `Mangum(app, lifespan="off")` buffers the entire `StreamingResponse` body in memory before returning a single JSON proxy payload, and `BedrockConverseProvider.invoke()` (`services/api/code/aiorg/llm.py:818`) calls synchronous `converse()` rather than `converse_stream()`. Users see zero incremental progress until the entire multi-tool loop completes.
3. **Unbounded single-iteration tool batches:** In `services/api/code/aiorg/chat/turn.py:352-357`, `CHAT_TURN_BUDGET_SECONDS=24` is only checked *between* tool-loop iterations when `iteration > 0`. When a single LLM response requests 30–40 `mutate_agent` tool calls (each running SME graph impact evaluation and RDS Data API round-trips), iteration 1 runs well past 30 seconds without ever reaching the budget check.

**Goal:** Replace synchronous in-request chat turn execution with **Recipe 2 (Decoupled Async Worker + Managed WebSockets via AWS AppSync Events)** built strictly on established libraries and CDK constructs (no hand-rolled tokens, WebSocket protocols, or L1 CloudFormation boilerplate):
- Starting a chat turn from the UI (`POST /v1/chat/threads/{thread_id}/turns`) validates auth, thread ownership, model, single-active-turn guard, and usage allowance, persists the user message and a `chat_turns` record, enqueues a `kind="chat_turn"` SQS job onto `aiorg-prod-agent-runs`, and returns `202 Accepted` in `<500ms`.
- `WorkerLambda` (15-minute timeout, 1024 MB) executes the multi-iteration LLM + 12-tool MCP loop using streaming model output (`converse_stream` on Bedrock preserving full `reasoningContent` + `signature`), persists ordered turn events in Postgres (`chat_turn_events`), and publishes real-time events over **AWS AppSync Events** WebSockets (`/chat/{tenant_id}/{thread_id}`).
- The SPA (`services/ui`) subscribes via the official **`aws-amplify`** (`aws-amplify/data` `events.connect` / `channel.subscribe`) client in production (with `after_seq` catch-up / polling fallback in prod and SSE fallback in local Docker) and supports mid-turn cooperative **Stop / Cancel**.

---

## 2. User Experience & Functional Requirements

### 2.1 Fast Turn Acceptance (`202 Accepted`)
- Sending a message in the docked chat sidebar (`services/ui/code/src/components/chat/chat-sidebar.tsx`) calls `POST /v1/chat/threads/{thread_id}/turns`.
- The API validates:
  1. Caller authentication (`get_auth_context`, which enforces `403` on `read_only` PAT/OAuth tokens for `POST`) and thread ownership (`404` if thread does not exist or belongs to another user/tenant).
  2. Model validity (`400` if unsupported) and non-blank message content (`400`).
  3. No other `'queued'` or `'running'` turn is currently active on the same thread (`409 Conflict`).
  4. Tenant billing/usage allowance via `usage_meter.require_allowance(conn, tenant_id)` (`402 Payment Required` before inserting any message or turn row).
- The API atomically inserts the `'user'` `chat_messages` row and a `'queued'` `chat_turns` row (capturing a complete `AuthContext` snapshot), updates `chat_threads.title` (if `'New chat'`) and `updated_at`, dispatches a `kind="chat_turn"` SQS envelope when `AGENT_RUNS_QUEUE_URL` is configured, and returns `202 Accepted` with the created `turn`, `user_message`, and `realtime` channel credentials.

### 2.2 Real-Time Streaming via AWS AppSync Events + Durable Event Log
- During turn execution in `WorkerLambda` (prod) or the local `worker` container (dev), the worker emits ordered events preserving the existing `ChatStreamEvent` contract plus monotonically increasing per-turn `seq` (`1, 2, ...`) and `turn_id`:
  - `thinking_delta` (`{"type": "thinking_delta", "seq": N, "turn_id": "...", "text": "..."}`)
  - `tool_call_start` (`{"type": "tool_call_start", "seq": N, "turn_id": "...", "tool_call_id": "...", "name": "...", "arguments": {...}}`)
  - `tool_call_result` (`{"type": "tool_call_result", "seq": N, "turn_id": "...", "tool_call_id": "...", "name": "...", "ok": true|false, "summary": "..."}`)
  - `ui_card` (`{"type": "ui_card", "seq": N, "turn_id": "...", "card": {...}}`)
  - `text_delta` (`{"type": "text_delta", "seq": N, "turn_id": "...", "text": "..."}`)
  - `ui_effects` (`{"type": "ui_effects", "seq": N, "turn_id": "...", "effects": {...}}`)
  - `usage_snapshot` (`{"type": "usage_snapshot", "seq": N, "turn_id": "...", "usage": {...}}`)
  - `done` (`{"type": "done", "seq": N, "turn_id": "...", "status": "succeeded" | "cancelled", "message": {...}, "thread": {...}, "ui_effects": {...}, "usage": {...}}`)
  - `error` (`{"type": "error", "seq": N, "turn_id": "...", "detail": "...", "message": {...}}`)
- Every event is both:
  1. **Published immediately to AWS AppSync Events** (`POST https://<APPSYNC_EVENTS_HTTP_DOMAIN>/event` with SigV4 `appsync:EventPublish` on channel `/chat/{tenant_id}/{thread_id}`, staying below AppSync's 240 KB per-event limit) when `APPSYNC_EVENTS_HTTP_DOMAIN` is configured.
  2. **Checkpointed to `chat_turn_events` and `chat_turns` in Postgres** (coalescing rapid token deltas into ~100–150ms batches to minimize RDS Data API round-trips while flushing immediately on tool boundaries, UI cards, and terminal states).

### 2.3 Multi-Tool Turn Execution Without 30-Second Timeout
- `WorkerLambda` has a 15-minute (`900s`) timeout. Multi-step operations such as `"turn off all the nodes"` (30–40 `mutate_agent` calls with SME impact checks) run to completion without hitting API Gateway's 30-second limit.
- `MAX_WORKER_TOOL_ITERATIONS` is raised to `25` for worker-executed turns, and the 24-second `CHAT_TURN_BUDGET_SECONDS` cutoff applies only to synchronous `/messages`; async worker turns are bounded by `CHAT_WORKER_TURN_BUDGET_SECONDS` (default `780` seconds, leaving a 2-minute buffer before Lambda's 900s hard timeout).

### 2.4 Mid-Turn Cooperative Cancellation ("Stop" Button)
- While a turn is in `'queued'` or `'running'` state, the chat composer renders a **Stop** button (`data-testid="chat-stop-btn"`).
- Clicking **Stop** calls `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel`, which sets `cancel_requested = true` (and immediately transitions `'queued'` turns to `'cancelled'`).
- The worker checks `cancel_requested` before each LLM invocation and before each tool call inside a multi-tool batch. When cancellation is detected, the worker halts further tool/LLM calls, persists the partial assistant message (preserving already-completed tool calls and partial text), records token/compute usage incurred so far, and emits a terminal `done` event with `status: "cancelled"`.

### 2.5 Reconnect, Tab Refresh & Local Dev Parity
- `GET /v1/chat/threads/{thread_id}` includes `active_turn` (and its `realtime` connection metadata) whenever the thread has a `'queued'` or `'running'` turn.
- `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/events?after_seq=N` returns all persisted events with `seq > N` plus current turn status, enabling:
  1. Gapless catch-up and short-poll fallback in production if events are emitted before the browser finishes subscribing over AppSync Events or if WebSocket disconnects.
  2. Full streaming parity in local Docker (`./dev_start.sh`) where AppSync Events is not present, via `GET /v1/chat/threads/{thread_id}/turns/{turn_id}/stream?after_seq=N` (and `/events?after_seq=N` catch-up).
- Existing `POST /v1/chat/threads/{thread_id}/messages` (`stream: false` and `stream: true`) remains intact and backward-compatible (`docs/devops_plan.md` §7.5).

---

## 3. Non-Goals

- Changing the 12 MCP tools, SME gate logic (`solid`/`good`/`neutral`/`worried`/`terrified`), or `POST /v1/chat/threads/{thread_id}/confirm-draft` semantics.
- Replacing API Gateway HTTP API for regular REST or `/mcp` endpoints.
- Introducing a third-party WebSocket broker (Pusher, Ably, Socket.IO) or self-hosted WebSocket containers in AWS.
- Modifying agent node background execution (`kind="agent_run"` on `aiorg-prod-agent-runs`), other than sharing the SQS queue envelope dispatcher cleanly.

---

## 4. Acceptance Criteria

1. **Fast `202 Accepted` turn creation:** `POST /v1/chat/threads/{thread_id}/turns` persists the user message and `chat_turns` row, enqueues `kind="chat_turn"` when `AGENT_RUNS_QUEUE_URL` is set, and returns `202` with `turn` + `realtime` metadata; returns `404` on cross-user/cross-tenant access, `409` when another turn is active on the thread, and `402` when usage allowance is exhausted.
2. **Async worker execution & multi-tool completion:** Worker claims `'queued'` turns (via SQS `kind="chat_turn"` or local `claim_ready_chat_turns` polling), streams canonical `ChatStreamEvent` frames (`thinking_delta`, `tool_call_start`, `tool_call_result`, `ui_card`, `text_delta`, `ui_effects`, `usage_snapshot`, `done`) with monotonic `seq`, preserves Bedrock `reasoningContent.signature` across iterations, and completes multi-tool batch turns without timing out at 30 seconds.
3. **AppSync Events security & channel isolation:** `appsync_authorizer_handler` validates `PyJWT` HS256 channel tokens (failing closed if `CHAT_EVENTS_SIGNING_SECRET` is unset in prod), enforces expiration, rejects `EVENT_PUBLISH`, and restricts `EVENT_SUBSCRIBE` strictly to the token's `/chat/{tenant_id}/{thread_id}` channel using Event API's `requestContext.operation` and `handlerContext`.
4. **Mid-turn cancellation & orphan safety:** `POST /v1/chat/threads/{thread_id}/turns/{turn_id}/cancel` stops an active turn between tool calls or LLM iterations, persists partial assistant output, and transitions the turn to `'cancelled'`; stale `'running'` turns past 16 minutes are marked `'failed'` with a terminal `error` event (never re-run).
5. **UI live streaming, catch-up & E2E verification:** `ChatSidebar` streams turns via `aws-amplify/data` (`events.connect` / `channel.subscribe`) when `realtime.mode === "appsync_events"` with `after_seq` catch-up and `/events` polling fallback in prod (and `/stream` SSE in local dev), deduplicates by `seq`, resumes `active_turn` across reload, supports the Stop button, and passes all backend pytest suites, CDK synth tests, UI Vitest/build checks, and Playwright E2E chat tests.
