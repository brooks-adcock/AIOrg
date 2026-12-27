# Approach — `26_12_25_billing`

## Overview

Deliver **Holistic AIOrg Token Metering (`10,000 AIOrg Tokens = $1.00`)**, **Customer Usage & Billing with Stripe (`services/ui`)**, and the **Ception Labs `backoffice` Control Plane (`services/backoffice` + `/v1/backoffice/*`)**:
1. **Schema, Materialized Provider Base Costs, Margin Rules & Audit Tables (`011_usage_and_billing.sql`):**
   - Extend `tenants` with `token_balance`, `credit_balance_usd`, Stripe customer/card metadata, auto-reload settings, default `margin_pct` override, and `docs/devops_plan.md` §9.5 deletion lifecycle columns (`status`, `flagged_for_deletion_at`, `purge_scheduled_at`, `purged_at`).
   - Create `provider_base_costs` (materialized vendor COGS rates per provider/meter, seeded and regularly synced), `billing_margin_rules` (global category `margin_pct` defaults), and `tenant_margin_overrides` (per-tenant category `margin_pct` overrides).
   - Extend `usage_events` with `raw_cost_usd`, `aiorg_tokens`, `margin_pct`, and `category`, and widen `source_type` to cover `'agent_run'`, `'agent_session'`, `'embedding'`, `'mcp_tool'`, `'chat_turn'`, `'document_commit'`, and `'compute'`.
   - Create RLS-protected `billing_ledger_entries` (tracking both `amount_tokens`/`balance_after_tokens` and `amount_usd`/`balance_after_usd` with unique `stripe_event_id` deduplication) plus staff-only `backoffice_staff` and append-only `backoffice_audit_log`.
2. **Holistic AIOrg Token Metering & `402` Allowance Gate (`aiorg/metering.py`, `llm.py`, `executor.py`, `supervisor/runner.py`, `chat.py`, `mcp_tools.py`, `commit.py`, `tavus_sdr.py`):**
   - Replace hardcoded `_MODEL_PRICING_PER_MILLION` in `llm.py` with `provider_base_costs` lookups (with in-memory TTL cache + fallback).
   - Record holistic `AIOrg Token` burn across normal LLM nodes, `Agent Supervisor` (`special_node`), in-app chat, MCP tools, Tavus `video_seconds`, document commits & S3/DB storage KB (`commit.py`), and execution `lambda_gb_seconds` (`compute`, including zero-LLM `python_connector` runs).
   - Enforce `UsageMeter.check_allowance` (`token_balance > 0`, `status == 'active'`, and `monthly_token_budget` when set) with HTTP `402 Payment Required`.
3. **Customer Stripe Billing API & `Usage & Billing` UI (`/v1/billing/*`, `/v1/webhooks/stripe`, `services/ui`):**
   - Implement buy-ahead AIOrg Token packs (`1M`, `5.25M`, `22M`, `115M`, custom), Stripe Hosted Checkout (`payment` + `setup`), Billing Portal, off-session auto-reload invoicing, and idempotent webhook processing.
   - Wire `'billing'` into `services/ui` displaying AIOrg Token balances, breakdowns, auto-reload controls, and Stripe pack checkout.
4. **Ception Labs `backoffice` API & Standalone SPA (`/v1/backoffice/*`, `services/backoffice`):**
   - Implement `aiorg/backoffice.py`, `aiorg/backoffice_auth.py`, and `handlers/backoffice.py` with disjoint staff auth (`aud: aiorg-backoffice` / `BACKOFFICE_STAFF_ALLOWLIST`), `SECURITY DEFINER` cross-tenant queries, mandatory `reason` audit logging (`backoffice_audit_log` + `aiorg-prod-security-audit`), provider base-cost sync/edit, global + per-tenant category `margin_pct` controls, USD + Token P&L, `Project=aiorg` AWS Cost Explorer / `$50` Budget insight, manual token adjustments, and §9.5 tenant flag/restore/purge execution.
   - Create `services/backoffice/` (React 19 + Vite 8 + Tailwind v4 + shadcn/ui on port `3002`, wired into `services/docker-compose.dev.yml`) adhering strictly to `docs/architecture/ui_framework.md`.

## Delegation & Verification Rule (Hard Invariant)

1. **Implementation delegees never write or edit test files.**
2. **Separate spec-driven test delegees** write unit, integration, and Playwright E2E tests directly from this spec and `change_contract.json`.

---

## Where the Code Goes

