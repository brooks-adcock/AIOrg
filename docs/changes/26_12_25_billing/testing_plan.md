# Testing Plan

**Branch:** `26_12_25_billing`
**Created:** `2026-12-25`

## New Tests to Write

| Status | Test File | Test Name | Description |
|--------|-----------|-----------|-------------|
| ✓ | `services/api/code/tests/test_usage_meter.py` | `test_seed_dogfood_grants_initial_aiorg_tokens` | Verifies `dogfood` tenant starts with `5,000,000 AIOrg Tokens` and a `seed_grant` ledger entry, and resets cleanly on `seed_dogfood(reset=True)`. |
| ✓ | `services/api/code/tests/test_usage_meter.py` | `test_holistic_usage_meter_converts_llm_tavus_documents_and_compute_to_aiorg_tokens` | Verifies `usage_meter.record` looks up `provider_base_costs`, applies effective tenant `margin_pct` (`coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct)`), computes `raw_cost_usd`, `cost_usd`, and `aiorg_tokens = cost_usd * 10000`, and debits `tenants.token_balance`. |
| ✓ | `services/api/code/tests/test_usage_meter.py` | `test_document_commit_and_agent_execution_record_holistic_token_burn` | Verifies `commit.commit_document` records `document_commit` + `document_kilobytes` events and `executor.execute_agent_run` records `lambda_gb_seconds` compute events alongside LLM token events. |
| ✓ | `services/api/code/tests/test_usage_meter.py` | `test_allowance_gate_blocks_runs_chat_and_embed_when_depleted_or_flagged` | Verifies `UsageMeter.check_allowance` returns `False` when `token_balance <= 0` or `status == 'flagged_for_deletion'` and returns `402 Payment Required` on `/v1/agents/{id}/run`, `/v1/chat/threads/{id}/messages` (`stream=True` and `stream=False`), and `/v1/embed/sessions`. |
| ✓ | `services/api/code/tests/test_billing.py` | `test_token_pack_tiers_and_custom_amount_bonuses` | Verifies `$100` (`1M` tokens, 0%), `$500` (`5.25M` tokens, +5%), `$2,000` (`22M` tokens, +10%), `$10,000` (`115M` tokens, +15%), and custom amounts calculate paid USD and granted AIOrg Tokens accurately. |
| ✓ | `services/api/code/tests/test_billing.py` | `test_stripe_checkout_setup_portal_sessions` / `test_stripe_webhook_signature_and_multi_key_idempotency` / `test_auto_reload_threshold_crossing_and_fault_isolation` | Verifies `/v1/billing/checkout-session`, `/v1/billing/setup-session`, `/v1/billing/portal-session`, post-commit off-session auto-reload invoicing (never firing on rollback), and `/v1/webhooks/stripe` credit AIOrg Tokens once, update card metadata, and deduplicate repeated Stripe IDs. |
| ✓ | `services/api/code/tests/test_billing.py` | `test_billing_rbac_view_all_admin_manage` | Verifies non-admin tenant users can read `GET /v1/billing/overview` (`200 OK`) but receive `403 Forbidden` on mutating `/v1/billing/*` endpoints, and admin can set/clear `monthly_token_budget` and `billing_email`. |
| ✓ | `services/api/code/tests/test_backoffice.py` | `test_backoffice_auth_rejects_customer_tokens_and_allows_staff` | Verifies `/v1/backoffice/*` rejects customer `app` sessions, PATs, and MCP tokens (`401`/`403`) and permits only authorized `backoffice_staff` principals. |
| ✓ | `services/api/code/tests/test_backoffice.py` | `test_backoffice_provider_base_costs_sync_and_edit_with_audit_log` | Verifies `GET /v1/backoffice/rates`, `POST /v1/backoffice/rates/sync`, and `PATCH /v1/backoffice/rates/{meter_key}` update `provider_base_costs`, require a `reason`, and append a `backoffice_audit_log` entry. |
| ✓ | `services/api/code/tests/test_backoffice.py` | `test_backoffice_global_and_tenant_margin_overrides_affect_token_burn` | Verifies updating `platform_billing_settings.default_margin_pct` or per-tenant `tenants.margin_pct` via `/v1/backoffice/*` immediately changes subsequent `aiorg_tokens` burn for that tenant while preserving `raw_cost_usd`. |
| ✓ | `services/api/code/tests/test_backoffice.py` | `test_backoffice_pnl_overview_and_aws_billing_insight` | Verifies `GET /v1/backoffice/overview` and `GET /v1/backoffice/aws-billing` return cash collected, unearned token liability, earned revenue, COGS by resource/provider, realized gross profit, and `Project=aiorg` AWS Cost Explorer / `$50` Budget metrics. |
| ✓ | `services/api/code/tests/test_backoffice.py` | `test_backoffice_tenant_flag_restore_purge_and_token_adjustments` | Verifies `docs/devops_plan.md` §9.5 flag-for-deletion (blocking runs and cancelling pending/running `agent_runs`), restore, immediate purge override, revenue/COGS tenant summaries, and manual token adjustments with audit logging. |
| ✓ | `services/ui/code/e2e/billing.spec.ts` | `Customer Usage & Billing and Ception Labs Backoffice E2E` | Playwright E2E test verifying customer AIOrg Token balance, pack checkout, auto-reload, holistic usage breakdown, non-admin read-only mode on `:3000`, and `backoffice` P&L, rate sync, tenant margin override, tenant lifecycle, and audit log on `:3002`. |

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
| Webhook idempotency | Replay identical `checkout.session.completed` and `invoice.paid` webhook payloads and assert `token_balance` and `billing_ledger_entries` only increment once. |
| Holistic cost+ & AIOrg Token math | Assert `cost_usd = round(raw_cost_usd / (1 - margin_pct / 100), 6)` and `aiorg_tokens = round(cost_usd * 10000, 2)` across LLM, Tavus, document, and compute events. |
| Backoffice isolation & mandatory audit reason | Assert customer tokens cannot access `/v1/backoffice/*`, customer `services/ui` bundle contains no backoffice routes, and every mutating `/v1/backoffice/*` request without a non-empty `reason` is rejected (`400`/`422`). |
| UI token compliance | Run `npm --prefix services/ui/code run lint`, `npm --prefix services/ui/code run build`, `npm --prefix services/backoffice/code run lint`, and `npm --prefix services/backoffice/code run build`. |

## Test Commands

```bash
docker exec $(./devops/compose_project_name.sh)-api-1 pytest -q
npm --prefix services/ui/code run lint
npm --prefix services/ui/code run build
npm --prefix services/backoffice/code run lint
npm --prefix services/backoffice/code run build
npx --prefix services/ui/code playwright test e2e/billing.spec.ts
```
