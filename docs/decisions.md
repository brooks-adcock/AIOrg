Decision: Implement git-like history as append-only Postgres versions and causal lineage without literal Git repositories or branching/merging.
Background/Problem: We want time-travel, diffs, provenance ("blame"), and replayable reasoning without operational overhead or reinventing Git.
Decision Reason: Three relational tables (`contexts`, `context_versions`, `version_sources`) give full time-travel and causal replay while avoiding multi-tenant Git ops and branch/merge complexity.

Decision: Model contexts as right-sized whole documents (and collections of documents) stored as `zstd`-compressed full snapshots in S3, without section-block CAS.
Background/Problem: Contexts receive frequent updates and need efficient storage plus clear agent ownership.
Decision Reason: Separate concerns become separate contexts, keeping documents small enough that compressed S3 snapshots cost pennies and offer O(1) reads; `storage_mode` allows transparent delta compaction later if ever needed.

Decision: Use auto-publish with human review/revert and glitch-free "update is coming" DAG wave propagation.
Background/Problem: Multi-source agents in diamond DAGs (`A -> B, C -> D`) must not trigger prematurely or stall on unrelated quiet branches, and human oversight should not block autonomous ops.
Decision Reason: Marking the transitive downstream wave `pending` on commit and running only when direct ancestors are clean eliminates diamond glitches and short-circuits no-ops; human edits/reverts append normal versions while prompt tuning stays orthogonal via `agent_versions`.

Decision: Support built-in and custom Python connectors as first-class DAG nodes (`executor_kind = 'python_connector'`) alongside LLM agents.
Background/Problem: Inbound (Gong) and outbound (Salesforce/Jira) syncs are non-LLM transforms that participate in the same operational graph.
Decision Reason: Unifying LLM and Python executors under `agents`/`agent_versions` with `agent_version_sources`, `agent_version_outputs`, `connector_connections.secret_ref`, and `external_object_links` lets all nodes share one canvas, queue, and lineage model.

Decision: Use React/Vite static SPA (S3 + CloudFront), Python Lambda/SQS/EventBridge, Aurora PostgreSQL 17 Serverless v2 (`MinCapacity=0`), MinIO locally, and AWS CDK (Python) in `devops/prod/`.
Background/Problem: Target deployment is modular AWS serverless with near-$0 idle POC cost and strong local dev parity.
Decision Reason: Static SPA avoids a redundant Node SSR runtime alongside the Python backend; Aurora Serverless v2 with Data API avoids NAT Gateway/RDS Proxy fixed floors; MinIO gives exact `boto3` S3 parity locally; CDK Python keeps IaC in the same language as the backend and connectors.

Decision: Build the UI on Tailwind v4 + shadcn/ui (Radix) + `@xyflow/react` for the graph canvas, with `next-themes` (dark-first), TanStack Query, and lucide icons. All color/size comes from design tokens in `src/index.css`; a `scripts/check-tokens.mjs` guardrail (wired into `npm run lint`) bans raw hex and arbitrary Tailwind values. Full guide in `docs/architecture/ui_framework.md`.
Background/Problem: Cursor does most UI work and is weak at it, so foundations must constrain it toward on-system output. Next.js "looks better" only because of the Tailwind + shadcn stack it ships with, all of which runs in our React/Vite SPA unchanged.
Decision Reason: shadcn vendors components into the repo as editable examples Cursor can pattern-match; a locked token vocabulary plus a lint that forbids literals removes the degrees of freedom where agent UI regresses to grey-box defaults. Domain tokens (`--node-*`, `--status-*`) mirror the data model so the canvas has named colors, never ad-hoc ones. Do not reintroduce ESLint (the repo uses oxlint) or `baseUrl` (removed in TS7).

Decision: Support interactive specialist agents via `executor_kind = 'specialist'` with shared `agent_surfaces`, `agent_sessions`, and append-only `usage_events`; first instance is Tavus Inbound SDR with A/B variants in one node config. Reserve `executor_kind = 'custom'` for future customer-built agents.
Background/Problem: Some virtual employees are live, externally triggered surfaces (embed + WebRTC), not batch transforms, and tenant billing must cover LLM tokens and provider meters like video seconds.
Decision Reason: Extending the unified `agents` model keeps one canvas/lineage/queue story; surfaces keep provider secrets off the browser; sessions pin version + variant + upstream commits for provenance; `usage_events` is the single ledger while `UsageMeter.check_allowance` can stay stubbed until billing is real. A/B lives inside `agent_versions.config.variants` so methodology/prompt experiments do not duplicate nodes. The `specialist` kind names platform-authored handlers (e.g. `specialist.tavus_sdr`); `custom` stays free for tenant-defined executors later.

