# Plan — `26_12_25_billing`

**Goal:** Implement holistic **AIOrg Token** metering (`10,000 AIOrg Tokens = $1.00`) across all resources (normal LLM nodes, special nodes / `Agent Supervisor`, Tavus video, document commits/storage/embeddings, and Lambda compute seconds), customer **Usage & Billing with Stripe** in `services/ui`, and the standalone **Ception Labs `backoffice`** service (`services/backoffice` + `/v1/backoffice/*`) for provider base-cost sync, global default and per-tenant `margin_pct` controls, platform P&L + AWS Cost Explorer insight, and §9.5 tenant flag/restore/purge lifecycle.

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify each phase before dependent work builds on it.

---

## Phase 1 — Schema, Materialized Base Costs, Holistic `AIOrg Token` Metering & `402` Allowance Gate

### Step 1A (Impl Delegee) — Database Migration `011`, Core `UsageMeter` Cost+ Engine, `llm.py` Rates & Dogfood Seed
**What:**
1. Update `devops/local/.env` and `services/docker-compose.dev.yml` (`api` and `worker` environment blocks) with Dashlane Stripe references (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`), `BACKOFFICE_PORT=3002`, and `BACKOFFICE_STAFF_ALLOWLIST=brooks@ceptionlabs.ai,dev-staff` (deferring the `backoffice` Compose service block until `services/backoffice/Dockerfile.dev` is created in Step 4B so Compose stays runnable).
2. Create idempotent migration `services/db/migrations/011_usage_and_billing.sql` (wired into `services/db/Dockerfile.dev` and applied to the running local Postgres volume) defining `tenants` token/margin/billing/deletion-lifecycle columns, `platform_billing_settings`, `provider_base_costs`, extended `usage_events`, RLS-protected `billing_ledger_entries` (with unique indexes on `stripe_event_id`, `stripe_invoice_id`, and `stripe_checkout_session_id`), `backoffice_staff`, `backoffice_audit_log`, and `SECURITY DEFINER` helpers (including updating `claim_ready_agent_runs` to require `t.status = 'active'`).
3. Update `services/api/code/aiorg/metering.py` and `services/api/code/aiorg/llm.py` to:
   - Define `AIORG_TOKENS_PER_USD = Decimal("10000")` and `AllowanceExceededError(PermissionError)`.
   - Replace hardcoded `_MODEL_PRICING_PER_MILLION` in `llm.py` with `provider_base_costs` lookups (with in-memory TTL cache + catalog fallback when DB is unavailable in pure unit tests).
   - In `UsageMeter.record`, resolve `raw_unit_cost_usd` from `provider_base_costs`, apply effective tenant margin `coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)` to compute `raw_cost_usd`, `cost_usd`, and `aiorg_tokens` (`cost_usd * 10000`), atomically decrement `tenants.token_balance`, and insert a `usage_debit` row in `billing_ledger_entries`.
   - Implement `UsageMeter.check_allowance` and `UsageMeter.require_allowance` enforcing `tenants.status == 'active'`, `tenants.token_balance > 0`, and optional `monthly_token_budget`.
4. Update `services/api/code/aiorg/seed.py:seed_dogfood` so that after starter contexts/documents are seeded (and on `reset=True`), it directly clears seed-time `usage_events` / `billing_ledger_entries` and resets `dogfood` to `token_balance = 5,000,000`, `monthly_token_budget = NULL`, `margin_pct = NULL`, `status = 'active'`, and a single `5,000,000` `seed_grant` row in `billing_ledger_entries` (`F2`).
**Why:** Establishes the schema, materialized rate lookup, core cost+ token debit engine, and clean dogfood seed state in a tight 6-file foundation before touching call sites or external APIs.
**Files:**
- `devops/local/.env` (modify)
- `services/docker-compose.dev.yml` (modify)
- `services/db/migrations/011_usage_and_billing.sql` (create)
- `services/db/Dockerfile.dev` (modify)
- `services/api/code/aiorg/metering.py` (modify)
- `services/api/code/aiorg/llm.py` (modify)
- `services/api/code/aiorg/seed.py` (modify)
**Test criteria:** Migration `011` applies cleanly; `POST /v1/seed/dogfood` leaves `dogfood` with `token_balance = 5,000,000` and one `seed_grant` ledger entry; `UsageMeter.record` computes `raw_cost_usd`, `cost_usd`, and `aiorg_tokens` from `provider_base_costs` and effective `margin_pct` and debits `tenants.token_balance`; `UsageMeter.check_allowance` returns `False` when `token_balance <= 0` or `status != 'active'`. Do not write test files in this step.
**Depends on:** —
**Status:** ⬜

### Step 1B (Impl Delegee) — Holistic Metering Call-Sites (Commits, Compute, Tavus) & `402` Allowance Gate
**What:**
1. Wire holistic resource metering into all execution and storage paths:
   - `services/api/code/aiorg/commit.py`: record `document_commit` and `document_kilobytes` (`source_type = 'document_commit'`) on every context version commit.
   - `services/api/code/aiorg/executor.py`, `services/api/code/aiorg/supervisor/runner.py`, `services/api/code/aiorg/chat.py`, and `services/api/code/aiorg/mcp_tools.py`: record execution `lambda_gb_seconds` (`source_type = 'compute'`, `meter_kind = 'lambda_gb_seconds'`) alongside LLM token events (including zero-LLM `python_connector` runs).
   - `services/api/code/specialist_agents/tavus_sdr.py`: record `video_seconds` (`source_type = 'agent_session'`) using `provider_base_costs` (`tavus:video_seconds`).
2. Enforce `UsageMeter.require_allowance` / `check_allowance` (`AllowanceExceededError` → `402 Payment Required`):
   - `services/api/code/aiorg/nodes.py` & `services/api/code/handlers/nodes.py`: check allowance in `trigger_agent_run` and map `AllowanceExceededError` to `HTTPException(status_code=402)`.
   - `services/api/code/handlers/chat.py` & `services/api/code/aiorg/chat.py`: check `usage_meter.require_allowance` in `handlers/chat.py:_ensure_thread_exists` immediately after `chat.get_thread` succeeds (preserving `404` for unknown/unauthorized threads per `F1`) and at the top of `chat.iter_chat_turn_events` before inserting into `chat_messages`, mapping `AllowanceExceededError` to `402` on both `stream=True` and `stream=False`.
   - `services/api/code/handlers/embed.py`: check allowance before starting specialist sessions (`402 Payment Required`).
   - `services/api/code/aiorg/executor.py` & `services/api/code/aiorg/supervisor/runner.py`: check allowance before invoking the provider and classify `AllowanceExceededError` in `_classify_run_failure` as non-retryable (`is_retryable = False` per `F4`).
**Why:** Connects every non-LLM and LLM resource path to the Step 1A metering engine and enforces the `402` allowance perimeter across REST, SSE streaming, embed, and background worker runs.
**Files:**
- `services/api/code/aiorg/commit.py` (modify)
- `services/api/code/aiorg/executor.py` (modify)
- `services/api/code/aiorg/supervisor/runner.py` (modify)
- `services/api/code/aiorg/chat.py` (modify)
- `services/api/code/aiorg/mcp_tools.py` (modify)
- `services/api/code/specialist_agents/tavus_sdr.py` (modify)
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/handlers/nodes.py` (modify)
- `services/api/code/handlers/chat.py` (modify)
- `services/api/code/handlers/embed.py` (modify)
**Test criteria:** Document commits emit `document_commit` + `document_kilobytes` events; agent/supervisor/chat/MCP executions emit `lambda_gb_seconds` compute events; depleted (`token_balance <= 0`) or non-active tenants receive `402 Payment Required` on `/v1/agents/{id}/run`, `/v1/chat/threads/{id}/messages` (`stream=True` and `stream=False`, without inserting orphaned user messages), and `/v1/embed/sessions`, and fail worker runs non-retryably. Do not write test files in this step.
**Depends on:** Step 1A
**Status:** ⬜

