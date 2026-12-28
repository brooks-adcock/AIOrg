# PRD — AIOrg Token Billing, Stripe & Ception Labs Backoffice (`26_12_25_billing`)

## 1. Problem & Goal

AIOrg is sold on metered consumption rather than per-seat licensing. Per the Ception Labs operating plan (`../CeptionLabs/business-plan/operating-plan.md`), customers purchase **AIOrg Tokens** in advance at volume-based discounts, and every unit of work performed through AIOrg burns tokens at a cost+ gross margin target (default `30%`). Today:
- `UsageMeter.check_allowance()` is stubbed (`return True`), and `llm.py` relies on a hardcoded `_MODEL_PRICING_PER_MILLION` dict while `tavus_sdr.py`, `commit.py`, and Lambda/connector executions do not convert holistic resource cost into unified token burn.
- Tenants have no prepaid **AIOrg Token** balance, saved Stripe payment method, or off-session auto-reload.
- The `Usage & Billing` item in the customer left-hand navigation menu (`services/ui`) is unwired.
- Ception Labs has no isolated internal **`backoffice`** service (`services/backoffice`, `/v1/backoffice/*`) to manage materialized provider base costs, global default and per-tenant cost+ margins, platform P&L / AWS billing insight (`docs/devops_plan.md` §8.4), or tenant deletion/purge operations (`docs/devops_plan.md` §9.5).

**Goal:**
1. Deliver holistic **AIOrg Token** metering (`10,000 AIOrg Tokens = $1.00`) across **all** resources — normal LLM nodes, special nodes (`Agent Supervisor`), in-app chat, MCP tool calls, Tavus conversational video, document commits/S3 storage/embeddings, and Lambda/worker compute seconds — backed by materialized `provider_base_costs` and a single cost+ margin model (global `platform_billing_settings.default_margin_pct = 30%`, overridable per tenant via `tenants.margin_pct`).
2. Deliver zero-PCI **Stripe** buy-ahead token packs (with `0%` / `+5%` / `+10%` / `+15%` volume bonuses), saved card on file, Customer Portal, off-session auto-reload invoicing, hard `402 Payment Required` allowance enforcement, and the customer `Usage & Billing` view in `services/ui`.
3. Deliver the standalone Ception Labs **`backoffice`** SPA (`services/backoffice` on `:3002` / `backoffice.aiorg.ceptionlabs.ai`) and `/v1/backoffice/*` API restricted strictly to authorized Ception Labs staff (Brooks), providing provider base-cost sync/editing, global default + per-tenant margin controls, full USD & Token P&L + AWS Cost Explorer/Budget insight, manual token adjustments, §9.5 tenant flag/restore/purge controls, and an append-only audit log.

---

## 2. Holistic `AIOrg Token` Commercial & Cost+ Model

### A. Unified Currency (`10,000 AIOrg Tokens = $1.00`) & Single-Source Cost+ Pipeline
- Tenant balances are denominated strictly in **AIOrg Tokens** (`tenants.token_balance`, where `10,000 AIOrg Tokens = $1.00` par value; there is no separate USD balance column on `tenants`).
- Because raw provider HTTP responses (Bedrock Converse, Anthropic, Gemini, Tavus) return token counts or seconds rather than USD, AIOrg materializes vendor unit rates in Postgres (`provider_base_costs`) and syncs them regularly (and on-demand from `backoffice`).
- **Single Source of Truth for Margin:**
  - `platform_billing_settings.default_margin_pct` stores the platform-wide default gross margin (`30.00%`).
  - `tenants.margin_pct` (`nullable`) stores an optional per-tenant gross margin override (`effective_margin_pct = coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct)`).