### 1. Environment, Compose & Database Migration (`devops/local/.env`, `services/docker-compose.dev.yml`, `services/db/migrations/011_usage_and_billing.sql`)
- **`devops/local/.env` & `services/docker-compose.dev.yml`:**
  - Add `STRIPE_SECRET_KEY=dl://0F713D87-D0AB-4857-B9B6-93F674253F8D/content`, `STRIPE_PUBLISHABLE_KEY=dl://C47BBCDF-C61B-43AD-B6BC-12723C3D7B63/content`, `STRIPE_WEBHOOK_SECRET=`, `BACKOFFICE_PORT=3002`, and `BACKOFFICE_STAFF_ALLOWLIST=brooks@ceptionlabs.ai,dev-staff`.
  - Add `backoffice` service (`./backoffice`, port `3002:3002`) to `services/docker-compose.dev.yml` and pass Stripe + Backoffice env vars to `api` and `worker`.
- **`services/db/migrations/011_usage_and_billing.sql` (wired into `services/db/Dockerfile.dev`):**
  - `ALTER TABLE tenants`:
    - `token_balance numeric(18, 2) not null default 0`
    - `credit_balance_usd numeric(14, 6) not null default 0`
    - `default_margin_pct numeric(5, 2)` (nullable tenant-wide cost+ margin override)
    - `stripe_customer_id text unique`, `stripe_default_payment_method_id text`, `payment_method_brand text`, `payment_method_last4 text`, `payment_method_exp_month integer`, `payment_method_exp_year integer`
    - `auto_reload_enabled boolean not null default false`, `auto_reload_threshold_usd numeric(14, 6) not null default 50.000000`, `auto_reload_pack_id text not null default 'growth_500'`, `billing_email text`
    - `status text not null default 'active' check (status in ('active', 'flagged_for_deletion', 'purged'))`
    - `flagged_for_deletion_at timestamptz`, `purge_scheduled_at timestamptz`, `purged_at timestamptz`
  - `CREATE TABLE IF NOT EXISTS provider_base_costs`:
    - `meter_key text primary key` (e.g. `anthropic:claude-sonnet-4-6:input`, `anthropic:claude-sonnet-4-6:output`, `anthropic:claude-opus-4-6:input`, `anthropic:claude-opus-4-6:output`, `google:gemini-2.5-pro:input`, `google:gemini-2.5-pro:output`, `google:gemini-2.5-flash:input`, `google:gemini-2.5-flash:output`, `tavus:video_seconds`, `aws:lambda_gb_seconds`, `aws:document_commit`, `aws:document_kilobytes`, `aws:embedding_tokens`, `aws:aurora_data_api_request`)
    - `provider text not null`, `meter_kind text not null`, `category text not null check (category in ('normal_node', 'special_node', 'tavus', 'document', 'compute'))`
    - `unit text not null`, `display_unit text not null`, `display_multiplier numeric(18, 6) not null default 1`
    - `raw_unit_cost_usd numeric(18, 10) not null check (raw_unit_cost_usd >= 0)`
    - `source text not null default 'catalog'`, `last_synced_at timestamptz not null default now()`, `updated_at timestamptz not null default now()`
  - `CREATE TABLE IF NOT EXISTS billing_margin_rules`:
    - `category text primary key check (category in ('normal_node', 'special_node', 'tavus', 'document', 'compute'))`
    - `margin_pct numeric(5, 2) not null default 30.00 check (margin_pct >= 0 and margin_pct < 100)`
    - `updated_at timestamptz not null default now()`, `updated_by text`
  - `CREATE TABLE IF NOT EXISTS tenant_margin_overrides`:
    - `tenant_id uuid not null references tenants(id) on delete cascade`
    - `category text not null check (category in ('normal_node', 'special_node', 'tavus', 'document', 'compute'))`
    - `margin_pct numeric(5, 2) not null check (margin_pct >= 0 and margin_pct < 100)`
    - `updated_at timestamptz not null default now()`, `updated_by text`
    - `primary key (tenant_id, category)`
  - `ALTER TABLE usage_events`:
    - Widen `source_type` check constraint to `('agent_run', 'agent_session', 'embedding', 'mcp_tool', 'chat_turn', 'document_commit', 'compute')`.
    - Add `raw_cost_usd numeric(12, 6) not null default 0`, `aiorg_tokens numeric(18, 2) not null default 0`, `margin_pct numeric(5, 2) not null default 30.00`, `category text not null default 'normal_node'`.
  - `CREATE TABLE IF NOT EXISTS billing_ledger_entries` (RLS-enabled for tenant reads):
    - `id uuid primary key`, `tenant_id uuid not null references tenants(id) on delete cascade`
    - `entry_type text not null check (entry_type in ('seed_grant', 'checkout_purchase', 'auto_reload', 'manual_adjustment', 'usage_debit', 'refund'))`
    - `amount_tokens numeric(18, 2) not null default 0`, `balance_after_tokens numeric(18, 2) not null default 0`
    - `amount_usd numeric(14, 6) not null`, `paid_amount_usd numeric(14, 6) not null default 0`, `bonus_pct numeric(5, 2) not null default 0`, `balance_after_usd numeric(14, 6) not null`
    - `pack_id text`, `stripe_event_id text unique`, `stripe_checkout_session_id text`, `stripe_invoice_id text`, `stripe_payment_intent_id text`, `invoice_pdf_url text`, `hosted_invoice_url text`
    - `usage_event_id uuid references usage_events(id) on delete set null`, `description text not null default ''`, `actor_id text`, `metadata jsonb not null default '{}'::jsonb`, `created_at timestamptz not null default now()`
  - `CREATE TABLE IF NOT EXISTS backoffice_staff` & `CREATE TABLE IF NOT EXISTS backoffice_audit_log`:
    - `backoffice_staff`: `email text primary key`, `display_name text not null`, `role text not null default 'founder'`, `is_active boolean not null default true`, `created_at timestamptz not null default now()`.
    - `backoffice_audit_log`: `id uuid primary key`, `actor_id text not null`, `action text not null`, `target_tenant_id uuid`, `resource_id text`, `reason text not null`, `before_state jsonb`, `after_state jsonb`, `ip_address text`, `request_id text`, `created_at timestamptz not null default now()`.
  - `SECURITY DEFINER` functions for tenant billing state, atomic token/USD delta updates, Stripe webhook tenant resolution, and cross-tenant backoffice queries/mutations.

