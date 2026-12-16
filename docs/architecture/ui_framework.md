# UI Framework

The source of truth for how UI is built in this repo. Read this before writing
or changing any UI. The `design` skill reads it in its "frameworks" step.

Service: `services/ui`, app source in `services/ui/code` (React + Vite SPA,
built to static assets for S3 + CloudFront).

## Stack

| Concern | Choice | Notes |
|---|---|---|
| Framework | React 19 + Vite 8 | Static SPA; no SSR. |
| Language | TypeScript 7 (native `tsgo`) | No `baseUrl`; path aliases resolve relative to the tsconfig. |
| Styling | Tailwind CSS v4 (`@tailwindcss/vite`) | Tokens only — see below. |
| Components | shadcn/ui (new-york, Radix) | Vendored into `src/components/ui`; we own them. |
| Icons | `lucide-react` | |
| Graph canvas | `@xyflow/react` (React Flow) | The DAG editor; see the node pattern below. |
| Server state | `@tanstack/react-query` | Client lives in `src/lib/query-client.ts`. |
| Theme | `next-themes` | Dark-first; works in plain Vite. |
| Linting | `oxlint` + `scripts/check-tokens.mjs` | The token script is the design guardrail. |

Why Vite and not Next: this is a static SPA behind CloudFront; Next's SSR buys
nothing here. The visual quality people attribute to Next comes from
Tailwind + shadcn, which we use directly. (See `docs/decisions.md`.)

## The one rule: tokens, never literals

All color, radius, and spacing come from **design tokens** defined in
`src/index.css`. This is what keeps agent-written UI on-system.

- **Never** write a raw hex/rgb/oklch color in a component.
- **Never** use an arbitrary Tailwind *value* for a color or size:
  `bg-[#fff]`, `text-[10px]`, `w-[137px]` are banned.
- Arbitrary *variant selectors* (`has-[...]`, `[&_svg]:...`) and `var()` token
  refs (`w-[var(--x)]`) are fine.
- `npm run lint` runs `scripts/check-tokens.mjs`, which fails on violations.
  `components/ui/` (vendored shadcn) is exempt.

To add a color or size: add a token in `src/index.css` (`:root` + `.dark`, then
map it under `@theme inline`), not a literal in a component.

### Token groups in `src/index.css`

- **Brand:** `--brand` / `--brand-foreground` — the single swap point to
  rebrand. `--primary` and `--ring` key off it.
- **shadcn base:** `--background`, `--foreground`, `--card`, `--muted`,
  `--border`, etc. (light in `:root`, dark in `.dark`).
- **Domain — node kinds:** `--node-document`, `--node-guidance`, `--node-collection`,
  `--node-agent-llm`, `--node-agent-specialist`, `--node-connector`. Mirror
  `contexts.node_kind` / `executor_kind` (specialist agents use
  `agent-specialist` and label "Specialist Agent"). Use via `NODE_KIND_CLASS` in
  `src/lib/graph-types.ts`.
- **Domain — run statuses:** `--status-pending|running|succeeded|skipped|failed|blocked|off`.
  Mirror `agent_runs.status` plus unified `'off'` when `is_enabled === false`.
  Use via `STATUS_DOT` / `StatusBadge` and `STATUS_HIGHLIGHT_CLASS` in
  `src/lib/graph-types.ts`.
- **Canvas & swimlanes:** `--canvas`, `--canvas-grid` for the graph surface, and
  `--lane-band-a`, `--lane-band-b`, `--lane-border` for department swimlanes.
- **Layout sizing tokens:** `--chat-sidebar-width: 24rem` (fixed width for the
  docked right rail `ChatSidebar` and for offsetting overlays: `NodeDrawer` uses
  `right-[var(--chat-sidebar-width)]` when chat is open) and
  `--context-dialog-height: 90vh` (`ContextExpandDialog` viewport height) in `:root`.
- **Charts:** `--chart-1..5` (follow the `dataviz` skill when building charts).

Keep these token sets in sync with the data model
(`docs/architecture/data_architecture.md`).

## Conventions

- **Path alias:** import app code as `@/…` (→ `src/…`). Configured in
  `vite.config.ts`, `tsconfig.json`, `tsconfig.app.json`.
- **Add a shadcn primitive:** `npx shadcn@latest add <name>` (config in
  `components.json`). Prefer an existing primitive in `src/components/ui`
  before adding a library.
