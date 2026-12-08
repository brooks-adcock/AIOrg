# Early Architecture: Git-Like Context Store & Serverless DAG Orchestration

Early architectural draft capturing the proposed data model and execution runtime prior to formal PRD/grooming. Designed around two hard constraints:

1. **AWS serverless target** (scale-to-zero, minimal always-on infrastructure).
2. **Low POC cost** (near-$0 idle infrastructure; LLM tokens are the primary variable cost).

---

## 1. High-Level Topology

```
External Sources (Gong, Google Calls, Salesforce, Jira)
        │  (webhooks / scheduled sync Lambdas)
        ▼
┌────────────────────────────────────────────────────────┐
│  Control Plane & Context Store                         │
│  - Aurora PostgreSQL Serverless v2 (MinCapacity = 0)   │
│    * Git-like commit graph, branch refs, DAG config    │
│    * Run queue / dirty state + pgvector leaf index     │
│  - S3 (immutable content-addressed blobs)              │
└───────────────────────────┬────────────────────────────┘
                            │ commit event / due run
                            ▼
┌────────────────────────────────────────────────────────┐
│  Serverless Orchestration                              │
│  - SQS + EventBridge Scheduler (debounce / dispatch)   │
│  - AWS Lambda workers (agent execution, <= 15m)        │
│  - AWS Step Functions Standard (optional human gates)  │
└────────────────────────────────────────────────────────┘
```

### Local Dev Parity
- **Database:** `postgres:17` in `services/db` with the same SQL schema (`pgvector` enabled).
- **Blobs:** Local filesystem or MinIO behind a tiny `BlobStore` interface (`put(hash, bytes)`, `get(hash)`).
- **Execution:** Same worker handler code invoked by a lightweight Postgres polling loop in `services/api`, rather than requiring AWS deployment or LocalStack to iterate.

---

## 2. Git-Like Data Store

Git semantics are implemented in Postgres + S3 rather than literal Git repositories.

### Core Tables

#### `blobs`
Immutable, content-addressed payloads. Small payloads can live inline or in S3; larger transcripts/documents live in S3 keyed by `<tenant_id>/<sha256>`.
- `tenant_id` (uuid)
- `sha256` (text, PK with `tenant_id`)
- `content_type` (text — e.g., `text/markdown`, `application/json`, `text/plain`)
- `byte_size` (bigint)
- `storage_uri` (text — S3 key or inline reference)
- `created_at` (timestamptz)

#### `contexts`
Logical, persistent knowledge nodes in a tenant's org graph (both raw leaf collections and distilled documents).
- `id` (uuid, PK)
- `tenant_id` (uuid)
- `slug` (text, unique per tenant — e.g., `raw/prospect-calls`, `research/product-gaps`, `product/prd-billing`)
- `kind` (text — `corpus` | `document`)
- `title` (text)
- `metadata` (jsonb)
- `created_at` (timestamptz)

#### `branches`
Named timelines per tenant (`main` by default, plus experimental/planning branches).
- `id` (uuid, PK)
- `tenant_id` (uuid)
- `name` (text, unique per tenant)
- `base_branch_id` (uuid, nullable)
- `created_at` (timestamptz)

#### `commits`
Append-only history capturing both **context lineage** and **causal DAG lineage**.
- `id` (uuid, PK)
- `tenant_id` (uuid)
- `branch_id` (uuid)
- `context_id` (uuid)
- `blob_sha256` (text, FK -> `blobs`)
- `parent_commit_ids` (uuid[]) — previous version(s) of *this* context (version history / merges)
- `source_commit_ids` (uuid[]) — exact upstream context commits read to produce this commit (causal provenance / blame / replay)
- `actor_type` (text — `agent` | `human` | `connector`)
- `actor_id` (text)
- `agent_version_id` (uuid, nullable, FK -> `agent_versions`)
- `run_id` (uuid, nullable, FK -> `agent_runs`)
- `citations` (jsonb — structured references back to source chunks/commits/quotes)
- `summary` (text — commit message / change summary)
- `created_at` (timestamptz)

#### `branch_refs`
Mutable head pointers (`(tenant_id, branch_id, context_id) -> head_commit_id`). Copy-on-write branching copies only ref pointers (or resolves via `base_branch_id` fallback), never blobs.
- `tenant_id` (uuid)
- `branch_id` (uuid)
- `context_id` (uuid)
- `head_commit_id` (uuid, FK -> `commits`)
- `updated_at` (timestamptz)