### 2. Holistic Metering, Materialized Base Costs & Allowance Gate (`aiorg/metering.py`, `llm.py`, `executor.py`, `supervisor/runner.py`, `chat.py`, `mcp_tools.py`, `commit.py`, `specialist_agents/tavus_sdr.py`)
- **`AIORG_TOKENS_PER_USD = Decimal("10000")`.**
- **`UsageMeter.record(conn, event)`:**
  - Resolves `raw_unit_cost_usd` from `provider_base_costs` (if not explicitly provided on `event`) and resolves effective `margin_pct` (`tenant_margin_overrides` → `tenants.default_margin_pct` → `billing_margin_rules` → `30%`).
  - Computes `raw_cost_usd`, `cost_usd = raw_cost_usd / (1 - margin_pct / 100)`, and `aiorg_tokens = cost_usd * 10000`.
  - Inserts into `usage_events`, atomically decrements `tenants.token_balance` and `tenants.credit_balance_usd`, inserts a `usage_debit` row in `billing_ledger_entries`, and triggers off-session auto-reload if `auto_reload_enabled` and `credit_balance_usd < auto_reload_threshold_usd`.
- **Holistic Call Sites:**
  - `llm.py`: reads token unit costs from `provider_base_costs` (fallback to default catalog when DB unavailable in pure unit tests).
  - `executor.py` & `supervisor/runner.py`: records LLM tokens (`category = 'special_node'` for supervisor, `'normal_node'` for standard LLM agents) **plus** execution `lambda_gb_seconds` (`category = 'compute'`) on every run (including `python_connector` runs).
  - `chat.py` & `mcp_tools.py`: records LLM tokens and `lambda_gb_seconds`.
  - `commit.py`: records `document_commit` and `document_kilobytes` (`category = 'document'`) on every context version commit.
  - `specialist_agents/tavus_sdr.py`: records `video_seconds` (`category = 'tavus'`) using `provider_base_costs` (`tavus:video_seconds`).
- **Hard Allowance Gate (`UsageMeter.check_allowance`):**
  - Blocks when `tenants.status != 'active'`, `tenants.token_balance <= 0`, or monthly token budget is exceeded; wired into `nodes.py`, `handlers/nodes.py`, `chat.py`, `handlers/chat.py`, `handlers/embed.py`, `executor.py`, and `supervisor/runner.py`.

