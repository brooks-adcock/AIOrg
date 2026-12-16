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
     - `Users & Access` in the left rail is visible to all users (role-scoped by `is_admin`) with three tabs: `Groups & Permissions`, `MCP Access`, and `API & Docs`.
- Wrote `approach.md`, `plan.md` (6 phases, 13 discrete steps strictly separating `Impl Delegee` and spec-driven `Test Delegee` tasks), `testing_plan.md`, and synced `change_contract.json` (`acceptance_checks`, `invariants`, and `touch_list`).
- Plan review tightened Step 1A (`services/db/Dockerfile.dev`, `PUBLIC_UI_BASE_URL`, `GET /v1/oauth/authorize` redirect, `refresh_token`, REST `read_only` write-blocking, CORS `WWW-Authenticate`), split Phase 3 into Step 3A (`aiorg/llm.py` multi-provider tool-calling) → Step 3B (chat backend + deterministic `confirm-draft`), and updated Phase 4–6 (`sheet.tsx` non-modal `NodeDrawer` coexistence, live `NodeDrawer` refresh, zero-dependency OpenAPI explorer & markdown, and Playwright non-admin/saturation verification).

## What's next
- Review `docs/changes/26_12_16_mcp/plan.md` and `approach.md`, then execute Phase 1 (`Step 1A` → `Step 1B`).
