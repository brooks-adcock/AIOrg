# Agent Runtime: Prompts, Bedrock, Langfuse & Parallel Nodelets

How AIOrg executes agent nodes using **AWS Bedrock**, traces and manages platform prompts with **Langfuse**, separates **System Prompts** from **Tenant Prompts**, and scales execution across collection changes via parallel **nodelets**.

---

## 1. Three-Way Runtime Split: Postgres vs. Bedrock vs. Langfuse

| System | Responsibility | Why |
|---|---|---|
| **AIOrg Postgres** (`agent_versions`, `agent_runs`, `usage_events`) | Source of truth for **Tenant Prompts**, DAG wiring, causal lineage (`version_sources`), run queue state, and the billing ledger (`usage_events`). | Keeps time-travel, blame, RBAC, and tenant billing ACID-consistent inside Postgres under RLS. |
| **AWS Bedrock** (`bedrock-runtime` Converse API) | Unified LLM execution engine backing the platform's curated `model` dropdown (plus native tool use for MCP connectors and `allow_internet_access`). | Single `boto3` Converse interface across model families with IAM auth and zero third-party LLM SDK sprawl. |
| **Langfuse** | Observability/trace sink (`agent_runs.langfuse_trace_id` tagged with `tenant_id`, `agent_id`, `agent_version_id`) and versioned store for platform **System Prompts**. | Deep prompt/generation telemetry and platform prompt tuning without duplicating tenant `agent_versions` or `usage_events`. |

---

## 2. System Prompts vs. Tenant Prompts

AIOrg strictly separates platform-owned **System Prompts** from customer-owned **Tenant Prompts**:

1. **Tenant Prompts (`agent_versions.prompt` in Postgres):**
   - Owned and edited by the tenant in a node's `Configure` tab (seeded from materialized **Best-Practice Templates** and co-edited with the Global Chat Agent).
   - Versioned in `agent_versions` so every `context_version` commit pins the exact tenant prompt that produced it.
2. **System Prompts (Platform-owned in code / Langfuse):**
   - **System Agents:** Prompts driving platform-managed agents with no user-editable prompt surface — specifically **`Agent Supervisor`** (which inspects prompts, runs, and meetings to author Red Flags and template suggestions) and the **Global Chat Co-Editor** (which helps users draft and refine node configurations).
   - **Execution Harness:** The platform system instructions wrapped around a Tenant Prompt at runtime (enforcing the universal `Properties + Markdown Body` output contract, structured `version_citations`, and boundary rules).

At execution time on Bedrock Converse:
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
