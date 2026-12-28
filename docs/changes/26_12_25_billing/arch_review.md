# Architecture Review — `26_12_25_billing`

**Reviewed:** 2026-12-27 · **Plan version:** 11 steps across 5 phases (Phase 1A/1B/1C, Phase 2A/2B, Phase 3A/3B, Phase 4A/4B, Phase 5A/5B)

## Verdict

The overall architecture — a single **AIOrg Token** currency (`10,000 AIOrg Tokens = $1.00`), materialized `provider_base_costs`, a single cost+ margin hierarchy (`coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)`), zero-PCI Stripe Hosted Checkout + Billing Portal + off-session Invoices via `httpx`, and an isolated `services/backoffice` SPA + `/v1/backoffice/*` API — fits cleanly into AIOrg's existing Postgres RLS, `SECURITY DEFINER`, and React/Vite/Tailwind v4 conventions with zero new Python dependencies. Three blockers (**F1** SSE chat `402` pre-flight ordering, **F2** `seed_dogfood` document-commit metering & reset state, and **F3** auto-reload transaction isolation & invoice/session deduplication) and two should-fix seams (**F4** worker `claim_ready_agent_runs` / non-retryable allowance failure, and **F5** backoffice `:3002` CORS + self-contained `tsconfig.json`) should be applied before `/change_build`.

## What already exists

- **`services/api/code/aiorg/metering.py` (`UsageMeter`, `UsageEvent`):** Existing metering singleton already called by `executor.py`, `supervisor/runner.py`, `chat.py`, `mcp_tools.py`, and `specialist_agents/tavus_sdr.py`. Reuse and extend in-place rather than introducing a second metering service.
- **`services/api/code/aiorg/llm.py` (`MODEL_CATALOG`, `_model_spec`, `_compute_cost`):** Central model spec and cost helper used across `AnthropicProvider`, `GeminiProvider`, `BedrockConverseProvider`, and `LocalDeterministicProvider`. Replace hardcoded `_MODEL_PRICING_PER_MILLION` lookup inside `_model_spec` with a cached `provider_base_costs` lookup + catalog fallback.
- **`services/api/code/aiorg/db.py` + `services/db/migrations/002_rls_lookups.sql` & `010_mcp_api_access_and_chat.sql`:** Existing `db.connect(tenant_id=...)` RLS pattern (`app_user`) paired with narrow `SECURITY DEFINER` Postgres functions (`claim_ready_agent_runs`, `resolve_surface_tenant`, `update_tenant_access_policies`). Reuse this exact `SECURITY DEFINER` pattern for Stripe webhook tenant resolution and `/v1/backoffice/*` cross-tenant queries.
- **`services/api/code/specialist_agents/tavus_sdr.py:331` (`verify_tavus_signature`) & `httpx` in `services/api/requirements.txt`:** Standard library `hmac` + `hashlib` webhook signature verification (`ALLOW_UNSIGNED_WEBHOOKS=1` in local dev) and `httpx` client calls. Reuse for Stripe REST calls and `Stripe-Signature` (`t=...,v1=...`) verification without adding the `stripe` Python package.
- **`services/api/code/aiorg/secrets.py` (`get_secret_vault`, `delete_secret`) & `services/api/code/aiorg/blobs.py` (`_s3_client`, `_bucket`):** Existing S3/MinIO client and secret vault abstraction to reuse in `docs/devops_plan.md` §9.5 tenant purge.
- **`services/ui/code/src/index.css` & `services/ui/code/scripts/check-tokens.mjs`:** Semantic design token system and token-lint guardrail to copy directly into `services/backoffice/code/`.

## Findings

