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
- **Domain — run statuses:** `--status-pending|running|succeeded|skipped|failed|blocked`.
  Mirror `agent_runs.status`. Use via `STATUS_DOT` / `StatusBadge`.
- **Canvas:** `--canvas`, `--canvas-grid` for the graph surface.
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

- **App layout:** `src/components/app-shell.tsx` — top bar + left rail + `<main>`.
- **Graph canvas:** `src/components/graph/org-graph.tsx` — `ReactFlow` with
  `Background`/`Controls`/`MiniMap`, token-colored edges with `ArrowClosed`
  markers, `fitView`. Because each node exposes a single source/target handle,
  `org-graph` assigns every edge a per-side slot (grouping by shared source and
  shared target, ordered by the opposite end's height) so connectors fan out
  along a node's side instead of stacking on one point; the slot is recomputed
  from live positions, so it holds during manual dragging.
- **Custom edge:** `src/components/graph/routed-step-edge.tsx` — orthogonal
  rounded step router with draggable segments; offsets its endpoints by the slot
  above (`slotOffset`) to render the fan-out.
- **Custom node:** `src/components/graph/graph-node.tsx` — one registered
  `nodeType`, color accent from `NODE_KIND_CLASS`, left target + right source
  handles, optional `StatusBadge`. Copy this shape for new node types.
- **Status pill:** `src/components/graph/status-badge.tsx`.

## Verify before claiming done

`npm run lint` (oxlint + token lint) and `npm run build` (tsgo + vite) must both
pass. For UI changes, also check the flow in the browser, including empty/error
states, per the `design` skill.
