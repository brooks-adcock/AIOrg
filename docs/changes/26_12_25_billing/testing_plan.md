# Testing Plan

**Branch:** `26_12_25_billing`
**Created:** `2026-12-25`

## New Tests to Write

| Test File | Test Name | Description |
|-----------|-----------|-------------|
| `services/api/code/tests/test_billing.py` | `test_seed_dogfood_grants_initial_credit_balance` | Verifies `dogfood` tenant starts with `$500.00` credit balance and a `seed_grant` ledger entry. |
| `services/api/code/tests/test_billing.py` | `test_usage_meter_applies_30_pct_gross_margin_and_debits_balance` | Verifies `usage_meter.record` stores `raw_cost_usd`, computes `cost_usd = raw_cost_usd / 0.70`, debits `tenants.credit_balance_usd`, and inserts a `usage_debit` row in `billing_ledger_entries`. |
| `services/api/code/tests/test_billing.py` | `test_allowance_gate_blocks_runs_chat_and_embed_when_depleted` | Verifies `UsageMeter.check_allowance` returns `False` when `credit_balance_usd <= 0` and `POST /v1/agents/{id}/run`, `POST /v1/chat/threads/{id}/messages`, and `POST /v1/embed/sessions` return `402 Payment Required`. |
| `services/api/code/tests/test_billing.py` | `test_credit_pack_tiers_and_custom_amount_bonuses` | Verifies `$100` (0%), `$500` (+5% → `$525`), `$2,000` (+10% → `$2,200`), `$10,000` (+15% → `$11,500`), and custom amounts calculate paid vs. credited USD accurately. |
| `services/api/code/tests/test_billing.py` | `test_stripe_checkout_and_webhook_idempotency` | Verifies `POST /v1/billing/checkout-session` and `POST /v1/webhooks/stripe` (`checkout.session.completed`, `setup_intent.succeeded`, `invoice.paid`) credit the balance once, save card brand/last4, and ignore duplicate `stripe_event_id` deliveries. |
| `services/api/code/tests/test_billing.py` | `test_auto_reload_triggers_when_balance_below_threshold` | Verifies that when `auto_reload_enabled = true`, a saved payment method exists, and a usage debit drops `credit_balance_usd` below `auto_reload_threshold_usd`, an off-session reload invoice is triggered and credits the tenant balance. |
| `services/api/code/tests/test_billing.py` | `test_billing_rbac_view_all_admin_manage` | Verifies non-admin users can read `GET /v1/billing/overview` (`200 OK`) but receive `403 Forbidden` on `PATCH /v1/billing/settings`, `POST /v1/billing/checkout-session`, `POST /v1/billing/setup-session`, `POST /v1/billing/portal-session`, and `POST /v1/billing/auto-reload/trigger`. |
| `services/ui/code/e2e/billing.spec.ts` | `Usage & Billing view renders telemetry, credit packs, auto-reload, and role gating` | Playwright E2E test verifying left-nav `Usage & Billing` navigation, KPI cards, credit pack purchase flow, auto-reload configuration, usage breakdowns, ledger table, and non-admin read-only gating. |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_usage_meter.py` | Existing `UsageMeter` unit tests. |
| `services/api/code/tests/test_supervisor.py` | Supervision token metering into `usage_events`. |
| `services/api/code/tests/test_chat.py` | Chat turn `usage_events` recording and allowance check. |
| `services/api/code/tests/test_mcp_tools_and_server.py` | MCP tool `usage_events` recording. |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| Zero PCI scope | Assert API schemas and UI components never accept or store raw PAN/CVC; only Stripe session URLs and masked card metadata (`brand`, `last4`, `exp_month`, `exp_year`) are handled. |
| Webhook idempotency | Replay identical `checkout.session.completed` and `invoice.paid` webhook payloads and assert `credit_balance_usd` and `billing_ledger_entries` only increment once. |
| 30% gross margin math | Assert `round((cost_usd - raw_cost_usd) / cost_usd, 4) == 0.3000` on metered events with non-zero cost. |
| UI token compliance | Run `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build`. |

## Edge Cases

- [ ] Custom top-up amount below minimum (`<$25`) or above maximum (`>$100,000`) rejected with `400 Bad Request`.
- [ ] Duplicate Stripe webhook delivery (`stripe_event_id` collision) returns `200 OK` with `{"deduped": true}` and does not double-credit.
- [ ] Invalid `Stripe-Signature` when `ALLOW_UNSIGNED_WEBHOOKS=0` returns `401 Unauthorized`.
- [ ] Enabling `auto_reload_enabled = true` when no payment method is on file returns a clear warning / skips off-session charge until a card is saved.
- [ ] Exhausted credit balance (`credit_balance_usd <= 0`) returns `402 Payment Required` on `/v1/agents/{id}/run`, `/v1/chat/threads/{id}/messages`, and `/v1/embed/sessions`.

## Manual Testing Checklist

- [ ] Run `scripts/setup_stripe_sandbox.py` against `Ception Labs LLC sandbox` (`acct_1UqSt3AbVXpsaHi6`) and verify Stripe Products/Prices and Customer Portal configuration are created.
- [ ] Open `Usage & Billing` in the left nav at `http://localhost:3000` and verify balance, usage breakdown, credit packs, and auto-reload controls.

## Test Commands

```bash
docker exec $(./devops/compose_project_name.sh)-api-1 pytest -q
npm --prefix services/ui/code run lint
npm --prefix services/ui/code run build
npx --prefix services/ui/code playwright test e2e/billing.spec.ts
```
