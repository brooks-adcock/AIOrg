# Change Distillation — `26_12_29_async_chat`

Distilled from `docs/prd/`, `docs/architecture/`, `docs/changes/`, `docs/decisions.md`, and `docs/devops_plan.md` for transitioning the in-app Cursor-style chat flow (`POST /v1/chat/threads/{id}/messages`) to Recipe 2:
- Decoupled async chat turn execution (persisted turn + user message, SQS enqueue, durable turn state + Worker Lambda execution, cooperative mid-turn cancellation, and tab-refresh / reconnect recovery).
- Real-time token & tool event push via AWS AppSync Events in production (serverless WebSocket Event API with Auth0 / Lambda channel authorization and IAM HTTP publish from Worker Lambda) plus local dev parity on `:8888` / `:3000` with `AUTH_MODE=dev_bypass` and `AUTH_MODE=auth0`.
- Real token streaming from Bedrock (`converse_stream`) and local providers (`AnthropicProvider`, `GeminiProvider`, `LocalDeterministicProvider`).

---

## 1. Existing Chat Architecture, Endpoints, Data Model & Event Contract

### A. Product & UI Architecture
- **Docked Right-Sidebar Assistant (`ChatSidebar`):**
  - Rendered as a persistent full-height column (`w-[var(--chat-sidebar-width)]`, `24rem`, `border-l`, `bg-sidebar`) in `services/ui/code/src/components/app-shell.tsx` (`rightSidebar` slot) and `services/ui/code/src/components/chat/chat-sidebar.tsx`, toggled from the header (`data-testid="chat-toggle-btn"`) or `⌘J` (`docs/architecture/ui_framework.md` §Token groups & §Canonical patterns; `docs/prd/prd.md` §AIOrg Assistant; `docs/prd/mcp.md` §In-app AIOrg Assistant).
  - **Coexistence with `NodeDrawer`:** When both `NodeDrawer` and `ChatSidebar` are open, `NodeDrawer` renders non-modally (`modal={false}`, `showOverlay={false}`, `top-14 h-[calc(100dvh-3.5rem)]`) shifted left by `right-[var(--chat-sidebar-width)]` so the graph, drawer, and chat remain simultaneously interactive without focus trapping (`docs/architecture/ui_framework.md` §Canonical patterns; `docs/decisions.md` lines 97–101).
  - **Shared 12-Tool MCP Dispatcher:** In-app chat orchestration (`services/api/code/aiorg/chat.py`, `services/api/code/handlers/chat.py`) invokes the exact same in-process Python tool catalog (`services/api/code/aiorg/mcp_tools.py`: 6 read tools `get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report` and 6 write/governance tools `mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`) as `/mcp`, never via HTTP loopback (`docs/prd/mcp.md` §Server & execution boundary & §12-tool composable catalog; `docs/architecture/api_contract.md` §3.9).
  - **UI Context & Live Cache Sync:** Each chat turn request passes `ui_context` (`active_view`, `selected_node_id`, `selected_node_type`), and assistant `ui_effects` (`invalidate_keys`, `navigate`) invalidate TanStack Query caches (including `['graph']`, `['flags']`, CRM, and open `NodeDrawer` via `drawerRefreshNonce`) and deep-link to nodes/views (`docs/architecture/ui_framework.md` §Canonical patterns; `docs/changes/26_12_16_mcp/approach.md` §4–5).

