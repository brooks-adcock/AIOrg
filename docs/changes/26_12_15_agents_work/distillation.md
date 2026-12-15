# Distillation

**Branch:** `26_12_15_agents_work`

## Goal

Make LLM agents executable end-to-end across local development (`AnthropicProvider` + `GeminiProvider` behind `DirectApiRouterProvider` using Dashlane API keys) and production (`BedrockConverseProvider`), wire `services/worker` to execute DAG runs across `document`, `collection`, and CRM specialist contexts, enable reactive wave percolation on the dogfood starter graph, and add manual run triggering (`POST /v1/agents/{agent_id}/run` + drawer button).

## Current State (Completed & Verified)

1. **Polymorphic `LlmProvider` (`services/api/code/aiorg/llm.py`):**
   - `list_models() -> list[dict[str, str]]` and `invoke(request: LlmRequest) -> LlmResponse` (no `fastapi` import so `services/worker` imports cleanly).
   - `LLM_BACKEND=direct` (local): `DirectApiRouterProvider` enables `AnthropicProvider` (`claude-sonnet-4-6`, `claude-opus-4-6`) via `ANTHROPIC_API_KEY` (`dl://4BEDCD48-9ADB-4422-8F39-0AB329B163E1/content`) and `GeminiProvider` (`gemini-2.5-pro`, `gemini-2.5-flash`) via `GEMINI_API_KEY` (`dl://5B9E5A0F-4482-400C-B15F-1EAE9E926CDA/content`). Drops `gpt-5.4`.
   - `LLM_BACKEND=bedrock` (prod): `BedrockConverseProvider` calls `boto3` `bedrock-runtime` Converse API with canonical-to-Bedrock model ID mapping (`us.anthropic.claude-*`).
   - `LLM_BACKEND=local_deterministic` (offline tests): deterministic responses; `APP_ENV=prod` rejects any backend other than `bedrock`.
   - `coedit_agent()` sits above `LlmProvider.invoke()`.
2. **Worker Run Executor (`services/api/code/aiorg/executor.py` + `services/worker/code/main.py`):**
   - Resolves upstream `document`/`guidance` head versions and `collection` child versions with `version_sources` lineage, invokes `LlmProvider.invoke()`, records `usage_events`, and commits downstream `document`, `append_only` collection, `keyed` collection, and CRM (`crm/accounts`, `crm/opportunities`) versions.
3. **Reactive Starter Graph & Manual Run (`seed.py`, `nodes.py`, `handlers/nodes.py`, `handlers/embed.py`, `node-drawer.tsx`):**
   - Starter `llm` agents are seeded with `is_enabled = true`, `trigger_mode = 'reactive'`, `debounce_seconds = 2`, `triggers_run = true` on sources, and recomputed acyclic `agent_dependencies` (`python_connector` MCP hubs excluded from `target_agent_id` dependency edges).
   - `POST /v1/seed/dogfood` accepts `{"reset": true}` to wipe transient `agent_runs`, `usage_events`, and non-seed collection/CRM children back to initial dogfood state.
   - `POST /v1/agents/{agent_id}/run` (202) and the **Run now** button in `NodeDrawer`'s `Status` tab enqueue manual runs.
4. **Verification:**
   - 62/62 backend `pytest` tests pass (`LLM_BACKEND=local_deterministic`), UI `npm run lint` + `npm run build` pass, `worker` is rebuilt with `httpx`, and the local stack is running with `LLM_BACKEND=direct` and both Dashlane API keys resolved (`GET /v1/models` returns all 4 models; `aiorg-worker-1` is polling cleanly).

## Next Step: Live Synthetic Zoom Customer Conversation Percolation Run

Not yet executed against live Anthropic/Gemini APIs. The planned next step is to write and run a test/driver script that:

