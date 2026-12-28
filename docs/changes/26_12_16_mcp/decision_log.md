# Decision Log

**Branch:** `26_12_16_mcp`
**Created:** `2026-12-16`

## Context

Add an auth-scoped AIOrg MCP Server as a product feature and reuse that exact MCP tool layer to power an in-app side-panel chatbot that can execute any authorized product action and answer detailed questions across organizational context, CRM state, reports, and causal lineage.

## Decisions Made

- **Open-in-Drawer Canvas Centering Offset (`App.tsx`, `org-graph.tsx`):** Keep `NodeDrawer` mounted inside the `Operational Map` view (switching to `'map'` on **Open in Drawer**) and pan React Flow via `setCenter` with a rightward flow-X offset of `overlapPx / (2 * targetZoom)` so the selected node lands dead-center in the visible strip to the left of `NodeDrawer`. Measure `drawerEl.offsetWidth` rather than `drawerRect.left` because `SheetContent` runs a `500ms` `slide-in-from-right` CSS transform animation whose in-flight `left` underestimates the resting drawer width (`576px`). Also run `setNodes` selection + `setCenter` inside a `focusTimerRef`-managed callback rather than cancelling on `nodes` dependency updates (which caused status-mode polling or the selection `setNodes` itself to cancel the pan timer).
- **Provider Thinking & Multi-Turn Signature Replay (`aiorg/llm.py`, `aiorg/chat.py`, `chat-sidebar.tsx`):** Request native model thinking when tool-calling or `include_thinking` is set (`thinking: {"type": "enabled", "budget_tokens": 4096}` on Anthropic/Bedrock while omitting `temperature`, and `generationConfig.thinkingConfig: {"includeThoughts": True}` on Gemini 2.5), replay raw `thinking`/`reasoningContent` blocks across multi-turn tool loops, capture intermediate preamble `resp.text` emitted alongside tool calls into `thinking_steps`/`thinking_delta`, and render `tc.summary` beside tool badges inside `ThinkingDisclosure`.
- **Header Chrome Cleanup (`app-shell.tsx`):** Remove `<ThemeToggle />` from the top-right header next to the `Chat ⌘J` button while keeping `theme-toggle.tsx` and the theme provider intact for later placement.
- **Non-Modal `NodeDrawer` Below Header (`node-drawer.tsx`):** Keep `NodeDrawer` non-modal (`modal={false}`, `showOverlay={false}`) and positioned at `top-14 h-[calc(100dvh-3.5rem)]` so the top header (`Chat ⌘J`) is never covered or pointer-blocked when inspecting a node before opening chat; prevent outside clicks on `<header>` or `[data-testid="chat-sidebar"]` from dismissing the drawer.
- **In-Process Shared-Domain MCP in `services/api`:** Mount the MCP server inside `services/api` over stateless Streamable HTTP (`/mcp`), with MCP tools calling shared Python domain functions in `aiorg/*.py` directly (rather than making internal HTTP loopback requests to `/v1/*`), and have the in-app chatbot invoke the exact same MCP tool layer. Any handler-only query logic (such as `handlers/graph.py`) moves into `aiorg/` so REST and MCP share one implementation.
- **12-Tool Composable Catalog:** Standardize on 6 composable read/query primitives (`get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`) and 6 action/governance primitives (`mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`).
- **Template-Backed SME Guidance & Anti-Practice Gate in `mutate_agent` / `mutate_context`:** Bake `node_templates` context and AIOrg SME best practices directly into `mutate_agent` and `mutate_context`. Every response returns `advice: str` and `assessment: "solid" | "good" | "neutral" | "worried" | "terrified"`; when `assessment` is `"worried"` or `"terrified"`, the tool holds the change as an uncommitted draft unless `force: true` is passed.
- **UI-Coupled Chat Choreography (Current-User Session):** The side-panel chatbot passes the current user's active UI context (`activeView`, selected `nodeId` / open drawer) on each turn, and chat responses return structured tool-execution metadata and entity references (`node_id`, `context_id`, `view`) so the current browser session immediately invalidates matching TanStack Query caches and supports one-click/auto navigation to referenced nodes, drawers, and views.
- **Persistent Docked Right Sidebar in `AppShell`:** Render the chatbot as a collapsible flex column docked to the right edge of `AppShell` (toggled from the top header / `⌘J`) that persists across all left-rail views and shrinks `<main>` rather than overlapping it; when `NodeDrawer` is also open, position `NodeDrawer` immediately to the left of the chat column so both the selected node's drawer and the chatbot remain visible simultaneously.
- **Shadcn-Native Typed-Block Chat Stream (`chat_threads` + `chat_messages`):** Build the chat UI directly on `shadcn/ui` primitives and our design tokens (`docs/architecture/ui_framework.md`) backed by a typed event stream from `services/api` (`thinking_delta`, `tool_call_start`, `tool_call_result`, `text_delta`, `ui_card`, `usage_snapshot`) with:
  1. **Ephemeral/Collapsible Thinking:** Live thinking and tool-call steps stream while running and auto-collapse into a compact 1-line summary disclosure as soon as the answer begins streaming.
  2. **Multi-Turn History, Cross-Chat Reference & Context Saturation:** Persist `chat_threads` and `chat_messages` in Postgres with cumulative context-window token tracking, a live context saturation indicator that recommends starting a fresh chat when high, and `@`-referencing historical chats.
  3. **Billing Ledger Integration:** Record every chat turn's input/output token usage and cost into `usage_events`.
  4. **Inline Quick-Action UI Cards (`ui_cards`):** Render typed interactive cards inline in assistant turns (e.g. `worried`/`terrified` SME draft confirmation/override actions, node/report deep-link cards, and structured clarification prompts).
- **Tier 2 OAuth 2.1 + PKCE Auto-Discovery & 3-Tab `Users & Access` Surface (`Groups & Permissions` | `MCP Access` | `API & Docs`):**
  1. **Protocol:** Expose `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, dynamic client registration, and PKCE authorization/token endpoints so external MCP clients (Claude, Cursor, etc.) connect via login redirect rather than manual API key generation.
  2. **3-Tab Placement in `Users & Access` (All Users, Role-Scoped by `is_admin`):** Remove the `is_admin`-only left-rail gate on `Users & Access` so all users can open it, organized into three tabs:
     - **`Groups & Permissions`:** Full group/swimlane management for Tenant Admins (`is_admin`); read-only `My Access` summary for non-admin users.
     - **`MCP Access`:** **Connect Card** (1-click **Connect in Cursor** deeplink `cursor://...` and **Copy MCP URL** `/mcp`) + personal active OAuth grants with 1-click **Revoke** for all users; **3-way Tenant MCP Policy toggle** (`Disabled | Read-Only | Read & Write`) + org-wide active OAuth grants table with admin **Revoke** for Tenant Admins.
     - **`API & Docs`:** Personal API Keys (`aiorg_pat_...` with `Read-Only` / `Read & Write` scope, expiry, and revoke) + embedded interactive OpenAPI explorer / `/docs` & `/openapi.json` launcher for all users; **3-way Tenant API Policy toggle** (`Disabled | Read-Only | Read & Write`) + org-wide API keys audit/revoke table for Tenant Admins.
  3. **OAuth Consent Screen:** Browser consent prompt where the user selects `Read-Only` or `Read & Write` scope (bounded by the user's RBAC permissions and the tenant's MCP policy ceiling).

## Assumptions

- 

## Open Questions Resolved

| Question | Answer |
|----------|--------|
| | |

## References

- 