### B. HTTP Endpoints (`docs/architecture/api_contract.md` §2 & §3.10)
All `/v1/chat/*` routes are session-authenticated via `get_auth_context`, with threads private per `(tenant_id, auth.actor_id)`:
- `GET /v1/chat/threads?limit=50` (`limit` 1–100) → `200 OK` `{ "threads": [...] }` including `saturation_pct` and `recommend_new_chat`.
- `POST /v1/chat/threads` → `201 Created` with optional `{ "title"?, "model"?, "parent_thread_id"? }`.
- `GET /v1/chat/threads/{thread_id}` → `200 OK` thread metadata + ordered `messages[]` (`404` if unknown or owned by another `actor_id`).
- `DELETE /v1/chat/threads/{thread_id}` → `200 OK` `{ "deleted": true, "id": "..." }`.
- `POST /v1/chat/threads/{thread_id}/messages`:
  - Request body:
    ```json
    {
      "message": "…",
      "model": null,
      "stream": true,
      "ui_context": { "active_view": "map", "selected_node_id": null },
      "referenced_thread_ids": [],
      "deterministic": false,
      "simulate_saturation": false
    }
    ```
  - Optional header `X-Chat-Deterministic: 1` (non-prod only) forces `LocalDeterministicProvider`.
  - Pre-flight `402 Payment Required` check runs immediately after `chat.get_thread` resolves ownership (preserving `404` for unknown/other-user threads) and before starting `StreamingResponse` or inserting into `chat_messages` (`docs/architecture/api_contract.md` §3.10; `docs/changes/26_12_25_billing/decision_log.md` §Architecture Review Refinements `F1`).
  - Supports `stream: true` (`Content-Type: text/event-stream`) and `stream: false` (`200 OK` `{ message, thread, events, ui_effects, usage }`).
- `POST /v1/chat/threads/{thread_id}/confirm-draft`:
  - Request body: `{ "message_id": "...", "card_id": "...", "decision": "force" | "cancel" }`.
  - Deterministically replays the staged tool call in `card.draft` (`mutate_agent` or `mutate_context`) against `call_mcp_tool` with `force: true` (or marks the card cancelled) under the caller's `AuthContext` without LLM reinterpretation, updates `chat_messages.ui_cards`, and returns `ui_effects` (`docs/architecture/api_contract.md` §3.10; `docs/decisions.md` lines 81–84; `docs/changes/26_12_16_mcp/approach.md` §4).

### C. Data Model (`chat_threads`, `chat_messages`) (`docs/architecture/data_architecture.md` §3.1; `services/db/migrations/010_mcp_api_access_and_chat.sql`)
- Both tables enforce `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` with `tenant_isolation_policy` on `tenant_id = (select current_setting('app.current_tenant_id', true)::uuid)`, and application queries additionally filter by `user_id = auth.actor_id`.
- **`chat_threads`:**
  - Columns: `id uuid PK` (UUIDv7), `tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE`, `user_id text NOT NULL`, `title text` (default `'New chat'`), `model text` (default `'claude-sonnet-4-6'`), `context_tokens bigint`, `context_window_tokens bigint` (default `200000`), `total_input_tokens bigint`, `total_output_tokens bigint`, `total_cost_usd numeric(12,6)`, `summary text`, `parent_thread_id uuid REFERENCES chat_threads(id)`, `created_at timestamptz`, `updated_at timestamptz`.
  - Index: `(tenant_id, user_id, updated_at desc)`.
- **`chat_messages`:**
  - Columns: `id uuid PK` (UUIDv7), `tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE`, `thread_id uuid NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE`, `role text` (`'user' | 'assistant'`), `content text`, `thinking_steps jsonb`, `tool_calls jsonb`, `ui_cards jsonb`, `ui_effects jsonb`, `referenced_thread_ids uuid[]`, `input_tokens bigint`, `output_tokens bigint`, `cost_usd numeric(12,6)`, `created_at timestamptz`.
  - Index: `(tenant_id, thread_id, created_at asc)`.