### 3. Customer Billing API & `Usage & Billing` View (`aiorg/billing.py`, `handlers/billing.py`, `services/ui`)
- **REST Endpoints (`/v1/billing/*`, `/v1/webhooks/stripe`):**
  - `GET /v1/billing/overview`: returns `billing` (`token_balance`, `credit_balance_usd`, `monthly_token_budget`, `payment_method`, `auto_reload`), `packs` (with `tokens_granted` and `credit_usd`), `usage_summary` (in `aiorg_tokens` and `cost_usd` by category, department, node, and daily burn), `ledger`, and `is_admin`.
  - `PATCH /v1/billing/settings`, `POST /v1/billing/checkout-session`, `POST /v1/billing/setup-session`, `POST /v1/billing/portal-session`, `POST /v1/billing/auto-reload/trigger`, `POST /v1/webhooks/stripe`.
- **Customer UI (`services/ui/code/src/components/billing/usage-billing-view.tsx`):**
  - Displays **AIOrg Tokens** across all balance, KPI, and usage breakdown surfaces, with USD shown on Stripe pack purchase cards and invoice history.

### 4. Ception Labs `backoffice` Backend & Standalone SPA (`aiorg/backoffice.py`, `aiorg/backoffice_auth.py`, `handlers/backoffice.py`, `services/backoffice/`)
- **Backoffice REST API (`/v1/backoffice/*`):**
  - `GET /v1/backoffice/me`: verifies staff identity (`brooks@ceptionlabs.ai` / `dev-staff`).
  - `GET /v1/backoffice/overview`: platform-wide P&L (Prepaid Cash Collected, Unearned Token Liability, Earned Consumption Revenue, Metered COGS by provider/category, Realized Gross Profit & Margin %, Top-Down `Project=aiorg` AWS Cost Explorer & `$50` Budget summary, Net Margin, and per-tenant rollup).
  - `GET /v1/backoffice/rates`, `PATCH /v1/backoffice/rates/{meter_key}`, `POST /v1/backoffice/rates/sync`: inspect, update, and sync materialized `provider_base_costs` (requires `reason` on PATCH).
  - `GET /v1/backoffice/margins`, `PATCH /v1/backoffice/margins/global`, `PUT /v1/backoffice/tenants/{tenant_id}/margins`: inspect and update global category `margin_pct` (`normal_node`, `special_node`, `tavus`, `document`, `compute`) and per-tenant `margin_pct` overrides (requires `reason`).
  - `GET /v1/backoffice/tenants`, `GET /v1/backoffice/tenants/{tenant_id}`, `POST /v1/backoffice/tenants/{tenant_id}/adjust-tokens`, `POST /v1/backoffice/tenants/{tenant_id}/flag-deletion`, `POST /v1/backoffice/tenants/{tenant_id}/restore`, `POST /v1/backoffice/tenants/{tenant_id}/purge`: tenant drilldown, manual AIOrg Token adjustments, and `docs/devops_plan.md` §9.5 flag/restore/purge lifecycle (all requiring `reason` and logging to `backoffice_audit_log` + security audit log).
  - `GET /v1/backoffice/audit-log`: returns immutable staff audit log entries.
- **Standalone Backoffice SPA (`services/backoffice/code/`):**
  - React 19 + Vite 8 + Tailwind v4 + shadcn/ui on port `3002`, sharing the semantic token system (`src/index.css` + `scripts/check-tokens.mjs`).
  - 4 primary navigation tabs:
    1. **`P&L, Usage & AWS Cost` (`data-testid="backoffice-tab-overview"`):** Cash vs. Earned Revenue, COGS, Gross Profit, `Project=aiorg` AWS Cost Explorer service breakdown + `$50` Budget bar, and usage burn by category/provider.
    2. **`Rates & Margins` (`data-testid="backoffice-tab-rates"`):** Materialized `provider_base_costs` table with **Sync Provider Rates** button and inline rate editing, plus Global Category Margin % cards (`normal_node`, `special_node`, `tavus`, `document`, `compute`).
    3. **`Tenants & Lifecycle` (`data-testid="backoffice-tab-tenants"`):** Tenant table & detail drawer with per-tenant `margin_pct` overrides, manual AIOrg Token grant/debit, and §9.5 **Flag for Deletion (30d)** / **Restore** / **Immediate Purge** controls (with mandatory `reason` input).
    4. **`Audit Log` (`data-testid="backoffice-tab-audit"`):** Append-only staff action log showing timestamp, staff actor, target tenant, action, before/after state, and `reason`.
