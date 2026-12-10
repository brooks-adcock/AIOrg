# Distillation

**Branch:** `26_12_10_crm`

## What this change builds

Reusable **Specialist Contexts** (`contexts.schema_ref`) plus a first-class native **CRM context layer** (`Accounts`, `Opportunities`, `Contacts`) with typed Postgres projections, `context_entity_links` for deterministic SQL revenue-impact math, bidirectional field-ownership Salesforce sync, starter org graph wiring (folding `Relationship Statuses` into `Accounts` + `Opportunities`), and the `Accounts & Prospects` UI view.

## Read first

- `docs/decisions.md` (do not revisit settled decisions)
- `docs/architecture/data_architecture.md`
- `docs/changes/26_12_10_crm/change_contract.json`, `approach.md`, `plan.md`, `decision_log.md`

## Core model deltas

- `contexts.schema_ref` (nullable text, e.g. `specialist.crm_account`, `specialist.crm_opportunity`, `specialist.crm_contact`); `node_kind` stays `document | collection | guidance`.
- New RLS-enforced tables in `005_crm_specialist_contexts.sql`: `crm_accounts`, `crm_opportunities`, `crm_contacts` (each 1:1 with `contexts.id`), and `context_entity_links`.
- Field ownership: when Salesforce is connected (`commercial_source = 'salesforce'`), Salesforce owns commercial fields (`name`, `domain`, `lifecycle_stage`, `owner`, `arr_cents`, `renewal_date`, opp `stage`/`amount_cents`/`probability_pct`/`close_date`/`is_closed`/`is_won`), while AIOrg owns operational fields (`relationship_status`, `health_score`, `qualification_*`, `next_step`, `blockers`, `narrative`). Standalone accounts (`commercial_source = 'aiorg'`) allow native commercial edits.
- Every CRM write commits a canonical JSON blob (`application/json`) via `aiorg.commit` and upserts its projection row in one ACID transaction.
- Deterministic revenue math joins `context_entity_links` → distinct `crm_accounts` / open `crm_opportunities` to compute exact `arr_at_risk_cents`, `open_pipeline_cents`, and `weighted_pipeline_cents`.

## Graph deltas

- Fold `sales/relationship-statuses` and `relationship-status-updater` into `crm/accounts` (`Accounts`) and `crm/opportunities` (`Opportunities`).
- Add `Account Updater`, `Opportunity Updater`, `Salesforce Sync` (inbound commercial), and rename `Salesforce Prospect Updater` → `Salesforce Opportunity Updater`.
- Wire `Accounts` + `Opportunities` into `Product Researcher`, `Account Manager`, and outbound Salesforce updaters while keeping `agent_dependencies` acyclic.

## Build phases (see `plan.md`)

1. Migration `005_crm_specialist_contexts.sql` + architecture/decision docs — done (including composite tenant FKs on `crm_opportunities` / `crm_contacts`)
2. `aiorg/crm.py` domain logic + ACID commit + field ownership + revenue-impact math + unit tests — done
3. `handlers/crm.py` FastAPI endpoints + `SALESFORCE_SYNC_SECRET` guard + API tests — done
4. `seed.py` + `handlers/graph.py` graph migration + dogfood CRM sample records — done
5. UI `Accounts & Prospects` view + account drawer + graph specialist badge — done