### Step 1C (Test Delegee) — Spec-Driven Unit & Integration Tests for Holistic Metering, Seed & `402` Gate (`test_usage_meter.py`)
**What:** Extend `services/api/code/tests/test_usage_meter.py` from the Phase 1 spec to verify:
- `dogfood` `5,000,000 AIOrg Tokens` initial seed grant and clean reset after `seed_dogfood(reset=True)`.
- Materialized `provider_base_costs` lookup and cost+ conversion (`raw_cost_usd`, `cost_usd`, `aiorg_tokens`) across LLM runs, `Agent Supervisor`, Tavus `video_seconds`, document commits (`document_commit` + `document_kilobytes`), and compute (`lambda_gb_seconds`).
- Global `platform_billing_settings.default_margin_pct` and per-tenant `tenants.margin_pct` overrides dynamically altering `cost_usd` and `aiorg_tokens` while preserving `raw_cost_usd`.
- `402 Payment Required` allowance gate across `POST /v1/agents/{id}/run`, `POST /v1/chat/threads/{id}/messages` (both `stream=True` and `stream=False`, while preserving `404` on unknown threads and avoiding orphaned user messages), `POST /v1/embed/sessions`, and non-retryable worker run failure.
**Why:** Verifies the schema, holistic metering math, dogfood seed state, and `402` allowance gate before layering Stripe and Backoffice endpoints on top.
**Files:**
- `services/api/code/tests/test_usage_meter.py` (modify)
**Test criteria:** `pytest services/api/code/tests/test_usage_meter.py` and existing `test_chat.py`, `test_supervisor.py`, and `test_mcp_tools_and_server.py` pass with zero regressions.
**Depends on:** Step 1B
**Status:** ⬜

