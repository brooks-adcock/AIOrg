# Agent Runtime: Prompts, LLM Providers, Langfuse & Parallel Nodelets

How AIOrg executes agent nodes through a polymorphic **`LlmProvider`** layer, traces and manages platform prompts with **Langfuse**, separates **System Prompts** from **Tenant Prompts**, and scales execution across collection changes via parallel **nodelets**.

---

## 1. Runtime Split: Postgres vs. `LlmProvider` vs. Langfuse

| System | Responsibility | Why |
|---|---|---|
| **AIOrg Postgres** (`agent_versions`, `agent_runs`, `usage_events`) | Source of truth for **Tenant Prompts**, DAG wiring, causal lineage (`version_sources`), run queue state, and the billing ledger (`usage_events`). | Keeps time-travel, blame, RBAC, and tenant billing ACID-consistent inside Postgres under RLS. |
| **`LlmProvider` (`services/api/code/aiorg/llm.py`)** | Polymorphic LLM execution seam: `list_models()` advertises the platform-curated catalog; `invoke(request)` runs generation for worker nodelets and co-edit drafts. Selected by `LLM_BACKEND`. | One interface for local direct APIs, production Bedrock, and deterministic tests without branching executor logic on environment. |
| **Langfuse** | Observability/trace sink (`agent_runs.langfuse_trace_id` tagged with `tenant_id`, `agent_id`, `agent_version_id`) and versioned store for platform **System Prompts**. | Deep prompt/generation telemetry and platform prompt tuning without duplicating tenant `agent_versions` or `usage_events`. |

### A. Polymorphic `LlmProvider` (`LLM_BACKEND`)

`get_llm_provider()` resolves the active backend. **`APP_ENV=prod` rejects any `LLM_BACKEND` other than `bedrock`** (fail closed).

| `LLM_BACKEND` | Implementation | Use |
|---|---|---|
| **`direct`** | `DirectApiRouterProvider` composes **`AnthropicProvider`** (`claude-sonnet-4-6`, `claude-opus-4-6` via `httpx` + `ANTHROPIC_API_KEY`) and **`GeminiProvider`** (`gemini-2.5-pro`, `gemini-2.5-flash` via `httpx` + `GEMINI_API_KEY`). Each sub-provider is enabled only when its key is present (Dashlane references such as `dl://…`, resolved in memory by `devops/resolve_secrets.sh` locally). Routes `invoke()` to the provider that owns the requested model. | Local development against vendor APIs with the same canonical model IDs as production. |
| **`bedrock`** | **`BedrockConverseProvider`**: `boto3` `bedrock-runtime` **Converse** API; maps canonical IDs (`claude-sonnet-4-6`, `claude-opus-4-6`, etc.) to Bedrock model / inference-profile IDs. | Production LLM execution (IAM auth, no third-party LLM SDK sprawl). |
| **`local_deterministic`** | **`LocalDeterministicProvider`**: fixed, offline responses for fast unit tests. **Forbidden when `APP_ENV=prod`.** | CI and offline tests without network calls. |

**Curated catalog (4 models):** `claude-sonnet-4-6` (200k context), `claude-opus-4-6` (200k context), `gemini-2.5-pro` (1M context), `gemini-2.5-flash` (1M context). Each `ModelSpec` exposes `context_window_tokens` (used for chat saturation tracking), and `GET /v1/models` returns whatever subset `list_models()` exposes for the active backend and configured keys.

**Structured tool-calling & provider thinking:** `LlmRequest.tools` and multi-turn `tool_calls` / `tool` messages are encoded natively across `AnthropicProvider`, `GeminiProvider`, `BedrockConverseProvider`, and `LocalDeterministicProvider`, returning structured `LlmResponse.tool_calls`, `thinking`, and `stop_reason`. When tools or `metadata["include_thinking"]` are requested (without `output_schema`), Anthropic and Bedrock enable extended thinking (`thinking: {"type": "enabled", "budget_tokens": 4096}`, omitting `temperature` and replaying raw `thinking` / `reasoningContent` blocks across tool-use turns) and Gemini 2.5 sets `generationConfig.thinkingConfig: {"includeThoughts": True}`.

### B. Execution Lifecycle (`services/api/code/aiorg/executor.py` & `services/worker/code/main.py`)