### D. Typed Stream Event Contract, SME Drafts, `@`-References & Saturation (`docs/architecture/api_contract.md` §3.10; `docs/prd/mcp.md` §In-app AIOrg Assistant; `docs/changes/26_12_16_mcp/decision_log.md`)
- **Stream Event Types (`data: <json>\n\n`):**
  1. `thinking_delta`: `{ "text": "..." }` — provider reasoning (`thinking` on Anthropic/Bedrock with `budget_tokens: 4096`, `thinkingConfig.includeThoughts` on Gemini 2.5) and intermediate tool-loop preamble narration; rendered in auto-collapsing `ThinkingDisclosure` (`docs/architecture/agent_runtime.md` §1.A; `docs/changes/26_12_16_mcp/decision_log.md`).
  2. `tool_call_start`: tool invocation metadata (`id`, `name`, `arguments`).
  3. `tool_call_result`: tool output summary (`id`, `name`, `summary`, `assessment`, `is_error`).
  4. `ui_card`: `{ "card": ... }` — interactive assistant cards, notably `sme_draft_review` (when `mutate_agent` or `mutate_context` returns `assessment` in `worried` | `terrified` without `force: true`, holding `draft: { tool, arguments }`) and `entity_link` cards (`Open in Drawer`).
  5. `text_delta`: `{ "text": "..." }` — assistant response text deltas; triggers auto-collapse of `ThinkingDisclosure` once answer text arrives.
  6. `ui_effects`: `{ "effects": { "invalidate_keys": [...], "navigate": ... } }` — live UI cache invalidation and navigation hints.
  7. `usage_snapshot`: `{ "usage": { "input_tokens", "output_tokens", "context_tokens", "context_window_tokens", "saturation_pct", "recommend_new_chat", "cost_usd" } }`.
  8. `done`: `{ "message": ..., "thread": ... }` — final persisted assistant `chat_messages` row and updated `chat_threads` summary.
  9. `error`: `{ "detail": "..." }` — terminal turn failure.
- **`@`-References & Context Saturation:**
  - Every catalog model in `aiorg/llm.py` (`MODEL_CATALOG`) defines `context_window_tokens` (`claude-sonnet-4-6`: `200,000`; `claude-opus-4-6`: `200,000`; `gemini-2.5-pro`: `1,000,000`; `gemini-2.5-flash`: `1,000,000`) (`docs/architecture/agent_runtime.md` §1.A).
  - `chat_threads.context_tokens` tracks rolling thread context usage against `context_window_tokens`. At **`saturation_pct >= 80%`** (or when `simulate_saturation: true`), `recommend_new_chat` flips to `true`, and `ChatSidebar` displays a saturation warning banner offering **Start New Chat**, which creates a child thread (`parent_thread_id`) and pre-attaches the saturated thread in `referenced_thread_ids` (`@`-reference picker) so prior context is carried over cleanly (`docs/prd/mcp.md` §In-app AIOrg Assistant; `docs/decisions.md` lines 92–95).

---

## 2. Existing Worker & Queue Architecture

### A. `agent_runs` State Machine & Cooperative Cancellation (`docs/architecture/data_architecture.md` §3 & §5.B; `docs/architecture/agent_runtime.md` §1.B)
- **`agent_runs` table (`docs/architecture/data_dictionary.md` §4):**
  - Statuses: `'pending' | 'running' | 'succeeded' | 'skipped_noop' | 'failed' | 'blocked_upstream' | 'cancelled'`.
  - Partial unique indexes enforce at most one `'pending'` run (`agent_runs_one_pending_per_agent_idx`) and at most one `'running'` run (`agent_runs_one_running_per_agent_idx`) per `(tenant_id, agent_id)`.
  - Claiming ready runs uses `claim_ready_agent_runs(p_limit, p_worker_id)` (`SECURITY DEFINER` with `FOR UPDATE OF r SKIP LOCKED`), requiring `tenants.status = 'active'`, `r.run_after <= now()`, zero `pending`/`running` upstream dependencies, and active tenant runs `< tenants.max_concurrent_runs` (default `5`).
  - **No-DB-lock across LLM I/O & cooperative cancellation:** `executor.py` and `supervisor/runner.py` do not hold a Postgres transaction or row lock across network LLM calls; they check `_check_run_still_active` before and after `LlmProvider.invoke()` so `POST /v1/agents/{id}/stop` or node disable (`PATCH /v1/agents/{id}`) aborts in-flight runs before committing outputs (`docs/architecture/agent_runtime.md` §1.B & §4.B).

### B. Local Worker vs. AWS SQS + Worker Lambda (`docs/devops_plan.md` §1.3 & §7.5; `docs/architecture/infrastructure.md` §1–2)
- **Local Worker (`services/worker/code/main.py` / `aiorg/worker.py`):**
  - Polls Postgres (`claim_ready_agent_runs` with `SKIP LOCKED`) every `WORKER_POLL_INTERVAL_SECONDS` (default `2`) and executes runs concurrently in a `ThreadPoolExecutor` bounded by `WORKER_MAX_CONCURRENCY` (default `5`), invoking shared handlers in `services/api/code/aiorg/` (`docs/architecture/agent_runtime.md` §1.B; `docs/architecture/infrastructure.md` §2.4).