---

## Phase 2 — Customer Stripe Billing Backend (`/v1/billing/*`, `/v1/webhooks/stripe`)

### Step 2A (Impl Delegee) — Stripe Token Packs, Checkout/Setup/Portal, Fault-Isolated Auto-Reload & Webhooks
**What:**
1. Create `services/api/code/aiorg/billing.py` and `services/api/code/handlers/billing.py` (mounted in `services/api/code/app.py`):
   - Define buy-ahead token packs (`starter_100` `$100` → `1M`, `growth_500` `$500` [+5%] → `5.25M`, `scale_2000` `$2,000` [+10%] → `22M`, `enterprise_10000` `$10,000` [+15%] → `115M`, and `custom` `$25`–`$100,000` with tier-matched bonus).
   - Implement `GET /v1/billing/overview` (open to all authenticated tenant users) returning `billing` (`token_balance`, `monthly_token_budget`, `payment_method`, `auto_reload`), `packs`, `usage_summary` (in `aiorg_tokens` by category, department, node, and daily burn), `ledger`, and `is_admin`.
   - Implement Tenant Admin (`is_admin = true`) endpoints: `PATCH /v1/billing/settings`, `POST /v1/billing/checkout-session` (`mode="payment"`, `setup_future_usage="off_session"`, `invoice_creation.enabled=true`), `POST /v1/billing/setup-session` (`mode="setup"`), `POST /v1/billing/portal-session`, and `POST /v1/billing/auto-reload/trigger`.
   - Implement `POST /v1/webhooks/stripe` with `Stripe-Signature` (`t=...,v1=...`) HMAC-SHA256 verification (honoring `ALLOW_UNSIGNED_WEBHOOKS=1` in local dev) and idempotent processing of `checkout.session.completed`, `invoice.paid`, `invoice.payment_failed`, and `setup_intent.succeeded` deduplicated across `stripe_event_id`, `stripe_invoice_id`, and `stripe_checkout_session_id` (`F3`).
2. Update `services/api/code/aiorg/metering.py` (`UsageMeter.record`) to trigger off-session auto-reload when `auto_reload_enabled` is true, `stripe_default_payment_method_id` is present, and the debit crosses below `auto_reload_threshold_tokens`, wrapped in `try/except Exception` so Stripe/card errors never roll back `usage_events` or `commit_document` (`F3`).
3. Create `scripts/setup_stripe_sandbox.py` for idempotent Stripe sandbox verification/setup.
**Why:** Delivers the complete customer-facing Stripe billing and webhook pipeline in an isolated backend slice.
**Files:**
- `services/api/code/aiorg/billing.py` (create)
- `services/api/code/handlers/billing.py` (create)
- `services/api/code/aiorg/metering.py` (modify)
- `services/api/code/app.py` (modify)
- `scripts/setup_stripe_sandbox.py` (create)
**Test criteria:** `/v1/billing/overview` returns token balance, pack tiers, usage rollups, and ledger history for all tenant users; mutating `/v1/billing/*` endpoints enforce `is_admin`; Stripe Checkout/Setup/Portal sessions, off-session auto-reload, and `/v1/webhooks/stripe` credit tokens once and never abort caller transactions on Stripe errors. Do not write test files in this step.
**Depends on:** Step 1C
**Status:** ⬜

