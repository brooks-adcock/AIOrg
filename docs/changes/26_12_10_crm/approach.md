# Approach: First-Class CRM Context & Deterministic Revenue Math

**Branch:** `26_12_10_crm`

## Overview

Extend AIOrg's unified `contexts` model with a reusable **Specialist Contexts** primitive (`contexts.schema_ref`), then implement the first specialist context domain — **CRM (`Accounts`, `Opportunities`, `Contacts`)** — backed by thin relational projection tables (`crm_accounts`, `crm_opportunities`, `crm_contacts`) and a general `context_entity_links` table. Every CRM write commits a normal `context_version` (blob + lineage + wave mark) and updates its typed Postgres projection in the same ACID transaction, enforcing commercial-vs-operational field ownership for bidirectional Salesforce sync and enabling exact SQL revenue-impact rollups. Finally, fold `Relationship Statuses` into `Accounts` + `Opportunities` on the starter org graph and wire the left-nav `Accounts & Prospects` view.

## Where the Code Goes

### Database
- **New:** `services/db/migrations/005_crm_specialist_contexts.sql`
  - `alter table contexts add column schema_ref text;` (with partial index on `(tenant_id, schema_ref) where schema_ref is not null`)
  - `crm_accounts`, `crm_opportunities`, `crm_contacts`, and `context_entity_links`
  - Forced RLS (`tenant_isolation_policy`) + `grant select, insert, update, delete ... to app_user`
- **Modify:** `services/db/Dockerfile.dev` — copy `005_crm_specialist_contexts.sql` into `/docker-entrypoint-initdb.d/`

### API / Domain (`services/api/code/`)
- **Modify:** `services/api/code/aiorg/commit.py`
  - Allow optional `schema_ref` on `create_collection_child_document` and optional `content_type` pass-through so specialist records use the exact same ACID commit + wave-marking path.
- **New:** `services/api/code/aiorg/crm.py`
  - Pydantic schemas + field-ownership sets (`COMMERCIAL_FIELDS` vs `OPERATIONAL_FIELDS`) for `specialist.crm_account`, `specialist.crm_opportunity`, `specialist.crm_contact`.
  - ACID upsert/patch functions (`upsert_account`, `upsert_opportunity`, `upsert_contact`, `sync_salesforce_batch`) that validate ownership, serialize canonical JSON (`{"commercial": ..., "operational": ..., "narrative": ...}`), call `commit.commit_document` / `commit.create_collection_child_document`, and upsert the matching projection row in the same transaction.
  - `link_context_entity` and deterministic `compute_revenue_impact` SQL queries (deduplicated per account/opportunity).
- **New:** `services/api/code/handlers/crm.py`
  - FastAPI router mounted in `services/api/code/app.py`:
    - `GET/POST /v1/crm/accounts`, `GET/PATCH /v1/crm/accounts/{context_id}`
    - `GET/POST /v1/crm/opportunities`, `PATCH /v1/crm/opportunities/{context_id}`
    - `GET/POST /v1/crm/contacts`
    - `POST /v1/crm/links`
    - `GET /v1/crm/revenue-impact`
    - `POST /v1/crm/salesforce/sync` (bidirectional inbound commercial sync using `external_object_links`)
- **Modify:** `services/api/code/aiorg/seed.py` & `services/api/code/handlers/graph.py`
  - Remove `sales/relationship-statuses` and `relationship-status-updater` (clean migration helper for existing local DBs).
  - Seed specialist collections `crm/accounts`, `crm/opportunities`, and `crm/contacts` with `schema_ref` set.
  - Replace `Salesforce Prospect Updater` with `Salesforce Opportunity Updater`, add `Account Updater`, `Opportunity Updater`, and inbound `Salesforce Sync`, and wire `Accounts` + `Opportunities` into `Product Researcher`, `Account Manager`, and outbound Salesforce updaters.
  - Expose `schema_ref` on graph node responses in `handlers/graph.py` (filtering `crm/contacts` out of the canvas if hidden by metadata, or displaying per confirmation).
  - Seed 3–4 realistic dogfood accounts, open/closed opportunities, contacts, and entity links to `Product Gaps` so `Accounts & Prospects` and `/v1/crm/revenue-impact` work immediately out of the box.

