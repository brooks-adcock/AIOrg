# Plan — `26_12_25_billing`

**Goal:** Implement AIOrg Usage & Billing with Stripe (zero-PCI Hosted Checkout buy-ahead USD credit packs with volume bonuses, saved card on file via `setup_future_usage` / Setup mode and Customer Portal, automatic off-session reload via Stripe Invoicing, 30% gross margin usage metering and hard `402` allowance enforcement in `UsageMeter`, and the left-nav `Usage & Billing` UI view).

**Delegation Rule (Hard Invariant):** Implementation steps (`Impl Delegee`) and test steps (`Test Delegee`) are strictly separated. An implementation delegee **never** writes or edits test files; a separate test delegee writes tests directly from the spec and contract to objectively verify the implementation.

---

## Phase 1 — Schema, 30% Margin Metering, Allowance Gate & Stripe Billing Backend

### Step 1A (Impl Delegee) — Database Migration, Metering Ledger, Stripe Service & `/v1/billing/*` API
**What:** Add Dashlane Stripe references (`STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET`) to `devops/local/.env` and `services/docker-compose.dev.yml`; create idempotent migration `services/db/migrations/011_usage_and_billing.sql` (wired into `services/db/Dockerfile.dev` and applied to the running local Postgres volume); implement `services/api/code/aiorg/billing.py` and `services/api/code/handlers/billing.py` (mounted in `services/api/code/app.py`); update `services/api/code/aiorg/metering.py` (`30%` gross margin calculation, atomic `credit_balance_usd` debit, `billing_ledger_entries` recording, auto-reload check, and real `UsageMeter.check_allowance` enforcement); wire `402 Payment Required` allowance checks into `nodes.py`, `handlers/nodes.py`, `chat.py`, `handlers/chat.py`, `executor.py`, and `supervisor/runner.py`; update `seed.py` to seed `$500.00` on `dogfood`; and create `scripts/setup_stripe_sandbox.py` to idempotently provision the Stripe product/prices/portal in `Ception Labs LLC sandbox`.
**Why:** Establishes the complete Postgres schema, 30% margin credit ledger, hard `402` allowance gate, Stripe Checkout/Setup/Portal/Invoice/Webhook integration, and sandbox catalog provisioning.
**Files:**
- `devops/local/.env` (modify)
- `services/docker-compose.dev.yml` (modify)
- `services/db/migrations/011_usage_and_billing.sql` (create)
- `services/db/Dockerfile.dev` (modify)
- `services/api/code/aiorg/billing.py` (create)
- `services/api/code/handlers/billing.py` (create)
- `services/api/code/aiorg/metering.py` (modify)
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/handlers/nodes.py` (modify)
- `services/api/code/aiorg/chat.py` (modify)
- `services/api/code/handlers/chat.py` (modify)
- `services/api/code/aiorg/executor.py` (modify)
- `services/api/code/aiorg/supervisor/runner.py` (modify)
- `services/api/code/app.py` (modify)
- `scripts/setup_stripe_sandbox.py` (create)
**Test criteria:** Migration `011` applies cleanly; `POST /v1/seed/dogfood` seeds `$500.00` balance and a `seed_grant` ledger row; `GET /v1/billing/overview` returns balance, packs, usage breakdowns, and ledger entries; `usage_meter.record` records `raw_cost_usd` and billed `cost_usd = raw_cost_usd / 0.70`, debits `credit_balance_usd`, writes a `usage_debit` ledger entry, and triggers auto-reload when below threshold; `UsageMeter.check_allowance` blocks runs/chat/embeds with `402` when balance `<= 0`; `POST /v1/webhooks/stripe` processes events idempotently; `scripts/setup_stripe_sandbox.py` provisions the sandbox catalog. Do not write test files in this step.
**Depends on:** —
**Status:** ⬜

### Step 1B (Test Delegee) — Spec-Driven Unit & Integration Tests for Billing, Stripe Webhooks & Allowance Gate
**What:** Write `services/api/code/tests/test_billing.py` (and update `services/api/code/tests/test_usage_meter.py` if needed) directly from the Phase 1 spec to verify `$500.00` dogfood seed grant, 30% gross margin calculation (`cost_usd = raw_cost_usd / 0.70`), credit pack tier bonuses (`0%`, `+5%`, `+10%`, `+15%`, and custom amounts), `402 Payment Required` allowance enforcement across `/v1/agents/{id}/run`, `/v1/chat/threads/{id}/messages`, `/v1/embed/sessions`, and `executor.execute_agent_run`, Stripe Checkout/Setup/Portal session creation, webhook signature verification and `stripe_event_id` idempotency, automatic off-session reload when balance drops below threshold, and admin vs. non-admin RBAC enforcement.
**Why:** Objectively verifies Step 1A against the contract without self-testing by the implementation delegee.
**Files:**
- `services/api/code/tests/test_billing.py` (create)
- `services/api/code/tests/test_usage_meter.py` (modify)
**Test criteria:** `pytest services/api/code/tests/test_billing.py services/api/code/tests/test_usage_meter.py` passes along with the full API pytest suite.
**Depends on:** Step 1A
**Status:** ⬜

---

## Phase 2 — Frontend UI: `Usage & Billing` View & Playwright E2E Verification

### Step 2A (Impl Delegee) — Left-Nav `Usage & Billing` View (`usage-billing-view.tsx`)
**What:** Wire `'billing'` into `AppView` in `services/ui/code/src/components/app-shell.tsx` and `services/ui/code/src/App.tsx`, and create `services/ui/code/src/components/billing/usage-billing-view.tsx` displaying the 4-card KPI strip (`Prepaid Credit Balance`, `Billed Spend & Volume`, `Payment Method on File`, `Auto-Reload`), 3 tabs (`Buy Credits & Settings`, `Usage Breakdown`, `Credit Ledger & Invoices`), credit pack purchase cards with volume bonuses, card setup & Stripe Billing Portal actions, auto-reload settings form, and role-scoped read-only mode for non-admins.
**Why:** Connects the `Usage & Billing` left-nav entry to the Stripe billing and usage telemetry backend while adhering strictly to the semantic token system.
**Files:**
- `services/ui/code/src/components/app-shell.tsx` (modify)
- `services/ui/code/src/App.tsx` (modify)
- `services/ui/code/src/components/billing/usage-billing-view.tsx` (create)
**Test criteria:** `npm --prefix services/ui/code run lint` (`oxlint` + `check-tokens.mjs`) and `npm --prefix services/ui/code run build` pass with zero errors. Do not write test files in this step.
**Depends on:** Step 1A
**Status:** ⬜

### Step 2B (Test Delegee) — Playwright E2E Suite for `Usage & Billing`
**What:** Write `services/ui/code/e2e/billing.spec.ts` from the spec to verify navigating to `Usage & Billing` from the left rail, viewing the `$500.00` seeded balance and KPI strip, saving a card on file, purchasing a volume-bonus credit pack (`Growth $500` → `+$525.00` credit), configuring and triggering Auto-Reload, inspecting the `Usage Breakdown` and `Credit Ledger & Invoices` tabs, and verifying non-admin read-only gating (`X-Dev-User-Id` / `X-Dev-Group-Slug`).
**Why:** Provides end-to-end browser verification of the `Usage & Billing` experience for both admins and non-admins.
**Files:**
- `services/ui/code/e2e/billing.spec.ts` (create)
**Test criteria:** `npx --prefix services/ui/code playwright test e2e/billing.spec.ts` passes with zero regressions.
**Depends on:** Step 2A, Step 1B
**Status:** ⬜

---

## Phase 3 — Documentation Sync

### Step 3A (Impl Delegee) — PRD, Architecture & Decisions Documentation Sync
**What:** Update `docs/prd/prd.md`, `docs/architecture/api_contract.md`, `docs/architecture/auth.md`, `docs/architecture/data_architecture.md`, `docs/architecture/data_dictionary.md`, and `docs/decisions.md` to document the shipped Stripe prepaid credit model, 30% gross margin metering, off-session auto-reload invoicing, `/v1/billing/*` and `/v1/webhooks/stripe` endpoints, `011_usage_and_billing.sql` schema, and `Usage & Billing` UI view.
**Why:** Keeps `./docs` authoritative and synchronized with the implementation.
**Files:**
- `docs/prd/prd.md` (modify)
- `docs/architecture/api_contract.md` (modify)
- `docs/architecture/auth.md` (modify)
- `docs/architecture/data_architecture.md` (modify)
- `docs/architecture/data_dictionary.md` (modify)
- `docs/decisions.md` (modify)
**Test criteria:** Documentation accurately reflects all shipped tables, columns, endpoints, and UI behavior.
**Depends on:** Step 2B
**Status:** ⬜
