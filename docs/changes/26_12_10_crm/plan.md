# Build Plan: First-Class CRM Context & Deterministic Revenue Math

**Branch:** `26_12_10_crm`

Five atomic, shippable steps. Each step leaves the stack working and maps directly to the acceptance checks in `change_contract.json`.

---

## Step 1 — Schema migration & architecture docs
**Goal:** Add `contexts.schema_ref`, typed CRM projection tables, and `context_entity_links` with forced RLS and `app_user` grants.
- **Files:**
  - Create `services/db/migrations/005_crm_specialist_contexts.sql`
  - Modify `services/db/Dockerfile.dev`
  - Modify `docs/architecture/data_architecture.md`
  - Modify `docs/decisions.md`
- **Done when:**
  - Migration applies cleanly to both fresh and existing local Postgres volumes.
  - All 4 new tables enforce RLS under `app_user` and reject cross-tenant access.
  - `contexts.schema_ref` accepts `specialist.crm_*` values and keeps `node_kind` constrained to `document | collection | guidance`.

## Step 2 — Core CRM domain module, field ownership & deterministic revenue math
**Goal:** Implement ACID CRM record commits, commercial-vs-operational field ownership enforcement, Salesforce inbound sync merge, and SQL revenue-impact aggregation.
- **Files:**
  - Modify `services/api/code/aiorg/commit.py`
  - Create `services/api/code/aiorg/crm.py`
  - Create `services/api/code/tests/test_crm.py`
- **Done when:**
  - Creating/updating an Account, Opportunity, or Contact writes blob + `context_versions` + `version_sources` + projection row in one transaction.
  - Salesforce inbound sync updates commercial fields via `external_object_links` without clobbering operational fields; agent/operational patches cannot mutate Salesforce-managed commercial fields; standalone mode allows editing commercial fields.
  - `compute_revenue_impact` returns exact deduplicated `arr_at_risk_cents`, `open_pipeline_cents`, and `weighted_pipeline_cents` even with duplicate/multi-call links.
  - `pytest /app/code/tests/test_crm.py` passes.

## Step 3 — CRM FastAPI endpoints
**Goal:** Expose authenticated tenant-scoped REST endpoints for accounts, opportunities, contacts, entity links, deterministic revenue impact, and Salesforce sync.
- **Files:**
  - Create `services/api/code/handlers/crm.py`
  - Modify `services/api/code/app.py`
  - Modify `services/api/code/tests/test_crm.py`
- **Done when:**
  - `GET/POST/PATCH` endpoints for accounts/opportunities, `GET/POST` contacts, `POST /v1/crm/links`, `GET /v1/crm/revenue-impact`, and `POST /v1/crm/salesforce/sync` enforce `get_auth_context`, return typed Pydantic responses, and return `409`/`422` when a caller attempts to edit Salesforce-locked commercial fields.
  - Endpoint integration tests pass under `app_user` RLS.

## Step 4 — Starter org graph migration & dogfood CRM seed
**Goal:** Fold `Relationship Statuses` into `Accounts` + `Opportunities` on the graph, add inbound/outbound Salesforce sync wiring without cycles, expose `schema_ref` in `/v1/graph`, and seed realistic dogfood CRM data + gap links.
- **Files:**
  - Modify `services/api/code/aiorg/seed.py`
  - Modify `services/api/code/handlers/graph.py`
  - Modify `services/api/code/tests/test_graph.py`
  - Modify `services/api/code/tests/test_seed.py`
- **Done when:**
  - Re-running `seed_dogfood()` removes legacy `Relationship Statuses` / `Relationship Status Updater` cleanly and creates `Accounts` (`crm/accounts`), `Opportunities` (`crm/opportunities`), `Contacts` (`crm/contacts`), `Account Updater`, `Opportunity Updater`, `Salesforce Sync`, and `Salesforce Opportunity Updater`.
  - Seed populates idempotent mock accounts (mix of Salesforce-linked and standalone), opportunities, contacts, and links to `Product Gaps`.
  - `/v1/graph` includes `schema_ref` on context nodes; full `pytest /app/code/tests` suite passes.

## Step 5 — Accounts & Prospects UI + graph specialist badge
**Goal:** Wire the `Accounts & Prospects` left-nav view to the live CRM API and show a subtle specialist indicator on typed graph nodes.
- **Files:**
  - Modify `services/ui/code/src/components/app-shell.tsx`
  - Modify `services/ui/code/src/App.tsx`
  - Modify `services/ui/code/src/lib/graph-types.ts`
  - Modify `services/ui/code/src/components/graph/graph-node.tsx`
  - Modify `services/ui/code/src/components/graph/org-graph.tsx`
  - Create `services/ui/code/src/components/crm/accounts-view.tsx`
  - Create `services/ui/code/src/components/crm/account-drawer.tsx`
- **Done when:**
  - Left nav switches between `Operational Map` and `Accounts & Prospects`.
  - `Accounts & Prospects` displays seeded accounts with ARR, open pipeline, relationship status, commercial source, and a detail drawer showing opportunities, contacts, lineage, and edit controls (commercial fields locked when Salesforce-managed, editable when standalone).
  - Graph cards show a token-styled specialist indicator for nodes with `schema_ref`.
  - `npm run lint` (oxlint + `check-tokens.mjs`) and `npm run build` pass in `services/ui/code`, and manual browser check confirms both views render cleanly.

---

## Acceptance-Check Coverage

| Acceptance check | Covered by |
|------------------|------------|
| Migration 005 + forced RLS + `app_user` grants | Step 1 |
| ACID commit + projection sync + lineage | Step 2 |
| Bidirectional field ownership + standalone mode | Step 2, Step 3 |
| Deterministic deduplicated revenue-impact math | Step 2, Step 3 |
| Graph folds Relationship Statuses into Accounts + Opportunities | Step 4 |
| `Accounts & Prospects` UI + specialist badge | Step 5 |
| Automated pytest + UI lint/build pass | Steps 2–5 |