### Step 2B (Test Delegee) — Spec-Driven Unit & Integration Tests for Customer Stripe Billing (`test_billing.py`)
**What:** Write `services/api/code/tests/test_billing.py` directly from the Phase 2 spec to verify:
- Token pack tiers (`$100` `1M`, `$500` `5.25M`, `$2,000` `22M`, `$10,000` `115M`) and custom amount (`$25`–`$100,000`) tier-matched bonus math.
- `GET /v1/billing/overview` response structure and AIOrg Token usage rollups by source category, department, and node.
- Tenant Admin vs. non-admin RBAC (`200 OK` on `GET /v1/billing/overview`, `403 Forbidden` on mutating `/v1/billing/*` routes for non-admins).
- Stripe Checkout/Setup/Portal session creation, `Stripe-Signature` webhook verification, multi-key idempotency (`stripe_event_id`, `stripe_invoice_id`, `stripe_checkout_session_id`), and fault-isolated off-session auto-reload on threshold crossing (including verifying that a mocked Stripe error during auto-reload does not roll back `usage_events` or `commit_document`).
**Why:** Objectively verifies Step 2A against the contract before moving to Backoffice and UI work.
**Files:**
- `services/api/code/tests/test_billing.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_billing.py` passes with zero regressions.
**Depends on:** Step 2A
**Status:** ⬜

---

## Phase 3 — Ception Labs `backoffice` Backend (`/v1/backoffice/*`)

### Step 3A (Impl Delegee) — Backoffice Staff Auth, P&L / AWS Cost Insight, Rate/Margin Controls & §9.5 Lifecycle API
**What:**
1. Create `services/api/code/aiorg/backoffice_auth.py` implementing `require_backoffice_staff`:
   - Rejects all customer tokens (`app`, `aiorg_pat_...`, `aiorg_mcp_...`) with `401`/`403`.
   - Verifies staff identity against `aud: aiorg-backoffice`, `BACKOFFICE_STAFF_ALLOWLIST`, and active `backoffice_staff` rows, and rejects non-backoffice browser `Origin` headers on `/v1/backoffice/*`.
2. Create `services/api/code/aiorg/backoffice.py` and `services/api/code/handlers/backoffice.py` (mounted in `services/api/code/app.py` with `http://localhost:3002`, `http://127.0.0.1:3002`, and `https://backoffice.aiorg.ceptionlabs.ai` added to `CORSMiddleware` per `F5`):
   - `GET /v1/backoffice/me`: returns verified staff principal.
   - `GET /v1/backoffice/overview`: platform P&L (Prepaid Cash Collected, Unearned Token Liability, Earned Consumption Revenue, Metered COGS by provider/resource, Realized Gross Profit & Margin %, Top-Down `Project=aiorg` AWS Cost Explorer & `$50` Budget summary, Net Margin, and per-tenant rollup).
   - `GET /v1/backoffice/rates`, `PATCH /v1/backoffice/rates/{meter_key}`, `POST /v1/backoffice/rates/sync`: view, edit, and sync materialized `provider_base_costs`.
   - `GET /v1/backoffice/margins`, `PATCH /v1/backoffice/margins/global`, `PUT /v1/backoffice/tenants/{tenant_id}/margin`: view and update `platform_billing_settings.default_margin_pct` and per-tenant `tenants.margin_pct` override.
   - `GET /v1/backoffice/tenants`, `GET /v1/backoffice/tenants/{tenant_id}`, `POST /v1/backoffice/tenants/{tenant_id}/adjust-tokens`, `POST /v1/backoffice/tenants/{tenant_id}/flag-deletion`, `POST /v1/backoffice/tenants/{tenant_id}/restore`, `POST /v1/backoffice/tenants/{tenant_id}/purge`: tenant drilldown, manual token adjustments, and `docs/devops_plan.md` §9.5 flag/restore/purge execution.
   - `GET /v1/backoffice/audit-log`: returns immutable `backoffice_audit_log` entries; every mutating endpoint requires a non-empty `reason` and writes before/after state to `backoffice_audit_log` + security audit log.