- Every metered event (`usage_events`) executes the same 3-step cost+ conversion in `UsageMeter.record`:
  1. **Provider COGS (`raw_cost_usd`):** `round(quantity * raw_unit_cost_usd, 6)` from `provider_base_costs`.
  2. **Customer Billed Value (`cost_usd`):** `round(raw_cost_usd / (1 - effective_margin_pct / 100), 6)`.
  3. **AIOrg Token Burn (`aiorg_tokens`):** `round(cost_usd * 10000, 2)`, atomically debited from `tenants.token_balance` and recorded in `billing_ledger_entries` (`entry_type = 'usage_debit'`).
- The `dogfood` tenant is seeded with **`5,000,000 AIOrg Tokens`** (`$500.00` value, `entry_type = 'seed_grant'`).

### B. Holistic Resource Coverage (`provider_base_costs` → `usage_events`)
Every resource consumed by a tenant has a materialized unit cost in `provider_base_costs` and burns AIOrg Tokens:
1. **LLM Inference (`agent_run`, `chat_turn`, `mcp_tool`):** Model input tokens, output tokens, and web-search tool calls across standard LLM agents (`executor.py`), `Agent Supervisor` (`supervisor/runner.py`), in-app chat (`chat.py`), and MCP tools (`mcp_tools.py`).
2. **Tavus Conversational Video (`agent_session`):** Active conversation `video_seconds` (`specialist_agents/tavus_sdr.py`).
3. **Documents, Storage & Embeddings (`document_commit`, `embedding`):** Context document and collection commits (`commit.py`, `blobs.py`) — metering `document_commit` (S3 PUT + Data API write), `document_kilobytes` (compressed `zstd` blob + DB storage footprint), and `embedding_tokens` when indexed for retrieval.
4. **Compute (`compute`):** Execution wall-clock × memory (`lambda_gb_seconds`) recorded on every agent run (including zero-LLM `python_connector` syncs like Gong/Salesforce), supervisor run, chat turn, and MCP tool invocation.

### C. Buy-Ahead AIOrg Token Packs & Volume Bonuses
Customers purchase prepaid AIOrg Token packs upfront via Stripe Hosted Checkout (or automatic off-session reload):

| Pack ID | Name | Amount Paid (USD) | Volume Bonus | AIOrg Tokens Granted | USD Equivalent Value |
|---|---|---:|---:|---:|---:|
| `starter_100` | Starter Pack | `$100.00` | `0%` | `1,000,000` | `$100.00` |
| `growth_500` | Growth Pack | `$500.00` | `+5%` | `5,250,000` | `$525.00` |
| `scale_2000` | Scale Pack | `$2,000.00` | `+10%` | `22,000,000` | `$2,200.00` |
| `enterprise_10000` | Enterprise Pack | `$10,000.00` | `+15%` | `115,000,000` | `$11,500.00` |
| `custom` | Custom Top-Up (`$25`–`$100,000`) | `$X` | Tier-matched (`0%` / `5%` / `10%` / `15%`) | `$X * (1 + bonus) * 10,000` | `$X * (1 + bonus)` |

---

## 3. Customer Stripe Integration & `Usage & Billing` UI (`services/ui`)

