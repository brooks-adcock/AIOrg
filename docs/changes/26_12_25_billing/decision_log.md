# Decision Log

**Branch:** `26_12_25_billing`
**Created:** `2026-12-25`

## Context

`usage_events` records partial usage today, `UsageMeter.check_allowance()` in `services/api/code/aiorg/metering.py` is stubbed (`return True`), `llm.py` uses a hardcoded `_MODEL_PRICING_PER_MILLION` dict, non-LLM resources (Tavus video cost, document commits/storage, and Lambda compute seconds) are not unified into token burn, the `Usage & Billing` left-nav button in `services/ui` is unwired, and Ception Labs has no internal control plane (`backoffice`) to manage rates, margins, P&L / AWS cost telemetry, or `docs/devops_plan.md` §9.5 tenant offboarding.

## Code Quality Review Refinements (2026-12-27)

1. **Post-Commit Auto-Reload via `db.after_commit`:** Moved off-session Stripe auto-reload out of `UsageMeter.record`'s open transaction into a post-commit hook (`db.after_commit`) running on a fresh `db.connect(tenant_id=...)` connection so Stripe I/O never holds `tenants FOR UPDATE` locks and rolled-back transactions never trigger charges.
2. **Single Rate Cache & Unified Compute Metering:** Removed duplicate `_LLM_RATE_CACHE` from `llm.py` in favor of `metering.get_provider_base_cost`, consolidated `lambda_gb_seconds` metering into `UsageMeter.record_compute` (including non-LLM `python_connector` runs), and replaced `get_margin_settings`'s full tenant usage scan with `backoffice_list_tenant_margin_overrides()`.
3. **Security & Contract Fixes:** Switched `process_stripe_webhook` tenant lookup off `admin=True` to regular `app_user` (`SECURITY DEFINER`), added `app.current_tenant_id` guard to `update_tenant_stripe_metadata`, preserved Auth0 trailing-slash `iss` in `backoffice_auth.py`, isolated `purge_tenant` secret/S3 cleanup with warning logs, normalized empty Stripe IDs to `NULL`, added `clear_billing_email` and optional JSON bodies on setup/portal session routes, and fixed `backoffice_list_tenants()` revenue/COGS totals.
4. **File Decomposition (<1k lines):** Split `011_usage_and_billing.sql` into `011_usage_and_billing.sql` + `012_backoffice_functions.sql`, `aiorg/billing.py` into `aiorg/billing/{packs,stripe_client,service,webhooks,__init__}.py`, `usage-billing-view.tsx` into 6 billing UI modules, and `services/backoffice/code/src/App.tsx` into `App.tsx` + `lib/` + `components/ui/primitives.tsx` + `tabs/` while wiring all previously dropped UI panels.

## Architecture Review Refinements (2026-12-27)

1. **Pre-Stream `402` Allowance Gate on Chat Turns (`F1`):**
   - **Context:** `POST /v1/chat/threads/{id}/messages` defaults to `stream: true` (`StreamingResponse`), which commits HTTP `200 OK` headers before `iter_chat_turn_events` begins, while `test_chat.py` requires `404` on unknown/other-user threads.
   - **Decision:** Define `AllowanceExceededError(PermissionError)` in `aiorg/metering.py`, invoke `usage_meter.require_allowance` inside `handlers/chat.py:_ensure_thread_exists` immediately after `chat.get_thread` succeeds (and at the start of `chat.iter_chat_turn_events` before inserting into `chat_messages`), and map `AllowanceExceededError` to `402 Payment Required` in `handlers/chat.py` and `handlers/nodes.py`.
