# Notes — `26_12_16_mcp`

## What's done
- **Phases 1–6 built, documented, and verified** (`dab323c`):
  - Migration `010_mcp_api_access_and_chat.sql` (applied cleanly to `aiorg-db-1`), Tier 2 OAuth 2.1 + PKCE (`S256`, `authorization_code` + `refresh_token`), Personal API Keys (`aiorg_pat_...`), 3-way tenant `mcp_policy`/`api_policy`, and `read_only` REST write-blocking on `/v1/*`.
  - Shared 12-tool MCP catalog (`aiorg/mcp_tools.py`) with template-backed 5-tier SME advisor gate (`solid`..`terrified`, draft hold unless `force: true`), CRM/reports 4-level RBAC + `GET /v1/crm/opportunities/{context_id}`, and stateless Streamable HTTP `POST /mcp`.
  - Multi-provider tool-calling + `context_window_tokens` in `aiorg/llm.py` and persisted `/v1/chat/*` threads, SSE streaming, `@`-referenced thread injection, context saturation tracking, deterministic `confirm-draft`, and `usage_events` billing (`mcp_tool`, `chat_turn`).
  - Role-scoped 3-tab `Users & Access` (`Groups & Permissions`, `MCP Access`, `API & Docs` with native shadcn OpenAPI explorer), `OAuthConsentDialog`, docked right-sidebar `ChatSidebar` (`⌘J`) beside non-modal `NodeDrawer` (`top-14`), and `<ThemeToggle />` removed from header (`app-shell.tsx`).
  - Synced `docs/prd/{mcp,prd}.md`, `docs/architecture/{api_contract,auth,data_architecture,ui_framework}.md`, and `docs/decisions.md`.
- **Post-build UX polish:**
  - Enabled provider thinking (`thinking` on Anthropic/Bedrock with multi-turn signature replay, `thinkingConfig.includeThoughts` on Gemini 2.5), captured intermediate tool-loop preamble narration in `thinking_steps`, and rendered tool summaries in `ThinkingDisclosure` (`d3ab12d`).
  - **Open in Drawer** (`App.tsx`, `org-graph.tsx`) switches to the Operational Map if needed, highlights the node, and pans React Flow via `setCenter` offset by `drawerEl.offsetWidth / (2 * targetZoom)` so the node centers in the visible strip to the left of `NodeDrawer` (verified in Chromium: `visibleStripCenterX === nodeCenterX === 440`).
- **Verification:** API `pytest -q` (`81 passed`), `scripts/test_mcp_and_api_client.py` (`54 passed`), full Playwright E2E (`20 passed`), `npm --prefix services/ui/code run build` clean.

## What's next
- Optional follow-ups (not yet requested): add teardown to remaining `test_chat.py` threads (and purge historical `dev-admin` test threads from local `dogfood` DB); add relative timestamps and prevent right-edge trash-icon clipping in the **Recent chats** dropdown.

## Gotchas
- `services/api` container does not install `python-multipart`; `POST /v1/oauth/token` parses `application/x-www-form-urlencoded` with stdlib `urllib.parse.parse_qsl`.
- `SheetContent` uses a `500ms` `slide-in-from-right` CSS transform animation — always measure `drawerEl.offsetWidth` (never `drawerRect.left`) when calculating pan offset on drawer open.
- `test_chat.py` runs against `dogfood` as `dev-admin`, so test threads (`SSE graph`, `JSON tool loop`, `Child thread`, `Saturation`) appear in the local UI's **Recent chats** unless cleaned up.
