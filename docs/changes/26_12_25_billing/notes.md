# Implementation Notes — `26_12_25_billing`

## Settled Architecture Summary

1. **Cherry-Picked DevOps Plan:** `104bf21` and `af3be4b` from `origin/2026-12-24_devop` (`docs/devops_plan.md`) are on `26_12_25_billing`.
2. **Holistic `AIOrg Token` Economy (`10,000 AIOrg Tokens = $1.00`):**
   - Customers buy and hold **AIOrg Tokens** (`tenants.token_balance`, seeded to `5,000,000 AIOrg Tokens` = `$500.00` on `dogfood`).
   - All resource usage — LLM tokens (`normal_node`, `special_node`), Tavus `video_seconds` (`tavus`), document commits & S3/DB storage KB + embeddings (`document`), and Lambda/worker compute duration (`compute`: `lambda_gb_seconds`, including `python_connector` runs) — calculates `raw_cost_usd` from materialized `provider_base_costs`, applies cost+ `margin_pct` (`billed_usd = raw_cost_usd / (1 - margin_pct)`), and debits `aiorg_tokens = billed_usd * 10000`.
   - Customer UI (`services/ui`) shows **AIOrg Tokens** on all usage/balance surfaces and USD only on Stripe pack purchases and invoices.
3. **Ception Labs `backoffice` (`services/backoffice` on `:3002`, `/v1/backoffice/*`):**
   - Standalone SPA + API prefix restricted strictly to authorized Ception Labs staff (`BACKOFFICE_STAFF_ALLOWLIST` + `backoffice_staff` table, disjoint `aud: aiorg-backoffice`).
   - Materialized `provider_base_costs` table with regular + on-demand sync (`POST /v1/backoffice/rates/sync`) and inline editing.
   - Global default `margin_pct` (default `30%`) and per-tenant `margin_pct` overrides across `normal_node`, `special_node`, `tavus`, `document`, and `compute`.
   - Full USD + AIOrg Token P&L, bottom-up COGS vs. top-down `Project=aiorg` AWS Cost Explorer & `$50` Budget insight (`docs/devops_plan.md` §8.4), manual token adjustments, `docs/devops_plan.md` §9.5 tenant flag/restore/purge lifecycle, and append-only `backoffice_audit_log` with mandatory `reason`.

## Future Todos (Out of Scope for This Change)

- **Backoffice Edge/Ingress CIDR Filtering (`BACKOFFICE_ALLOWED_CIDRS` / VPN / Zero-Trust Proxy):** Hold CIDR enforcement for now; enforce when production VPN / static egress IP is provisioned.
- **Individual User & CRM Contact DSAR Export / LLM Redaction (`docs/devops_plan.md` §9.6):** Deferred to a separate design per `docs/devops_plan.md`.
- **Customer CRM Product-Usage Metering Streams:** Deferred to a subsequent change after AIOrg Token Billing & Backoffice ship.
