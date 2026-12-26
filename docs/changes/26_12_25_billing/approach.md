# Approach — `26_12_25_billing`

## Overview

Deliver **AIOrg Usage & Billing** across Postgres, FastAPI (`services/api`), Stripe (`Ception Labs LLC sandbox` locally via `dl://` Dashlane keys), and React (`services/ui`):
1. **Schema & Tenant Ledger (`011_usage_and_billing.sql`):** Extend `tenants` with Stripe customer, saved card metadata, prepaid `credit_balance_usd`, and auto-reload settings; add `raw_cost_usd` to `usage_events`; create RLS-protected `billing_ledger_entries` with idempotent `stripe_event_id` deduplication; and provide `SECURITY DEFINER` helpers for `app_user`.
2. **30% Gross Margin Metering & Hard Allowance Gate (`aiorg/metering.py`, `aiorg/billing.py`):** Compute `cost_usd = round(raw_cost_usd / 0.70, 6)` on every metered event, atomically debit `tenants.credit_balance_usd`, record `usage_debit` ledger rows, trigger off-session auto-reload when below threshold, and enforce `UsageMeter.check_allowance` (`402 Payment Required` when `credit_balance_usd <= 0`).
3. **Stripe Checkout, Setup, Portal, Auto-Reload Invoicing & Webhooks (`aiorg/billing.py`, `handlers/billing.py`):** Implement `/v1/billing/*` and `/v1/webhooks/stripe` against the Stripe REST API (`https://api.stripe.com/v1`) with deterministic local/test fallback when running offline tests, plus `scripts/setup_stripe_sandbox.py` to idempotently provision the credit pack catalog and portal config in the Stripe sandbox.
4. **Role-Scoped `Usage & Billing` UI (`services/ui/code/src/components/billing/usage-billing-view.tsx`):** Wire the left-nav `Usage & Billing` view (`view = 'billing'`) with KPI cards, buy-ahead credit pack selector, auto-reload controls, card-on-file & portal actions (gated by `is_admin`), usage breakdowns, and credit ledger / invoice history.

## Delegation & Verification Rule (Hard Invariant)

1. **Implementation delegees never write or edit test files.**
2. **Separate spec-driven test delegees** write unit, integration, and Playwright E2E tests directly from this spec and `change_contract.json`.

---

## Where the Code Goes

### 1. Environment & Database Migration (`devops/local/.env`, `services/docker-compose.dev.yml`, `services/db/migrations/011_usage_and_billing.sql`)
- **`devops/local/.env` & `services/docker-compose.dev.yml`:**
  - Add `STRIPE_SECRET_KEY=dl://0F713D87-D0AB-4857-B9B6-93F674253F8D/content`, `STRIPE_PUBLISHABLE_KEY=dl://C47BBCDF-C61B-43AD-B6BC-12723C3D7B63/content`, and `STRIPE_WEBHOOK_SECRET=` to `devops/local/.env` and pass them into `api` and `worker` in `services/docker-compose.dev.yml`.
