# Early Thoughts

Working notes from initial concept exploration. These capture the emerging product vision, core abstractions, architectural leanings, and open questions prior to a formal PRD.

## Vision

A multi-tenant SaaS platform that a company runs its entire operations on across Sales, Marketing, Product, Engineering, and Support/CX.

- **In-stack orchestration:** All context persistence, agent coordination, and history live inside our platform.
- **Connectors at the boundary:** Integrations (e.g., Gong, Google Calls, Salesforce, Jira) sync external inputs in and mirror outputs out, rather than acting as the orchestrator.
- **Pre-configured, loosely coupled:** Ships with a working starter org graph out of the box, while letting customers heavily customize roles, prompts, contexts, and dependencies.
- **Build as little as possible:** Avoid reinventing undifferentiated infrastructure; focus custom engineering on the context-graph model, versioning, and orchestration semantics.

## Core Model

1. **Ever-growing source corpus:** Raw organizational inputs (customer calls, prospect calls, internal meetings, etc.) continuously enter the system as leaf source contexts. Vector/indexed retrieval applies primarily at this raw leaf layer.
2. **Persistent contexts:** Intermediate and downstream knowledge artifacts ("contexts") are first-class, durable, versioned documents—not ephemeral chat state.
3. **Configurable agent DAG:** Virtual employees (agents) are directed transforms wired into a DAG. Each agent reads one or more source contexts, applies a prompt, and writes a destination context as a distillation of its inputs.
4. **Layered distillation:** Downstream agents consume upstream distillations rather than re-reading the full raw corpus.

### Illustrative Example

- **Leaf source contexts:** Transcripts from prospect calls, customer calls, and internal meetings.
- **Product Researcher:** Reads prospect and CX transcripts -> maintains a persistent list of product gaps, win/loss reasons, etc.
- **CX Evangelist:** Reads existing customer calls -> maintains top pain points for existing customers.
- **Product Manager:** Reads the Product Researcher and CX Evangelist contexts (without reading every call) -> identifies salient product opportunities and writes PRDs.
- **Technical Product Manager:** Reads PRDs and architecture standards -> writes implementation stories.

## Git-Like History & Provenance

**Settled direction:** Git-like history inside the product is sufficient; literal cloneable Git repositories per tenant are not required.

The platform should implement git semantics over an application store (content-addressed context versions + an append-only commit log, Postgres-backed early):

- **Commits:** Each agent (or human) write records parent versions, agent/prompt version, source context versions, resulting content/diff, citations, and timestamp.
- **Time-travel & replay:** Inspect what the organization believed at a past point in time, and replay thinking/runs from a given state.
- **Provenance ("blame"):** Trace any downstream artifact (e.g., a PRD or story) back through intermediate distillations to the underlying calls/sources.
- **Branching:** Support parallel plans or experiments without disrupting mainline operations.

## Architectural Leanings

- **Deployment & cost constraints:**
  - Target deployment is **AWS with a heavy emphasis on serverless** (scale-to-zero where possible, minimal always-on compute).
  - **Low POC cost:** Avoid fixed-floor services during early prototyping (e.g., no always-on Temporal/Hatchet clusters, no OpenSearch Serverless, no NAT Gateway/RDS Proxy if avoidable).
- **Data store:** S3 (immutable content-addressed blobs) + Aurora PostgreSQL Serverless v2 (`MinCapacity = 0` ACUs, PG 17.4+) with `pgvector` + full-text search for leaf transcripts. Local dev runs against Docker `postgres:17` + local blob storage.
- **Execution model:** Context-commit driven asset graph:
  `context version committed -> mark downstream dependents dirty -> durable job runs agent -> commit new destination context -> emit commit`
- **Orchestration runtime:** Postgres-tracked DAG/run state + **AWS SQS / EventBridge Scheduler + AWS Lambda**, adding **AWS Step Functions Standard** only for long-running / human-approved runs ($0 while paused via task tokens). Alternative: **Inngest** invoking AWS Lambdas if we prefer not to own debounce/fan-in scheduling code.
- **Why not n8n as the kernel:** Suitable at most as an edge connector; poor fit as a multi-tenant core runtime for versioned context dependencies, fan-in, selective recompute, and provenance.
- **Why not Kafka/RabbitMQ as the architecture:** Brokers handle event transport ("context committed"), not graph semantics (fan-in, dirty-node scheduling, idempotent LLM runs, human approval gates). A queue is a transport primitive, not the kernel.
- **Why not Temporal / Hatchet for POC:** Require always-on orchestration compute or commercial minimums, conflicting with serverless scale-to-zero and low POC cost.

## Market Context

Existing tools cover fragments of this space:
- **Orchestration DAGs** (LangGraph, LlamaIndex Workflows, n8n) handle execution flows, but treat contexts as ephemeral state rather than durable, versioned, role-owned nodes.
- **Memory / knowledge graphs** (Cognee, Graphiti/Zep, Mem0) ingest growing corpora, but do not model configurable multi-role distillation DAGs.
- **Transcript / feedback & workspace tools** (Enterpret, Dovetail, Dust) synthesize customer calls and support triggered agents, but do not provide a unified, loosely coupled, replayable company-ops graph across all functions.

The differentiation is the **first-class versioned context graph + loosely coupled cross-functional agent DAG** with replayable history.

## Open Questions

- **Starter org graph:** Which default contexts, virtual employees, and edges ship in the initial template across Sales, Marketing, Product, Engineering, and Support/CX?
- **Scheduling layer:** Pure AWS-native (Postgres dirty queue + SQS/EventBridge + Lambda + Step Functions) vs. Inngest over AWS Lambda.
- **Trigger & recompute policies:** Per-event vs. batched/scheduled vs. manual approval gates along the DAG, and how fan-in ("wait until multiple upstream contexts commit") behaves.
- **Connector scope:** Initial v1 connectors and which external systems are read-only sources vs. bidirectional sync targets.
- **Leaf corpus chunking & retrieval:** Chunking, metadata filtering (account, call type, date), and hybrid `pgvector` + full-text search design for raw transcripts.
- **Early architectural drafts:** See `docs/architecture/early_architecture.md`, `docs/architecture/data_architecture.md`, and `docs/architecture/infrastructure.md`.
