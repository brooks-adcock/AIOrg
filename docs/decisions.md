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
Decision Reason: Unifying LLM and Python executors under `agents`/`agent_versions` with nullable `output_context_id`, `connector_connections.secret_ref`, and `external_object_links` lets all nodes share one canvas, queue, and lineage model.

Decision: Use React/Vite static SPA (S3 + CloudFront), Python Lambda/SQS/EventBridge, Aurora PostgreSQL 17 Serverless v2 (`MinCapacity=0`), MinIO locally, and AWS CDK (Python) in `devops/prod/`.
Background/Problem: Target deployment is modular AWS serverless with near-$0 idle POC cost and strong local dev parity.
Decision Reason: Static SPA avoids a redundant Node SSR runtime alongside the Python backend; Aurora Serverless v2 with Data API avoids NAT Gateway/RDS Proxy fixed floors; MinIO gives exact `boto3` S3 parity locally; CDK Python keeps IaC in the same language as the backend and connectors.

Decision: Build the UI on Tailwind v4 + shadcn/ui (Radix) + `@xyflow/react` for the graph canvas, with `next-themes` (dark-first), TanStack Query, and lucide icons. All color/size comes from design tokens in `src/index.css`; a `scripts/check-tokens.mjs` guardrail (wired into `npm run lint`) bans raw hex and arbitrary Tailwind values. Full guide in `docs/architecture/ui_framework.md`.
Background/Problem: Cursor does most UI work and is weak at it, so foundations must constrain it toward on-system output. Next.js "looks better" only because of the Tailwind + shadcn stack it ships with, all of which runs in our React/Vite SPA unchanged.
Decision Reason: shadcn vendors components into the repo as editable examples Cursor can pattern-match; a locked token vocabulary plus a lint that forbids literals removes the degrees of freedom where agent UI regresses to grey-box defaults. Domain tokens (`--node-*`, `--status-*`) mirror the data model so the canvas has named colors, never ad-hoc ones. Do not reintroduce ESLint (the repo uses oxlint) or `baseUrl` (removed in TS7).
