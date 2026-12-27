# Decision Log

**Branch:** `26_12_25_billing`
**Created:** `2026-12-25`

## Context

`usage_events` records partial usage today, `UsageMeter.check_allowance()` in `services/api/code/aiorg/metering.py` is stubbed (`return True`), `llm.py` uses a hardcoded `_MODEL_PRICING_PER_MILLION` dict, non-LLM resources (Tavus video cost, document commits/storage, and Lambda compute seconds) are not unified into token burn, the `Usage & Billing` left-nav button in `services/ui` is unwired, and Ception Labs has no internal control plane (`backoffice`) to manage rates, margins, P&L / AWS cost telemetry, or `docs/devops_plan.md` §9.5 tenant offboarding.

## Decisions Made

1. **Holistic `AIOrg Token` Currency (`10,000 AIOrg Tokens = $1.00`):**
   - Everything a tenant consumes in AIOrg — LLM input/output/thinking/search tokens, `Agent Supervisor` runs, Tavus `video_seconds`, document commits & S3/DB storage KB, vector embeddings, and execution `lambda_gb_seconds` (including zero-LLM `python_connector` runs) — converts into **AIOrg Token** burn (`aiorg_tokens = billed_usd * 10000`) against `tenants.token_balance`.
   - Customers in `services/ui` see **AIOrg Tokens** across all balance, node, department, and usage breakdown surfaces, and only see USD on Stripe pack purchases and invoices.
   - Seed `dogfood` with **`5,000,000 AIOrg Tokens`** (`$500.00` value, `seed_grant`).
2. **Materialized `provider_base_costs` + Cost+ Category `margin_pct` (No Static Sell Prices):**
   - Because raw Bedrock, Anthropic, Gemini, and Tavus responses return token counts or seconds rather than USD cost, AIOrg materializes vendor unit rates in Postgres (`provider_base_costs`), synced regularly and editable in `backoffice` (replacing `_MODEL_PRICING_PER_MILLION` in `llm.py`).
   - Customer pricing is strictly **cost+ margin** (`billed_usd = raw_cost_usd / (1 - margin_pct)`), configured as global default `margin_pct` (default `30%`) and per-tenant `margin_pct` overrides across 5 workload categories: `normal_node`, `special_node`, `tavus`, `document`, and `compute`.
3. **Tiered Buy-Ahead AIOrg Token Packs & Off-Session Auto-Reload via Stripe:**
   - `starter_100`: Pay `$100` (`0%` bonus) → `1,000,000 AIOrg Tokens`
   - `growth_500`: Pay `$500` (`+5%` bonus) → `5,250,000 AIOrg Tokens`
   - `scale_2000`: Pay `$2,000` (`+10%` bonus) → `22,000,000 AIOrg Tokens`
   - `enterprise_10000`: Pay `$10,000` (`+15%` bonus) → `115,000,000 AIOrg Tokens`
   - `custom`: Custom USD purchase (`$25`–`$100,000`), earning tier-matched bonus and `paid_usd * (1 + bonus) * 10,000` AIOrg Tokens.
   - Zero-PCI card handling via Stripe Hosted Checkout (`payment` with `setup_future_usage="off_session"` and `setup` mode), Stripe Billing Portal, and off-session Stripe Invoicing for automatic reload.
4. **Standalone Ception Labs `backoffice` Service (`services/backoffice`, `/v1/backoffice/*`):**
   - Named **`backoffice`** (`services/backoffice` on `:3002` / `backoffice.aiorg.ceptionlabs.ai`, `/v1/backoffice/*`) to avoid colliding with customer `admin`, `supervisor`, or `operations`.
   - Enforces 5 security practices: (1) separate SPA bundle & CORS origin, (2) disjoint staff token audience (`aud: aiorg-backoffice`) and `backoffice_staff` allowlist rejecting all customer tokens, (3) `SECURITY DEFINER` cross-tenant DB functions keeping `app_user` RLS intact, (4) mandatory `reason` + append-only `backoffice_audit_log` (and 365-day `aiorg-prod-security-audit` log), and (5) future edge CIDR allowlisting (`BACKOFFICE_ALLOWED_CIDRS` noted as a future todo).
   - Provides P&L (Cash Collected, Unearned Token Liability, Earned Revenue, Metered COGS, Gross Profit), `Project=aiorg` AWS Cost Explorer & `$50` Budget insight (`docs/devops_plan.md` §8.4), provider base-cost sync/editing, global + per-tenant category `margin_pct` controls, manual token adjustments, and `docs/devops_plan.md` §9.5 tenant flag/restore/purge controls.

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| How should the internal Ception Labs admin system be named and hosted? | Named **`backoffice`** (`services/backoffice` on `:3002` / `backoffice.aiorg.ceptionlabs.ai` + `/v1/backoffice/*`) as a standalone SPA and API boundary with disjoint staff auth and audit logging; hold CIDR filtering as a future todo. |
| How should rates, margins, and holistic costs be modeled? | Materialize vendor unit costs in `provider_base_costs` (synced regularly + editable in `backoffice`), apply global + per-tenant cost+ `margin_pct` across `normal_node`, `special_node`, `tavus`, `document`, and `compute`, and convert everything into **AIOrg Token** burn at **`10,000 AIOrg Tokens = $1.00`**. |
| Which `docs/devops_plan.md` operations and cost metrics belong in `backoffice` now? | Include per-execution Lambda compute + S3/document metering, bottom-up vs. top-down `Project=aiorg` AWS Cost Explorer / `$50` Budget insight (§8.4), manual token adjustments, and §9.5 tenant flag/restore/purge controls; keep §9.6 individual DSAR deferred. |

## References

- `docs/devops_plan.md` (§8.4, §9.5, §9.6, §13.1.1)
- `docs/prd/prd.md` (§ Metering and billing)
- `docs/architecture/api_contract.md`
- `docs/architecture/data_architecture.md`
- `../CeptionLabs/business-plan/operating-plan.md` (§2 Commercial model)
