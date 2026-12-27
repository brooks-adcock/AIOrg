# Plan — `26_12_25_billing`

**Goal:** Implement holistic **AIOrg Token** metering (`10,000 AIOrg Tokens = $1.00`) across all resources (normal LLM nodes, special nodes / `Agent Supervisor`, Tavus video, document commits/storage/embeddings, and Lambda compute seconds), customer **Usage & Billing with Stripe** in `services/ui`, and the standalone **Ception Labs `backoffice`** service (`services/backoffice` + `/v1/backoffice/*`) for provider base-cost sync, global/per-tenant cost+ margin controls, platform P&L + AWS Cost Explorer insight, and §9.5 tenant flag/restore/purge lifecycle.

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify the implementation.

---

## Phase 1 — Schema, Holistic AIOrg Token Metering, Stripe Billing & `/v1/backoffice/*` Backend

### Step 1A (Impl Delegee) — Database Migration, Holistic `AIOrg Token` Metering, Stripe Service & Backoffice API
**What:**
1. Update `devops/local/.env` and `services/docker-compose.dev.yml` with Dashlane Stripe references (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`), `BACKOFFICE_PORT=3002`, `BACKOFFICE_STAFF_ALLOWLIST=brooks@ceptionlabs.ai,dev-staff`, and the `backoffice` Compose service definition.
2. Create idempotent migration `services/db/migrations/011_usage_and_billing.sql` (wired into `services/db/Dockerfile.dev` and applied to the running local Postgres volume) defining `tenants` token/billing/deletion-lifecycle columns, `provider_base_costs`, `billing_margin_rules`, `tenant_margin_overrides`, extended `usage_events`, RLS-protected `billing_ledger_entries`, `backoffice_staff`, `backoffice_audit_log`, and `SECURITY DEFINER` helpers.
3. Update `services/api/code/aiorg/metering.py`, `llm.py`, `executor.py`, `supervisor/runner.py`, `chat.py`, `mcp_tools.py`, `commit.py`, `specialist_agents/tavus_sdr.py`, `nodes.py`, and `seed.py` to:
   - Read materialized `provider_base_costs` and apply global/per-tenant category `margin_pct` (`normal_node`, `special_node`, `tavus`, `document`, `compute`) to compute `raw_cost_usd`, `cost_usd`, and `aiorg_tokens` (`cost_usd * 10000`).
   - Record holistic token burn on LLM calls, Tavus sessions, document commits (`document_commit` + `document_kilobytes`), and execution `lambda_gb_seconds` (including `python_connector` runs).
   - Seed `dogfood` with `5,000,000 AIOrg Tokens` (`$500.00`).
   - Enforce `UsageMeter.check_allowance` (`402 Payment Required` when `token_balance <= 0` or monthly budget reached, and block runs/sessions when `status != 'active'`).
4. Implement `services/api/code/aiorg/billing.py` and `services/api/code/handlers/billing.py` (`/v1/billing/*` and `/v1/webhooks/stripe`), plus `scripts/setup_stripe_sandbox.py`.
5. Implement `services/api/code/aiorg/backoffice_auth.py`, `services/api/code/aiorg/backoffice.py`, and `services/api/code/handlers/backoffice.py` (`/v1/backoffice/*` for staff auth, P&L + `Project=aiorg` AWS Cost Explorer/Budget insight, provider base-cost sync/edit, global + per-tenant `margin_pct` overrides, manual token adjustments, §9.5 tenant flag/restore/purge lifecycle, and append-only audit log with mandatory `reason`), mounted in `services/api/code/app.py`.
**Why:** Establishes the complete backend foundation for holistic AIOrg Token metering, customer Stripe billing, and the isolated Ception Labs backoffice control plane.
**Files:**
- `devops/local/.env` (modify)
- `services/docker-compose.dev.yml` (modify)
- `services/db/migrations/011_usage_and_billing.sql` (create)
- `services/db/Dockerfile.dev` (modify)
- `services/api/code/aiorg/metering.py` (modify)
- `services/api/code/aiorg/llm.py` (modify)
- `services/api/code/aiorg/executor.py` (modify)
- `services/api/code/aiorg/supervisor/runner.py` (modify)
- `services/api/code/aiorg/chat.py` (modify)
- `services/api/code/aiorg/mcp_tools.py` (modify)
- `services/api/code/aiorg/commit.py` (modify)
- `services/api/code/specialist_agents/tavus_sdr.py` (modify)
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/aiorg/billing.py` (create)
- `services/api/code/aiorg/backoffice_auth.py` (create)
- `services/api/code/aiorg/backoffice.py` (create)
- `services/api/code/handlers/billing.py` (create)
- `services/api/code/handlers/backoffice.py` (create)
- `services/api/code/handlers/nodes.py` (modify)
- `services/api/code/handlers/chat.py` (modify)
- `services/api/code/handlers/embed.py` (modify)
- `services/api/code/app.py` (modify)
- `scripts/setup_stripe_sandbox.py` (create)
**Test criteria:** Migration `011` applies cleanly; `POST /v1/seed/dogfood` seeds `5,000,000 AIOrg Tokens` (`$500.00`); `UsageMeter.record` converts LLM tokens, Tavus seconds, document commits/KB, and Lambda GB-seconds into `raw_cost_usd`, `cost_usd`, and `aiorg_tokens` using `provider_base_costs` and effective category `margin_pct`; `check_allowance` enforces `402`; `/v1/billing/*`, `/v1/webhooks/stripe`, and `/v1/backoffice/*` work end-to-end. Do not write test files in this step.
**Depends on:** —
**Status:** ⬜

### Step 1B (Test Delegee) — Spec-Driven Backend Unit & Integration Tests (`test_billing.py`, `test_backoffice.py`, `test_usage_meter.py`)
**What:** Write `services/api/code/tests/test_billing.py` and `services/api/code/tests/test_backoffice.py` (and update `services/api/code/tests/test_usage_meter.py` if needed) from the Phase 1 spec to verify:
- `5,000,000 AIOrg Tokens` (`$500.00`) dogfood seed grant.
- Materialized `provider_base_costs` lookup and holistic `AIOrg Token` burn across `normal_node`, `special_node` (`Agent Supervisor`), `tavus` (`video_seconds`), `document` (`document_commit` + `document_kilobytes`), and `compute` (`lambda_gb_seconds`).
- Global and per-tenant category `margin_pct` overrides dynamically altering customer `cost_usd` and `aiorg_tokens` while preserving `raw_cost_usd`.
- `402 Payment Required` allowance gate across `/v1/agents/{id}/run`, `/v1/chat/threads/{id}/messages`, `/v1/embed/sessions`, and `executor.execute_agent_run`.
- Stripe Checkout/Setup/Portal session creation, webhook signature verification, `stripe_event_id` idempotency, off-session auto-reload invoicing, and tenant admin vs. non-admin RBAC.
- `/v1/backoffice/*` auth isolation (rejecting customer tokens and non-staff callers with `401`/`403`), mandatory `reason` validation and `backoffice_audit_log` persistence, provider rate sync/editing, P&L + AWS Cost Explorer reporting, manual token adjustments, and §9.5 tenant flag/restore/purge lifecycle.
**Why:** Objectively verifies Step 1A against the contract without self-testing by the implementation delegee.
**Files:**
- `services/api/code/tests/test_billing.py` (create)
- `services/api/code/tests/test_backoffice.py` (create)
- `services/api/code/tests/test_usage_meter.py` (modify)
**Test criteria:** `pytest services/api/code/tests/test_billing.py services/api/code/tests/test_backoffice.py services/api/code/tests/test_usage_meter.py` passes along with the full API pytest suite.
**Depends on:** Step 1A
**Status:** ⬜

---

## Phase 2 — Customer `Usage & Billing` UI (`services/ui`) & Standalone `services/backoffice` SPA

### Step 2A (Impl Delegee) — Customer `Usage & Billing` View (`services/ui`) & Standalone `services/backoffice` Service
**What:**
1. Wire `'billing'` into `AppView` in `services/ui/code/src/components/app-shell.tsx` and `services/ui/code/src/App.tsx`, and create `services/ui/code/src/components/billing/usage-billing-view.tsx` displaying AIOrg Token balances (`5,000,000 AIOrg Tokens`), token usage breakdowns (by category, department, and node), buy-ahead AIOrg Token pack cards (`1M`, `5.25M`, `22M`, `115M`, custom), saved card & Stripe Billing Portal actions, auto-reload controls, and non-admin read-only gating.
2. Scaffold and implement `services/backoffice/` (`Dockerfile.dev`, `start.sh`, `code/package.json`, `code/src/index.css`, `code/scripts/check-tokens.mjs`, `code/src/App.tsx`, and components) on port `3002` with 4 views: `P&L, Usage & AWS Cost`, `Rates & Margins` (materialized `provider_base_costs` + sync + global category margins), `Tenants & Lifecycle` (per-tenant margin overrides, manual token adjustments, §9.5 flag/restore/purge with mandatory `reason`), and `Audit Log`.
**Why:** Delivers both the customer-facing AIOrg Token billing experience and the isolated Ception Labs backoffice console using the repo's semantic token system.
**Files:**
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/App.tsx` (modify)
- `services/ui/code/src/components/billing/usage-billing-view.tsx` (create)
- `services/backoffice/Dockerfile.dev` (create)
- `services/backoffice/start.sh` (create)
- `services/backoffice/code/package.json` (create)
- `services/backoffice/code/tsconfig.json` (create)
- `services/backoffice/code/vite.config.ts` (create)
- `services/backoffice/code/index.html` (create)
- `services/backoffice/code/scripts/check-tokens.mjs` (create)
- `services/backoffice/code/src/index.css` (create)
- `services/backoffice/code/src/main.tsx` (create)
- `services/backoffice/code/src/App.tsx` (create)
**Test criteria:** `npm --prefix services/ui/code run lint`, `npm --prefix services/ui/code run build`, `npm --prefix services/backoffice/code run lint`, and `npm --prefix services/backoffice/code run build` pass with zero errors. Do not write test files in this step.
**Depends on:** Step 1A
**Status:** ⬜

### Step 2B (Test Delegee) — Playwright E2E Suite for Customer `Usage & Billing` and Ception Labs `backoffice`
**What:** Write `services/ui/code/e2e/billing.spec.ts` to verify the customer `Usage & Billing` view (`http://localhost:3000`) and `services/backoffice` (`http://localhost:3002`), covering AIOrg Token balances, purchasing a volume-bonus token pack, configuring auto-reload, inspecting holistic token burn (LLM, Tavus, documents, compute), non-admin read-only gating, and using `backoffice` to sync/edit provider base costs, override tenant margins, inspect P&L + AWS Cost Explorer insight, flag/restore a tenant, and verify the audit log entry.
**Why:** Provides end-to-end browser verification of both the customer billing view and the standalone backoffice console.
**Files:**
- `services/ui/code/e2e/billing.spec.ts` (create)
**Test criteria:** `npx --prefix services/ui/code playwright test e2e/billing.spec.ts` passes with zero regressions.
**Depends on:** Step 2A, Step 1B
**Status:** ⬜

---

## Phase 3 — Documentation Sync

### Step 3A (Impl Delegee) — PRD, Architecture, DevOps Plan & Decisions Documentation Sync
**What:** Update `docs/prd/prd.md`, `docs/architecture/api_contract.md`, `docs/architecture/auth.md`, `docs/architecture/data_architecture.md`, `docs/architecture/data_dictionary.md`, `docs/devops_plan.md`, and `docs/decisions.md` to document holistic AIOrg Token metering (`10,000 AIOrg Tokens = $1.00`), materialized `provider_base_costs`, global/per-tenant cost+ `margin_pct`, Stripe prepaid token packs & off-session auto-reload invoicing, and the isolated `services/backoffice` + `/v1/backoffice/*` architecture.
**Why:** Keeps `./docs` authoritative and synchronized with the shipped system.
**Files:**
- `docs/prd/prd.md` (modify)
- `docs/architecture/api_contract.md` (modify)
- `docs/architecture/auth.md` (modify)
- `docs/architecture/data_architecture.md` (modify)
- `docs/architecture/data_dictionary.md` (modify)
- `docs/devops_plan.md` (modify)
- `docs/decisions.md` (modify)
**Test criteria:** Documentation accurately reflects all shipped tables, columns, endpoints, and services.
**Depends on:** Step 2B
**Status:** ⬜