### F1 — `POST /v1/chat/threads/{id}/messages` with default `stream=True` returns `200 OK` (and inserts an orphaned user message) unless allowance is checked pre-stream · Blocker
**Where:** Step 1A & Step 1B / `approach.md` §2 / `services/api/code/handlers/chat.py:29,42-49,121-174` & `services/api/code/aiorg/chat.py:482-539`
**Quote:** `change_contract.json:25` — *"When `tenants.token_balance <= 0` or `tenants.status != 'active'`, `UsageMeter.check_allowance` returns `False` and `POST /v1/agents/{id}/run`, `POST /v1/chat/threads/{id}/messages`, and `POST /v1/embed/sessions` return `402 Payment Required`"*
**What the plan does:** States that `UsageMeter.check_allowance` is wired into `chat.py` and `handlers/chat.py`, without accounting for `ChatMessageBody.stream: bool = True` (`handlers/chat.py:29`), `_http_from_chat_error` mapping `PermissionError` to `403` (`handlers/chat.py:47`), or `test_chat.py:400-409` requiring `404` on unknown/other-user threads before allowance checks.
**Why it's a problem:** When `stream=True` (the default), `post_thread_message_route` returns `StreamingResponse(event_generator())` with HTTP `200 OK` before `iter_chat_turn_events` executes its first line; any exception inside `iter_chat_turn_events` is emitted as an SSE `{"type": "error"}` frame on a `200` response instead of HTTP `402`. Furthermore, if `iter_chat_turn_events` inserts the `'user'` message (`chat.py:514`) before checking allowance, blocked turns leave orphaned user messages in `chat_messages`.
**Well-trodden alternative:** Define `AllowanceExceededError(PermissionError)` in `services/api/code/aiorg/metering.py`. In `handlers/chat.py:_ensure_thread_exists`, immediately after `chat.get_thread(conn, auth=auth, thread_id=thread_id)` succeeds (preserving `404` for missing/unauthorized threads per `test_chat.py:400`), call `usage_meter.require_allowance(conn, tenant_id=auth.tenant_id)`. Also call `usage_meter.require_allowance` at the top of `chat.iter_chat_turn_events` before inserting into `chat_messages`. Map `AllowanceExceededError` to `HTTPException(status_code=402, detail=str(exc))` in `handlers/chat.py:_http_from_chat_error` and `handlers/nodes.py:_handle_node_error`.
**Precedent:** `services/api/code/handlers/embed.py:155-156` (`except PermissionError as exc: raise HTTPException(status_code=402, detail=str(exc))`) and `services/api/code/handlers/chat.py:62-64` (`_ensure_thread_exists`).
**Cost of changing:** Zero extra files; updates `metering.py`, `chat.py`, `handlers/chat.py`, `nodes.py`, and `handlers/nodes.py`.
**Status:** ✅ applied

### F2 — `seed_dogfood()` commits ~60 starter documents via `commit.commit_document`, which will debit `dogfood`'s `5,000,000` seed balance and pollute `billing_ledger_entries` unless `seed.py` resets the balance/budget at the end of seeding · Blocker
**Where:** Step 1A / `approach.md` §1–2 / `services/api/code/aiorg/seed.py:229-275,1468-1482`
**Quote:** `change_contract.json:23` — *"`POST /v1/seed/dogfood` seeds the dogfood tenant with `token_balance = 5000000` and an initial `seed_grant` row in `billing_ledger_entries`"* and `services/api/code/aiorg/seed.py:250` — `values (tenant_id, TENANT_SLUG, "AIOrg Dogfood", 1_000_000, 5)`
**What the plan does:** Records `document_commit` and `document_kilobytes` usage events on every `commit.commit_document` call while also requiring `seed_dogfood` to leave `dogfood` at `token_balance = 5,000,000` with a clean `seed_grant` ledger entry.
**Why it's a problem:**
1. `seed_dogfood()` calls `commit.commit_document` and `commit.create_collection_child_document` ~60 times. Those seed commits burn tokens during seeding, leaving `dogfood` with `< 5,000,000` tokens and ~120 `usage_debit` rows unless `seed.py` resets the balance and ledger after seeding starter contexts.
2. `seed.py:250` sets `monthly_token_budget = 1_000_000`, which is smaller than the `5,000,000` AIOrg Token balance and would prematurely block `dogfood` at 1M tokens.
3. Existing tests (`test_supervisor.py:855`, `test_llm_runtime.py:640`) call `seed_dogfood(reset=True)` to clean up; if `seed_dogfood` does not reset `billing_ledger_entries` and `tenants` billing/lifecycle columns (`token_balance = 5000000`, `margin_pct = null`, `status = 'active'`, `monthly_token_budget = null`), any test that depletes or flags `dogfood` will cause `402` failures in subsequent tests.
**Well-trodden alternative:** Keep `commit.commit_document` pure (no seed-specific logic in `commit.py`). Instead, at the end of `seed.py:seed_dogfood()` (after starter documents are seeded, on initial seed or `reset=True`), directly clear seed-time `usage_events` / `billing_ledger_entries` and set `tenants.token_balance = 5000000`, `tenants.monthly_token_budget = NULL`, `tenants.status = 'active'`, `tenants.margin_pct = NULL`, and the single `5,000,000` `seed_grant` row in `billing_ledger_entries`.
**Precedent:** `services/api/code/aiorg/seed.py:1468-1481` (`_wipe_dogfood_reset_state`).
**Cost of changing:** Zero extra files; handled in `seed.py` and `011_usage_and_billing.sql`.
**Status:** ✅ applied