Decision: Use FastAPI (ASGI via uvicorn locally; Mangum/API Gateway Lambda in AWS) for `services/api`, not Tornado.
Background/Problem: The control plane must serve typed JSON APIs, CORS for the UI/website embeds, and deploy to API Gateway → Lambda without owning a long-lived HTTP server process.
Decision Reason: FastAPI maps cleanly to ASGI/Lambda adapters, gives Pydantic validation and OpenAPI for agent configs/embed payloads, and matches the serverless topology in `docs/architecture/infrastructure.md`. Tornado's process-owned IOLoop does not.

Decision: Introduce a single FastAPI `get_auth_context` dependency (`AUTH_MODE=dev_bypass` locally; Auth0 JWKS later) and enforce Postgres RLS via `app_user`, with narrow `SECURITY DEFINER` lookups for embed keys and webhook session correlation.
Background/Problem: Control-plane routes need tenant identity without Auth0 slowing iteration, while embed/webhook callers are unauthenticated and must still set `app.current_tenant_id` under RLS.
Decision Reason: One dependency seam avoids route rewrites when Auth0 lands; `dev_bypass` is fail-closed in `APP_ENV=prod`; SECURITY DEFINER resolvers keep runtime queries on `app_user` so RLS is real from day one without granting broad anon table access.

Decision: Introduce **Specialist Contexts** via optional `contexts.schema_ref` (mirroring `agent_versions.handler_ref` namespacing, e.g. `specialist.crm_account`) with thin typed Postgres projection tables keyed by `context_id`.
Background/Problem: Some domains (CRM accounts/opportunities/contacts) need exact SQL filters and rollups while still using the standard blob + `context_versions` + wave-marking commit path.
Decision Reason: One ACID transaction can write the canonical versioned document and upsert a projection row; callers query Postgres for deterministic aggregates without parsing blobs or forking lineage.

Decision: Model CRM as first-class specialist contexts (`specialist.crm_*`) with **bidirectional Salesforce field ownership**: commercial fields are Salesforce-authoritative when `commercial_source = 'salesforce'` (via `external_object_links`); operational fields stay AIOrg-authoritative always.
Background/Problem: Standalone dogfood tenants must edit all fields locally, while connected tenants need inbound sync that does not clobber AIOrg relationship narrative and outbound agents that do not fight Salesforce on deal economics.
Decision Reason: Split commercial vs operational columns in projections and canonical JSON; inbound connector commits touch commercial slices only; API rejects operational patches on locked commercial fields, enabling cycle-safe sync and exact revenue-impact SQL.

Decision: Unify all canvas nodes around a shared spine (`name`, `description`, `type`, `inputs`, `outputs`, `is_enabled`, `node_flags`, and 4-level swimlane/node group RBAC `minimum | view | edit | admin`) and a single 5-tab right-hand drawer (`Configure | Status | Connections | Flags | Access`) with a near-full-viewport modal `Dialog` for expanding documents and collections.
Background/Problem: Agents, connectors, specialists, and contexts had inconsistent configuration surfaces, no place for AI supervisor or human red flags, and no group access model that scales across 40+ graph nodes.
Decision Reason: One drawer shell with shared tabs keeps `Status` (live parallel executions), `Connections`, `Flags` (with author and addressed-by tracking), and `Access` (swimlane defaults overridden by node-level rules) uniform across every node while letting `Configure` dispatch to custom handlers or kind defaults.

Decision: Consolidate `specialist` nodes to two platform flavors — **Tavus Conversation** (`inbound-sdr`, `in-app-ai-support`) and **Agent Supervisor** (read-only `Configure`) — reclassifying `competitive-researcher`, `support-agent`, `engineering-planning`, and `engineering-manager` as standard `llm` agents with `allow_internet_access` and **materialized best-practice templates** co-edited via the global chat agent.
Background/Problem: Seven starter nodes were marked `specialist` even though four are prompt-driven transforms that only needed web search (`allow_internet_access`) or stock tool-handoff presets (`Engineering Manager → Cursor/Claude`).
Decision Reason: Keeping those four as standard `llm` agents avoids bespoke UI/runtime code per role; materialized templates prefill best-practice drafts that users refine with the global chat agent and commit as a new `agent_version` only upon acceptance.

Decision: Unify every context item (`document`, `guidance`, and `collection` children) as **Structured Properties + Markdown Body**, enforce single-writer ownership on `document`/`guidance` (`guidance` has `inputs = []`), and allow multiple writers on `collection` contexts tagged with `collection_mode in ('append_only', 'keyed')`.
Background/Problem: `Transcripts`, `Stories`, and `Opportunities` appeared structurally different, and a blanket unique constraint on `agents.output_context_id` forced multi-writer collections to hide edges in `agent_versions.config`.
Decision Reason: Treating every item as typed header properties plus markdown body lets one collection navigator/editor serve event streams (`append_only`) and stateful work/CRM tables (`keyed`) alike while supporting multiple upstream writers on collections cleanly.

