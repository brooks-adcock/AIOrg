# Distillation

**Branch:** `26_12_25_billing`

## Purpose of This Change

Deliver end-to-end **AIOrg Token Usage & Billing with Stripe** and the standalone **Ception Labs `backoffice` Control Plane**:
1. **Holistic `AIOrg Token` Metering (`10,000 AIOrg Tokens = $1.00`):**
   - Every tenant resource consumption event — normal LLM runs/chat/MCP (`normal_node`), `Agent Supervisor` / specialist runs (`special_node`), Tavus video seconds (`tavus`), document commits & S3/DB storage KB + embeddings (`document`), and execution `lambda_gb_seconds` (`compute`, including `python_connector` syncs) — computes `raw_cost_usd` from materialized `provider_base_costs`, applies cost+ `margin_pct` (`cost_usd = raw_cost_usd / (1 - margin_pct)`), and burns `aiorg_tokens = cost_usd * 10000` from `tenants.token_balance`.
   - `UsageMeter.check_allowance` enforces `token_balance > 0`, `status == 'active'`, and optional `monthly_token_budget` with HTTP `402 Payment Required`.
2. **Zero-PCI Stripe Token Packs & Auto-Reload (`/v1/billing/*`, `/v1/webhooks/stripe`, `services/ui`):**
   - Buy-ahead AIOrg Token packs (`$100` → `1M`, `$500` [+5%] → `5.25M`, `$2,000` [+10%] → `22M`, `$10,000` [+15%] → `115M`, and custom `$25`–`$100,000`) via Stripe Hosted Checkout (`mode="payment"`, `setup_future_usage="off_session"`), card setup (`mode="setup"`), Stripe Billing Portal, and off-session auto-reload via Stripe Invoicing.
   - Customer `Usage & Billing` view (`view = 'billing'` in `services/ui`) displays **AIOrg Tokens** across all balance and usage breakdown surfaces, with USD only on pack purchases and Stripe invoices.
3. **Standalone Ception Labs `backoffice` (`services/backoffice` on `:3002`, `/v1/backoffice/*`):**
   - Isolated SPA (`services/backoffice`) and `/v1/backoffice/*` API gated by `require_backoffice_staff` (`aud: aiorg-backoffice` + `BACKOFFICE_STAFF_ALLOWLIST` + `backoffice_staff` table), `SECURITY DEFINER` cross-tenant DB functions, and mandatory `reason` audit logging (`backoffice_audit_log` + `aiorg-prod-security-audit`).
   - Provides materialized `provider_base_costs` sync/editing, global + per-tenant category `margin_pct` overrides, full USD + AIOrg Token P&L, `Project=aiorg` AWS Cost Explorer & `$50` Budget insight (`docs/devops_plan.md` §8.4), manual token adjustments, and `docs/devops_plan.md` §9.5 tenant flag/restore/purge controls.

## Existing Codebase Touchpoints

- **`devops/local/.env` & `services/docker-compose.dev.yml`:**
  - `STRIPE_SECRET_KEY=dl://0F713D87-D0AB-4857-B9B6-93F674253F8D/content`
  - `STRIPE_PUBLISHABLE_KEY=dl://C47BBCDF-C61B-43AD-B6BC-12723C3D7B63/content`
  - `STRIPE_WEBHOOK_SECRET=`
  - `BACKOFFICE_PORT=3002`
  - `BACKOFFICE_STAFF_ALLOWLIST=brooks@ceptionlabs.ai,dev-staff`
- **`services/db/migrations/011_usage_and_billing.sql` & `services/db/Dockerfile.dev`:**
  - `tenants` token/billing/deletion columns, `provider_base_costs`, `billing_margin_rules`, `tenant_margin_overrides`, extended `usage_events`, RLS-protected `billing_ledger_entries`, `backoffice_staff`, `backoffice_audit_log`, and `SECURITY DEFINER` functions.
- **`services/api/code/aiorg/`:**
  - `metering.py`, `llm.py`, `executor.py`, `supervisor/runner.py`, `chat.py`, `mcp_tools.py`, `commit.py`, `specialist_agents/tavus_sdr.py`, `billing.py`, `backoffice_auth.py`, `backoffice.py`.
- **`services/ui/` & `services/backoffice/`:**
  - Both SPAs use the semantic design token system (`src/index.css` + `scripts/check-tokens.mjs`) documented in `docs/architecture/ui_framework.md`.