- **Model `max_tokens` Resolution:** When `LlmRequest.max_tokens` is omitted, `AnthropicProvider` interrogates and caches per-model `max_tokens` from Anthropic `GET /v1/models`, while `GeminiProvider` and `BedrockConverseProvider` rely on provider/model defaults.
- **Immediate Usage Metering:** Token counts and cost (`usage_events`, including `unit_cost_usd`) are persisted immediately after `LlmProvider.invoke()` returns—before structured output parsing or downstream commits—so even failed parses accurately meter real spend.
- **Retries & Diagnostics:** Transient/LLM errors retry up to `MAX_RUN_ATTEMPTS = 3` (re-enqueuing the run as `pending` with backoff when no newer pending run exists). `GET /v1/agents/{agent_id}` exposes `attempt_count`, human-readable `status_message` (running activity, completion summary, or stop reason), and `error_message` for the drawer's `Status` tab. For **`Agent Supervisor`** succeeded runs with no DAG output `change_summary`, `status_message` falls back to the audit summary stored on `agent_runs.error_message` (see [`api_contract.md`](./api_contract.md) §3.2).
- **Manual Run, Stop & Disable Cancellation:**
  - `POST /v1/agents/{agent_id}/run` (requires `edit`) enqueues an immediate `pending` run (`trigger_reason = 'manual'`) for enabled `llm` agents and for **`Agent Supervisor`** (`specialist.agent_supervisor`).
  - `POST /v1/agents/{agent_id}/stop` (requires `edit`) cancels any `pending` or `running` runs on the agent (`status = 'skipped_noop'`, `error_message = 'Stopped by user'`).
  - Disabling an agent (`PATCH /v1/agents/{agent_id}` with `is_enabled: false`, or `scripts/turn_on_some.py`) likewise cancels its `pending`/`running` runs (`Stopped (node disabled)`).
  - Cooperative cancellation checks in `executor.py` before and after `LlmProvider.invoke()` ensure stopped or disabled runs never commit downstream outputs.
- **Concurrent Local Worker:** `services/worker/code/main.py` polls Postgres (`claim_ready_agent_runs` with `SKIP LOCKED`) every `WORKER_POLL_INTERVAL_SECONDS` (default `2`) and executes claimed runs concurrently in a `ThreadPoolExecutor` bounded by `WORKER_MAX_CONCURRENCY` (default `5`).

---

## 2. System Prompts vs. Tenant Prompts

AIOrg strictly separates platform-owned **System Prompts** from customer-owned **Tenant Prompts**:

1. **Tenant Prompts (`agent_versions.prompt` in Postgres):**
   - Owned and edited by the tenant in a node's `Configure` tab (seeded from materialized **Best-Practice Templates** and co-edited with the Global Chat Agent).
   - Versioned in `agent_versions` so every `context_version` commit pins the exact tenant prompt that produced it.
2. **System Prompts (Platform-owned in code / Langfuse):**
   - **System Agents:** Prompts driving platform-managed agents with no user-editable prompt surface — specifically **`Agent Supervisor`** (which inspects prompts, runs, and meetings to author Red Flags and template suggestions) and the **Global Chat Co-Editor** (which helps users draft and refine node configurations).
   - **Execution Harness:** The platform system instructions wrapped around a Tenant Prompt at runtime (enforcing the universal `Properties + Markdown Body` output contract, structured `version_citations`, and boundary rules).

At execution time via `LlmProvider.invoke()` (Bedrock Converse in prod, direct APIs locally):
- `system` = Platform Execution Harness (System Prompt) + Node Role/Schema Contract
- `messages` = Tenant Prompt (`agent_versions.prompt`) + resolved upstream Context payloads (`Properties + Markdown Body`).

---

## 3. Nodes as "Buckets of Executables" & Parallel Nodelets

A canvas node is a logical **bucket of executables** — it defines *what* work happens (prompt, model, connections, RBAC, flags), while *how many* worker executions spin up to process incoming changes is an elastic **scaling strategy** (balancing latency, concurrency, and cost).

### A. Wave Gating vs. Nodelet Parallelism
- **Wave Coalescing (`agent_runs`):** The DAG wave marker still tracks one parent `agent_runs` wave entry per node so diamond dependencies (`A -> B, C -> D`) wait cleanly until upstream buckets finish.
- **Nodelets (Parallel Execution Units):** When a node's wave run becomes `running`, the runner determines the work items in its bucket (e.g., 1 whole-context synthesis vs. \(K\) changed items in an upstream `collection`) and spins up **1 to \(N\) parallel nodelets** (bounded by node/tenant concurrency and cost policy):
  - **Serialized (`max_parallel = 1`):** One nodelet steps through changes sequentially (lowest rate-limit pressure, ordered updates).
  - **Parallel Nodelets (`max_parallel = N`):** Multiple worker invocations (SQS/Lambda in AWS, worker pool locally) execute concurrently under the same parent `agent_run` to blast through a burst of collection changes (e.g., 20 new support tickets, 15 newly ready stories, or concurrent live Tavus sessions).
- **Completion:** Once all nodelets in the bucket finish, the parent `agent_run` transitions to `succeeded` (or `skipped_noop` / `failed`), unblocking downstream wave dependents.