- **`services/db/migrations/011_usage_and_billing.sql` (wired into `services/db/Dockerfile.dev`):**
  - `ALTER TABLE tenants`:
    - `stripe_customer_id text unique`
    - `stripe_default_payment_method_id text`
    - `payment_method_brand text`
    - `payment_method_last4 text`
    - `payment_method_exp_month integer`
    - `payment_method_exp_year integer`
    - `credit_balance_usd numeric(14, 6) not null default 0`
    - `auto_reload_enabled boolean not null default false`
    - `auto_reload_threshold_usd numeric(14, 6) not null default 50.000000 check (auto_reload_threshold_usd >= 0)`
    - `auto_reload_pack_id text not null default 'growth_500'`
    - `billing_email text`
  - `ALTER TABLE usage_events ADD COLUMN IF NOT EXISTS raw_cost_usd numeric(12, 6) not null default 0;`
  - `CREATE TABLE IF NOT EXISTS billing_ledger_entries`:
    - `id uuid primary key`
    - `tenant_id uuid not null references tenants(id) on delete cascade`
    - `entry_type text not null check (entry_type in ('seed_grant', 'checkout_purchase', 'auto_reload', 'manual_adjustment', 'usage_debit', 'refund'))`
    - `amount_usd numeric(14, 6) not null`
    - `paid_amount_usd numeric(14, 6) not null default 0`
    - `bonus_pct numeric(5, 2) not null default 0`
    - `balance_after_usd numeric(14, 6) not null`
    - `pack_id text`
    - `stripe_event_id text unique`
    - `stripe_checkout_session_id text`
    - `stripe_invoice_id text`
    - `stripe_payment_intent_id text`
    - `invoice_pdf_url text`
    - `hosted_invoice_url text`
    - `usage_event_id uuid references usage_events(id) on delete set null`
    - `description text not null default ''`
    - `actor_id text`
    - `metadata jsonb not null default '{}'::jsonb`
    - `created_at timestamptz not null default now()`
    - Enable & force RLS (`tenant_isolation_policy`), grant `select, insert, update, delete` to `app_user`.
  - `SECURITY DEFINER` functions (granted `EXECUTE` to `app_user`):
    - `get_tenant_billing_state(p_tenant_id uuid)`
    - `update_tenant_billing_settings(p_tenant_id uuid, p_auto_reload_enabled boolean, p_auto_reload_threshold_usd numeric, p_auto_reload_pack_id text, p_billing_email text, p_monthly_token_budget bigint, p_update_budget boolean)`
    - `update_tenant_stripe_customer(p_tenant_id uuid, p_stripe_customer_id text, p_pm_id text, p_brand text, p_last4 text, p_exp_month integer, p_exp_year integer)`
    - `apply_tenant_credit_delta(p_tenant_id uuid, p_delta_usd numeric) returns numeric`
    - `resolve_tenant_by_stripe_customer(p_stripe_customer_id text) returns uuid`

### 2. Metering, 30% Margin & Allowance Enforcement (`services/api/code/aiorg/metering.py`, `seed.py`, `nodes.py`, `chat.py`, `executor.py`, `supervisor/runner.py`)
- **`services/api/code/aiorg/metering.py`:**
  - `GROSS_MARGIN_TARGET = Decimal("0.30")` (`COST_DIVISOR = Decimal("0.70")`).
  - `UsageMeter.record(conn, event)`:
    - Computes `raw_cost = (quantity * unit_cost).quantize(Decimal("0.000001"))`.
    - Computes customer-billed `billed_cost = (raw_cost / Decimal("0.70")).quantize(Decimal("0.000001"))` when `raw_cost > 0` else `Decimal("0.000000")` (if caller passes `event.billed_cost_usd` explicitly or `raw_cost == 0`, handles cleanly).
    - Inserts into `usage_events` (`raw_cost_usd = raw_cost`, `cost_usd = billed_cost`).
    - When `billed_cost > 0`:
      - Calls `select apply_tenant_credit_delta(%s, %s) as balance_after` with `(-billed_cost)`.
      - Inserts a `usage_debit` row into `billing_ledger_entries` (`amount_usd = -billed_cost`, `balance_after_usd = balance_after`, `usage_event_id = event_id`, `description = f"{event.source_type}: {event.provider} ({event.meter_kind})"`).
      - Invokes `billing.maybe_trigger_auto_reload_in_conn(conn, tenant_id=event.tenant_id, balance_after_usd=balance_after)` (non-blocking / safe so a reload error never aborts an in-flight agent commit).
  - `UsageMeter.check_allowance(conn, *, tenant_id: UUID, agent_id: UUID | None = None) -> bool`:
    - Reads `get_tenant_billing_state(tenant_id)`.
    - If `credit_balance_usd <= 0`: returns `False`.
    - If `monthly_token_budget is not None`: sums current calendar month's token `quantity` in `usage_events` (`where tenant_id = %s and unit = 'token' and created_at >= date_trunc('month', now())`); if `>= monthly_token_budget`, returns `False`.
    - Returns `True`.
- **Allowance Gate Call Sites:**
  - `services/api/code/aiorg/nodes.py` (`trigger_agent_run`) & `handlers/nodes.py`: check `usage_meter.check_allowance`; raise `AllowanceExceededError("Prepaid credit balance exhausted. Top up credits in Usage & Billing.")` → HTTP `402 Payment Required`.
  - `services/api/code/aiorg/chat.py` (`iter_chat_turn_events`) & `handlers/chat.py`: check `usage_meter.check_allowance` before invoking LLM; raise `PermissionError` / HTTP `402 Payment Required`.
  - `services/api/code/aiorg/executor.py` (`execute_agent_run`) & `services/api/code/aiorg/supervisor/runner.py` (`execute_supervisor_run`): check `usage_meter.check_allowance` before invoking LLM; if `False`, mark run `failed` with `"Usage allowance exceeded (insufficient prepaid credit balance)"` without retrying.
  - `services/api/code/aiorg/seed.py` (`seed_dogfood`): ensure `dogfood` tenant has an initial `seed_grant` ledger entry (`$500.00`) and `credit_balance_usd >= 500.00` on initial seed or `reset=True`.