- **Providers:** one composition root, `src/components/providers.tsx`
  (theme → query → tooltip → toaster). `main.tsx` wraps `<App/>` in it.
- **Dark mode:** `.dark` on `<html>` (via `next-themes`). Never read the theme
  in a component — consume tokens and both themes work for free.

## Canonical patterns (copy these)

- **App layout:** `src/components/app-shell.tsx` — top bar + left rail (`Operational Map`, `Connection Secrets` [gated by `can_manage_secrets`], `Red Flags`, `Accounts & Prospects`, `Reports`, divider, `Users & Access` [visible to all users; role-scoped inside by `is_admin`], `Usage & Billing`) + `<main>` + optional `rightSidebar` slot. Header **Chat** toggle (`data-testid="chat-toggle-btn"`, `⌘J` kbd hint) calls `onToggleChat`; when open, `App.tsx` passes `<ChatSidebar open … />` as `rightSidebar` so chat docks beside the work area without covering the left nav. (`ThemeToggle` in `src/components/theme-toggle.tsx` and the `next-themes` provider remain intact, though the icon is currently omitted from the top header.)
- **Chat sidebar:** `src/components/chat/chat-sidebar.tsx` — full-height column `w-[var(--chat-sidebar-width)]`, `border-l`, `bg-sidebar`; returns `null` when `open={false}`. Streams `POST /v1/chat/threads/{id}/messages` SSE events, renders auto-collapsing `ThinkingDisclosure` (provider reasoning steps, intermediate tool-loop narration, and tool badges with `summary` text), thread history dropdown, `@` referenced-thread picker, ≥ 80% context saturation warning with `Start New Chat` carryover, and inline `QuickActionCard` items (`sme_draft_review` wired to `confirm-draft`, `entity_link` with **Open in Drawer**), and applies `ui_effects` from the assistant (graph/CRM/nav invalidation). Sends `ui_context` (`active_view`, selected node id/type) on each turn.
- **Graph canvas:** `src/components/graph/org-graph.tsx` — `ReactFlow` with
  department swimlanes (`department-lanes.tsx`), custom four-phase auto-layout
  (`layout-graph.ts`), `Background`/`Controls`/`MiniMap`, token-colored edges
  with `ArrowClosed` markers, and `fitView`. Accepts `focusNodeRequest` (`{ id, nonce }`)
  from `App.tsx`'s unified `openNodeInDrawer` helper (triggered on canvas click,
  newly created node, connection-row navigation, drawer **Back**, and chat
  **Open in Drawer**) so the Operational Map highlights the node and smoothly
  pans via `setCenter` offset rightward by `drawerEl.offsetWidth / (2 * targetZoom)`,
  centering the node in the visible strip to the left of `NodeDrawer` (measuring
  `offsetWidth` rather than animated `left`).
  Right-clicking the canvas opens the
  context menu (New node at click position, auto-layout, route reset). An
  upper-left **Display Mode** dropdown (`aiorg:graph-display-mode` in
  `sessionStorage`) switches between `Color by Node Type` (construction) and
  `Color by Status` (monitoring — Off/On/Active card and outbound-edge
  treatments, polling `GET /v1/graph` every 2s). Because each node exposes a
  single source/target handle, `org-graph` assigns every edge a per-side slot
  (grouping by shared source and shared target, ordered by the opposite end's
  height) so connectors fan out along a node's side instead of stacking on one
  point; the slot is recomputed from live positions, so it holds during manual
  dragging.
- **Custom edge:** `src/components/graph/routed-step-edge.tsx` — orthogonal
  rounded step router with draggable segments; offsets its endpoints by the slot
  above (`slotOffset`) to render the fan-out, honors `prefers-reduced-motion`
  for animated edges, and reflects Display Mode status strokes.
- **Custom node:** `src/components/graph/graph-node.tsx` — one registered
  `nodeType`, color accent from `NODE_KIND_CLASS` (Node Type mode) or
  `STATUS_HIGHLIGHT_CLASS` (Status mode), left target + right source handles,
  top header bar with icon + `NODE_KIND_LABEL`, and a wrapping bottom pill row
  for red flags, collection mode, structured/restricted badges, and consolidated
  `StatusBadge` (including `'off'`). Copy this shape for new node types.