### UI (`services/ui/code/`)
- **Modify:** `services/ui/code/src/components/app-shell.tsx` & `services/ui/code/src/App.tsx`
  - Lift active nav view state (`map` | `crm`) so clicking `Operational Map` and `Accounts & Prospects` switches the main workspace cleanly.
- **Modify:** `services/ui/code/src/lib/graph-types.ts`, `src/components/graph/graph-node.tsx`, `src/components/graph/org-graph.tsx`
  - Pass `schema_ref` through graph node data and show a subtle specialist indicator on typed collections/documents using existing tokens.
- **New:** `services/ui/code/src/components/crm/accounts-view.tsx` & `account-drawer.tsx`
  - Accounts & Prospects table (account, lifecycle stage, relationship status, ARR, open pipeline, renewal date, commercial source) + summary strip (total ARR, open pipeline, weighted pipeline) + "Add Account" action in standalone mode.
  - Detail `Sheet` showing commercial fields (locked with Salesforce badge when Salesforce-managed, editable when standalone), editable operational fields (relationship status, health score, next step, narrative), linked opportunities, contacts, and version history.

### Docs
- **Modify:** `docs/architecture/data_architecture.md` and `docs/decisions.md` to record `contexts.schema_ref`, CRM projections, `context_entity_links`, and field-ownership sync semantics.

## Interface & Schema Details

### Field Ownership Matrix

| Object | Commercial fields (Salesforce-authoritative when connected; AIOrg-editable standalone) | Operational fields (AIOrg-authoritative always) |
|--------|----------------------------------------------------------------------------------------|------------------------------------------------|
| **Account** (`specialist.crm_account`) | `name`, `domain`, `lifecycle_stage`, `owner`, `arr_cents`, `renewal_date` | `relationship_status`, `health_score`, `next_step`, `summary`, `narrative` |
| **Opportunity** (`specialist.crm_opportunity`) | `account_context_id`, `name`, `stage`, `amount_cents`, `probability_pct`, `close_date`, `is_closed`, `is_won`, `owner` | `qualification_framework`, `qualification_summary`, `next_step`, `blockers`, `narrative` |
| **Contact** (`specialist.crm_contact`) | `account_context_id`, `full_name`, `email`, `title`, `phone` | `role`, `sentiment`, `notes`, `narrative` |

### Sync Loop & Cycle Prevention
- `crm_accounts.commercial_source` / `crm_opportunities.commercial_source` is `'salesforce'` when linked via `external_object_links` (`direction = 'bidirectional'`) or `'aiorg'` in standalone mode.
- Inbound `Salesforce Sync` updates **only** `commercial` fields and writes `actor_type = 'connector'`, `metadata_patch = {'sync_origin': 'salesforce'}`.
- Outbound Salesforce updaters filter out or no-op on commercial-only commits (`last_synced_version_id` on `external_object_links` tracks synced heads), and their feedback relationship with `Salesforce` keeps `agent_dependencies` strictly acyclic.

### Deterministic Revenue-Impact Math
For any target context (e.g. a Product Gap, Customer Issue, or PRD):
- Join `context_entity_links` → distinct `account_context_id` in `crm_accounts` for **ARR at risk** (`sum(arr_cents)` across distinct customer accounts).
- Join `context_entity_links` → distinct `opportunity_context_id` (plus open opportunities belonging to linked prospect accounts when linked at account level) in `crm_opportunities` where `not is_closed` for **Open Pipeline** (`sum(amount_cents)`) and **Weighted Pipeline** (`sum(amount_cents * probability_pct / 100)`).
- Return integer cents plus account/opportunity counts and the underlying linked IDs so callers can trace every dollar back to specific records and call citations.

## Patterns Followed
- Mirrors `agent_versions.handler_ref` (`specialist.*`) for `contexts.schema_ref`.
- Uses existing `aiorg.commit` ACID commit + wave marking and `aiorg.auth.get_auth_context` + `app_user` RLS seam.
- Uses vendored shadcn primitives (`Table`/`Card`/`Sheet`/`Badge`/`Input`/`Button`) and semantic tokens only (`npm run lint` token check).
- No new runtime dependencies in Python or TypeScript.

## What This Alters in `docs/architecture/`
- Adds `contexts.schema_ref`, `crm_accounts`, `crm_opportunities`, `crm_contacts`, and `context_entity_links` to `docs/architecture/data_architecture.md`.
- Records the Specialist Contexts + bidirectional CRM field-ownership decision in `docs/decisions.md`.