### 3. Stripe Service & Billing API (`services/api/code/aiorg/billing.py`, `services/api/code/handlers/billing.py`, `scripts/setup_stripe_sandbox.py`)
- **Credit Pack Catalog (`CREDIT_PACKS`):**
  - `starter_100`: `paid_usd = 100`, `bonus_pct = 0`, `credit_usd = 100`
  - `growth_500`: `paid_usd = 500`, `bonus_pct = 5`, `credit_usd = 525`
  - `scale_2000`: `paid_usd = 2000`, `bonus_pct = 10`, `credit_usd = 2200`
  - `enterprise_10000`: `paid_usd = 10000`, `bonus_pct = 15`, `credit_usd = 11500`
  - `resolve_pack_or_custom(pack_id, custom_amount_usd)`: validates custom amount (`25 <= amount <= 100000`) and computes bonus (`>=10000` → 15%, `>=2000` → 10%, `>=500` → 5%, else 0%).
- **Stripe API Client & Sandbox Provisioning:**
  - Uses `httpx` with `Authorization: Bearer {STRIPE_SECRET_KEY}` against `https://api.stripe.com/v1` (form-encoded body for Stripe v1 POST endpoints).
  - When `STRIPE_BACKEND=mock` (or `STRIPE_SECRET_KEY` is unset in offline test runs, or `simulate_immediate=True` is passed in non-prod dev/test mode), provides deterministic synthetic Stripe IDs (`cus_...`, `cs_test_...`, `in_test_...`, `pm_test_...`) and can immediately fulfill checkout/setup in local dogfood/E2E tests while also supporting live calls against `Ception Labs LLC sandbox` (`acct_1UqSt3AbVXpsaHi6`).
  - `scripts/setup_stripe_sandbox.py`: Idempotently creates the `AIOrg Prepaid Credits` product, the 4 tiered Prices (`starter_100`, `growth_500`, `scale_2000`, `enterprise_10000`), and a default Stripe Billing Portal configuration in `Ception Labs LLC sandbox`.
