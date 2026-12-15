# Plan — `26_12_15_agents_work`

**Goal:** Implement polymorphic LLM providers (`AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider`, `BedrockConverseProvider`, `LocalDeterministicProvider`) and wire end-to-end worker execution, manual run triggering, and reactive starter graph percolation.

## Step 1 — Polymorphic `LlmProvider` Layer & Env Wiring
**What:** Refactor `services/api/code/aiorg/llm.py` around `LlmProvider` (`list_models` + `invoke`) with `AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider`, `BedrockConverseProvider`, and `LocalDeterministicProvider`, and wire `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, and `LLM_BACKEND` in `devops/local/.env`, `services/docker-compose.dev.yml`, and `services/worker/requirements.txt`.
**Why:** Satisfies Acceptance Checks 1, 2, and 3.
**Files:**
- `services/api/code/aiorg/llm.py` (modify)
- `services/worker/requirements.txt` (modify)
- `services/docker-compose.dev.yml` (modify)
- `devops/local/.env` (modify)
- `services/api/code/tests/test_secrets.py` (modify)
**Test criteria:** Unit tests verify `AnthropicProvider`, `GeminiProvider`, `DirectApiRouterProvider` model filtering and routing, `BedrockConverseProvider` Converse invocation, `LocalDeterministicProvider`, and prod fail-closed checks.
**Depends on:** —
**Status:** ✅

## Step 2 — Shared LLM Agent Executor & Worker Loop
**What:** Create `services/api/code/aiorg/executor.py` to resolve upstream `document`/`guidance`/`collection` sources, invoke `LlmProvider`, record `usage_events`, and commit outputs to downstream `document`, `append_only` collection, `keyed` collection, and CRM specialist contexts, and wire `services/worker/code/main.py` to call it.
**Why:** Satisfies Acceptance Check 4.
**Files:**
- `services/api/code/aiorg/executor.py` (create)
- `services/worker/code/main.py` (modify)
**Test criteria:** Executing an `agent_run` against `document`, `append_only` collection, `keyed` collection, and CRM `accounts`/`opportunities` targets commits new `context_versions` with `version_sources`, records `usage_events`, and transitions the run to `succeeded`.
**Depends on:** Step 1
**Status:** ✅

## Step 3 — Reactive Starter Graph, Manual Run Endpoint & Drawer Button
**What:** Enable reactive wave propagation on starter `llm` agents in `seed.py` (with `reset=True` support on `POST /v1/seed/dogfood`), prevent false MCP connector cycles in `recompute_agent_dependencies()`, add `POST /v1/agents/{agent_id}/run`, add the **Run now** button in `node-drawer.tsx`, and update docs and tests.
**Why:** Satisfies Acceptance Checks 5 and 6.
**Files:**
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/handlers/nodes.py` (modify)
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/handlers/embed.py` (modify)
- `services/ui/code/src/components/graph/node-drawer.tsx` (modify)
- `services/api/code/tests/test_graph.py` (modify)
- `services/api/code/tests/test_nodes.py` (modify)
- `services/api/code/tests/test_seed.py` (modify)
- `services/api/code/tests/test_llm_runtime.py` (create)
- `docs/architecture/agent_runtime.md` (modify)
- `docs/architecture/api_contract.md` (modify)
**Test criteria:** All backend `pytest` suites (including end-to-end conversation percolation across the seeded DAG) and UI `npm run lint` + `npm run build` pass.
**Depends on:** Step 2
**Status:** ✅

## Step 4 — Graph Display Mode (`Color by Node Type` / `Color by Status`) & Live Run Status
**What:** Consolidate `'off'` into `RunStatus` / `StatusBadge` (`--status-off`), move node pills (red flags, collection mode, structured, restricted, status) into a wrapping row below the title so they never collide with the header label, wire `GET /v1/graph` (and `get_agent_detail`) to derive agent status from `is_enabled` and live `agent_runs`, and add the upper-left `Display Mode` dropdown with Off (`--status-off`), On (`--status-succeeded`), and Active (`--status-running`) node/edge styling.
**Why:** Satisfies Acceptance Check 7 and `docs/changes/26_12_15_agents_work/highlighting.md`.
**Files:**
- `services/api/code/handlers/graph.py` (modify)
- `services/api/code/aiorg/nodes.py` (modify)
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/tests/test_graph.py` (modify)
- `services/ui/code/src/index.css` (modify)
- `services/ui/code/src/lib/graph-types.ts` (modify)
- `services/ui/code/src/components/graph/graph-node.tsx` (modify)
- `services/ui/code/src/components/graph/status-badge.stories.tsx` (modify)
- `services/ui/code/src/components/graph/routed-step-edge.tsx` (modify)
- `services/ui/code/src/components/graph/org-graph.tsx` (modify)
- `services/ui/code/src/components/graph/graph-node.stories.tsx` (modify)
- `services/ui/code/e2e/highlighting.spec.ts` (create)
**Test criteria:** `pytest` verifies `GET /v1/graph` reflects live `running` and terminal `agent_runs` statuses; `npm run lint` (`check-tokens.mjs` + `oxlint`) and `npm run build` pass; switching `Display Mode` between `Color by Node Type` and `Color by Status` switches nodes and outbound edges between construction and Off/On/Active monitoring treatments.
**Depends on:** Step 3
**Status:** ✅

## Step 5 — Persona Ear Agents & Keyed Call Notes Collections
**What:** Insert three reactive `llm` Ear agents (`CX Ear`, `Product Ear`, `Account Ear`) and three `keyed` Call Notes collections (`CX Call Notes`, `Product Call Notes`, `Account Call Notes`) between `Account & Prospect Conversations` and its downstream readers, rewire all six existing readers (`CX Evangelist`, `Product Researcher`, `Account Updater`, `Opportunity Updater`, `Account Manager Assistant`, `Handoff Writer`) onto their respective Call Notes collections, and wire `Product Call Notes` into `Bug Triage`.
**Why:** Separates persona-specific call observation (with verbatim supporting quotes) from downstream synthesis and CRM updates ahead of the first live Zoom percolation test.
**Files:**
- `services/api/code/aiorg/seed.py` (modify)
- `services/api/code/tests/test_graph.py` (modify)
- `services/api/code/tests/test_nodes.py` (modify)
- `services/api/code/tests/test_llm_runtime.py` (modify)
- `docs/prd/nodes.md` (modify)
**Test criteria:** Backend `pytest` verifies the new nodes, departments, `keyed` collection mode, rewired edges (old direct edges from `Account & Prospect Conversations` removed), acyclic `agent_dependencies`, clean `reset=True` wipe, and end-to-end percolation through all three Ears and Call Notes collections into downstream nodes including `Bug Triage`.
**Depends on:** Step 4
**Status:** ✅
