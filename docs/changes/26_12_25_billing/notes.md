# Implementation Notes — `26_12_25_billing`

## Settled Architecture Summary

1. **Cherry-Picked DevOps Plan:** `104bf21` and `af3be4b` from `origin/2026-12-24_devop` (`docs/devops_plan.md`) are on `26_12_25_billing`.
2. **Holistic `AIOrg Token` Economy (`10,000 AIOrg Tokens = $1.00`):**
   - Customers buy and hold **AIOrg Tokens** (`tenants.token_balance`, seeded to `5,000,000 AIOrg Tokens` on `dogfood`; no redundant USD balance columns).
   - All resource usage — LLM tokens (`agent_run`, `chat_turn`, `mcp_tool`), Tavus `video_seconds` (`agent_session`), document commits & S3/DB storage KB + embeddings (`document_commit`, `embedding`), and Lambda/worker compute duration (`compute`: `lambda_gb_seconds`, including `python_connector` runs) — calculates `raw_cost_usd` from materialized `provider_base_costs`, applies the tenant's effective cost+ `margin_pct` (`coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)`), and debits `aiorg_tokens = cost_usd * 10000`.
   - Customer UI (`services/ui`) shows **AIOrg Tokens** on all usage/balance surfaces and USD only on Stripe pack purchases and invoices.
3. **Ception Labs `backoffice` (`services/backoffice` on `:3002`, `/v1/backoffice/*`):**
   - Standalone SPA + API prefix restricted strictly to authorized Ception Labs staff (`BACKOFFICE_STAFF_ALLOWLIST` + `backoffice_staff` table, disjoint `aud: aiorg-backoffice`).
   - Materialized `provider_base_costs` table with regular + on-demand sync (`POST /v1/backoffice/rates/sync`) and inline editing.
   - Single global default margin (`platform_billing_settings.default_margin_pct = 30.00`) and nullable per-tenant override (`tenants.margin_pct`).
   - Full USD + AIOrg Token P&L, bottom-up COGS vs. top-down `Project=aiorg` AWS Cost Explorer & `$50` Budget insight (`docs/devops_plan.md` §8.4), manual token adjustments, `docs/devops_plan.md` §9.5 tenant flag/restore/purge lifecycle, and append-only `backoffice_audit_log` with mandatory `reason`.

## What's Done

- All 5 phases of `plan.md` shipped and verified (`107` backend pytest tests passing, `services/ui` and `services/backoffice` `oxlint` + `check-tokens.mjs` + Vite builds clean, and `4/4` Playwright E2E tests in `e2e/billing.spec.ts` passing against live `:3000`, `:3002`, `:8888`).
- Full code-quality review fixes and decompositions applied (`011`/`012` SQL split, `aiorg/billing/` package, post-commit `db.after_commit` auto-reload, unified `metering.get_provider_base_cost` & `record_compute`, decomposed Customer Billing & Backoffice UIs with all analytics/detail panels wired).

## What's Next

— (Open PR to `main` via `/change_wrap`; deferred follow-ups tracked under Future Todos below.)

## Future Todos (Out of Scope for This Change)

- **Backoffice Edge/Ingress CIDR Filtering (`BACKOFFICE_ALLOWED_CIDRS` / VPN / Zero-Trust Proxy):** Hold CIDR enforcement for now; enforce when production VPN / static egress IP is provisioned.
- **Individual User & CRM Contact DSAR Export / LLM Redaction (`docs/devops_plan.md` §9.6):** Deferred to a separate design per `docs/devops_plan.md`.
- **Customer CRM Product-Usage Metering Streams:** Deferred to a subsequent change after AIOrg Token Billing & Backoffice ship.