- **Status pill:** `src/components/graph/status-badge.tsx`.
- **Node drawer:** `src/components/graph/node-drawer.tsx` — unified right-hand
  `Sheet` (`showCloseButton={false}`) with pinned header chrome (upper-left
  **Back** button when traversing connection history, **Expand** button for
  contexts, canvas-matching `NodeTypeIdentity` + department/collection-mode
  badges, upper-right `···` actions menu for Turn off/on + Delete node beside
  explicit `SheetClose`), prominent `Node is turned off` banner with inline
  **Turn on**, click-to-edit Title/Description (showing `Save details` / `Cancel`
  only when dirty), and five shared top tabs (`Configure | Status | Connections | Flags | Access`).
  Config editors hide `Save new version` / `Discard changes` until dirty and
  display `Modified from vN` (`text-status-pending`) badges. `Connections` rows
  are full-row clickable navigation buttons with trailing chevrons that push to
  `App.tsx`'s drawer back-stack (no raw JSON editors). `Status` includes `Run now` /
  `Stop`, live `status_message` / `error_message` / `attempt_count`, and
  unbound-connector warnings. **`modal={false}`** and **`showOverlay={false}`**
  so the canvas stays interactive; `className` pins `top-14` /
  `h-[calc(100dvh-3.5rem)]` under the app header. When `chatOpen`, shifts with
  `right-[var(--chat-sidebar-width)]`. Outside-click handlers ignore `header`,
  `[data-testid="chat-sidebar"]`, and Radix dropdown poppers (and prevent dismiss
  while chat is open).
- **Context expand modal:** `src/components/graph/context-expand-dialog.tsx` —
  near-full-viewport `Dialog` (`h-[var(--context-dialog-height)]`, `showCloseButton={false}`)
  for `document`/`guidance` and `collection` (left item navigator + full-height
  scrolling markdown editor/view). Matches `NodeDrawer` header chrome
  (`ContextTypeIdentity` + department/collection-mode/version badges + explicit
  `DialogClose`), `Node is turned off` banner with inline **Turn on**,
  click-to-edit Title/Description, shadcn `Tabs` (`Document` | `Version History (N)`),
  collapsed inline `Properties` chips with an opt-in `Edit properties` / `Done`
  toggle, and dirty-only bottom `Change summary` / `Discard changes` /
  `Commit New Version` bar with `Modified from vN` indicators. `App.tsx` wires
  `onSaved` to invalidate `['graph']` and bump `drawerRefreshNonce`.
- **Node Creation Wizard:** `src/components/graph/node-wizard-dialog.tsx` —
  3-section multi-step wizard (`Agent`, `Context`, `Connector`) backed by
  `src/lib/connector-catalog.ts` (8 providers), top-left Back button, and
  trailing dashed Blank tile.
- **Admin & domain views:** `src/components/secrets/connection-secrets-view.tsx`
  (`Connection Secrets`), `src/components/access/users-access-view.tsx`
  (`Users & Access`), `src/components/crm/accounts-view.tsx`, and
  `src/components/reports/reports-view.tsx`.
- **Users & Access (3-tab):** `users-access-view.tsx` — shadcn `Tabs`:
  **Groups & Permissions** (admin group CRUD + swimlane matrix; non-admin
  identity/`MyAccessCard`), **MCP Access** (server URL card, tenant `mcp_policy`,
  grant revoke lists), **API & Docs** (tenant `api_policy`, Personal API Keys,
  admin org-wide audit, **Interactive OpenAPI explorer** — collapsible route
  list from `GET {VITE_API_BASE_URL}/openapi.json` with filter + optional
  in-browser GET try; links to Swagger UI and raw JSON).
- **MCP OAuth consent:** `src/components/access/oauth-consent-dialog.tsx` —
  mounted once in `App.tsx`. When `?oauth_authorize=1` is present, opens a shadcn
  `Dialog`, loads `GET /v1/oauth/authorize-info`, lets the user pick an allowed
  scope, and `POST /v1/oauth/authorize` (then redirects to `redirect_url` unless
  `no_redirect=1`). Clears OAuth query params via `history.replaceState` after
  completion.

## Verify before claiming done

`npm run lint` (oxlint + token lint) and `npm run build` (tsgo + vite) must both
pass. Playwright E2E suites live in `services/ui/code/e2e/` (`node-wizard.spec.ts`,
`highlighting.spec.ts`, `mcp-and-chat.spec.ts`). For UI changes, also check the flow in the browser,
including empty/error states, per the `design` skill.