**Why:** Isolates the cross-tenant Ception Labs control plane and security perimeter into a dedicated 4-file backend step.
**Files:**
- `services/api/code/aiorg/backoffice_auth.py` (create)
- `services/api/code/aiorg/backoffice.py` (create)
- `services/api/code/handlers/backoffice.py` (create)
- `services/api/code/app.py` (modify)
**Test criteria:** `/v1/backoffice/*` rejects customer tokens (`401`/`403`) and missing `reason` payloads (`400`/`422`); serves P&L + AWS Cost Explorer insight; updates `provider_base_costs` and global/per-tenant `margin_pct`; executes manual token adjustments and §9.5 flag/restore/purge operations; records every mutation in `backoffice_audit_log`. Do not write test files in this step.
**Depends on:** Step 2A
**Status:** ⬜

### Step 3B (Test Delegee) — Spec-Driven Unit & Integration Tests for `/v1/backoffice/*` (`test_backoffice.py`)
**What:** Write `services/api/code/tests/test_backoffice.py` directly from the Phase 3 spec to verify:
- Staff auth isolation: customer session tokens, PATs, MCP tokens, and non-allowlisted users receive `401`/`403` on `/v1/backoffice/*`, while authorized `backoffice_staff` principals succeed.
- Mandatory `reason` validation (`400`/`422` when blank) and append-only `backoffice_audit_log` persistence (actor, action, target tenant, before/after state, reason) across all mutating endpoints.
- `provider_base_costs` listing, `POST /v1/backoffice/rates/sync`, and `PATCH /v1/backoffice/rates/{meter_key}` updating subsequent `UsageMeter.record` COGS and token burn.
- Global `platform_billing_settings.default_margin_pct` and per-tenant `tenants.margin_pct` updates immediately affecting customer `aiorg_tokens` burn.
- `GET /v1/backoffice/overview` P&L math (cash collected, unearned token liability, earned revenue, COGS, gross profit, and `Project=aiorg` AWS Cost Explorer / `$50` Budget metrics).
- Manual token adjustments (`adjust-tokens`) and `docs/devops_plan.md` §9.5 tenant lifecycle (`flag-deletion` blocking runs and cancelling active runs, `restore` re-enabling runs, and `purge` wiping tenant data/secrets/blobs while recording `purged` tombstone).
**Why:** Objectively verifies Step 3A against all backoffice security, financial, and lifecycle invariants before building the UIs.
**Files:**
- `services/api/code/tests/test_backoffice.py` (create)
**Test criteria:** `pytest services/api/code/tests/test_backoffice.py` passes along with the full API pytest suite.
**Depends on:** Step 3A
**Status:** ⬜

---

## Phase 4 — Customer `Usage & Billing` UI (`services/ui`) & Standalone `services/backoffice` SPA

### Step 4A (Impl Delegee) — Customer `Usage & Billing` View in `services/ui` (`:3000`)
**What:**
1. Wire `'billing'` into `AppView` in `services/ui/code/src/components/app-shell.tsx` and `services/ui/code/src/App.tsx`.
2. Create `services/ui/code/src/components/billing/usage-billing-view.tsx` adhering strictly to `docs/architecture/ui_framework.md` semantic tokens:
   - Displays **AIOrg Tokens** across all balance (`5,000,000 AIOrg Tokens`), KPI, and usage breakdown surfaces (by source category, department swimlane, and node/agent).
   - Renders buy-ahead AIOrg Token pack cards (`1M`, `5.25M`, `22M`, `115M`, and custom USD top-up showing bonus % and tokens granted), saved card summary & Stripe Billing Portal / Setup triggers, auto-reload toggle/threshold/pack controls, and token ledger + Stripe invoice links.
   - Enforces read-only gating for non-admin tenant users (`is_admin == false`).