1. **Resets the DB slate:** `POST http://localhost:8888/v1/seed/dogfood` with `{"reset": true}` (using `X-Tenant-Slug: dogfood`).
2. **Posts a rich confabulated customer conversation (as if imported from Zoom) into `Account & Prospect Conversations` (`raw/prospect-calls`)** via `POST http://localhost:8888/v1/contexts/{conversations_context_id}/children` (if any API gap surfaces, pause and fix cleanly — the goal is to surface gremlins).
3. **Designs the conversation with deliberate "nuggets" for every downstream node to latch onto:**
   - **Account & CRM (`Account Updater`, `Opportunity Updater`, `Account Manager Assistant`, `Handoff Writer`, `Salesforce * Push`):** Reference an existing seeded account/deal (e.g., **Pindrop** / *Pindrop Multi-BU Expansion* and/or **ServiceTrade** / *ServiceTrade Enterprise Rollout*) with clear deal-stage movement, health/relationship signal, champion feedback, blockers, timeline, and follow-up actions.
   - **Product Gaps & PRDs & Stories (`Product Researcher`, `Product Manager`, `Engineering Planning`, `Jira Push`, `Engineering Manager`):** Concrete unmet product requirements (e.g., Okta SCIM provisioning >500 users, granular RBAC audit log exports, custom retention controls) with business impact and ARR attached.
   - **CX Pains & Bugs (`CX Evangelist`, `Bug Triage`):** Specific customer pain points, workflow friction, and reproducible product defects mentioned on the call.
   - **Marketing & Sales Enablement (`Objection Analyst`, `Battlecard Writer`, `SDR Enablement`, `AE Enablement`):** Explicit pricing/packaging objections (annual commit vs. usage-based/pilot tiers) and named competitor comparisons/claims so objection handling, battlecards, and SDR/AE enablement all update meaningfully.
4. **Watches it percolate wave-by-wave** through `aiorg-worker-1` (`LLM_BACKEND=direct`) across all downstream agents, inspecting `agent_runs`, `usage_events`, committed `context_versions`, and the UI canvas/drawers to surface and fix real-world gremlins (prompt/JSON formatting, CRM operational updates, timeouts/rate limits, UI display).

## Design