- **AWS SQS Queue & Worker Lambda (`devops/prod/cdk/stacks/aiorg_stack.py`, `services/api/code/aiorg/aws_runtime.py`):**
  - **Queue (`AgentRunsQueue` / `AGENT_RUNS_QUEUE_URL`) & DLQ (`AgentRunsDlq`):**
    - `WorkerLambda` timeout is **≤ 15 minutes**; SQS visibility timeout is **16 minutes**; redrive policy sends messages to `AgentRunsDlq` after **3 receives** (`maxReceiveCount = 3`, DLQ retention 14 days) (`docs/devops_plan.md` §1.3 & §7.5).
    - SQS event-source mapping targets the `function:worker:live` alias, never `$LATEST` (`docs/devops_plan.md` §1.3 & §7.5).
  - **Queue Envelope & Version Drain Rules (`docs/devops_plan.md` §7.5 — SQS / EventBridge envelopes):**
    - `aws_runtime.py` (`build_queue_envelope` / `parse_queue_envelope` / `handle_sqs_message`) wraps every SQS message in a versioned JSON envelope:
      ```json
      {
        "schema_version": 1,
        "kind": "agent_run",
        "tenant_id": "...",
        "agent_run_id": "...",
        "nodelet_id": null
      }
      ```
    - **`schema_version` is required.** Additive fields or new `kind` values keep `schema_version = 1`; breaking changes bump `schema_version`, and consumers on `N-1` and `N` must accept both current and previous versions during the drain window (15-min Worker timeout, 16-min visibility, 14-day DLQ). Unknown future `schema_version` values fail closed to the DLQ (`docs/devops_plan.md` §7.5 & §11.1).

---

## 3. Auth & RBAC Invariants

### A. `get_auth_context` & Dual Auth Modes (`docs/architecture/auth.md` §1 & §4; `docs/architecture/api_contract.md` §1.A)
- **Single FastAPI dependency seam (`services/api/code/aiorg/auth.py:get_auth_context`):**
  - Resolves `AuthContext` (`tenant_id`, `actor_id`, `tenant_slug`, `mode`, `email`, `display_name`, `group_ids`, `group_slugs`, `is_admin`, `can_manage_secrets`, `token_scope`, `auth_channel`).
  - **Tier-2 Bearer Tokens (`aiorg_mcp_…`, `aiorg_pat_…`):** Resolved first via `SECURITY DEFINER` hash lookups (`resolve_mcp_oauth_grant_by_access_hash`, `resolve_api_key_by_hash`), clamped by tenant `mcp_policy` / `api_policy` (`disabled | read_only | read_write`). When `token_scope == 'read_only'`, `get_auth_context` rejects mutating HTTP verbs (`POST`, `PUT`, `PATCH`, `DELETE`) on `/v1/*` with `403` (`docs/architecture/auth.md` §4).
  - **`AUTH_MODE=dev_bypass` (local default; fail-closed with `RuntimeError` if `APP_ENV=prod`):**
    - Resolves tenant from `X-Tenant-Slug` (default `dogfood`), user from `X-Dev-User-Id` (default `dev-admin`), optional `X-Dev-Group-Slug`, `X-Dev-Email`, and `X-Dev-Name`.
    - In `services/ui` (`src/lib/auth.tsx`), an idempotent `window.fetch` wrapper scoped to `apiBase` injects active dev persona/tenant headers (when overridden in `localStorage` `aiorg.dev_auth`) or, in `auth0` mode, `Authorization: Bearer <access_token>` from `@auth0/auth0-react`'s `getAccessTokenSilently()` (`docs/architecture/auth.md` §4; `docs/changes/26_12_27_auth0/plan.md` §Step 4A).
  - **`AUTH_MODE=auth0` (production; also runnable locally):**
    - Expects `Authorization: Bearer <jwt>` signed with `RS256`, verified via cached `PyJWKClient` against `https://{AUTH0_DOMAIN}/.well-known/jwks.json` checking `iss`, `aud` (`AUTH0_AUDIENCE` = `https://api.aiorg.ceptionlabs.ai`), and `exp` (`401` + `emit_security_audit("auth.jwt_invalid", outcome="denied")` on failure).
    - Maps `sub` → `actor_id` and resolves `org_id` → `tenants` via `resolve_tenant_by_auth0_org_id(org_id)` (`SECURITY DEFINER` lookup on `tenants.auth0_org_id`, migration `013_auth0_and_tenant_onboarding.sql`). Missing/unknown `org_id` or `tenants.status != 'active'` fails closed with `403` (`docs/architecture/auth.md` §4).

