# Testing Plan — `26_12_16_mcp`

**Branch:** `26_12_16_mcp`
**Created:** `2026-12-16`

**Rule:** Implementation delegees never write tests. Dedicated test delegees author the test suites below directly from the specification and `docs/changes/26_12_16_mcp/plan.md`.

## New Tests to Write

| Test File | Test Name / Scope | Description | Status |
|-----------|-------------------|-------------|--------|
| `services/api/code/tests/test_mcp_and_api_auth.py` | `test_oauth_discovery_and_pkce_flow` | Verifies `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, dynamic client registration, `GET /v1/oauth/authorize` UI redirect, PKCE `S256` code challenge/verifier validation, `aiorg_mcp_...` token issuance, `grant_type=refresh_token` rotation/revocation, and CORS `WWW-Authenticate` header exposure | planned |
| `services/api/code/tests/test_mcp_and_api_auth.py` | `test_personal_api_keys_and_tenant_policies` | Verifies `aiorg_pat_...` creation, masked hints, `read_only` vs `read_write` scopes (including REST `POST`/`PUT`/`PATCH`/`DELETE` write-blocking on `/v1/*` while exempting `POST /mcp`), user vs admin revocation, and 3-way tenant `mcp_policy` / `api_policy` (`disabled`, `read_only`, `read_write`) enforcement | planned |
| `services/api/code/tests/test_mcp_tools_and_server.py` | `test_mcp_read_tools_and_rbac_enforcement` | Verifies all 6 read tools (`get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`) across `minimum`, `view`, `edit`, and `admin` permissions, including CRM/report RBAC gating | planned |
| `services/api/code/tests/test_mcp_tools_and_server.py` | `test_mcp_write_tools_and_sme_assessment_gate` | Verifies all 6 write tools (`mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`), template-backed `advice` + `assessment` (`solid`..`terrified`), draft hold on `worried`/`terrified`, and `force: true` override | planned |
| `services/api/code/tests/test_mcp_tools_and_server.py` | `test_mcp_streamable_http_jsonrpc_protocol` | Verifies `/mcp` JSON-RPC `initialize`, `ping`, `tools/list`, `tools/call`, `401` `WWW-Authenticate` challenge, `read_only` scope blocking write tools, and `usage_events` (`source_type = 'mcp_tool'`) logging | planned |
| `services/api/code/tests/test_chat.py` | `test_llm_tool_calling_and_chat_threads` | Verifies `aiorg/llm.py` structured tool-calling + `context_window_tokens` across providers (unit/mocked HTTP + `LocalDeterministicProvider`), `/v1/chat/threads*` CRUD, multi-turn tool loop over `aiorg/mcp_tools.py`, `ui_context` awareness, `@`-referenced historical thread injection, and `usage_events` (`source_type = 'chat_turn'`) billing | planned |
| `services/api/code/tests/test_chat.py` | `test_chat_typed_stream_sme_confirm_and_saturation` | Verifies SSE/JSON typed events (`thinking_delta`, `tool_call_start`, `tool_call_result`, `ui_card`, `text_delta`, `ui_effects`, `usage_snapshot`), deterministic `POST /v1/chat/threads/{id}/confirm-draft` (`force: true` commit + cancel) without LLM replay, and `saturation_pct` / `recommend_new_chat` calculation | planned |
| `services/api/code/tests/test_external_mcp_api_scripted.py` | `test_scripted_external_mcp_and_api_clients` | Runs `scripts/test_mcp_and_api_client.py` end-to-end simulating external Claude/Cursor MCP OAuth session + external `aiorg_pat_...` REST script across read/write flows, policy toggles, and revocation | planned |
| `services/ui/code/e2e/mcp-and-chat.spec.ts` | `Users & Access 3-tab MCP/API controls, OAuth consent, and scripted external client sync` | Playwright E2E verifying `Groups & Permissions`, `MCP Access`, and `API & Docs` for admin and non-admin roles (`page.route` header injection), OAuth 2.1 consent screen, API key creation/revocation, native OpenAPI explorer, and scripted external MCP/API calls | planned |
| `services/ui/code/e2e/mcp-and-chat.spec.ts` | `Docked right-sidebar chatbot, non-modal NodeDrawer coexistence, ephemeral thinking, SME quick-action cards, and live UI refresh` | Playwright E2E verifying `⌘J` / header chat toggle, non-modal `NodeDrawer` positioned immediately left of `ChatSidebar` with both panels simultaneously interactive and non-overlapping, auto-collapsing thinking disclosure, inline SME `Commit Anyway (Force)` confirmation via `confirm-draft`, live TanStack Query + open `NodeDrawer` refresh, deterministic ≥ 80% context saturation `Start New Chat`, and `@`-chat reference | planned |

## Existing Tests to Verify

| Test File | Relevance |
|-----------|-----------|
| `services/api/code/tests/test_nodes.py` | Verifies `/v1/agents*`, `/v1/contexts*`, `/v1/flags*`, `/v1/rbac*`, and 4-level RBAC |
| `services/api/code/tests/test_graph.py` | Verifies `GET /v1/graph` after extracting shared `get_org_graph` into `aiorg/nodes.py` |
| `services/api/code/tests/test_crm.py` | Verifies `/v1/crm/*` after adding RBAC checks and `GET /v1/crm/opportunities/{context_id}` |
| `services/api/code/tests/test_reports.py` | Verifies `/v1/reports/*` after adding RBAC checks |
| `services/api/code/tests/test_secrets.py` | Verifies `/v1/secrets*` and prod fail-closed adapter checks |
| `services/api/code/tests/test_llm_runtime.py` | Verifies `LlmProvider` and DAG wave execution |
| `services/ui/code/e2e/node-wizard.spec.ts` | Verifies Node Creation Wizard E2E regressions |
| `services/ui/code/e2e/highlighting.spec.ts` | Verifies Graph Display Mode E2E regressions |

## Invariant Tests

| Invariant | How Tested |
|-----------|------------|
| Every MCP and chat tool invocation enforces tenant RLS, 4-level RBAC (`minimum < view < edit < admin`), OAuth/API key scope (`read_only` vs `read_write`), and tenant policy ceiling (`disabled | read_only | read_write`) | `test_mcp_and_api_auth.py`, `test_mcp_tools_and_server.py`, and `test_external_mcp_api_scripted.py` |
| `Guidance` contexts remain human-owned (`inputs = []`) and Salesforce commercial fields remain locked when `commercial_source = 'salesforce'` | `test_mcp_tools_and_server.py` (`mutate_context` and `mutate_crm`) |
| Every agent prompt/model/config/wiring mutation mints a new immutable `agent_version` and preserves DAG acyclicity | `test_mcp_tools_and_server.py` (`mutate_agent`) |
| `mutate_agent` and `mutate_context` consult `node_templates` + SME rules, return `advice` + `assessment`, and hold `worried`/`terrified` changes as uncommitted drafts unless `force: true` | `test_mcp_tools_and_server.py`, `test_chat.py`, and `e2e/mcp-and-chat.spec.ts` |
| UI uses design tokens only (`scripts/check-tokens.mjs`) and `ChatSidebar` + `NodeDrawer` never overlap | `npm --prefix services/ui/code run lint` and `e2e/mcp-and-chat.spec.ts` |

## Edge Cases

- [ ] External MCP client calls `POST /mcp` without a token → receives `401` with `WWW-Authenticate` header pointing to `/.well-known/oauth-protected-resource`.
- [ ] User approves an OAuth grant with `read_write`, then Tenant Admin switches Tenant MCP Policy to `read_only` → subsequent write tool calls with that existing token are rejected (`403`) while read tools continue to succeed.
- [ ] User with `minimum` permission on a sensitive node searches contexts or queries CRM/reports via MCP or Chat → `minimum` node content and restricted CRM/report rows are never leaked.
- [ ] User asks Chat to wire raw `Account & Prospect Conversations` directly into a downstream synthesis agent (bypassing `Ear` agents) → `mutate_agent` returns `assessment: "worried"` with SME `advice`, holding the change as a draft and rendering an inline confirmation card until the user confirms `force: true` or accepts the recommended `Ear` wiring.
- [ ] Chat thread reaches ≥ 80% context window saturation → `usage_snapshot` sets `recommend_new_chat: true`, UI displays the saturation warning banner, and clicking `Start New Chat` creates a fresh thread pre-linked to the prior thread via `@` reference.

## Manual Testing Checklist

- [ ] Run `./dev_start.sh` and execute `python3 scripts/test_mcp_and_api_client.py` against `http://localhost:8888`.
- [ ] Open `http://localhost:3000`, navigate to `Users & Access`, verify `Groups & Permissions`, `MCP Access`, and `API & Docs` tabs, and test toggling tenant policies and creating an API key.
- [ ] Open the docked right-sidebar chatbot (`⌘J`) while clicking a node on the `Operational Map` so both `NodeDrawer` and `ChatSidebar` are open side-by-side, and ask a multi-hop question plus a node mutation.

## Test Commands

```bash
docker compose -f services/docker-compose.dev.yml exec -T api pytest -q
npm --prefix services/ui/code run lint
npm --prefix services/ui/code run build
npx --prefix services/ui/code playwright test
```