1. **The Ask:**
   - Add an upper-left `Display Mode` dropdown on the org graph canvas with two options: `Color by Node Type` (default, preserving today's construction-oriented node kind palette and animated edges) and `Color by Status` (monitoring-oriented view).
   - In `Color by Status` mode:
     - **Off** (`is_enabled === false` or `status === 'off'`): consolidated into `RunStatus` (`--status-off`) and rendered via the bottom `StatusBadge` (removing the duplicate header `Off` pill); nearly all gray and de-emphasized; outbound edges are solid gray (not dotted, not animated).
     - **Card pill placement:** Move red flags (`openFlags`), `Append-only`/`Keyed`, `Structured`, `Restricted`, and `StatusBadge` out of the header row and into a wrapping flex row below the title/subtitle so they never collide with the header kind label (`COLLECTION`, `SPECIALIST AGENT`, etc.).
     - **On** (enabled, idle): reuses `--status-succeeded` for a steady "on but not active" accent; outbound edges are solid `--status-succeeded` (not animated).
     - **Active** (agent currently running, `status === 'running'`): running accent (`--status-running`) with a slow pulsing border/ring and matching animated outbound edges.
     - Keep all existing drawer, layout, swimlane, and node creation interactions unchanged.
2. **UI Frameworks Observed (`services/ui`):**
   - React 19 + Vite 8 + TypeScript 7 (`tsgo`), Tailwind CSS v4 (`@tailwindcss/vite`), vendored shadcn/ui (`new-york`, Radix) in `src/components/ui`, `lucide-react` icons, `@xyflow/react` v13 for the DAG canvas, `@tanstack/react-query` v5, `next-themes`.
   - Token guardrail (`scripts/check-tokens.mjs`) forbids raw hex colors and arbitrary Tailwind values (`-[#...]`, `-[0-9...]`); all colors must be defined in `src/index.css` (`:root`, `.dark`, `@theme inline`) and referenced via complete class literals in `src/lib/graph-types.ts`.
3. **Modern UX Best Practices & Sources:**
   - [Hairline UI — Workflow Canvas Specification](https://hairlineui.com/ui/workflow-canvas): Keep nodes neutral and express operational state on the card outline + badge rather than flashing full card backgrounds; pause/remove pulses and edge flow animations under `prefers-reduced-motion: reduce`; pair color with text/badges (`Off`, `Running`) so state is never conveyed by color alone.
   - [DataPipelines — Pipeline Editor UI Specification](https://datapipelines.co/docs/pipeline-editor): State is carried by the card border and status dot while surface and typography stay legible; CSS-driven animations allow a single `prefers-reduced-motion` media query to stop both border pulse and edge dash flow.
   - [Bruno Delorence — Workflow Builder Accessibility](https://brunodelorence.com/components/workflow-builder): View-mode controls must be keyboard-accessible with explicit labels (`Display Mode`) and polite status semantics.
4. **Framework Application (`@xyflow/react` + Tailwind v4):**
   - [React Flow `<Panel position="top-left">`](https://reactflow.dev/api-reference/components/panel) and [`EdgeProps` / `BaseEdge`](https://reactflow.dev/api-reference/types/edge-props): Mount the `Display Mode` control in `<Panel position="top-left">`; drive `edge.animated` (`true` vs `false`) and `edge.style.stroke` from the source node's state in `org-graph.tsx`, and render matching arrowhead markers in `RoutedStepEdge`.
   - [Tailwind CSS v4 `@theme inline` & `motion-safe:animate-pulse`](https://tailwindcss.com/docs/animation): Add `--status-off` (`oklch(0.55 0 0)` light / `oklch(0.52 0 0)` dark) and `--color-status-off: var(--status-off)` in `src/index.css`, reuse `--status-succeeded` for **On** and `--status-running` for **Active**, use `motion-safe:animate-pulse` on the active node border/ring (`border-status-running ring-2 ring-status-running/40 motion-safe:animate-pulse`), and disable `.react-flow__edge.animated path` animation under `@media (prefers-reduced-motion: reduce)`.
5. **Alignment / Pushback Check:**
   - The user's ask (border-focused slow pulse for Active, solid quiet edges for Off/On, animated matching edges only for Active, and a top-left mode switcher separating construction vs monitoring) directly matches modern workflow canvas UX practice.
6. **Planned Files to Change:**
   - `services/api/code/handlers/graph.py` (derive live agent `status` from `agent_runs` so `running` reflects real in-flight execution rather than static seed metadata)
   - `services/api/code/aiorg/nodes.py` (prefer live `agent_runs` status over static `canvas_status` in `get_agent_detail`)
   - `services/api/code/aiorg/seed.py` (seed `product-researcher` static fallback status as `succeeded` instead of `running` so idle graphs do not show a false running node)
   - `services/api/code/tests/test_graph.py` (verify `/v1/graph` reflects live `agent_runs` `running`/`succeeded` status)
   - `services/ui/code/src/index.css` (add `--status-on` / `--color-status-on` tokens and reduced-motion edge rule)
   - `services/ui/code/src/lib/graph-types.ts` (add `GraphDisplayMode`, `StatusHighlightState`, `STATUS_HIGHLIGHT_CLASS`, and `resolveStatusHighlightState`)
   - `services/ui/code/src/components/graph/graph-node.tsx` (switch card border/header styling between `NODE_KIND_CLASS` and `STATUS_HIGHLIGHT_CLASS`)
   - `services/ui/code/src/components/graph/routed-step-edge.tsx` (match arrowhead marker color to custom edge stroke color)
   - `services/ui/code/src/components/graph/org-graph.tsx` (add `top-left` `Display Mode` dropdown with session persistence, pass `displayMode` to nodes, compute Status-mode edge `animated` and `stroke` from source node state, and poll `/v1/graph` in Status mode without re-posting `/v1/seed/dogfood`)
   - `services/ui/code/src/components/graph/graph-node.stories.tsx` (add Status mode stories for Off, On, and Active nodes)

## Read also
- `docs/decisions.md`
- `docs/changes/26_12_15_agents_work/prd.md`
- `docs/changes/26_12_15_agents_work/approach.md`
- `docs/changes/26_12_15_agents_work/plan.md`
- `docs/changes/26_12_15_agents_work/notes.md`
- `docs/changes/26_12_15_agents_work/change_contract.json`
