# Decision Log

**Branch:** `26_12_25_billing`
**Created:** `2026-12-25`

## Context

`usage_events` already records token and video consumption across `agent_run`, `agent_session`, `embedding`, `mcp_tool`, and `chat_turn` (including `Agent Supervisor` under `metadata.category = 'supervision'`), but `UsageMeter.check_allowance()` in `services/api/code/aiorg/metering.py` is stubbed (`return True`), `tenants` has no Stripe customer, card-on-file, or prepaid balance state, and the `Usage & Billing` left-nav button in `services/ui/code/src/components/app-shell.tsx` is unwired.

Per the Ception Labs operating plan (`../CeptionLabs/business-plan/operating-plan.md`) and the Stripe implementation planner (`guide_id: iguide_61W06Eucfz2Bo6nvH41AbVXpsaHi6`), AIOrg is sold on metered consumption with buy-ahead credits at volume discounts, a 30% gross margin target (`billed_usd = raw_cost_usd / 0.70`), zero PCI footprint (Stripe Hosted Checkout + Customer Portal + saved card on file), and optional automatic off-session top-up via Stripe Invoicing.

## Decisions Made

1. **Prepaid USD Credit Balance + 30% Gross Margin Metering:**
   - Denominate tenant balances in **USD credits** (`tenants.credit_balance_usd`) rather than provider-specific token units so Claude tokens, Gemini tokens, embeddings, and Tavus video seconds draw down a single balance.
   - Store provider COGS in `usage_events.raw_cost_usd` and customer-billed charge in `usage_events.cost_usd = round(raw_cost_usd / 0.70, 6)` (30% gross margin).
2. **Tiered Buy-Ahead Credit Packs with Volume Bonuses:**
   - `starter_100`: Pay `$100` → `$100` credit (`0%` bonus)
   - `growth_500`: Pay `$500` → `$525` credit (`+5%` bonus)
   - `scale_2000`: Pay `$2,000` → `$2,200` credit (`+10%` bonus)
   - `enterprise_10000`: Pay `$10,000` → `$11,500` credit (`+15%` bonus)
   - `custom`: Custom USD purchase (`$25`–`$100,000`), earning the bonus tier corresponding to the purchase amount.
   - Seed `dogfood` with `$500.00` initial credit balance (`seed_grant`) so local dogfooding works out of the box.
3. **Zero-PCI Card-on-File & Off-Session Auto-Reload via Stripe Invoicing:**
   - Manual purchases use **Stripe Hosted Checkout** (`mode="payment"`, `payment_intent_data.setup_future_usage="off_session"`, `invoice_creation.enabled=true`).
   - Adding/replacing a card without a purchase uses **Stripe Hosted Checkout** (`mode="setup"`), and ongoing card/invoice self-service uses **Stripe Billing Portal** (`POST /v1/billing_portal/sessions`).
   - Optional **Auto-Reload** triggers an off-session Stripe Invoice (`POST /v1/invoiceitems` + `POST /v1/invoices` with `auto_advance=true` and `collection_method="charge_automatically"`) when `credit_balance_usd` falls below `auto_reload_threshold_usd`.
4. **Role-Scoped `Usage & Billing` Access:**
   - All authenticated users can open `Usage & Billing` and view balance, usage breakdowns, and ledger history (`GET /v1/billing/overview`).
   - Only Tenant Admins (`is_admin = true`) can purchase credit packs, save/replace payment methods, change auto-reload settings, or launch the Stripe Billing Portal.
5. **Scope Boundary:**
   - Scope this change to **AIOrg Usage & Billing with Stripe** plus the **Ception Labs Platform Admin API & UI** (employee-only access, global + per-tenant rate controls across normal nodes, special nodes, Tavus, and documents, and platform reporting for revenue, profit, cost, usage, and AWS billing insight); defer Customer CRM product-usage metering streams to a subsequent change.
6. **DevOps Plan Integration:**
   - Cherry-picked `docs/devops_plan.md` (`104bf21`, `af3be4b`) from `origin/2026-12-24_devop` into `26_12_25_billing`.

## Open Questions (Pending)

| Question | Options / Recommendation |
|----------|--------------------------|
| How should the Ception Labs Platform Admin UI and employee authorization (`is_platform_admin`) be structured? | Recommended: In-app Platform Admin view in `services/ui` gated by `PLATFORM_ADMIN_ALLOWLIST` + `platform_admins` table (or separate `/admin` route/app). |
| How should global and per-tenant rate settings and document metering be modeled? | Recommended: Provider unit cost + target margin % (with explicit sell-rate override), billing documents per commit + stored KB/embeddings. |
| Which `docs/devops_plan.md` operations should ship in Platform Admin in this change? | Recommended: Include §9.5 tenant flag/restore/purge + manual credit adjustments + §8.4 AWS Cost Explorer/Budget insight now; keep §9.6 DSAR deferred per `devops_plan.md`. |

## Assumptions

- Local development uses `Ception Labs LLC sandbox` (`acct_1UqSt3AbVXpsaHi6`) via Dashlane references in `devops/local/.env`, while offline unit/E2E tests can run deterministically without requiring live browser redirects to `checkout.stripe.com`.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| How should customer buy-ahead balances be denominated? | USD credit balance / prepaid packs with volume discounts and 30% gross margin over provider cost. |
| Should tenants support automatic off-session top-up? | Yes — support both manual Hosted Checkout buy-ahead packs and optional off-session auto-reload via Stripe Invoicing when balance drops below a threshold. |
| Who can access `Usage & Billing`? | All users can view usage telemetry; only Tenant Admins (`is_admin`) can buy credits, manage cards/auto-reload, or open the Stripe Portal. |
| Should Customer CRM metering be in this change? | No — scope this change to AIOrg Usage & Billing with Stripe first. |

## References

- `docs/prd/prd.md` (§ Metering and billing)
- `docs/architecture/api_contract.md`
- `docs/architecture/data_architecture.md`
- `../CeptionLabs/business-plan/operating-plan.md` (§2 Commercial model)
- Stripe MCP `stripe_implementation_planner` (`guide_id: iguide_61W06Eucfz2Bo6nvH41AbVXpsaHi6`)