2. **Dogfood Seed & Reset Manual Balance/Budget Adjustment (`F2`):**
   - **Context:** `seed_dogfood()` commits ~60 starter documents via `commit.commit_document`. Adding seed-specific bypass logic to `commit.commit_document` would leak test/seed concerns into production commit code.
   - **Decision:** Keep `commit.commit_document` pure; at the end of `seed.py:seed_dogfood()` (after starter documents are committed, and on `reset=True`), directly reset `dogfood`'s `usage_events` and `billing_ledger_entries` and set `token_balance = 5,000,000`, `monthly_token_budget = NULL`, `margin_pct = NULL`, `status = 'active'`, and the single `5,000,000` `seed_grant` ledger row.
3. **Fault-Isolated Auto-Reload & Multi-Key Ledger Idempotency (`F3`):**
   - **Context:** A single agent run calls `UsageMeter.record` multiple times inside an open transaction, and off-session auto-reload invoices may be confirmed synchronously and via `invoice.paid` webhooks.
   - **Decision:** Add unique partial indexes on `billing_ledger_entries(stripe_invoice_id)` and `billing_ledger_entries(stripe_checkout_session_id)` alongside `stripe_event_id`, trigger auto-reload only on the downward threshold crossing, and isolate auto-reload errors in `try/except` so Stripe/card failures never roll back `usage_events` or `commit_document`.
4. **Active-Tenant Worker Claim & Non-Retryable Allowance Failures (`F4`):**
   - **Context:** `claim_ready_agent_runs` did not check `tenants.status = 'active'`, and `executor._classify_run_failure` defaulted unknown exceptions to `is_retryable = True`.
   - **Decision:** Filter `t.status = 'active'` in `claim_ready_agent_runs`, check `usage_meter.check_allowance` before provider execution in `executor.py` and `supervisor/runner.py`, and classify `AllowanceExceededError` as non-retryable (`is_retryable = False`).
5. **Backoffice `:3002` CORS & Self-Contained `tsconfig.json` (`F5`):**
   - **Context:** `services/backoffice` runs on port `3002` and `touch_list` includes a single `services/backoffice/code/tsconfig.json`.
   - **Decision:** Add `http://localhost:3002`, `http://127.0.0.1:3002`, and `https://backoffice.aiorg.ceptionlabs.ai` to `CORSMiddleware` in `services/api/code/app.py` (rejecting non-backoffice browser `Origin` headers on `/v1/backoffice/*`) and use a self-contained `tsconfig.json` in `services/backoffice/code/`.

## Decisions Made

1. **Holistic `AIOrg Token` Currency (`10,000 AIOrg Tokens = $1.00`, Single Balance Column):**
   - Everything a tenant consumes in AIOrg — LLM input/output/thinking/search tokens, `Agent Supervisor` runs, Tavus `video_seconds`, document commits & S3/DB storage KB, vector embeddings, and execution `lambda_gb_seconds` (including zero-LLM `python_connector` runs) — converts into **AIOrg Token** burn (`aiorg_tokens = billed_usd * 10000`) against `tenants.token_balance`.
   - `tenants.token_balance` (and `auto_reload_threshold_tokens`) is the sole balance representation on `tenants` (no redundant `credit_balance_usd` column).
   - Customers in `services/ui` see **AIOrg Tokens** across all balance, node, department, and usage breakdown surfaces, and only see USD on Stripe pack purchases and invoices.
   - Seed `dogfood` with **`5,000,000 AIOrg Tokens`** (`seed_grant`).
2. **Materialized `provider_base_costs` + Single Per-Tenant Cost+ `margin_pct` (No Category Margin Tables or Static Sell Prices):**
   - Because raw Bedrock, Anthropic, Gemini, and Tavus responses return token counts or seconds rather than USD cost, AIOrg materializes vendor unit rates in Postgres (`provider_base_costs`), synced regularly and editable in `backoffice` (replacing `_MODEL_PRICING_PER_MILLION` in `llm.py`).
   - Customer pricing is strictly **cost+ margin** (`billed_usd = raw_cost_usd / (1 - margin_pct / 100)`), with a single global default (`platform_billing_settings.default_margin_pct = 30.00`) and a single nullable per-tenant override (`tenants.margin_pct`) — no separate category margin tables.
