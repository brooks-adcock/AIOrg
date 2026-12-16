# Notes — `26_12_16_mcp`

## What's done
- Initialized branch `26_12_16_mcp` and `docs/changes/26_12_16_mcp/`.
- Distilled `./docs` and `services/api/code/` into `distillation.md`.
- Locked in all 7 core architectural and UX decisions in `decision_log.md`:
  1. **In-Process Shared-Domain MCP in `services/api` (`/mcp`):** Stateless Streamable HTTP calling `aiorg/*.py` directly; shared with in-app chatbot.
  2. **12-Tool Composable Catalog:**
     - Read/Query (6): `get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`
     - Write/Governance (6): `mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`
  3. **Template-Backed SME Guidance & Anti-Practice Gate:** `mutate_agent` and `mutate_context` consult `node_templates` and SME rules, returning `advice: str` and `assessment: "solid" | "good" | "neutral" | "worried" | "terrified"`, holding `"worried"`/`"terrified"` changes as drafts unless `force: true`.
  4. **UI-Coupled Chat Choreography (Base Design):** Chat requests include current user UI state (`activeView`, selected `nodeId`); responses return tool mutation metadata + entity references to invalidate TanStack Query caches in the current browser session and deep-link to nodes/drawers/views.
  5. **Persistent Docked Right Sidebar in `AppShell`:** Collapsible right-hand flex column in `AppShell` (header toggle + `⌘J`) across all views; `NodeDrawer` sits immediately to the left of the chat column when both are open so neither covers the other.
  6. **Shadcn-Native Typed-Block Chat Stream:** Built directly on `shadcn/ui` + design tokens with typed backend stream events, ephemeral auto-collapsing thinking/tool disclosures, persisted `chat_threads`/`chat_messages` with `@`-historical-chat references, live context-window saturation meter + "start new chat" prompt, `usage_events` token billing, and inline quick-action `ui_cards`.
  7. **Tier 2 OAuth 2.1 + PKCE Auto-Discovery & 3-Tab `Users & Access` Surface (`Groups & Permissions` | `MCP Access` | `API & Docs`):**
     - `/.well-known/oauth-protected-resource` + `/.well-known/oauth-authorization-server` + dynamic client registration + PKCE flow for MCP.
     - `Users & Access` in the left rail is visible to all users (role-scoped by `is_admin`) with three tabs:
       1. **`Groups & Permissions`:** Group/swimlane management for admins; read-only effective access summary for non-admins.
       2. **`MCP Access`:** **Connect Card** (Copy `/mcp` URL + 1-click **Connect in Cursor** deeplink) + personal OAuth grants with **Revoke** for all users; 3-way tenant MCP policy (`Disabled | Read-Only | Read & Write`) + org-wide OAuth grants table with admin **Revoke** for admins; paired with browser **OAuth Consent Screen** (`Read-Only` vs `Read & Write`).
       3. **`API & Docs`:** Personal API Keys (`aiorg_pat_...` with `Read-Only` / `Read & Write` scope, expiry, revoke) + embedded OpenAPI explorer / `/docs` & `/openapi.json` launcher for all users; 3-way tenant API policy (`Disabled | Read-Only | Read & Write`) + org-wide API keys audit/revoke table for admins.

## What's next
- Ready to write PRD / groom / implementation plan as directed.