**Why:** Scopes the customer-facing `services/ui` changes to 3 files so the customer billing experience can be built and lint/build-verified independently of `services/backoffice`.
**Files:**
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/App.tsx` (modify)
- `services/ui/code/src/components/billing/usage-billing-view.tsx` (create)
**Test criteria:** `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build` pass with zero errors. Do not write test files in this step.
**Depends on:** Step 2B
**Status:** ⬜

### Step 4B (Impl Delegee) — Standalone Ception Labs `services/backoffice` Service & SPA (`:3002`)
**What:**
1. Add the `backoffice` service (`./backoffice`, port `3002:3002`) to `services/docker-compose.dev.yml`.
2. Scaffold and implement `services/backoffice/` (`Dockerfile.dev`, `start.sh`, `code/package.json`, self-contained `code/tsconfig.json` per `F5`, `code/vite.config.ts`, `code/index.html`, `code/scripts/check-tokens.mjs`, `code/src/index.css`, `code/src/main.tsx`, and `code/src/App.tsx`) on port `3002` with 4 primary tabs:
   - `P&L, Usage & AWS Cost` (`data-testid="backoffice-tab-overview"`): Cash vs. Earned Revenue, Unearned Token Liability, Metered COGS, Gross Profit, `Project=aiorg` AWS Cost Explorer service breakdown + `$50` Budget bar, and usage burn by resource/provider.
   - `Rates & Margin` (`data-testid="backoffice-tab-rates"`): Materialized `provider_base_costs` table with **Sync Provider Rates** button, inline rate editing (with mandatory `reason`), and Global Default `margin_pct` control.
   - `Tenants & Lifecycle` (`data-testid="backoffice-tab-tenants"`): Tenant table & detail drawer with per-tenant `tenants.margin_pct` override, manual AIOrg Token grant/debit, and §9.5 **Flag for Deletion (30d)** / **Restore** / **Immediate Purge** controls (all requiring `reason`).
   - `Audit Log` (`data-testid="backoffice-tab-audit"`): Append-only staff action log showing timestamp, staff actor, target tenant, action, before/after state, and `reason`.
**Why:** Isolates the new `services/backoffice` container and SPA into its own step with zero file overlap against `services/ui`.
**Files:**
- `services/docker-compose.dev.yml` (modify)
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
**Test criteria:** `npm --prefix services/backoffice/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/backoffice/code run build` pass with zero errors, and `services/backoffice` serves on `http://localhost:3002`. Do not write test files in this step.
**Depends on:** Step 3B
**Status:** ⬜

---

## Phase 5 — Playwright E2E Verification & Documentation Sync

### Step 5A (Test Delegee) — Playwright E2E Suite for Customer `Usage & Billing` (`:3000`) & `services/backoffice` (`:3002`)
**What:** Write `services/ui/code/e2e/billing.spec.ts` to verify both the customer `Usage & Billing` view (`http://localhost:3000`) and `services/backoffice` (`http://localhost:3002`), covering:
- Customer `5,000,000 AIOrg Tokens` balance display, purchasing a volume-bonus token pack, configuring auto-reload, inspecting holistic token burn (LLM, Tavus, documents, compute), and non-admin read-only gating.
- Ception Labs `backoffice` on `:3002`: inspecting P&L + `Project=aiorg` AWS Cost Explorer insight, syncing and editing `provider_base_costs`, overriding a tenant's `margin_pct`, granting/debiting tokens, flagging and restoring a tenant under §9.5, and verifying the resulting `backoffice_audit_log` entries.
**Why:** Provides end-to-end browser verification of both SPAs against the live local stack.
**Files:**
- `services/ui/code/e2e/billing.spec.ts` (create)
**Test criteria:** `npx --prefix services/ui/code playwright test e2e/billing.spec.ts` passes with zero regressions.
**Depends on:** Step 4A, Step 4B
**Status:** ⬜

### Step 5B (Impl Delegee) — PRD, Architecture, DevOps Plan & Decisions Documentation Sync
**What:** Update `docs/prd/prd.md`, `docs/architecture/api_contract.md`, `docs/architecture/auth.md`, `docs/architecture/data_architecture.md`, `docs/architecture/data_dictionary.md`, `docs/devops_plan.md`, and `docs/decisions.md` to document holistic AIOrg Token metering (`10,000 AIOrg Tokens = $1.00`), materialized `provider_base_costs`, global `platform_billing_settings.default_margin_pct` + per-tenant `tenants.margin_pct`, Stripe prepaid token packs & off-session auto-reload invoicing, and the isolated `services/backoffice` + `/v1/backoffice/*` architecture.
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
**Depends on:** Step 5A
**Status:** ⬜