### B. Postgres RLS & `SECURITY DEFINER` Boundaries (`docs/architecture/data_architecture.md` §3.1–3.3 & §4; `docs/decisions.md` lines 33–36)
- All runtime customer queries execute as non-superuser role `app_user` inside a transaction with `SET LOCAL app.current_tenant_id = '<tenant_uuid>'` (`db.connect(tenant_id=...)`).
- Every tenant-owned table (including `chat_threads`, `chat_messages`, `agent_runs`, `usage_events`, `billing_ledger_entries`, `contexts`, `agents`) enforces `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` using `tenant_id = (select current_setting('app.current_tenant_id', true)::uuid)`.
- Pre-RLS or cross-tenant lookups (such as `resolve_tenant_by_auth0_org_id`, `resolve_mcp_oauth_grant_by_access_hash`, `resolve_api_key_by_hash`, `claim_ready_agent_runs`) use narrow `SECURITY DEFINER` functions with `SET search_path = public` granted `EXECUTE` to `app_user` (`docs/architecture/data_architecture.md` §3.1–3.3).

### C. 4-Level Graph & Context RBAC (`minimum < view < edit < admin`) (`docs/architecture/auth.md` §2.B; `docs/architecture/api_contract.md` §1.D)
- Node rules (`rbac_node_permissions`) override department swimlane rules (`rbac_swimlane_permissions`) per group; highest permission across a user's groups wins.
- MCP and chat tools execute under the caller's `AuthContext` and enforce the exact same 4-level RBAC, single-writer `document` rules, human-only `guidance` rules, and `Agent Supervisor` singleton guardrails as REST endpoints (`docs/prd/mcp.md` §12-tool composable catalog).

---

## 4. Billing & Metering Invariants

