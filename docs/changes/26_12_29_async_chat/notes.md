# Notes — `26_12_29_async_chat`

## Root-Cause Evidence Summary
- Local Docker containers (`aiorg-api-1`, `aiorg-worker-1`, `aiorg-db-1`, `aiorg-ui-1`) had zero chat requests for `"turn off all the nodes"`; the failure occurred in production (`https://app.aiorg.ceptionlabs.ai` → `https://api.aiorg.ceptionlabs.ai`).
- In production:
  - `ApiGatewayHttpApi` (`devops/prod/cdk/stacks/aiorg_stack.py:973-1002`) has a hard 30-second timeout and does not support response streaming.
  - `Mangum(app, lifespan="off")` (`services/api/code/lambda_handlers.py:46-60`) buffers `StreamingResponse` in memory.
  - In `services/api/code/aiorg/chat/turn.py`, `CHAT_TURN_BUDGET_SECONDS=24` is only checked *between* tool-loop iterations when `iteration > 0`. A single iteration that emits 30–40 `mutate_agent` tool calls (each running SME graph impact evaluation + RDS Data API queries) exceeds 30 seconds, causing API Gateway to return a raw `504 Gateway Timeout` without `Access-Control-Allow-Origin` headers, which the browser surfaces as `TypeError: Failed to fetch`.

## CloudFormation Dependency Topology
- `ChatEventsAuthLambda` (`aiorg-chat-events-auth-lambda`, `:live` alias) is defined before `ChatEventsApi` (`AWS::AppSync::Api`) and does not need `APPSYNC_EVENTS_HTTP_DOMAIN`.
- `ChatEventsApi` (`aiorg-prod-chat-events`) and `ChatEventsNamespace` (`chat`) reference `ChatEventsAuthLambda:live` for `AWS_LAMBDA` auth and enable `AWS_IAM` auth for `appsync:EventPublish`.
- `ApiLambda` and `WorkerLambda` receive `APPSYNC_EVENTS_HTTP_DOMAIN = chat_events_api.attr_dns_http` and `APPSYNC_EVENTS_REALTIME_DOMAIN = chat_events_api.attr_dns_realtime`.
- This guarantees a strictly acyclic CloudFormation graph (`ChatEventsAuthLambda -> ChatEventsApi -> ApiLambda / WorkerLambda`).

## Build & Verification Findings
- **Local worker `specialist_agents` mount:** Added `./api/code/specialist_agents:/app/shared/specialist_agents` to `services/docker-compose.dev.yml` (and declared in `change_contract.json`) so local worker turns can run SME graph impact evaluation with full prod parity.
- **Milestones 5 & 6 Remediation (Thermo-Nuclear Code Review):**
  1. **Single source of truth (`chat_turn_events`) & store split:** Dropped the 6 duplicate mutable checkpoint columns from `chat_turns` (`015_async_chat_turns.sql`) and split `store.py` (`332` lines) + `turns_store.py` (`392` lines) with single-statement multi-row `append_turn_events`.
  2. **Unified `_run_turn_loop`, tool-preamble fix & atomic finalization:** Unified `stream_chat_turn` and `execute_queued_chat_turn` in `turn.py` (`746` lines), buffered per-iteration text until `resp.tool_calls` is known so tool-preamble text emits `thinking_delta` (never `text_delta`), committed `finalize_chat_turn_atomic` in one transaction with `db.after_commit` publishing `[ui_effects, usage_snapshot, done]`, and ran `usage_meter.record` / `record_compute` in a separate post-commit transaction to avoid `tenants` `FOR KEY SHARE` -> `FOR UPDATE` deadlocks.
  3. **AWS boundary & transport hardening:** Translated SQLSTATE `23505` / unique-constraint errors to `psycopg.errors.UniqueViolation` in `RdsDataApiConnection._execute`; published terminal AppSync events on queued cancel and stale-turn failure; hardened `appsync_authorizer_handler` to call `assert_prod_runtime_config()` and fail closed on empty/missing `operation`; deleted `/turns/{id}/stream` and `mode: "sse"` in favor of `appsync_events` + `mode: "poll"`; decomposed `ChatSidebar` (`396` lines) into `use-chat-turn-stream.ts` (`299` lines), `chat-header.tsx` (`163` lines), `chat-message-list.tsx` (`177` lines), and `chat-composer.tsx` (`141` lines); and split test files so every file in the change is strictly `<1,000` lines.
- **Milestone 7 Architecture Review & Build (`D7` — Remove `LiteLLM` & Coalesce Token Deltas):**
  - Folded `litellm_removal_plan.md` into `plan.md` as **Milestone 7** (**Task 7.1 `Impl Delegee`** and **Task 7.2 `Test Delegee`**) after resolving F1–F4 in `arch_review.md`.
  - Replaced `services/api/code/aiorg/llm/litellm_provider.py` (`570` lines) with `services/api/code/aiorg/llm/providers.py` (`542` lines) using direct `boto3` `converse_stream` block accumulation (`contentBlockStart` + `contentBlockDelta`), trimmed `deterministic.py` from `580` to `355` lines, coalesced adjacent `thinking_delta`/`text_delta` chunks into a single `pending_events` buffer across the 120ms window in `turn.py` (`753` lines), removed `litellm` from `services/api/requirements.txt`, `services/worker/requirements.txt`, and `devops/prod/cdk/stacks/lambda_bundling.py`, and verified 102 backend tests + 58 CDK tests pass with all files `<1,000` lines.