Decision: Replace the left-nav `Connectors` view with a `can_manage_secrets`-gated **Connection Secrets** vault (`connector_connections`) where secrets are named, scoped to a `provider` (`connector_type`), stored write-only behind `secret_ref` with a `masked_hint`, and selected via a provider-filtered dropdown in each Connector node's `Configure` tab.
Background/Problem: Listing connectors in the left nav duplicated the graph canvas while leaving credential management and rotation without a dedicated home.
Decision Reason: Separating secret vaulting (`can_manage_secrets` / tenant admin, write-only values) from connector binding (node `edit` permission, provider-scoped dropdown) lets multiple nodes share one credential (e.g. `Salesforce` and `Salesforce Pull`) without exposing secret material to node editors.

Decision: Use a polymorphic **`LlmProvider`** seam (`list_models` + `invoke` in `services/api/code/aiorg/llm.py`) backing **AWS Bedrock Converse** in production (`LLM_BACKEND=bedrock`, fail-closed when `APP_ENV=prod`), direct vendor APIs locally (`LLM_BACKEND=direct` via `AnthropicProvider` + `GeminiProvider` using Dashlane `dl://` keys), and `LocalDeterministicProvider` for offline tests, with a 4-model curated catalog (`claude-sonnet-4-6`, `claude-opus-4-6`, `gemini-2.5-pro`, `gemini-2.5-flash`; dropping `gpt-5.4`). Keep **Langfuse** for trace observability (`langfuse_trace_id`) and platform **System Prompts**, **AIOrg Postgres** (`agent_versions.prompt`, `usage_events`) for customer **Tenant Prompts** and billing, and model each agent node as a **bucket of executables** that scales to parallel **nodelets**.
Background/Problem: Local dogfooding needs real LLM execution against vendor keys without Bedrock AWS setup, while production must run exclusively on Bedrock Converse; Postgres, Langfuse, and the execution harness need crisp ownership boundaries.
Decision Reason: One `LlmProvider` interface keeps `aiorg/executor.py` and `services/worker` environment-agnostic across local `direct`, prod `bedrock`, and offline tests; keeping Tenant Prompts and `usage_events` in Postgres preserves ACID lineage and billing; treating nodelets as a scaling strategy inside `agent_runs` preserves diamond-join wave gating.

Decision: Replace flat node creation with a 3-section **Node Creation Wizard** (**Agent** [`Basic Agent`, `Specialist Agent`], **Context** [`Guidance`, `Document`, `Collection`], **Connector**) with kind-filtered templates (+ trailing Blank option), hidden auto-derived `slug`/`path`, **Pull / Push** naming across external starter nodes, and an API + UI guardrail forcing unbound `python_connector` nodes to `is_enabled = false`.
Background/Problem: The original dialog mirrored raw database tables, exposed internal `slug`/`path` fields, could not model directional external integrations cleanly, and allowed connectors to be enabled without credentials.
Decision Reason: Separating UX taxonomy from storage (`python_connector` remains in `agents`) lets deterministic Pull connectors (`Gong Pull`, `Zoom Pull`, `Salesforce Pull`) stay 1-node while MCP integrations scaffold wired 2-node `Connector + Agent` pairs (`Connector → Agent` for Pull, `Agent → Connector` for Push) and auto-open the drawer to surface unbound-secret warnings immediately.

Decision: Insert three persona **Ear** agents (`CX Ear`, `Product Ear`, `Account Ear`) and keyed **Call Notes** collections (`CX Call Notes`, `Product Call Notes`, `Account Call Notes`) between `Account & Prospect Conversations` and downstream synthesis/CRM agents.
Background/Problem: Having six downstream synthesis and CRM agents all read raw multi-topic call transcripts directly conflated verbatim signal extraction with cross-call synthesis and state updates.
Decision Reason: Persona-scoped Ears extract relevant observations with verbatim quotes into keyed per-call notes collections so downstream agents (`CX Evangelist`, `Product Researcher`, `Bug Triage`, `Account Updater`, `Opportunity Updater`, `Account Manager Assistant`, `Handoff Writer`) consume focused, role-filtered inputs.

Decision: Add a canvas **Display Mode** toggle (`Color by Node Type` for construction vs. `Color by Status` for real-time monitoring) backed by live `agent_runs` status from `GET /v1/graph`, consolidating `'off'` into `RunStatus` / `StatusBadge` (`--status-off`), alongside manual **Run now** / **Stop** controls (with disabling a node cancelling `pending`/`running` runs) and concurrent worker execution (`ThreadPoolExecutor`).
Background/Problem: Operators testing and running live DAG percolation need to see which agents are Off, On, or actively Running at a glance, trigger or cancel runs safely without committing stale outputs, and execute independent DAG branches concurrently.
Decision Reason: Reusing `--status-off`, `--status-succeeded`, and `--status-running` tokens suppresses the construction rainbow during monitoring; cooperative cancellation checks in `executor.py` and `PATCH /v1/agents/{id}` prevent stopped or disabled agents from committing partial work; a bounded worker pool lets independent branches run in parallel.



