# Decision Log

**Branch:** `26_12_10_crm`
**Created:** `2026-12-10`

## Context

The starter org graph needs first-class account and deal context. Salesforce is currently a write-only sink, and `Relationship Statuses` is a standalone collection detached from commercial CRM data. Agents across sales, CX, and product need structured account/deal state, and product prioritization requires deterministic "loud vs. revenue-risk" math rather than LLM-estimated dollars.

## Decisions Made

- **Native CRM context + bidirectional Salesforce sync:** AIOrg owns a first-class account/deal context layer, not a full CRM replacement. When Salesforce is connected, Salesforce stays authoritative for commercial fields and AIOrg stays authoritative for operational fields. When no CRM is connected, commercial fields are editable natively in AIOrg.
- **Fold `Relationship Statuses` into `Accounts` + `Opportunities`:** Remove `sales/relationship-statuses` and `relationship-status-updater` from the starter graph and seed; relationship status becomes an operational field on each Account (and deal progress on each Opportunity) so downstream agents read one source of truth per account.
- **Typed Postgres projections for deterministic revenue math:** LLMs extract and link signals to accounts/gaps (`context_entity_links`), while Postgres computes exact deduplicated ARR at risk, open pipeline, and weighted pipeline from `crm_accounts` and `crm_opportunities`.
- **Specialist Contexts via `contexts.schema_ref`:** Model typed contexts with a nullable `schema_ref` column on `contexts` (e.g. `specialist.crm_account`, `specialist.crm_opportunity`, `specialist.crm_contact`), mirroring `agent_versions.handler_ref`. Keep `node_kind` as `document | collection | guidance`.
- **Canonical JSON blob payload with `narrative` markdown:** CRM child contexts store sorted JSON (`content_type = 'application/json'`) containing `commercial`, `operational`, and `narrative` sections so Pydantic validates deterministically with zero new dependencies while keeping version diffs and LLM reads clean.
- **Acyclic bidirectional Salesforce wiring:** Outbound Salesforce updaters read `Accounts` / `Opportunities`, while inbound `Salesforce Sync` writes commercial fields with `triggers_run = false` (or skips firing outbound Salesforce updaters on commercial-only commits) so `agent_dependencies` stays acyclic and sync loops cannot occur.

## Assumptions

- Mid-market buyers already run Salesforce and will not accept AIOrg replacing it as commercial source of truth.
- Live Salesforce OAuth/API transport is out of scope for this change; we implement the `external_object_links` sync seam and an API endpoint (`POST /v1/crm/salesforce/sync`) that tests and future connectors invoke with the exact same merge logic.
- `crm/contacts` is seeded as a specialist collection in Postgres and exposed in `Accounts & Prospects`, while the graph canvas displays `Accounts` and `Opportunities` to avoid visual clutter (confirmable before build).

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| CRM boundary | Native account/deal context + bidirectional Salesforce sync; Salesforce authoritative on commercial fields; standalone fallback in AIOrg |
| Relationship Statuses | Fold into Accounts and Opportunities |
| Deterministic revenue math | Yes — typed SQL projections + `context_entity_links` own the arithmetic |
| Specialist Context representation | Confirmed: nullable `contexts.schema_ref` + subtle UI specialist badge (rather than a new `node_kind`) |
| `Contacts` on canvas vs. drawer-only | Confirmed: keep `crm/contacts` as a real specialist collection in DB + account drawer, and keep canvas focused on `Accounts` and `Opportunities` |
| Mock dogfood Salesforce state | Confirmed: seed dogfood with a mix of Salesforce-linked and standalone accounts so both locked-commercial and editable-standalone paths are visible immediately |

## References

- `docs/prd/2026-12-10_node_gaps.md`
- `docs/prd/prd.md`
- `docs/architecture/data_architecture.md`
- `docs/decisions.md`
- `.agents/product-marketing.md`