### F3 — Auto-reload inside `UsageMeter.record` risks aborting caller transactions on Stripe errors, firing duplicate invoices within one multi-event run, and double-crediting when `invoice.paid` webhook arrives · Blocker
**Where:** Step 1A & Step 2A / `approach.md` §1 (`billing_ledger_entries`) & §2 (`UsageMeter.record`)
**Quote:** `approach.md:73` — *"Inserts into `usage_events`, atomically decrements `tenants.token_balance`, inserts a `usage_debit` row in `billing_ledger_entries`, and triggers off-session auto-reload if `auto_reload_enabled` and `token_balance < auto_reload_threshold_tokens`"*
**What the plan does:** Triggers off-session Stripe auto-reload synchronously inside `UsageMeter.record(conn, event)` whenever `token_balance < auto_reload_threshold_tokens`, and only marks `stripe_event_id` as `unique` on `billing_ledger_entries`.
**Why it's a problem:**
1. **Multi-event runs:** A single `execute_agent_run` calls `usage_meter.record` 3–5 times (`llm_input_tokens`, `llm_output_tokens`, `document_commit`, `document_kilobytes`, `lambda_gb_seconds`). Triggering on `token_balance < threshold` without transition/invoice deduplication can fire multiple auto-reload invoices in one run.
2. **Transaction rollback hazard:** If Stripe returns an error or card decline during `UsageMeter.record`, an unhandled exception rolls back `conn` (aborting `commit_document` or `record_run_llm_usage`).
3. **Webhook double-credit:** If synchronous auto-reload (or checkout confirmation) credits `token_balance` with `stripe_invoice_id = 'in_...'` (`stripe_event_id = NULL`) and the `invoice.paid` webhook later arrives with `stripe_event_id = 'evt_...'` for the same `stripe_invoice_id`, deduplicating only on `stripe_event_id` credits `token_balance` twice.
**Well-trodden alternative:**
1. Add unique indexes on `billing_ledger_entries(stripe_invoice_id) where stripe_invoice_id is not null` and `billing_ledger_entries(stripe_checkout_session_id) where stripe_checkout_session_id is not null` alongside `stripe_event_id` so an invoice or checkout session can credit `token_balance` at most once.
2. In `UsageMeter.record`, trigger auto-reload only when `auto_reload_enabled` is true, `stripe_default_payment_method_id` is present, and the debit crosses `auto_reload_threshold_tokens` (or `token_balance < auto_reload_threshold_tokens` with no reload already credited in the current transaction), and wrap the auto-reload call in `try/except Exception` so Stripe/card failures never roll back `usage_events` or `commit_document`.
**Precedent:** Idempotent `on conflict` guards in `services/api/code/aiorg/blobs.py:80` and `services/api/code/aiorg/commit.py:199`.
**Cost of changing:** Zero extra files; refined in `011_usage_and_billing.sql`, `aiorg/metering.py`, and `aiorg/billing.py`.
**Status:** ✅ applied