### A. Holistic AIOrg Token Currency & Cost+ Margin Hierarchy (`docs/prd/prd.md` §Metering and billing; `docs/architecture/data_architecture.md` §3.2; `docs/decisions.md` lines 125–128)
- **Single Balance Column:** `tenants.token_balance` (`numeric(18,2)`) in **AIOrg Tokens**, where **`10,000 AIOrg Tokens = $1.00`** billed USD (`AIORG_TOKENS_PER_USD = Decimal("10000")`). `dogfood` is seeded with `5,000,000` AIOrg Tokens (`$500.00`).
- **Materialized Vendor Rates (`provider_base_costs`):** Global catalog table (`no RLS`, `GRANT SELECT TO app_user`) storing `raw_unit_cost_usd` per `meter_key` (e.g., `anthropic:claude-sonnet-4-6:input`, `anthropic:claude-sonnet-4-6:output`, `anthropic:claude-opus-4-6:input`, `anthropic:claude-opus-4-6:output`, `google:gemini-2.5-pro:input`, `google:gemini-2.5-pro:output`, `google:gemini-2.5-flash:input`, `google:gemini-2.5-flash:output`, `aws:lambda_gb_seconds`, `aws:document_commit`, `aws:document_kilobytes`, `aws:embedding_tokens`, `tavus:video_seconds`) (`docs/changes/26_12_25_billing/approach.md` §1).
- **Cost+ Conversion (`UsageMeter.record` in `services/api/code/aiorg/metering.py`):**
  - Effective margin: `effective_margin_pct = coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)`.
  - `raw_cost_usd = round(quantity * raw_unit_cost_usd, 6)`.
  - `cost_usd = round(raw_cost_usd / (1 - effective_margin_pct / 100), 6)`.
  - `aiorg_tokens = round(cost_usd * 10000, 2)` — recorded on `usage_events`, atomically debited from `tenants.token_balance` (`apply_tenant_token_delta`), and logged as a `usage_debit` entry in `billing_ledger_entries`.
  - Off-session Stripe auto-reload runs strictly post-commit via `db.after_commit` on a fresh connection, wrapped in `try/except` so payment errors never roll back `usage_events` or application transactions (`docs/changes/26_12_25_billing/decision_log.md` §Code Quality Review Refinements #1 & `F3`).

### B. Chat Metering & `402 Payment Required` Pre-Flight Gate (`docs/architecture/api_contract.md` §1.E & §3.10; `docs/changes/26_12_25_billing/plan.md` §Step 1B)
- **Pre-Flight Allowance Gate (`UsageMeter.check_allowance` / `UsageMeter.require_allowance`):**
  - Blocks with `AllowanceExceededError` when `tenants.status != 'active'`, `tenants.token_balance <= 0`, or `tenants.monthly_token_budget` is set and current-month AIOrg Token burn reaches the cap.
  - On `POST /v1/chat/threads/{thread_id}/messages`, `require_allowance` runs immediately after verifying thread existence/ownership (`404` preserved for unknown/other-user threads) and **before** `StreamingResponse` or inserting any user/assistant rows into `chat_messages`, returning HTTP **`402 Payment Required`** for both `stream=true` and `stream=false` without creating orphaned messages (`docs/changes/26_12_25_billing/decision_log.md` `F1`).
  - Worker executions also check `usage_meter.check_allowance` before invoking `LlmProvider` and classify `AllowanceExceededError` as non-retryable (`is_retryable = False`) (`docs/changes/26_12_25_billing/decision_log.md` `F4`).
- **Per-Turn Chat Metering (`source_type = 'chat_turn'` & `source_type = 'compute'`):**
  - Every chat turn records LLM input/output token usage in `usage_events` (`source_type = 'chat_turn'`) **plus** execution wall-clock × memory compute (`UsageMeter.record_compute`, `source_type = 'compute'`, `meter_kind = 'lambda_gb_seconds'`) (`docs/changes/26_12_25_billing/plan.md` §Step 1B; `docs/decisions.md` lines 102–105, 125–128).
  - Any MCP tools invoked during the turn also record their own `usage_events` (`source_type = 'mcp_tool'`) and `document_commit` events if they commit context versions.

---

## 5. DevOps & IAM Invariants

### A. Serverless Topology, Zero-NAT & Lambdas Outside VPC (`docs/devops_plan.md` §1, §1.2, §1.3, §1.5, §4)
- **Account & Stack:** AWS account `371544405947`, region `us-east-1`, single CDK stack `AIOrgProdStack` in `devops/prod/cdk/stacks/aiorg_stack.py`. Every AIOrg resource is tagged `Project=aiorg`. Never modify or reuse `ceptionlabs-*` resources except Route 53 records in hosted zone `Z0411450L3O9VYZQHN6J` (`docs/devops_plan.md` §1–2).
- **Zero NAT Gateways & Lambdas Outside VPC:**
  - Aurora PostgreSQL 17 Serverless v2 (`MinCapacity=0`, `MaxCapacity=2`, Data API enabled) sits in an isolated VPC with **0 NAT gateways** and **0 public endpoints**.
  - `ApiLambda`, `WorkerLambda`, `DispatcherLambda`, `MigrateLambda`, and `WebsiteFormLambda` all run **outside the VPC** and reach Aurora exclusively over HTTPS via the **RDS Data API** (`aiorg/db.py` Data API adapter), S3, Secrets Manager, SQS, and Bedrock (`docs/devops_plan.md` §1.2, §1.5 & §9.3).
  - `devops/prod/verify.sh` enforces `NAT gateway count == 0`, Aurora non-public + Data API enabled, and Lambdas not attached to a VPC (`docs/devops_plan.md` §7.6 & §9.3).
- **Near-$0 Idle Cost Bar:** Scale-to-zero serverless components only; no always-on ECS/EC2/Fargate containers, no NAT Gateway, no RDS Proxy, no AWS WAF (`docs/devops_plan.md` §4).

### B. CDK Bundling, `:live` Aliases & Rolling Deploy (`devops/prod/cdk/stacks/aiorg_stack.py`, `devops/prod/deploy.sh`) (`docs/devops_plan.md` §7.5–7.6; `docs/changes/26_12_28_cicd/decision_log.md`)
- **Retained `BootstrapVersion` + `:live` Aliases:**
  - Every Lambda (`website_form_lambda`, `api_lambda`, `worker_lambda`, `dispatcher_lambda`, `migrate_lambda`) uses `_add_bootstrap_live_alias(fn)` binding `Aliaslive` (`alias_name="live"`) to a retained `BootstrapVersion` (`RemovalPolicy.RETAIN`, `update_policy = None`).
  - API Gateway, SQS event-source mappings, EventBridge, and Function URLs always target `:live`, never `$LATEST`.
  - `cdk deploy` (`deploy.sh --steps infra`) updates infrastructure and `$LATEST` without shifting `:live` or deleting `N-1`.
- **Deploy Order in `devops/prod/deploy.sh`:**
  1. `checks` (lint, build, pytest, `cdk synth --no-lookups`).
  2. `infra` (`aiorg-provisioner`: `cdk deploy AIOrgProdStack --require-approval never`).
  3. `schema` (`aiorg-deployer`: publish `aiorg-migrate-lambda` version `N`, update `aiorg-migrate-lambda:live`, invoke expand-only SQL migrations over RDS Data API **before** shifting `api` or `worker`).
  4. `backend` (`aiorg-deployer`: publish immutable versions for `api`, `worker`, `dispatcher`, `website-form`; shift `api:live` and `worker:live` in parallel via CodeDeploy with `CurrentVersion` + `TargetVersion`, then update `dispatcher:live` and `website-form:live`).
  5. `frontends` (`aiorg-deployer`: 4-stage atomic swap to S3 + CloudFront `/index.html` invalidation).
  6. `verify` (`devops/prod/verify.sh`).
- **Database Expand/Contract & `/v1` Additive-Only Contract (`docs/devops_plan.md` §7.5):**
  - Migrations must be forward-only and expand-only so version `N-1` and version `N` can run concurrently during the 15-minute Worker drain window and CodeDeploy shift.
  - Within `/v1/...`, HTTP and queue changes must be additive-only (new optional fields, new routes, wider enums).

### C. Three-Role IAM Split (`devops/prod/iam/*.json`, `devops/prod/bootstrap_iam.sh`) (`docs/devops_plan.md` §1.7, §7.4; `docs/changes/26_12_28_cicd/approach.md` §2)
- **`aiorg-provisioning-supervisor`:** Human-only via AWS SSO (`AWSReservedSSO_*`); manages inline policies on `aiorg-provisioner` and `aiorg-deployer` (`devops/prod/bootstrap_iam.sh`, which prunes oldest non-default versions of `aiorg-permissions-boundary` before `create-policy-version`).
- **`aiorg-provisioner` (`devops/prod/iam/provisioner-policy.json` + `permissions-boundary.json`):** Assumed by GitHub OIDC on `main` (and SSO locally) to run `cdk deploy`. Any new AWS service resources created by `AIOrgProdStack` (such as AWS AppSync Events APIs, channel namespaces, authorizer permissions, or IAM roles/policies) **must** be permitted by both `devops/prod/iam/provisioner-policy.json` and `devops/prod/iam/permissions-boundary.json` (and any deploy/verify read actions in `devops/prod/iam/deployer-policy.json`), or `cdk deploy` in CI will fail with `AccessDenied` (`docs/devops_plan.md` §7.4).
- **`aiorg-deployer` (`devops/prod/iam/deployer-policy.json` + `permissions-boundary.json`):** Assumed by GitHub OIDC on `main` (and SSO locally) to run schema migrations, publish Lambda versions, shift `:live` aliases, sync SPA buckets, invalidate CloudFront, and run `verify.sh`.
- **Runtime Lambda Roles (`aiorg-api-lambda`, `aiorg-worker-lambda`):** Configured in `devops/prod/cdk/stacks/aiorg_stack.py`. `aiorg-api-lambda` and `aiorg-worker-lambda` require explicit least-privilege IAM grants for any new runtime actions (e.g., `sqs:SendMessage` from `api` for chat turns, `bedrock:InvokeModelWithResponseStream` on the Bedrock inference profiles and underlying foundation models, and AppSync Events HTTP publish permissions from `worker`).

---

## 6. Settled Decisions from `docs/decisions.md` Constraining This Change

1. **Serverless AWS Stack & Zero-Idle-Cost Topology (`docs/decisions.md` lines 16–19, 29–32):**
   - React/Vite static SPA (`services/ui` on S3 + CloudFront), FastAPI on Python Lambda + Mangum behind API Gateway HTTP API (`services/api`), SQS + Worker Lambda (`services/worker`), Aurora PostgreSQL 17 Serverless v2 (`MinCapacity=0`) via RDS Data API, and AWS CDK (Python) in `devops/prod/`. No long-lived HTTP server process or always-on worker in AWS.
2. **Single `get_auth_context` Seam, Auth0 Organizations & Postgres RLS (`docs/decisions.md` lines 33–36, 138–141):**
   - `AUTH_MODE=dev_bypass` locally (fail-closed in `APP_ENV=prod`) and `AUTH_MODE=auth0` (RS256 JWKS + `tenants.auth0_org_id`) in prod; all tenant queries run as `app_user` under `app.current_tenant_id` RLS, with narrow `SECURITY DEFINER` resolvers for pre-RLS/cross-tenant lookups.
3. **UI Stack & Token Guardrail (`docs/decisions.md` lines 21–24):**
   - Tailwind v4 + shadcn/ui + `@tanstack/react-query` + `lucide-react`. All colors and sizes must use semantic design tokens from `src/index.css`; `npm run lint` (`oxlint` + `scripts/check-tokens.mjs`) forbids raw hex/rgb/oklch literals and arbitrary Tailwind values. Do not introduce ESLint or `baseUrl`.
4. **Polymorphic `LlmProvider` Seam & Curated 4-Model Catalog (`docs/decisions.md` lines 61–64):**
   - `services/api/code/aiorg/llm/` (`__init__.py`, `models.py`, `providers.py`, `deterministic.py`) backs `LLM_BACKEND=bedrock` in prod (fail-closed when `APP_ENV=prod`, using direct `boto3` `converse` + `converse_stream` without `litellm`), `LLM_BACKEND=direct` locally (`AnthropicProvider` + `GeminiProvider` with Dashlane `dl://` keys), and `LLM_BACKEND=local_deterministic` for offline tests, across the 4-model catalog (`claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, `gemini-2.5-flash`).
5. **In-Process Shared-Domain MCP & 12-Tool Catalog (`docs/decisions.md` lines 73–84):**
   - In-app chat tool execution routes through `aiorg/mcp_tools.py` calling shared `aiorg/*.py` domain functions directly (never HTTP loopback), enforcing the 5-tier SME advisor gate (`solid | good | neutral | worried | terrified`) on `mutate_agent` and `mutate_context` and deterministic `POST /v1/chat/threads/{id}/confirm-draft` for `force: true` overrides.
6. **Docked `ChatSidebar`, Non-Modal `NodeDrawer` & `ui_effects` Choreography (`docs/decisions.md` lines 93–101):**
   - `ChatSidebar` docks on the right of `AppShell` (`⌘J`), backed by `chat_threads` / `chat_messages`, typed stream events (`thinking_delta`, tool events, `ui_card`, `text_delta`, `ui_effects`, `usage_snapshot`), auto-collapsing thinking/tool disclosures, `>= 80%` context saturation handoff to **Start New Chat** with `@`-referenced thread carryover, and non-modal side-by-side coexistence with `NodeDrawer`.
7. **Holistic AIOrg Token Metering & Ledger (`docs/decisions.md` lines 102–105, 125–132):**
   - Every chat turn records `usage_events` (`source_type = 'chat_turn'` and `compute` `lambda_gb_seconds`) priced via `provider_base_costs` and cost+ margin (`coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)`), debiting `tenants.token_balance` (`10,000 AIOrg Tokens = $1.00`) with `billing_ledger_entries` (`usage_debit`) and post-commit fault-isolated Stripe auto-reload (`db.after_commit`).
