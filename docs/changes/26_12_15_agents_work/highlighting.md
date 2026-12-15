# Graph Display Mode — Highlighting Spec & Design

**Branch:** `26_12_15_agents_work`  
**Status:** Designed & planned (Step 4 in `plan.md`)

## Purpose

Add a canvas **Display Mode** control so the same org graph can switch between a **construction** view (what each node *is*) and a **monitoring** view (whether work is *off / on / actively running*), while consolidating `off` into the unified status token and `StatusBadge` system.

## Control

- **Placement:** Upper-left of the graph canvas (`<Panel position="top-left" className="mt-3 ml-3">`), above React Flow's bottom-left `Controls`.
- **Control type:** Inline-prefix shadcn `DropdownMenu` + `DropdownMenuRadioGroup` (`src/components/ui/dropdown-menu.tsx`):
  - **Trigger:** Single slim `h-8` `Button` (`variant="outline"`, `size="sm"`, `aria-label="Display Mode"`) with `<EyeIcon />`, muted `Display:` prefix, active short label (`Node Type` / `Status`), and `<ChevronDownIcon />`.
  - **Menu content:** `DropdownMenuLabel` (`Display Mode`), `DropdownMenuSeparator`, and `DropdownMenuRadioGroup` with `DropdownMenuRadioItem` entries:
    1. `node_type` — **Color by Node Type** (`Construction`) (default)
    2. `status` — **Color by Status** (`Monitoring`)
- **Persistence:** `window.sessionStorage` key `aiorg:graph-display-mode` (defaults to `'node_type'`).
- **Live polling in Status mode:** While `Display Mode` is `Color by Status`, `useQuery(['graph'])` polls `GET /v1/graph` every `2000ms` (running the idempotent `POST /v1/seed/dogfood` bootstrap only once per session) so operators see nodes transition between **On** and **Active** in real time.

---

## Unified `off` Status & Card Pill Layout Consolidation

- Add `'off'` to `RunStatus` (`STATUS_LABEL.off = 'Off'`, `STATUS_DOT.off = 'bg-status-off'`) and define `--status-off` / `--color-status-off` in `services/ui/code/src/index.css` (`oklch(0.55 0 0)` in `:root`, `oklch(0.52 0 0)` in `.dark`).
- When a node has `isEnabled === false` (or `status === 'off'`), its effective status on the card is `'off'`, rendered via `<StatusBadge status="off" />` (replacing the duplicate header `Off` outline badge).
- Move all card pills (`openFlags` red flag badge, `collectionMode` `Append-only`/`Keyed`, `schemaRef` `Structured`, `Restricted`, and `StatusBadge`) out of the top header bar and into a wrapping flex row (`flex flex-wrap items-center gap-1.5 pt-1`) below the node title/subtitle so the top header bar contains only the icon and `NODE_KIND_LABEL` and never collides.

---

## Mode 1 — Color by Node Type (`node_type`)

**Workflow:** Construction / authoring.

**Behavior:** Keep the **current** scheme:

- Node accent (border, kind label, icon tint) from `--node-*` / `NODE_KIND_CLASS` by `NodeKind` (`document`, `guidance`, `collection`, `agent-llm`, `agent-specialist`, `connector`), with `isDisabled && 'opacity-60'`.
- Bottom `<StatusBadge>` shows `'off'` when `isEnabled === false`, or `data.status` when enabled.
- Edges remain the current default: `animated: true` dotted/dashed routed step edges in `var(--muted-foreground)` stroke (`var(--primary)` when hovered/selected).

---

## Mode 2 — Color by Status (`status`)

**Workflow:** Monitoring / operations.

**Intent:** Suppress the node-kind rainbow and emphasize operational state using the consolidated `--status-*` tokens (`--status-off`, `--status-succeeded`, `--status-running`).

### Visual states & precedence (`resolveStatusHighlightState`)

| State | Condition | Card chrome (`STATUS_HIGHLIGHT_CLASS`) | Outbound edges |
|---|---|---|---|
| **Active** | `nodeType === 'agent'` and `isEnabled !== false` and `status === 'running'` | `border-status-running ring-2 ring-status-running/40 motion-safe:animate-pulse bg-card`; icon & header label in `text-status-running` (`bg-status-running/15`) | **Animated** (`animated: true`), stroke `var(--status-running)`, width `2.5`, arrow `var(--status-running)` |
| **Off** | `isEnabled === false` or `status === 'off'` | `border-status-off/50 bg-muted/40 opacity-50`; icon & header label in `text-muted-foreground` (`bg-muted`) | **Solid gray** (`animated: false`), stroke `var(--status-off)`, opacity `0.45`, width `1.75`, arrow `var(--status-off)` |
| **On** | `nodeType === 'agent'` (LLM, specialist, or connector), `isEnabled !== false`, `status !== 'running'` | `border-status-succeeded/70 bg-card`; icon & header label in `text-status-succeeded` (`bg-status-succeeded/15`) | **Solid On-accent** (`animated: false`), stroke `var(--status-succeeded)`, width `2`, arrow `var(--status-succeeded)` |
| **Neutral (Context)** | `nodeType === 'context'` and `isEnabled !== false` | `border-border bg-card/80`; icon & header label in `text-muted-foreground` (`bg-muted`) | **Solid muted** (`animated: false`), stroke `var(--muted-foreground)`, width `1.75` |

### Design tokens (`services/ui/code/src/index.css`)

- Reuse `--status-running` (`oklch(0.6 0.16 240)` light / `oklch(0.68 0.16 240)` dark) for **Active**.
- Reuse `--status-succeeded` (`oklch(0.62 0.16 150)` light / `oklch(0.7 0.16 150)` dark) for **On**.
- Add `--status-off` (`oklch(0.55 0 0)` light / `oklch(0.52 0 0)` dark) and `--color-status-off: var(--status-off)` under `@theme inline` for **Off**.
- Add reduced-motion guardrail for React Flow edges:
  ```css
  @media (prefers-reduced-motion: reduce) {
    .react-flow__edge.animated path {
      animation: none;
    }
  }
  ```

### Live status truth in `GET /v1/graph` (`services/api/code/handlers/graph.py`)

1. If an agent has `is_enabled == false`, `GET /v1/graph` sets `node["status"] = "off"`.
2. Otherwise `GET /v1/graph` queries `agent_runs` for the tenant:
   - If the agent has any `agent_runs` row with `status = 'running'`, `node["status"] = "running"`.
   - Else if the agent has a latest `agent_runs` row, map its status (`skipped_noop` → `skipped`, `blocked_upstream` → `blocked`, `pending`/`succeeded`/`failed` as-is).
   - Else fall back to `config.get("canvas_status")` (converting any stale static `'running'` value to `'succeeded'` when no run is active).
3. In `services/api/code/aiorg/seed.py`, update `product-researcher`'s static seed `status` from `"running"` to `"succeeded"`.
4. In `services/api/code/aiorg/nodes.py` (`get_agent_detail`), prefer `'off'` when `not row["is_enabled"]`, then live `runs` status over static `config.get("canvas_status")`.
