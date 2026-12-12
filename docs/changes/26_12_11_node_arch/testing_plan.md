# Testing Plan

**Branch:** `26_12_11_node_arch`
**Created:** `2026-12-11`

## New Tests to Write

| Test File | Test Name | Description |
|-----------|-----------|-------------|
| `services/api/code/tests/test_graph.py` | `test_graph_edges_relational_without_canvas_config_hacks` | Verifies all graph edges come from `agent_version_sources` and `agent_version_outputs`, `agent_versions.config` has zero `canvas_*` edge keys, `guidance` rejects agent writers, and `document` enforces single-writer while `collection` allows multiple writers |
| `services/api/code/tests/test_secrets.py` | `test_create_rotate_and_mask_secret` | Verifies provider-scoped secrets store write-only values, return only `masked_hint`, and support in-place rotation |
| `services/api/code/tests/test_secrets.py` | `test_delete_secret_in_use_blocked` | Verifies deleting a secret bound to an active connector returns `409 Conflict` |
| `services/api/code/tests/test_nodes.py` | `test_specialist_consolidation_and_llm_internet_toggle` | Verifies only `inbound-sdr`, `in-app-ai-support`, and `agent-supervisor` are `specialist`, and `competitive-researcher` is `llm` with `allow_internet_access = true` |
| `services/api/code/tests/test_nodes.py` | `test_agent_and_context_connections_direction` | Verifies `GET /v1/contexts/{id}` lists writer agents (`Inbound SDR`, `Gong Sync`) in `inputs` and reader agents (`Account Updater`) in `outputs` |
| `services/api/code/tests/test_nodes.py` | `test_node_flags_create_and_address_lifecycle` | Verifies AI supervisor and human red flags on `/v1/agents/{id}/flags` and `/v1/contexts/{id}/flags` record author and `addressed_by` / `addressed_at` |
| `services/api/code/tests/test_nodes.py` | `test_rbac_swimlane_and_node_override` | Verifies node-level group permission (`minimum \| view \| edit \| admin`) overrides department swimlane permission |
| `services/api/code/tests/test_nodes.py` | `test_template_coedit_commits_version_only_on_accept` | Verifies applying a template and iterating with `POST /v1/agents/{id}/coedit` does not create an `agent_version` until `POST /v1/agents/{id}/versions` |
| `services/api/code/tests/test_nodes.py` | `test_context_versions_and_collection_children_modes` | Verifies `Properties + Markdown Body` commits via `/v1/contexts/{id}/versions` and `/v1/contexts/{id}/children` across `document`, `guidance` (human-only), `append_only` collections, and `keyed` collections |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_graph.py` | Graph node kinds, `is_enabled`, department lanes, and multi-writer collection edges |
| `services/api/code/tests/test_seed.py` | Idempotent `seed_dogfood()` with relational `agent_version_outputs`, updated node kinds, collection modes, and secrets |
| `services/api/code/tests/test_crm.py` | CRM `Accounts` / `Opportunities` `keyed` specialist collections and Salesforce sync compatibility |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| No raw secrets stored in `agent_versions` or `contexts` or returned by `/v1/secrets` | `test_create_rotate_and_mask_secret` asserts raw value is absent from DB config/metadata and API responses |
| Single `document` contexts enforce single-writer ownership, `guidance` contexts enforce `inputs = []`, and `collection` contexts allow multiple writers via `agent_version_outputs` | `test_graph_edges_relational_without_canvas_config_hacks` & `test_context_versions_and_collection_children_modes` |
| Node-level RBAC overrides department swimlane RBAC for the same group | `test_rbac_swimlane_and_node_override` |
| Draft edits via templates or the global chat agent only create a new `agent_version` when accepted by the user | `test_template_coedit_commits_version_only_on_accept` |
| UI uses design tokens only | `npm run lint` (`scripts/check-tokens.mjs`) |

## Edge Cases

- [ ] Red flag addressed lifecycle where `author_id` (AI supervisor) ≠ `addressed_by` (human user)
- [ ] Deleting a `Connection Secret` that is bound by `Salesforce` or `Salesforce Sync` (`409 Conflict`) vs rotating its value in place
- [ ] Multiple agents (`Inbound SDR`, `In-App AI Support`, `Gong Sync`) appending to `Account & Prospect Conversations` (`append_only` collection) and appearing as upstream `inputs` on the collection
- [ ] Group with `minimum` permission on a swimlane overridden to `edit` on one specific node (and vice versa)
- [ ] Opening `ContextExpandDialog` from inside an agent's `Connections` tab and pressing `Esc` returns to the agent's drawer

## Manual Testing Checklist

- [ ] Click every node kind on `Operational Map` (`llm`, `specialist` Tavus, `specialist` Supervisor, `connector`, `document`, `guidance`, `collection`) and verify the 5-tab right-hand drawer
- [ ] Click **Expand** on a `document` and a `collection` (both from `Configure` and from `Connections`) and verify the near-full-viewport modal + collection left navigator
- [ ] Open `Connection Secrets` in the left nav, add a provider-scoped secret, rotate it, and select it in a Connector node's `Configure` dropdown

## Test Commands

```bash
docker exec aiorg-api-1 pytest /app/code/tests
docker exec aiorg-ui-1 npm run lint
docker exec aiorg-ui-1 npm run build
```
