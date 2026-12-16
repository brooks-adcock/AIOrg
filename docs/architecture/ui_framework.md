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

- **App layout:** `src/components/app-shell.tsx` — top bar + left rail (`Operational Map`, `Connection Secrets` [gated by `can_manage_secrets`], `Red Flags`, `Accounts & Prospects`, `Reports`, divider, `Users & Access` [gated by `is_admin`], `Usage & Billing`) + `<main>`.
- **Graph canvas:** `src/components/graph/org-graph.tsx` — `ReactFlow` with
  department swimlanes (`department-lanes.tsx`), custom four-phase auto-layout
  (`layout-graph.ts`), `Background`/`Controls`/`MiniMap`, token-colored edges
  with `ArrowClosed` markers, and `fitView`. Right-clicking the canvas opens the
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
  `Sheet` with pinned header (`name`, `description`, `type`, `on/off` toggle)
  and five shared top tabs (`Configure | Status | Connections | Flags | Access`),
  including `Run now` / `Stop` actions, live `status_message` / `error_message` /
  `attempt_count`, and unbound-connector warnings.
- **Context expand modal:** `src/components/graph/context-expand-dialog.tsx` —
  near-full-viewport `Dialog` (~90vw × 88vh) for `document`/`guidance` and
  `collection` (left item navigator + full-height scrolling markdown editor/view).
- **Node Creation Wizard:** `src/components/graph/node-wizard-dialog.tsx` —
  3-section multi-step wizard (`Agent`, `Context`, `Connector`) backed by
  `src/lib/connector-catalog.ts` (8 providers), top-left Back button, and
  trailing dashed Blank tile.
- **Admin & domain views:** `src/components/secrets/connection-secrets-view.tsx`
  (`Connection Secrets`), `src/components/access/users-access-view.tsx`
  (`Users & Access`), `src/components/crm/accounts-view.tsx`, and
  `src/components/reports/reports-view.tsx`.

## Verify before claiming done

`npm run lint` (oxlint + token lint) and `npm run build` (tsgo + vite) must both
pass. Playwright E2E suites live in `services/ui/code/e2e/` (`node-wizard.spec.ts`,
`highlighting.spec.ts`). For UI changes, also check the flow in the browser,
including empty/error states, per the `design` skill.
