# PRD — AIOrg Usage & Billing (`26_12_25_billing`)

## 1. Problem & Goal

AIOrg is sold on metered consumption rather than per-seat licensing. While `usage_events` already records token and video consumption across `agent_run`, `agent_session`, `embedding`, `mcp_tool`, and `chat_turn` (including `Agent Supervisor` under `metadata.category = 'supervision'`), the billing loop is incomplete:
- `UsageMeter.check_allowance()` is stubbed (`return True`).
- Tenants have no prepaid credit balance, saved payment method, or Stripe customer link.
- The `Usage & Billing` item in the left-hand navigation menu is unwired.

**Goal:** Deliver end-to-end **AIOrg Usage & Billing** with **Stripe** so tenants hold a credit card on file with Stripe (zero PCI compliance scope for AIOrg), buy USD credits ahead at volume-discounted tiers, optionally auto-reload via Stripe Invoicing when their balance drops below a threshold, see real-time usage and invoice telemetry in `Usage & Billing`, and are gated (`402 Payment Required`) when their credit balance is exhausted.

---

## 2. Commercial & Pricing Model

### A. Prepaid USD Credit Balance & 30% Gross Margin
- Tenant balances are denominated in **USD credits** (`tenants.credit_balance_usd`).
- Every metered event (`usage_events`) records:
  - `raw_cost_usd`: Direct provider COGS (`quantity * raw_unit_cost_usd`).
  - `cost_usd`: Customer-billed USD amount with a **30% gross margin** (`cost_usd = round(raw_cost_usd / 0.70, 6)`).
- Each metered event with `cost_usd > 0` atomically decrements `tenants.credit_balance_usd` and writes an immutable `usage_debit` row to `billing_ledger_entries`.
- The `dogfood` tenant is seeded with a **`$500.00` initial credit balance** (`entry_type = 'seed_grant'`) so local dogfooding runs out of the box.

### B. Buy-Ahead Credit Packs & Volume Discounts
Customers purchase prepaid USD credit packs upfront via Stripe Hosted Checkout (or automatic off-session reload):

| Pack ID | Name | Amount Paid (USD) | Volume Bonus | Credit Granted (USD) |
|---|---|---:|---:|---:|
| `starter_100` | Starter Pack | `$100.00` | `0%` | `$100.00` |
| `growth_500` | Growth Pack | `$500.00` | `+5%` | `$525.00` |
| `scale_2000` | Scale Pack | `$2,000.00` | `+10%` | `$2,200.00` |
| `enterprise_10000` | Enterprise Pack | `$10,000.00` | `+15%` | `$11,500.00` |
| `custom` | Custom Top-Up (`$25`–`$100,000`) | `$X` | Tier-matched (`0%` / `5%` / `10%` / `15%`) | `$X * (1 + bonus)` |

---

## 3. Stripe Integration & Zero-PCI Architecture

1. **Buy-Ahead Checkout + Save Card on File (`POST /v1/billing/checkout-session`):**
   - Creates/reuses the tenant's Stripe `Customer` (`tenants.stripe_customer_id`).
   - Starts a **Stripe Hosted Checkout Session** (`mode = "payment"`, `payment_intent_data.setup_future_usage = "off_session"`, `invoice_creation.enabled = true`) so the customer pays on Stripe's hosted page, generates a tax/accounting invoice PDF, and saves the card on file for future off-session charges.
2. **Card Setup & Customer Portal (`POST /v1/billing/setup-session`, `POST /v1/billing/portal-session`):**
   - Admins can add or replace a saved card without an immediate purchase via Hosted Checkout (`mode = "setup"`) or open the **Stripe Billing Portal** to manage payment methods and download historical PDF invoices.
   - AIOrg stores only non-sensitive display metadata (`payment_method_brand`, `payment_method_last4`, `payment_method_exp_month`, `payment_method_exp_year`).
3. **Off-Session Auto-Reload via Stripe Invoicing (`PATCH /v1/billing/settings`, `POST /v1/billing/auto-reload/trigger`):**
   - Tenant Admins can enable **Auto-Reload** with a threshold (`auto_reload_threshold_usd`, e.g. `$50.00`) and reload pack (`auto_reload_pack_id`, e.g. `growth_500`).
   - When `credit_balance_usd < auto_reload_threshold_usd` and a saved payment method is on file, AIOrg creates an invoice item (`POST /v1/invoiceitems`) and a finalized off-session invoice (`POST /v1/invoices` with `auto_advance = true`, `collection_method = "charge_automatically"`, and an idempotency key) to charge the card on file and credit the tenant's balance upon payment.
4. **Webhook Reconciliation (`POST /v1/webhooks/stripe`):**
   - Verifies `Stripe-Signature` (HMAC-SHA256) and processes `checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, and `setup_intent.succeeded` idempotently (`billing_ledger_entries.stripe_event_id` unique constraint).

---

## 4. Allowance Enforcement & Role-Based UI

- **Hard Allowance Gate (`UsageMeter.check_allowance`):**
  - Returns `False` when `tenants.credit_balance_usd <= 0` (or when `monthly_token_budget` is set and current-month tokens reach the cap).
  - Enforced with `402 Payment Required` on manual agent runs (`POST /v1/agents/{id}/run`), chat turns (`POST /v1/chat/threads/{id}/messages`), and specialist sessions (`POST /v1/embed/sessions`), and marks pending worker runs `failed` with a clear insufficient-balance message before invoking an LLM.
- **Role-Scoped `Usage & Billing` View (`view = 'billing'`):**
  - Open to **all signed-in users** for viewing current credit balance, spend breakdowns (by source category, department swimlane, and agent/model), and credit ledger / invoice history.
  - **Tenant Admins (`is_admin = true`)** can purchase credit packs, save/update payment methods, configure auto-reload settings, and open the Stripe Billing Portal; non-admins see a read-only notice on payment controls.