#### `agents` & `agent_versions`
Versioned DAG configuration so replaying a historical commit uses the exact prompt, model, and edges active at that time.
- `agents`: `(id, tenant_id, slug, name, department, active_version_id)`
- `agent_versions`:
  - `id` (uuid, PK)
  - `agent_id` (uuid)
  - `version` (int)
  - `prompt` (text)
  - `model` (text)
  - `destination_context_id` (uuid)
  - `trigger_policy` (jsonb — `mode: on_commit | debounced | scheduled | manual`, `debounce_seconds`, `fan_in_mode: any | all`, `require_approval: bool`)
  - `created_at` (timestamptz)
- `agent_version_sources`: `(agent_version_id, source_context_id, access_mode: full_doc | retrieval)`

### Leaf Corpus Search (`corpus_chunks`)
Only raw leaf contexts (`kind = 'corpus'`, e.g., call transcripts) are chunked and embedded. Intermediate and downstream distilled contexts (`kind = 'document'`) are read as whole versioned documents.
- `id` (uuid, PK)
- `tenant_id` (uuid)
- `context_id` (uuid)
- `commit_id` (uuid)
- `chunk_index` (int)
- `content` (text)
- `tsv` (tsvector — generated for BM25/FTS)
- `embedding` (vector — `pgvector`)
- `metadata` (jsonb — call type, customer/account, date, speaker)

### ACID Commit Invariant
A single Postgres transaction performs:
1. Insert `blobs` row (if not already present after uploading to S3).
2. Insert `commits` row.
3. Upsert `branch_refs` head pointer (optimistic concurrency check on expected `parent_commit_id`).
4. Mark downstream dependent agents dirty in `agent_runs` (or write outbox event).

This eliminates split-brain between persisted context state and DAG triggers.

---

## 3. Processing Orchestration

### Execution Loop
1. **Commit lands** on `(branch_id, context_id)` -> transaction looks up all active `agent_versions` subscribed to `context_id`.
2. **Schedule / Coalesce (`agent_runs`):**
   - For each dependent agent, upsert a `pending` run with `run_after = now() + debounce_seconds`.
   - If another upstream commit arrives before `run_after`, coalesce into the same `pending` run and push/cap `run_after` (prevents cascading LLM storms when many transcripts arrive together).
   - If an agent is currently `running` when a new upstream commit lands, let the in-flight run finish cleanly against its pinned inputs and queue a single follow-up `pending` run.
3. **Dispatch:**
   - Due `pending` runs are dispatched to **SQS** (either via EventBridge Scheduler for exact delayed windows or a lightweight scheduled Lambda dispatcher).
   - **Idempotency key:** `hash(tenant_id, branch_id, agent_version_id, sorted source_commit_ids)`. If an identical run already committed, skip.
4. **Execute (AWS Lambda worker):**
   - Pin current `head_commit_id` for every source context at run start.
   - Load full documents for distilled source contexts (and/or run `pgvector` + FTS retrieval for `corpus` source contexts), plus the destination context's current head (so the agent updates/refines rather than rewriting blindly).
   - Call LLM with structured output (new content + citations + commit summary).
   - Record token usage and cost against per-tenant budgets/caps.
5. **Approval Gate (optional):**
   - If `require_approval = true`, pause via **AWS Step Functions Standard** task token (or write to a staging/proposal branch) until a human approves or edits; $0 compute cost while paused.
6. **Commit & Cascade:**
   - Write new blob to S3 and commit to Postgres with `source_commit_ids` pinned to the exact inputs read.
   - Commit automatically marks the next layer of downstream agents dirty, continuing down the DAG.

### Guardrails
- **Cycle prevention:** Validate DAG acyclicity on every `agent_version` save.
- **Per-tenant concurrency & token budgets:** Enforce max concurrent runs and daily/monthly token ceilings per tenant before invoking LLMs.
- **No-op detection:** If an agent determines new upstream signals do not warrant changing its destination context (or blob hash is unchanged), skip emitting a downstream cascade.

---

## 4. AWS Serverless Cost Hygiene (POC)

- **Aurora Serverless v2 (`MinCapacity = 0` ACUs, PG 17.4+):** $0 compute while paused (5-min idle timeout); pay only storage + active ACU-seconds.
- **Avoid VPC / NAT Gateway / RDS Proxy during POC:** Connect Lambdas to Aurora via **RDS Data API** (HTTPS) so Lambdas run outside a VPC with direct outbound internet access to LLM APIs at $0 networking overhead. *(Optional alternative for earliest prototype: Neon free tier, then cut over to Aurora with zero schema change.)*
- **No OpenSearch Serverless:** Avoids ~$350/mo minimum floor; `pgvector` + Postgres FTS covers leaf transcript search.
- **SQS + Lambda + Step Functions Standard:** Well within AWS free tier at POC volume; scales to zero when idle.
- **Primary cost control:** Debounce windows + no-op skipping + per-tenant LLM token caps.