### F4 — Worker `claim_ready_agent_runs` and `executor._classify_run_failure` must treat inactive/depleted tenants as non-retryable · Should-fix
**Where:** Step 1A & Step 1B / `approach.md` §2 / `services/db/migrations/002_rls_lookups.sql:44-86` & `services/api/code/aiorg/executor.py:278-323,549-645`
**Quote:** `prd.md:61` — *"...and fails pending worker runs cleanly before invoking an LLM."*
**What the plan does:** Adds `UsageMeter.check_allowance` to `executor.py` and `supervisor/runner.py` without updating `claim_ready_agent_runs` or `executor._classify_run_failure`.
**Why it's a problem:** `_classify_run_failure` (`executor.py:321`) defaults unrecognized exceptions to `is_retryable = True`, which would cause a worker run blocked by `check_allowance` to retry 3 times with backoff instead of failing immediately. In addition, `claim_ready_agent_runs` (`002_rls_lookups.sql:52-77`) does not filter `tenants.status = 'active'`.
**Well-trodden alternative:** Update `claim_ready_agent_runs` in `011_usage_and_billing.sql` to require `t.status = 'active'`, check `usage_meter.check_allowance` in `executor.execute_agent_run` and `supervisor/runner.py:execute_supervisor_run` before invoking the provider, and map `AllowanceExceededError` in `_classify_run_failure` to `("Usage allowance exceeded (insufficient AIOrg Token balance)", False)` (`is_retryable = False`).
**Precedent:** `services/api/code/aiorg/executor.py:298-319` (non-retryable auth/config failures in `_classify_run_failure`).
**Cost of changing:** Zero extra files; handled in `011_usage_and_billing.sql`, `aiorg/executor.py`, and `aiorg/supervisor/runner.py`.
**Status:** ✅ applied

### F5 — `services/api/code/app.py` CORS allowlist omits `:3002` for `services/backoffice`, and `services/backoffice/code/tsconfig.json` must be self-contained · Should-fix
**Where:** Step 3A & Step 4B / `services/api/code/app.py:38-50` & `plan.md`
**Quote:** `services/api/code/app.py:40-45` — `allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:3001", "http://127.0.0.1:3001"]`
**What the plan does:** Mounts `backoffice.router` in `app.py` without adding `http://localhost:3002` / `http://127.0.0.1:3002` / `https://backoffice.aiorg.ceptionlabs.ai` to `CORSMiddleware`, and lists only `services/backoffice/code/tsconfig.json` (without `tsconfig.app.json` / `tsconfig.node.json`) in the `touch_list`.
**Why it's a problem:** Browser `fetch` calls from `services/backoffice` (`http://localhost:3002`) send auth headers that trigger CORS preflight `OPTIONS` requests; without `:3002` in `CORSMiddleware`, every backoffice request in Playwright E2E fails CORS. And if `services/backoffice/code/tsconfig.json` copied `services/ui/code/tsconfig.json`'s `"references": [{"path": "./tsconfig.app.json"}]` without creating those files, `npm --prefix services/backoffice/code run build` would fail.
**Well-trodden alternative:** Add `http://localhost:3002`, `http://127.0.0.1:3002`, and `https://backoffice.aiorg.ceptionlabs.ai` to `CORSMiddleware` in `services/api/code/app.py` (while rejecting non-backoffice browser `Origin` headers on `/v1/backoffice/*`), and make `services/backoffice/code/tsconfig.json` a single self-contained TypeScript config (`"include": ["src"]`, `"paths": {"@/*": ["./src/*"]}`).
**Precedent:** `services/api/code/app.py:38-50` and `services/ui/code/tsconfig.app.json`.
**Cost of changing:** Zero extra files; specified in `approach.md` and `plan.md` Step 1A and Step 2A.
**Status:** ✅ applied

## Accepted as-is

- **Direct Stripe REST API via `httpx` + `hmac` instead of adding the `stripe` Python package:** `httpx` is already in `services/api/requirements.txt` and used for Anthropic, Gemini, and Tavus; `Stripe-Signature` (`t=...,v1=...`) is 15 lines of standard `hmac.new(..., hashlib.sha256)` matching `tavus_sdr.py:verify_tavus_signature`, avoiding a new dependency and image rebuild.
- **Materialized `provider_base_costs` + single `coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)` formula:** Settled in `decision_log.md` (#1 & #2) so raw vendor usage converts deterministically into `raw_cost_usd`, `cost_usd`, and `aiorg_tokens` (`cost_usd * 10000`) without category margin tables.
- **Standalone `services/backoffice` SPA on port `3002` + `/v1/backoffice/*` with `SECURITY DEFINER` helpers:** Settled in `decision_log.md` (#4) so customer bundles never include Ception Labs backoffice code while `app_user` remains strictly RLS-bound on customer routes.