### B. Live `Status` Tab Readout
The node drawer's **`Status` tab** visualizes the bucket in real time:
- **Active Nodelets:** Count and live list of running nodelets (including which collection item or session each nodelet is currently processing, elapsed time, and Langfuse trace link when applicable).
- **Queue / Wave State:** Pending items waiting for an available nodelet slot, or upstream wave blockers (`blocked_upstream`).
- **Recent History:** Recent completed runs with token/duration rollups and commit links.

---

## 4. `Agent Supervisor` — Two-Tier Hybrid Supervision (`services/api/code/aiorg/supervisor/`)

The platform **`Agent Supervisor`** (`slug = agent-supervisor`, `handler_ref = specialist.agent_supervisor`) is a non-deletable operations specialist with **zero explicit graph edges**. It raises and resolves tenant-wide **Red Flags** (`node_flags` with `author_type = agent`, `author_id = agent-supervisor`) through a **Two-Tier Hybrid** design: synchronous **Tier A** hooks that spend **no LLM tokens**, and **Tier B** omniscient worker runs that invoke `LlmProvider` and meter supervision spend in `usage_events`.

The supervision package is split so worker-executed modules stay free of FastAPI and `aiorg.nodes` imports:
- `policy.py` — singleton predicates and guardrail messages (`is_supervisor_agent`, `can_manual_run_agent`, `singleton_violation_message`)
- `flags.py` — flag serialization, deduplicated upsert (`upsert_supervisor_flag`), auto-addressing, and Tier A recorders
- `scheduler.py` — `WATCHED_CONTEXT_PATHS` and wave-settled reactive enqueue (`enqueue_supervisor_for_commit_if_idle`, `enqueue_supervisor_if_wave_settled`)
- `runner.py` — snapshot builder, `execute_supervisor_run`, and deterministic structured payload handler registered on `aiorg.llm`
- `telemetry.py` (API-only) — `get_supervisor_status_summary` used by `handlers/nodes.py`

### A. Tier A — synchronous 0-token hooks (commit + run health)

Tier A runs inside the same Postgres transaction semantics as the triggering mutation or terminal run state transition. Committed-state SME assessment lives in `services/api/code/aiorg/sme.py` (`sync_agent_sme_flag`, `sync_context_sme_flag`) and is called directly from `nodes.py` after every REST and MCP/chat mutation (create, version, revert, connection update, child upsert); runtime health hooks are called from `executor.py`.

| Hook | Entry point | Behavior |
|---|---|---|
| **SME assessment flags on commit** | `sme.sync_agent_sme_flag` / `sme.sync_context_sme_flag` → `supervisor.record_sme_assessment_flag` | Evaluates the node's full committed state (prompt/content plus active connections) so unrelated edits cannot clear an open flag for another concern. When assessment is `worried` or `terrified`, upserts a deduplicated open flag on the mutated `agent_id` or `context_id` with concern `[SME {LEVEL}] {advice}` and optional `suggested_template_ref` from `matched_templates[0].template_ref`. When assessment is `solid`, `good`, or `neutral`, auto-addresses open supervisor flags on that node with concern prefix `[SME `. |
| **Runtime health flags** | `supervisor.record_run_health_flag` (includes **auto-address on success** when `status = succeeded`) | On permanent `failed`, upserts `[Runtime] Agent run failed after maximum attempts: …` on the agent. On `blocked_upstream`, upserts `[Runtime] Agent run is blocked by a failed upstream dependency.` (including agents transitioned in `executor._block_downstream_pending`). On `succeeded`, auto-addresses open `[Runtime]` supervisor flags on that agent (runtime recovery). Ignores the supervisor's own runs. |

Deduplication uses `upsert_supervisor_flag` / `auto_address_supervisor_flags`: at most one open supervisor-authored flag per target node per concern family (`lower(concern)` match, explicit `prefix_tag` such as `[SME ` / `[Runtime]`, or leading bracketed category tag such as `[Churn Risk]`).

### B. Tier B — wave-settled reactive enqueue + specialist execution

Tier B enqueues a coalesced `pending` `agent_runs` row for `agent-supervisor` (`trigger_reason = commit`, `has_direct_change = true`, `run_after = now() + debounce_seconds`) when watched organization state changes and the tenant's downstream **LLM wave is idle**.

