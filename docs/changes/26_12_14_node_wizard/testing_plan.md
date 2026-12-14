# Testing Plan

**Branch:** `26_12_14_node_wizard`
**Created:** `2026-12-14`

## New Tests to Write

| Test File | Test Name | Description |
|-----------|-----------|-------------|
| `services/api/code/tests/test_nodes.py` | `test_templates_filter_agent_context_and_directional_connector` | Verifies `GET /v1/templates` returns agent, Tavus specialist, context (`guidance`/`document`/`collection`), and directional (`pull`/`push`) connector templates with `recommended_input_paths` / `recommended_output_paths` and honours query filters |
| `services/api/code/tests/test_nodes.py` | `test_unbound_connector_forced_off_and_blocks_enable` | Verifies `POST /v1/agents` with `executor_kind='python_connector'` and no `connection_id` persists `is_enabled=false`, `PATCH /v1/agents/{id}` with `is_enabled=true` returns `400`, and binding a secret via a new version allows enabling |
| `services/api/code/tests/test_nodes.py` | `test_auto_slug_and_path_disambiguation` | Verifies `POST /v1/agents` without `slug` and `POST /v1/contexts` without `path` auto-derive unique values and suffix collisions cleanly |
| `services/api/code/tests/test_nodes.py` | `test_create_tavus_specialist_and_context_from_template` | Verifies creating a Tavus specialist node initializes valid `handler_ref='specialist.tavus_sdr'` + config/surface, and creating a context with `template_ref` populates collection mode, properties, and starter markdown |
| `services/api/code/tests/test_nodes.py` | `test_create_two_node_connector_and_paired_agent` | Verifies creating a Connector node followed by a paired Pull/Push LLM agent wired via `inputs`/`outputs` plus recommended Context persists relational edges cleanly |
| `services/api/code/tests/test_graph.py` | `test_starter_graph_uses_push_pull_naming` | Verifies the 9 external starter nodes use `Pull`/`Push` names and slugs while `Account Updater` and `Opportunity Updater` retain their names and `seed_dogfood()` stays idempotent |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_nodes.py` | Existing `/v1/agents`, `/v1/contexts`, `/v1/templates`, RBAC, and version/connection contracts |
| `services/api/code/tests/test_graph.py` | Starter graph node kinds, relational edges, and department swimlanes |
| `services/api/code/tests/test_seed.py` | Idempotent `seed_dogfood()` after Migration `009` |
| `services/api/code/tests/test_secrets.py` | Provider-scoped secret creation, rotation, and delete guard after starter slug rename |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| Unbound `python_connector` nodes can never be enabled (`is_enabled = true`) | `test_unbound_connector_forced_off_and_blocks_enable` |
| `node_templates` rows are strictly typed as either `agent` (`executor_kind` set) or `context` (`context_node_kind` set) | Migration `009` check constraint + `test_templates_filter_agent_context_and_directional_connector` |
| `Guidance` rejects upstream writers and `Document` rejects duplicate writers even when wired from wizard templates | Existing `test_nodes.py` & `test_graph.py` wiring invariant tests |
| UI uses design tokens only | `docker exec aiorg-ui-1 npm run lint` (`scripts/check-tokens.mjs`) |

## Edge Cases

- [ ] Creating two agents or contexts with the same display name in the same department auto-disambiguates hidden `slug` / `path` without a `409 Conflict`
- [ ] Right-clicking empty canvas outside any swimlane falls back cleanly to a sensible default department in the dropdown
- [ ] Template recommends a Context path that does not exist on the tenant's graph → wizard leaves the slot unwired with an inline note instead of failing or creating an unrequested Context
- [ ] 2-node Connector + Agent creation fails on step 2 (e.g., single-writer conflict on a selected Document) → step-1 Connector is rolled back cleanly and the error is shown
- [ ] Unbound Connector created via wizard opens directly in the Connector drawer with warning banner and disabled `on/off` switch; binding a secret immediately unlocks the switch
- [ ] Non-`can_manage_secrets` user creating a Connector sees minimal `{id, name, connector_type}` secret options without leaking hints or metadata

## Manual Testing Checklist

- [ ] Right-click inside Sales, Product, and Engineering lanes → verify Department dropdown pre-selects the clicked lane and `slug`/`path` inputs are hidden
- [ ] Walk through **Agent → Basic Agent** (template with recommended context + Blank) → verify drawer auto-opens on the new agent
- [ ] Walk through **Agent → Specialist Agent** → verify only **Tavus Conversation** appears (`Agent Supervisor` absent), pick a preset, create, and verify Tavus drawer opens
- [ ] Walk through **Context → Guidance / Document / Collection** (template + Blank) → verify drawer auto-opens on the new context
- [ ] Walk through **Connector** search → verify default list shows project connectors before typing, search filters the 8 implemented providers, **Pull** on `Gong`/`Zoom`/`Salesforce` creates 1 Specialist Connector node, and **Pull**/**Push** on MCP providers (e.g., `GitHub`, `Jira`) creates 2 wired nodes side-by-side
- [ ] Create an unbound Connector → verify forced-Off warning in wizard and in auto-opened Connector drawer
- [ ] Open `Connection Secrets` → verify provider list matches the 8 implemented providers

## Test Commands

```bash
docker exec aiorg-api-1 pytest /app/code/tests
docker exec aiorg-ui-1 npm run lint
docker exec aiorg-ui-1 npm run build
```
