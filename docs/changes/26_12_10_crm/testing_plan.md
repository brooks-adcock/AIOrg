# Testing Plan

**Branch:** `26_12_10_crm`
**Created:** `2026-12-10`

## New Tests to Write

| Test File | Test Name | Description |
|-----------|-----------|-------------|
| `services/api/code/tests/test_crm.py` | `test_account_and_opportunity_commit_acid` | Committing an account/opportunity writes blob, `context_versions`, `version_sources`, and projection row atomically |
| `services/api/code/tests/test_crm.py` | `test_salesforce_field_ownership_no_clobber` | Inbound Salesforce sync updates commercial fields while preserving AIOrg operational fields; agent patch rejects commercial field mutation when Salesforce-managed |
| `services/api/code/tests/test_crm.py` | `test_standalone_mode_allows_commercial_edits` | Tenant/record with `commercial_source = 'aiorg'` can edit ARR, stage, renewal date natively |
| `services/api/code/tests/test_crm.py` | `test_salesforce_sync_dedupes_via_external_object_links` | Re-syncing the same Salesforce account/opportunity IDs updates in place without duplicating contexts |
| `services/api/code/tests/test_crm.py` | `test_deterministic_revenue_impact_deduplicates` | Multiple links/calls for the same account or opportunity do not double-count ARR at risk, open pipeline, or weighted pipeline |
| `services/api/code/tests/test_crm.py` | `test_crm_rls_isolation` | Cross-tenant queries against `crm_accounts`, `crm_opportunities`, `crm_contacts`, and `context_entity_links` return empty under `app_user` |
| `services/api/code/tests/test_crm.py` | `test_crm_api_endpoints` | REST endpoints return expected payloads and reject locked commercial edits with 409 |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_graph.py` | Updated for `Accounts` + `Opportunities` replacing `Relationship Statuses`, plus `schema_ref` and Salesforce sync edges |
| `services/api/code/tests/test_seed.py` | Dogfood seed stays idempotent with seeded CRM collections and sample records |
| `services/api/code/tests/test_commit_transcript.py` | Existing `commit.py` callers unaffected by optional `schema_ref` / `content_type` parameters |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| 1:1 projection + version atomicity | Simulate failure mid-transaction and assert rollback leaves no orphan context or projection |
| Commercial vs. operational field ownership | Round-trip SFDC sync + operational patch; verify neither side overwrites the other |
| No double-counting in revenue math | Link 2 calls + 1 gap to same customer account + open opp; verify ARR counted once |
| Forced RLS on all new tables | Query as `app_user` with second tenant UUID set |
| UI tokens only | `cd services/ui/code && npm run lint` (`check-tokens.mjs`) |

## Edge Cases

- [ ] Opportunity referencing a missing or cross-tenant `account_context_id` is rejected
- [ ] Contact email matching is case-insensitive within a tenant and allows null email
- [ ] Closed-won and closed-lost opportunities are excluded from open pipeline math
- [ ] Re-running `seed_dogfood()` on an already-seeded local DB removes legacy `Relationship Statuses` cleanly without breaking positions or routes
- [ ] Inbound Salesforce commercial sync does not create a cycle in `agent_dependencies`

## Manual Testing Checklist

- [ ] Apply migration `005_crm_specialist_contexts.sql` to local DB and restart API
- [ ] Open `http://localhost:3000/` — verify `Accounts` and `Opportunities` replace `Relationship Statuses` and show specialist indicators
- [ ] Click `Accounts & Prospects` in left nav — verify table renders seeded accounts with ARR, open pipeline, and commercial source
- [ ] Open a Salesforce-managed account drawer — verify commercial fields are locked and operational fields save a new context version
- [ ] Open a standalone account (or create one) — verify commercial fields are editable and revenue totals recalculate immediately
- [ ] Call `GET /v1/crm/revenue-impact` — verify deterministic totals match seeded accounts/opportunities

## Test Commands

```bash
docker exec aiorg-api-1 pytest -q /app/code/tests
cd services/ui/code && npm run lint && npm run build
```