| Trigger | Function | When it fires |
|---|---|---|
| **Commit while idle** | `enqueue_supervisor_for_commit_if_idle` (end of `commit._mark_wave`) | The committed context (or its parent collection) is **watched** (see §4.D), `has_downstream_wave` is `false`, and `tenant_has_active_non_supervisor_runs` is `false`. Requires supervisor `is_enabled = true` and `trigger_mode = reactive`. |
| **Wave settled** | `enqueue_supervisor_if_wave_settled` (end of `executor._finalize_run_supervision` after a **non-supervisor** run finishes `succeeded` / `skipped_noop` / `failed`, and after a supervisor run completes) | `tenant_has_active_non_supervisor_runs` is `false`, supervisor is enabled/reactive, and at least one `context_versions` row on a watched context (or child under a watched collection / any `node_kind = guidance`) was created **after** the watermark `coalesce(last_succeeded_supervisor_run.started_at, -infinity)` (only `status = 'succeeded'` supervisor runs advance the watermark). |
| **Manual** | `POST /v1/agents/{supervisor_id}/run` | Immediate `pending` run with `trigger_reason = manual` regardless of wave state. |

**Dispatch:** In `executor.py`, `SPECIALIST_RUNNERS` maps `handler_ref = specialist.agent_supervisor` to `supervisor.execute_supervisor_run`, which runs in three phases so no Postgres transaction or `agent_runs` row lock is held across network I/O (keeping `POST /v1/agents/{id}/stop` responsive):

1. **Phase 1 (short DB tx):** Builds a section-budgeted omniscient tenant snapshot (graph nodes, open `node_flags`, CRM accounts/opportunities, guidance, priority and other watched context heads with batched collection children) and commits the `"Auditing..."` progress message before closing the DB connection.
2. **Phase 2 (no DB connection):** Invokes `LlmProvider.invoke` with `SUPERVISOR_SYSTEM_PROMPT` and structured output schema **`SUPERVISOR_OUTPUT_SCHEMA`**:
   ```json
   {
     "summary": "string",
     "raise_flags": [
       {
         "target_type": "agent|context",
         "target_key": "<slug, path, UUID, or title>",
         "concern": "string",
         "suggested_template_ref": "string|null"
       }
     ],
     "resolve_flag_ids": ["<uuid>"]
   }
   ```
3. **Phase 3 (short DB tx):**
   - **Meters immediately** via shared `executor.record_run_llm_usage` → `usage_events` with `source_type = agent_run`, `source_id = run_id`, `agent_id = supervisor_id`, `agent_version_id` set, and `metadata = {"category": "supervision", "agent_slug": "agent-supervisor"}` for both input and output token rows.
   - Re-checks cooperative cancellation (`_check_run_still_active`), upserts flags from `raise_flags` (resolving `target_key` to canvas-visible `agent_id` / `context_id`), and addresses UUIDs in `resolve_flag_ids`.
   - Marks the run `succeeded` with audit `summary` on `agent_runs.error_message` (surfaced in UI `status_message` per §1.B).

`supervisor.runner` registers `deterministic_supervisor_payload` with `aiorg.llm.register_deterministic_structured_handler` so `LocalDeterministicProvider` (`LLM_BACKEND=local_deterministic`) returns deterministic churn/off-script/drift flags for offline tests without coupling `llm.py` to supervisor rules.

After every Tier B terminal transition, `enqueue_supervisor_if_wave_settled` may enqueue a **follow-on** supervisor run if new watched commits landed while the supervisor was running.

### C. Supervisor status telemetry (`supervisor.telemetry.get_supervisor_status_summary`)

`GET /v1/flags` includes `supervisor` assembled by `get_supervisor_status_summary` (live `status`, flag counts, `latest_run`, cumulative `usage`). Supervision billing rollups query `usage_events` where `agent_id = supervisor_id` **or** `metadata.category = supervision`. See [`api_contract.md`](./api_contract.md) §3.4.

### D. Watched context paths (`WATCHED_CONTEXT_PATHS` + guidance)

Reactive Tier B enqueue treats a commit as watched when the context's `path` is in `WATCHED_CONTEXT_PATHS`, the context has `node_kind = guidance`, or (for collection children) the parent context matches either rule.

Canonical watched **`path`** values:

| Department / domain | `path` |
|---|---|
| Raw conversations & issues | `raw/prospect-calls`, `raw/customer-issues`, `raw/meeting-transcripts` |
| Call notes | `cx/call-notes`, `product/call-notes`, `sales/call-notes` |
| CRM | `crm/accounts`, `crm/opportunities`, `crm/contacts` |
| Product & engineering | `product/prds`, `engineering/stories`, `engineering/bugs` |
| Sales enablement & motions | `sales/sdr-enablement`, `sales/ae-enablement`, `sales/closed-won-handoffs`, `sales/account-actions` |
| Guidance (any path) | all contexts with `node_kind = guidance` (e.g. Product Strategy, Pricing & Packaging, Architecture Standards) |

The supervisor does **not** rely on `agent_version_sources` / `agent_version_outputs` to these nodes; seed and guardrails keep `Agent Supervisor` at **zero explicit edges** on the operational map.
