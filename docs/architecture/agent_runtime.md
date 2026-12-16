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
- **Retries & Diagnostics:** Transient/LLM errors retry up to `MAX_RUN_ATTEMPTS = 3` (re-enqueuing the run as `pending` with backoff when no newer pending run exists). `GET /v1/agents/{agent_id}` exposes `attempt_count`, human-readable `status_message` (running activity, completion summary, or stop reason), and `error_message` for the drawer's `Status` tab.
- **Manual Run, Stop & Disable Cancellation:**
  - `POST /v1/agents/{agent_id}/run` (requires `edit`) enqueues an immediate `pending` run (`trigger_reason = 'manual'`).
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
