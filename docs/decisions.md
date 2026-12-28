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

Decision: Mount an in-process **AIOrg MCP Server** on stateless **Streamable HTTP** (`/mcp` in `services/api`) with MCP tools calling shared `aiorg/*.py` domain functions directly, and route in-app chat tool execution through the same dispatcher—not internal HTTP loopback to `/v1/*`.
Background/Problem: External MCP clients and the SPA chatbot both need auth-scoped product reads/writes without duplicating RBAC, lineage, and commit rules across separate services or handler-only code paths.
Decision Reason: One Python domain layer keeps REST (`/v1/*`) and MCP bitwise consistent; moving handler-only assembly (e.g. graph) into `aiorg/` avoids drift. Stateless Streamable HTTP matches remote MCP clients while staying compatible with API Gateway/Lambda deployment.

Decision: Standardize MCP and chat on a **12-tool composable catalog**: six read/query tools (`get_org_graph`, `search_contexts`, `get_context`, `get_agent`, `query_crm`, `get_report`) and six write/governance tools (`mutate_context`, `mutate_agent`, `mutate_crm`, `manage_flags`, `manage_access`, `manage_secrets`).
Background/Problem: Coarse one-off tools (e.g. per-report endpoints) explode schema surface area; overly generic CRUD leaks storage shape and bypasses SME/commit guardrails.
Decision Reason: Twelve composable primitives cover multi-hop org questions and authorized product actions with stable names for OAuth clients, OpenAPI, and the in-app assistant; write tools map to existing versioned commit, flags, RBAC, and secrets flows.

Decision: Bake **template-backed SME guidance** and a **5-tier anti-practice gate** into `mutate_agent` and `mutate_context`: every response returns `advice` and `assessment` (`solid` | `good` | `neutral` | `worried` | `terrified`); `worried`/`terrified` holds an uncommitted `draft` unless `force: true`.
Background/Problem: Agent and context edits need human enablement without silently committing anti-patterns that downstream DAG nodes would amplify.
Decision Reason: Reusing `node_templates` and AIOrg SME rules inside the tool layer gives consistent advisory text for MCP, REST-backed flows, and chat `ui_cards`; deterministic `POST /v1/chat/threads/{id}/confirm-draft` can replay the exact staged tool call with `force: true` without LLM reinterpretation.

