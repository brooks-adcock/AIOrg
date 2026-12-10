# Distillation

**Branch:** `26_12_10_swimlanes`

## What this change builds

Adds a `department` field to every graph node and assigns each starter-graph node to its home department. This is the data foundation for later department swimlanes.

## Node model

There is no `graph_nodes` table. A canvas node is an `agents` row or a root `contexts` row. `agents.department` already existed. Contexts now have `contexts.department text not null default 'unassigned'`.

`GET /v1/graph` returns `department` on both agent and context nodes. Collection children inherit their parent collection's department.

## Departments

`sales`, `marketing`, `product`, `engineering`, `cx`, `operations`.

Agent departments stay as previously seeded. Context home department is ownership, not every consumer.

Context assignments:

- sales: SDR Enablement, Account & Prospect Conversations, AE Enablement, Account Manager Guidance, Closed-Won Handoffs, Account Actions, Pricing & Packaging, Accounts, Opportunities, Contacts
- marketing: Competitive Intelligence, Objection Handling, Battlecards, Positioning & Tone
- product: Product Gaps, PRDs, Product Documentation, Product Strategy
- cx: CX Pain Points, Customer Issues, Escalations
- engineering: Architecture Standards, Stories, Release Notes, Bugs
- operations: Meeting Transcripts

## Apply on existing local DBs

Existing volumes do not re-run initdb. Apply `services/db/migrations/006_context_department.sql`, then re-seed.

## UI swimlanes

- `layout-graph.ts`: runs global `elk.layered` (`RIGHT`) for left-to-right columns, then groups nodes by department (`sales`, `marketing`, `cx`, `product`, `engineering`, `operations`, plus any others and `unassigned` last), snaps coordinates to the 20px grid with a 180px left label gutter, packs column overlaps into rows per lane, and clears stored edge bend points so `RoutedStepEdge` draws fresh orthogonal routes.
- `department-lanes.tsx`: renders horizontal lane bands via `<ViewportPortal>` derived from live node positions and dimensions (free-drag expands the lane band). Styled with `--lane-band-a`, `--lane-band-b`, and `--lane-border` tokens; `.react-flow__viewport-portal` sits at `z-index: -1` with `pointer-events: none`.
- Connector nodes are not wired to each other. `Salesforce Sync` pulls commercial fields into `Accounts` and `Opportunities` with no canvas edge from the `Salesforce` MCP boundary.

