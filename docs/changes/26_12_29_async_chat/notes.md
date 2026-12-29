# Notes — `26_12_29_async_chat`

## Root-Cause Evidence Summary
- Local Docker containers (`aiorg-api-1`, `aiorg-worker-1`, `aiorg-db-1`, `aiorg-ui-1`) had zero chat requests for `"turn off all the nodes"`; the failure occurred in production (`https://app.aiorg.ceptionlabs.ai` → `https://api.aiorg.ceptionlabs.ai`).
- In production:
  - `ApiGatewayHttpApi` (`devops/prod/cdk/stacks/aiorg_stack.py:973-1002`) has a hard 30-second timeout and does not support response streaming.
  - `Mangum(app, lifespan="off")` (`services/api/code/lambda_handlers.py:46-60`) buffers `StreamingResponse` in memory.
  - In `services/api/code/aiorg/chat/turn.py:352-357`, `CHAT_TURN_BUDGET_SECONDS=24` is only checked *between* tool-loop iterations when `iteration > 0`. A single iteration that emits 30–40 `mutate_agent` tool calls (each running SME graph impact evaluation + RDS Data API queries) exceeds 30 seconds, causing API Gateway to return a raw `504 Gateway Timeout` without `Access-Control-Allow-Origin` headers, which the browser surfaces as `TypeError: Failed to fetch`.

## CloudFormation Dependency Topology
- `ChatEventsAuthLambda` (`aiorg-chat-events-auth-lambda`, `:live` alias) is defined before `ChatEventsApi` (`AWS::AppSync::Api`) and does not need `APPSYNC_EVENTS_HTTP_DOMAIN`.
- `ChatEventsApi` (`aiorg-prod-chat-events`) and `ChatEventsNamespace` (`chat`) reference `ChatEventsAuthLambda:live` for `AWS_LAMBDA` auth and enable `AWS_IAM` auth for `appsync:EventPublish`.
- `ApiLambda` and `WorkerLambda` receive `APPSYNC_EVENTS_HTTP_DOMAIN = chat_events_api.attr_dns_http` and `APPSYNC_EVENTS_REALTIME_DOMAIN = chat_events_api.attr_dns_realtime`.
- This guarantees a strictly acyclic CloudFormation graph (`ChatEventsAuthLambda -> ChatEventsApi -> ApiLambda / WorkerLambda`).

## Build & Verification Findings
- **Local worker `specialist_agents` mount:** Added `./api/code/specialist_agents:/app/shared/specialist_agents` to `services/docker-compose.dev.yml` (and declared in `change_contract.json`) so local worker turns can run SME graph impact evaluation with full prod parity.
- **Postgres `tenants` lock ordering:** Separated `usage_meter.record` / `record_compute` into its own DB transaction after message/thread persistence in `execute_queued_chat_turn` (`services/api/code/aiorg/chat/turn.py`), preventing `FOR KEY SHARE` -> `FOR UPDATE` deadlocks on `tenants` during concurrent turn completion.
- **Terminal `done` event atomicity & dedup safety:** Emitted `ui_effects`, `usage_snapshot`, and `done` (flushed to `chat_turn_events`) *before* calling `complete_chat_turn` (`status='succeeded'|'cancelled'`), and omitted `seq` on synthetic terminal fallbacks in `services/ui/code/src/components/chat/chat-api.ts` so `seenSeqs` deduplication can never drop a synthetic `done`/`error` frame.
- **PL/pgSQL `fail_stale_chat_turns`:** Used `ON CONFLICT ON CONSTRAINT chat_turn_events_pkey DO NOTHING` in `015_async_chat_turns.sql` to avoid PL/pgSQL `RETURNS TABLE` `turn_id` column ambiguity.
- **UI Vitest scope:** Configured `"test": "vitest run src"` in `services/ui/code/package.json` so Vitest runs only unit tests under `src/` and does not collect Playwright specs under `e2e/`.