Decision: Expose **Tier 2 OAuth 2.1 + PKCE** auto-discovery (`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, `/v1/oauth/register`, `/v1/oauth/authorize`, `/v1/oauth/token` with `authorization_code` + `refresh_token`, PKCE `S256`) and **Personal API Keys** (`aiorg_pat_…`) for both `/v1/*` and `/mcp`, with tenant **`mcp_policy`** and **`api_policy`** each `disabled | read_only | read_write`.
Background/Problem: External MCP hosts (Cursor, Claude Desktop, etc.) expect standards-based login—not manual secret paste—and orgs need org-wide disable/read-only ceilings plus first-party REST access for scripts and integrations.
Decision Reason: OAuth grants (`aiorg_mcp_…`) and PATs share `AuthContext` (`auth_channel`, `token_scope`); tenant policy clamps or forbids access; `read_only` rejects mutating REST methods while `/mcp` enforces per-tool; CORS exposes `WWW-Authenticate` and `Mcp-Session-Id` for browser discovery.

Decision: Reorganize **Users & Access** as a **3-tab surface visible to all users** (`Groups & Permissions` | `MCP Access` | `API & Docs`), role-scoped by `is_admin`, with MCP Connect Card + OAuth consent, PAT management, **native shadcn OpenAPI explorer** from `/openapi.json`, and admin org-wide grant/key audit.
Background/Problem: MCP and API access were implicit or admin-only; users could not self-serve connection, and operators lacked tenant policy knobs in-product.
Decision Reason: One left-nav home mirrors how customers govern people, external AI clients, and programmatic access; embedding OpenAPI in-tab avoids extra npm dependencies while keeping `/docs` available for power users.

Decision: Render the in-app chatbot as a **persistent docked right sidebar** (`ChatSidebar` in `AppShell`, header toggle + `⌘J`) backed by **`chat_threads` / `chat_messages`**, a typed stream (`thinking_delta`, tool events, `ui_card`, `usage_snapshot`), auto-collapsing thinking/tool disclosures, **≥ 80% context saturation** handoff to **Start New Chat** with `@`-referenced thread carryover, and **`usage_events`** metering (`source_type = 'chat_turn'`).
Background/Problem: Operators need a command surface beside the graph that executes the same authorized actions as MCP, reflects live UI selection, and bills like other LLM usage without modal overlap with node configuration.
Decision Reason: Docking shrinks `<main>` instead of obscuring the canvas; persisting threads enables cross-session work; saturation and `@`-reference prevent unbounded context; ledger rows align chat with existing billing architecture.

Decision: When **`NodeDrawer` and `ChatSidebar` are both open**, render the drawer **non-modally** (no sheet overlay, non-trapping focus) immediately left of the chat column; apply chat **`ui_effects`** (`invalidate_keys`, `navigate`) to TanStack Query and open drawers so tool mutations refresh live UI.
Background/Problem: Modal drawers and a full-screen chat overlay force context switching between inspecting a node and running multi-step tool-assisted edits.
Decision Reason: Side-by-side panels match Cursor-style workflows; `ui_effects` tie MCP/chat mutations back to the SPA without requiring the user to manually refresh or re-open entities.

Decision: Record MCP tool invocations and chat turns in **`usage_events`** with `source_type = 'mcp_tool'` and `source_type = 'chat_turn'` respectively (alongside existing `agent_run`, `agent_session`, and `embedding` sources).
Background/Problem: Product MCP and the in-app assistant consume LLM and retrieval capacity that must appear on the same tenant billing ledger as graph agent runs.
Decision Reason: Extending the single append-only ledger keeps Usage & Billing one source of truth without a parallel metering pipeline.

Decision: Implement **Pattern 1 — Two-Tier Hybrid** supervision for **`Agent Supervisor`** (`specialist.agent_supervisor`): Tier A synchronous 0-token hooks upsert and auto-address `[SME …]` flags on `worried`/`terrified` vs. clean SME commits and `[Runtime]` flags on `failed`/`blocked_upstream` vs. recovery `succeeded`; Tier B reactive and manual specialist runs perform omniscient LLM audits over watched contexts, guidance, CRM, graph nodes, and open flags.
Background/Problem: Management needs timely red flags for bad commits, runtime failures, churn, guidance drift, and governance gaps without paying LLM cost on every deterministic gate or running the supervisor redundantly on every graph mutation.
Decision Reason: Tier A gives immediate, deduplicated flags at commit and run boundaries; Tier B concentrates semantic judgment in coalesced worker execution while sharing one SME flagging path for MCP and REST.

Decision: Keep **`Agent Supervisor`** as a **non-deletable singleton** in **Operations** with **zero canvas edges** (`source_keys = []`), reject explicit wiring and delete across REST/MCP/UI, and wire the left-nav **Red Flags** page with a live supervisor status, control, and token-burn header above the org-wide flags list.
Background/Problem: Spaghetti edges from every watched context into one supervisor misrepresent omniscient scope, invite accidental deletion, and left operators without a dedicated triage surface.
Decision Reason: Edge-free placement signals implicit org-wide watch; API and `NodeDrawer` guardrails enforce the singleton; `RedFlagsView` centralizes triage and supervision telemetry from `GET /v1/flags`.

Decision: Classify **`Agent Supervisor`** Tier B LLM usage in **`usage_events`** with `source_type = 'agent_run'`, supervisor `agent_id` / `agent_version_id`, and `metadata.category = 'supervision'` (plus `agent_slug = 'agent-supervisor'`) without schema migration.
Background/Problem: Supervision token burn must be visible to operators and separable from customer agent work on the billing ledger.
Decision Reason: Reusing the existing agent-run ledger row shape enables cumulative supervision totals on the Red Flags page and a future dedicated Usage & Billing line item.

Decision: **Wave-settled coalescing** for reactive **`Agent Supervisor`** enqueue: fire immediately when a commit has no downstream reactive wave and no other `pending`/`running` runs; when a DAG wave is active, enqueue a single coalesced supervisor run once the last `llm` run in that wave finishes.
Background/Problem: Enqueueing the supervisor on every commit would run it mid-wave (zero dependency edges) and re-trigger on every downstream wave commit.
Decision Reason: One audit after wave settlement matches operator intent, avoids duplicate LLM spend, and prevents supervisor output from racing incomplete downstream LLM commits.

Decision: Holistic **AIOrg Token** currency (`10,000 AIOrg Tokens = $1.00`) with a single `tenants.token_balance`, materialized `provider_base_costs`, and one cost+ margin hierarchy `coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)`.
Background/Problem: Partial `usage_events`, hardcoded LLM pricing, and non-LLM spend (Tavus video, document commits/storage, Lambda compute) were not unified into customer-visible burn or enforceable allowances.
Decision Reason: One token balance and ledger (`usage_events` + `billing_ledger_entries`) covers every meter; vendor unit rates live in Postgres for sync/backoffice edit; cost+ margin avoids category sell-price tables while preserving per-tenant overrides.

Decision: Zero-PCI Stripe integration via direct `httpx` REST and `hmac` webhooks — Hosted Checkout (SaaS tax code `txcd_10103001`), Billing Portal, post-commit fault-isolated off-session auto-reload invoicing (`db.after_commit`), and multi-key ledger deduplication (`stripe_event_id`, `stripe_invoice_id`, `stripe_checkout_session_id`).
Background/Problem: Customers need buy-ahead token packs and saved cards without card data touching AIOrg infrastructure; synchronous checkout confirmation and webhook delivery must never double-credit, and external payment HTTP calls must not hold tenant row locks or fire on rolled-back transactions.
Decision Reason: Stripe-hosted flows keep PCI scope off-platform; unique partial indexes on all Stripe correlation ids make credits idempotent; running auto-reload strictly after `conn.commit()` in a fresh connection isolates failures and avoids holding `FOR UPDATE` locks during network I/O.

Decision: Standalone Ception Labs **`services/backoffice`** SPA (`:3002` / `backoffice.aiorg.ceptionlabs.ai`) with `/v1/backoffice/*`, disjoint staff auth (`require_backoffice_staff`), `SECURITY DEFINER` cross-tenant helpers, mandatory `reason` audit log, and §9.5 tenant purge lifecycle.
Background/Problem: Ception Labs needs an internal control plane for P&L, AWS cost telemetry, rates/margins, and tenant lifecycle without colliding with customer admin surfaces or bypassing tenant RLS for normal users.
Decision Reason: Separate origin + JWT audience, staff allowlist, and audited `SECURITY DEFINER` mutations deliver cross-tenant ops while `app_user` RLS stays intact; flag/restore/purge reuses `docs/devops_plan.md` §9.5 with S3/vault cleanup and an idempotent `purged` tombstone.

Decision: Map each customer tenant 1:1 to an **Auth0 Organization** via `tenants.auth0_org_id`, with RS256 JWT verification (`Auth0IdentityProvider.resolve`) resolving `org_id` → tenant through `resolve_tenant_by_auth0_org_id`.
Background/Problem: Production requires Universal Login, Organization invitations, and Enterprise SSO without a parallel identity store or weakening tenant isolation on `/v1/*`.
Decision Reason: Auth0 owns authentication and org membership; Postgres RLS stays keyed off resolved `tenant_id`; missing/unknown/inactive orgs fail closed with `403`; one-time `scripts/setup_auth0.py` plus `aiorg/auth0_mgmt.py` provision apps, APIs, Post-Login claims, and org lifecycle.

Decision: **Early Access** provisions customer tenants from Backoffice (`POST /v1/backoffice/tenants`) with **`allow_self_signup = false` by default** and a platform-configurable **`default_starter_tokens`** (`1,000,000` AIOrg Tokens = `$100.00`) applied via `grant_tenant_starter_tokens` after starter graph seeding; post-EA self-signup is a Backoffice toggle (`PATCH /v1/backoffice/signup-settings`) gating `POST /v1/onboarding/tenant`.
Background/Problem: EA customers must not self-register until product readiness; starter credit must be consistent, auditable, and free of bootstrap seed usage debits.
Decision Reason: `platform_billing_settings` holds both knobs; Auth0 `disable_signup` / SPA `organization_usage` sync on toggle; starter credit is a single `seed_grant` ledger row after `materialize_starter_graph` wipes bootstrap usage.

Decision: Seed new tenants from declarative **starter graph blueprints** (`aiorg/blueprints/b2b_saas_default.json`, `materialize_starter_graph` / `seed_tenant_starter_graph`): clean topology (empty collections, only `agent-supervisor` enabled), distinct from full `seed_dogfood()` sample data; restrict `POST /v1/seed/dogfood` to the `dogfood` tenant.
Background/Problem: Hardcoded starter topology in `seed.py` coupled dogfood fixtures to customer onboarding and caused non-dogfood canvases to auto-call dogfood seed endpoints.
Decision Reason: Versioned JSON blueprints support `blueprint_slug` on Backoffice and self-serve onboarding; dogfood retains rich fixtures for internal dogfooding only.

Decision: Enforce **last-tenant-admin lockout protection** on user removal and admin-group mutations, and on member removal **cascade credential revocation** (`mcp_oauth_grants` + `api_keys` `revoked_at`) for that user in the tenant.
Background/Problem: Accidental removal of the sole admin bricks tenant governance; removed users could keep MCP/PAT access until token expiry.
Decision Reason: Server-side counts on `is_tenant_admin` groups return `400` before destructive changes; revocation is immediate and scoped per tenant.

Decision: Tenant admins manage **self-service Enterprise SSO** via `/v1/rbac/sso-connections` (Auth0 Organization Connections + optional self-service `ticket_url`), with **`rbac_groups.idp_group_name`** driving IdP `groups` claim reconciliation into `rbac_group_members` on login (manual groups with null `idp_group_name` unchanged).
Background/Problem: Enterprise customers need SAML/OIDC without Ception Labs operating their IdP consoles; AIOrg groups must stay tenant-defined while optionally mirroring IdP membership.
Decision Reason: Auth0 Connections handle protocol setup; Postgres mappings keep resource RBAC in AIOrg; empty-string `idp_group_name` is normalized to `NULL` to avoid clobbering manual membership.