1. **Zero-PCI Stripe Checkout, Card Setup, Portal & Auto-Reload (`/v1/billing/*`, `/v1/webhooks/stripe`):**
   - Buy-ahead packs use **Stripe Hosted Checkout** (`mode = "payment"`, `payment_intent_data.setup_future_usage = "off_session"`, `invoice_creation.enabled = true`).
   - Saving/replacing a card uses Hosted Checkout (`mode = "setup"`), and self-service card/invoice management uses **Stripe Billing Portal** (`POST /v1/billing/portal-session`).
   - **Auto-Reload** triggers an off-session Stripe Invoice (`POST /v1/invoiceitems` + `POST /v1/invoices` with `auto_advance = true`, `collection_method = "charge_automatically"`) when `token_balance` drops below `auto_reload_threshold_tokens` (default `500,000 AIOrg Tokens`).
   - Webhooks (`POST /v1/webhooks/stripe`) verify `Stripe-Signature` and process `checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, and `setup_intent.succeeded` idempotently via `billing_ledger_entries.stripe_event_id`.
2. **Hard Allowance Gate (`UsageMeter.check_allowance`):**
   - Returns `False` when `tenants.token_balance <= 0` (or when `tenants.status != 'active'`, or when `monthly_token_budget` is set and current-month AIOrg Token burn reaches the cap).
   - Enforced with `402 Payment Required` on manual agent runs (`POST /v1/agents/{id}/run`), chat turns (`POST /v1/chat/threads/{id}/messages`), and specialist sessions (`POST /v1/embed/sessions`), and fails pending worker runs cleanly before invoking an LLM.
3. **Customer `Usage & Billing` View (`services/ui`, `view = 'billing'`):**
   - Displays **AIOrg Tokens** across all balance, KPI, and usage breakdown surfaces (by source category, department swimlane, and node/agent), showing USD only on Stripe pack checkout cards and invoice records.
   - Open to all authenticated tenant users for read visibility; mutating billing actions require Tenant Admin (`is_admin = true`).

---

## 4. Ception Labs `backoffice` Service & API (`services/backoffice`, `/v1/backoffice/*`)

1. **Isolated Service & Staff Security Perimeter:**
   - Standalone React/Vite SPA in `services/backoffice/` (`backoffice.aiorg.ceptionlabs.ai` in prod, `http://localhost:3002` locally) so customer bundles on `app.aiorg.ceptionlabs.ai` never contain backoffice routes, COGS, or margin controls.
   - `/v1/backoffice/*` uses a disjoint `require_backoffice_staff` dependency (`aud: aiorg-backoffice` + `BACKOFFICE_STAFF_ALLOWLIST` + `backoffice_staff` table), rejecting all customer tokens (`app`, PAT, MCP) and restricting CORS to the backoffice origin. (Edge CIDR filtering via `BACKOFFICE_ALLOWED_CIDRS` is noted as a future todo.)
   - Cross-tenant database reads and writes execute exclusively through dedicated `SECURITY DEFINER` Postgres functions while keeping `app_user` strictly RLS-bound for customer routes.
   - Every backoffice mutation requires a non-empty `reason` string and writes an immutable before/after record to `backoffice_audit_log` (and emits a structured event to `aiorg-prod-security-audit` per `docs/devops_plan.md` §13.1.1).
2. **Backoffice Console Capabilities (`services/backoffice`):**
   - **P&L, Usage & AWS Billing Insight (`docs/devops_plan.md` §8.4):** Platform KPIs and time-series for Prepaid Cash Collected, Unearned Token Liability, Earned Consumption Revenue, Metered COGS (`raw_cost_usd` by LLM, Tavus, Lambda Compute, Documents/S3), Realized Gross Profit & Margin %, Top-Down `Project=aiorg` AWS Cost Explorer spend & `$50` monthly budget (`aiorg-prod-monthly`), and Net Margin after unallocated AWS overhead.
   - **Materialized Provider Base Costs & Sync:** View, edit, and trigger regular/on-demand sync (`POST /v1/backoffice/rates/sync`) of `provider_base_costs` across LLM models, Tavus `video_seconds`, `lambda_gb_seconds`, and document/S3/embedding units.
   - **Global Default & Per-Tenant Cost+ Margin Controls:** Configure `platform_billing_settings.default_margin_pct` (default `30%`) and set/clear each tenant's `tenants.margin_pct` override.
   - **Tenant Lifecycle (§9.5) & Manual Token Adjustments:** Inspect any tenant's unit economics, grant/debit AIOrg Tokens with a mandatory `reason`, flag a tenant for deletion (`status = 'flagged_for_deletion'`, `purge_scheduled_at` default `+30 days`, immediately blocking traffic and cancelling active runs), restore a flagged tenant, or execute an immediate/scheduled idempotent purge.
   - **Audit Log Viewer:** Inspect the append-only `backoffice_audit_log` with actor, target tenant, action, before/after JSON diff, and operator `reason`.
