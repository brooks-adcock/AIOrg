# Distillation

**Branch:** `26_12_25_billing`

## Purpose of This Change

Implement **AIOrg Usage & Billing** backed by **Stripe** (`Ception Labs LLC sandbox` locally via Dashlane `dl://` keys in `devops/local/.env`) and Postgres (`usage_events`, `billing_ledger_entries`, and `tenants` billing columns):
1. **Zero-PCI Card-on-File & Buy-Ahead USD Credit Packs:** Tenants purchase prepaid USD credit packs (`$100` [0%], `$500` [+5% → `$525`], `$2,000` [+10% → `$2,200`], `$10,000` [+15% → `$11,500`], or custom `$25`–`$100,000`) via **Stripe Hosted Checkout** (`mode="payment"`, `payment_intent_data.setup_future_usage="off_session"`, `invoice_creation.enabled=true`), save/update cards via Hosted Checkout (`mode="setup"`), and manage cards/invoices via **Stripe Billing Portal**.
2. **Off-Session Auto-Reload via Stripe Invoicing:** Tenants can enable automatic top-up (`auto_reload_enabled`, `auto_reload_threshold_usd`, `auto_reload_pack_id`). When a usage debit drops `credit_balance_usd` below the threshold and a saved card is on file, AIOrg creates and auto-finalizes an off-session Stripe Invoice (`POST /v1/invoiceitems` + `POST /v1/invoices` with `auto_advance=true`, `collection_method="charge_automatically"`).
3. **30% Gross Margin Metering & Hard Allowance Enforcement (`UsageMeter`):**
   - `UsageMeter.record` in `services/api/code/aiorg/metering.py` records provider COGS in `usage_events.raw_cost_usd` and bills `cost_usd = round(raw_cost_usd / 0.70, 6)` (30% gross margin), atomically debits `tenants.credit_balance_usd`, appends a `usage_debit` row to `billing_ledger_entries`, and checks the auto-reload trigger.
   - `UsageMeter.check_allowance` enforces `credit_balance_usd > 0` (and `monthly_token_budget` when set), returning `402 Payment Required` on manual agent runs (`POST /v1/agents/{id}/run`), chat turns (`POST /v1/chat/threads/{id}/messages`), and specialist sessions (`POST /v1/embed/sessions`), and failing worker runs when depleted.
4. **Role-Scoped `Usage & Billing` Left-Nav View (`services/ui`):**
   - Wire `'billing'` into `AppShell` and `App.tsx`.
   - All authenticated users can view balance, usage breakdowns (by source category, department swimlane, and agent/model), and ledger/invoice history; Tenant Admins (`is_admin = true`) can buy credits, manage cards, configure auto-reload, and open the Stripe Billing Portal.

## Existing Codebase Touchpoints

- **`devops/local/.env` & `services/docker-compose.dev.yml`:**
  - `STRIPE_SECRET_KEY=dl://0F713D87-D0AB-4857-B9B6-93F674253F8D/content`
  - `STRIPE_PUBLISHABLE_KEY=dl://C47BBCDF-C61B-43AD-B6BC-12723C3D7B63/content`
  - `STRIPE_WEBHOOK_SECRET=` (empty locally; `ALLOW_UNSIGNED_WEBHOOKS=1` allows local unsigned webhook testing when secret is empty).
- **`services/db/migrations/011_usage_and_billing.sql` & `services/db/Dockerfile.dev`:**
  - `tenants` is a global table (no RLS); `app_user` reads/updates tenant billing columns through `SECURITY DEFINER` functions verifying `p_tenant_id = current_setting('app.current_tenant_id', true)::uuid` (plus cross-tenant `resolve_tenant_by_stripe_customer` for `/v1/webhooks/stripe`).
  - `billing_ledger_entries` is tenant-isolated under RLS (`ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY`, `tenant_isolation_policy`).
- **`services/api/code/aiorg/metering.py`:**
  - `UsageEvent` and `UsageMeter` (`check_allowance`, `record`). Called from `executor.py`, `supervisor/runner.py`, `chat.py`, `mcp_tools.py`, and `specialist_agents/tavus_sdr.py`.
- **`services/ui/code/src/components/app-shell.tsx` & `services/ui/code/src/App.tsx`:**
  - Left-nav item `{ icon: ReceiptIcon, label: 'Usage & Billing', view: 'billing' }`.
  - Uses semantic design tokens in `services/ui/code/src/index.css` enforced by `scripts/check-tokens.mjs`.