- **REST Endpoints (`services/api/code/handlers/billing.py`, mounted in `app.py`):**
  - `GET /v1/billing/overview`: Authenticated (`view` for all users). Returns `billing` state (`credit_balance_usd`, `monthly_token_budget`, `stripe_customer_id`, `payment_method`, `auto_reload`), `packs`, `usage_summary` (`totals`, `by_category`, `by_department`, `by_agent`, `daily_spend`), `ledger` (recent `billing_ledger_entries`), and `is_admin`.
  - `PATCH /v1/billing/settings`: Tenant Admin (`is_admin`). Updates `auto_reload_enabled`, `auto_reload_threshold_usd`, `auto_reload_pack_id`, `billing_email`, `monthly_token_budget`.
  - `POST /v1/billing/checkout-session`: Tenant Admin (`is_admin`). Creates a Stripe Hosted Checkout Session (`mode="payment"`, `payment_intent_data[setup_future_usage]="off_session"`, `invoice_creation[enabled]="true"`) with `metadata` (`tenant_id`, `pack_id`, `paid_amount_usd`, `credit_amount_usd`, `bonus_pct`, `actor_id`). Supports `simulate_complete: bool = False` in non-prod so operators/E2E tests can test instant checkout completion on localhost without external webhook tunneling.
  - `POST /v1/billing/setup-session`: Tenant Admin (`is_admin`). Creates a Stripe Hosted Checkout Session (`mode="setup"`) to save/update the tenant's default card on file (with `simulate_card` option in non-prod for local/E2E testing).
  - `POST /v1/billing/portal-session`: Tenant Admin (`is_admin`). Creates a Stripe Billing Portal session (`/v1/billing_portal/sessions`) returning `{ portal_url }`.
  - `POST /v1/billing/auto-reload/trigger`: Tenant Admin (`is_admin`). Triggers an off-session Stripe Invoice (`POST /v1/invoiceitems` + `POST /v1/invoices` with `auto_advance=true`, `collection_method="charge_automatically"`) against the saved card on file.
  - `POST /v1/webhooks/stripe`: Public webhook endpoint; verifies `Stripe-Signature` (`t=...,v1=...` HMAC-SHA256 using `STRIPE_WEBHOOK_SECRET`, or allows unsigned in non-prod when `ALLOW_UNSIGNED_WEBHOOKS=1` and `STRIPE_WEBHOOK_SECRET` is empty) and idempotently processes `checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, and `setup_intent.succeeded`.
  - Preserve backward-compatible `GET /v1/usage/summary` alongside `/v1/billing/overview`.

### 4. Frontend `Usage & Billing` View (`services/ui/code/src/components/billing/usage-billing-view.tsx`)
- **`services/ui/code/src/components/app-shell.tsx` & `services/ui/code/src/App.tsx`:**
  - Add `'billing'` to `AppView`: `export type AppView = 'map' | 'secrets' | 'flags' | 'crm' | 'reports' | 'access' | 'billing'`.
  - Set `view: 'billing'` on `{ icon: ReceiptIcon, label: 'Usage & Billing', view: 'billing' }` in `NAV` and `SUBTITLE.billing = 'Usage & Billing'`.
  - Render `<UsageBillingView />` when `activeView === 'billing'` and allow `ChatSidebar` `onNavigateView` to navigate to `'billing'`.
- **`services/ui/code/src/components/billing/usage-billing-view.tsx`:**
  - Uses semantic design tokens only (`bg-card`, `bg-background`, `bg-muted`, `text-foreground`, `text-muted-foreground`, `border-border`, `Badge`, `Button`, `Card`, `Input`, `Label`, `Tabs`).
  - **KPI Strip:**
    - `data-testid="billing-balance-card"`: Current Prepaid Credit Balance (`$500.00`), status badge (`Healthy` / `Low Balance` / `Depleted`), and 30% margin / metered rate note.
    - `data-testid="billing-spend-card"`: Total Billed Spend, Total Tokens (`llm` + `chat` + `supervision`), and Tavus Video Seconds.
    - `data-testid="billing-payment-method-card"`: Saved card on file (`Visa •••• 4242 · exp 12/2029` or `No card on file`) with `Add / Update Card` (`data-testid="billing-setup-card-btn"`) and `Stripe Billing Portal` (`data-testid="billing-portal-btn"`) buttons for admins.
    - `data-testid="billing-autoreload-card"`: Auto-Reload status badge (`Enabled` / `Disabled`), threshold, and pack summary.
  - **Three In-View Tabs (`Buy Credits & Settings` | `Usage Breakdown` | `Credit Ledger & Invoices`):**
    1. **`Buy Credits & Settings` (`data-testid="billing-tab-packs"`):**
       - Credit pack cards (`data-testid="credit-pack-starter_100"`, `credit-pack-growth_500`, `credit-pack-scale_2000`, `credit-pack-enterprise_10000`, `credit-pack-custom`) showing Pay amount, Bonus badge (`+5%`, `+10%`, `+15%`), Credited USD, and **Buy Credits** button (`data-testid="billing-buy-credits-btn"`).
       - Auto-Reload configuration card (`data-testid="billing-autoreload-form"`) with enable toggle (`data-testid="autoreload-toggle"`), threshold input (`data-testid="autoreload-threshold-input"`), reload pack selector (`data-testid="autoreload-pack-select"`), **Save Auto-Reload Settings** button (`data-testid="autoreload-save-btn"`), and **Trigger Reload Now** button (`data-testid="autoreload-trigger-btn"`).
       - Read-only notice for non-admin users (`data-testid="billing-readonly-notice"`).
    2. **`Usage Breakdown` (`data-testid="billing-tab-usage"`):**
       - Spend & volume by **Source Category** (`Agent Runs`, `Agent Supervisor`, `In-App Chat`, `MCP Tool Calls`, `Tavus Video`), **Department Swimlane**, and **Agent / Model**.
    3. **`Credit Ledger & Invoices` (`data-testid="billing-tab-ledger"`):**
       - Chronological table (`data-testid="billing-ledger-row"`) showing timestamp, type badge (`seed_grant`, `checkout_purchase`, `auto_reload`, `usage_debit`), description, credit delta (`+$525.00` / `-$0.0210`), resulting balance, and Stripe Invoice link when present.