3. **Tiered Buy-Ahead AIOrg Token Packs & Off-Session Auto-Reload via Stripe:**
   - `starter_100`: Pay `$100` (`0%` bonus) → `1,000,000 AIOrg Tokens`
   - `growth_500`: Pay `$500` (`+5%` bonus) → `5,250,000 AIOrg Tokens`
   - `scale_2000`: Pay `$2,000` (`+10%` bonus) → `22,000,000 AIOrg Tokens`
   - `enterprise_10000`: Pay `$10,000` (`+15%` bonus) → `115,000,000 AIOrg Tokens`
   - `custom`: Custom USD purchase (`$25`–`$100,000`), earning tier-matched bonus and `paid_usd * (1 + bonus) * 10,000` AIOrg Tokens.
   - Zero-PCI card handling via Stripe Hosted Checkout (`payment` with `setup_future_usage="off_session"` and `setup` mode), Stripe Billing Portal, and off-session Stripe Invoicing for automatic reload.
4. **Standalone Ception Labs `backoffice` Service (`services/backoffice`, `/v1/backoffice/*`):**
   - Named **`backoffice`** (`services/backoffice` on `:3002` / `backoffice.aiorg.ceptionlabs.ai`, `/v1/backoffice/*`) to avoid colliding with customer `admin`, `supervisor`, or `operations`.
   - Enforces 5 security practices: (1) separate SPA bundle & CORS origin, (2) disjoint staff token audience (`aud: aiorg-backoffice`) and `backoffice_staff` allowlist rejecting all customer tokens, (3) `SECURITY DEFINER` cross-tenant DB functions keeping `app_user` RLS intact, (4) mandatory `reason` + append-only `backoffice_audit_log` (and 365-day `aiorg-prod-security-audit` log), and (5) future edge CIDR allowlisting (`BACKOFFICE_ALLOWED_CIDRS` noted as a future todo).
   - Provides P&L (Cash Collected, Unearned Token Liability, Earned Revenue, Metered COGS, Gross Profit), `Project=aiorg` AWS Cost Explorer & `$50` Budget insight (`docs/devops_plan.md` §8.4), provider base-cost sync/editing, global default + per-tenant `tenants.margin_pct` controls, manual token adjustments, and `docs/devops_plan.md` §9.5 tenant flag/restore/purge controls.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| How should the internal Ception Labs admin system be named and hosted? | Named **`backoffice`** (`services/backoffice` on `:3002` / `backoffice.aiorg.ceptionlabs.ai` + `/v1/backoffice/*`) as a standalone SPA and API boundary with disjoint staff auth and audit logging; hold CIDR filtering as a future todo. |
| How should rates, margins, and holistic costs be modeled? | Materialize vendor unit costs in `provider_base_costs` (synced regularly + editable in `backoffice`), store a single global `platform_billing_settings.default_margin_pct` (`30%`) + nullable per-tenant `tenants.margin_pct` override, and convert everything into **AIOrg Token** burn at **`10,000 AIOrg Tokens = $1.00`** against `tenants.token_balance`. |
| Which `docs/devops_plan.md` operations and cost metrics belong in `backoffice` now? | Include per-execution Lambda compute + S3/document metering, bottom-up vs. top-down `Project=aiorg` AWS Cost Explorer / `$50` Budget insight (§8.4), manual token adjustments, and §9.5 tenant flag/restore/purge controls; keep §9.6 individual DSAR deferred. |

## References

- `docs/devops_plan.md` (§8.4, §9.5, §9.6, §13.1.1)
- `docs/prd/prd.md` (§ Metering and billing)
- `docs/architecture/api_contract.md`
- `docs/architecture/data_architecture.md`
- `../CeptionLabs/business-plan/operating-plan.md` (§2 Commercial model)
