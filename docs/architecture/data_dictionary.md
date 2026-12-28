# Data Dictionary

Authoritative table-and-column reference for AIOrg's PostgreSQL 17 (`pgvector`) + S3 data model. Pairs with [`data_model.mmd`](./data_model.mmd) and [`data_architecture.md`](./data_architecture.md).

## Global Conventions

- **Primary Keys:** App-generated time-ordered **UUIDv7** (`uuid`), except composite natural keys (`blobs`, `version_sources`, `agent_dependencies`, `rbac_group_members`, `rbac_swimlane_permissions`, `graph_node_positions`, `graph_edge_routes`), 1:1 context projections (`crm_accounts`, `crm_opportunities`, `crm_contacts`), and global template slugs (`node_templates`).
- **Row-Level Security (RLS):** Every table with a `tenant_id` column enforces `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` via `tenant_isolation_policy` (`tenant_id = (select current_setting('app.current_tenant_id', true)::uuid)`). `tenants` and `node_templates` are global tables.
- **Timestamps:** All timestamps are `timestamptz` (`UTC`), defaulting to `now()`.

---

## 1. Tenants & Content-Addressed Blobs

### `tenants`

Root multi-tenant organization boundary and concurrency/budget envelope.

- **RLS:** Global table (no `tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 tenant identifier. |
| `slug` | `text` | `NOT NULL` | `UNIQUE` | URL/CLI-safe tenant handle (e.g. `dogfood`). |
| `name` | `text` | `NOT NULL` | | Display name of the tenant organization. |
| `monthly_token_budget` | `bigint` | `NULL` | | Optional monthly **AIOrg Token** burn cap; `NULL` = unlimited. Enforced with `token_balance` by `UsageMeter.check_allowance`. |
| `max_concurrent_runs` | `integer` | `NOT NULL DEFAULT 5` | `CHECK (max_concurrent_runs > 0)` | Maximum simultaneous `running` rows in `agent_runs` for this tenant. |
| `mcp_policy` | `text` | `NOT NULL DEFAULT 'read_write'` | `CHECK (mcp_policy IN ('disabled', 'read_only', 'read_write'))` | Org ceiling for MCP OAuth scopes (migration `010`). |
| `api_policy` | `text` | `NOT NULL DEFAULT 'read_write'` | `CHECK (api_policy IN ('disabled', 'read_only', 'read_write'))` | Org ceiling for Personal API Keys (migration `010`). |
| `token_balance` | `numeric(18, 2)` | `NOT NULL DEFAULT 0` | | Sole prepaid **AIOrg Token** balance (`10,000` tokens = `$1.00` billed USD). |
| `margin_pct` | `numeric(5, 2)` | `NULL` | `CHECK (margin_pct IS NULL OR (margin_pct >= 0 AND margin_pct < 100))` | Nullable per-tenant cost+ margin override; when `NULL`, inherits `platform_billing_settings.default_margin_pct`. |
| `stripe_customer_id` | `text` | `NULL` | `UNIQUE` where not null | Stripe Customer id for Hosted Checkout / Billing Portal. |
| `stripe_default_payment_method_id` | `text` | `NULL` | | Default payment method for off-session auto-reload. |
| `payment_method_brand` | `text` | `NULL` | | Card brand hint for UI. |
| `payment_method_last4` | `text` | `NULL` | | Last four digits hint for UI. |
| `payment_method_exp_month` | `integer` | `NULL` | | Card expiration month. |
| `payment_method_exp_year` | `integer` | `NULL` | | Card expiration year. |
| `auto_reload_enabled` | `boolean` | `NOT NULL DEFAULT false` | | Whether balance-triggered off-session Stripe invoicing is enabled. |
| `auto_reload_threshold_tokens` | `numeric(18, 2)` | `NOT NULL DEFAULT 500000.00` | `CHECK (auto_reload_threshold_tokens >= 0)` | Balance floor that may trigger auto-reload on downward crossing. |
| `auto_reload_pack_id` | `text` | `NOT NULL DEFAULT 'growth_500'` | | Token pack id used for auto-reload purchases. |
| `billing_email` | `text` | `NULL` | | Optional billing contact email for Stripe receipts. |
| `status` | `text` | `NOT NULL DEFAULT 'active'` | `CHECK (status IN ('active', 'flagged_for_deletion', 'purged'))` | Tenant lifecycle (`docs/devops_plan.md` §9.5); non-`active` tenants are blocked at the allowance gate. |
| `flagged_for_deletion_at` | `timestamptz` | `NULL` | | When the tenant was flagged for deletion. |
| `purge_scheduled_at` | `timestamptz` | `NULL` | | Scheduled purge time (default +30 days from flag). |
| `purged_at` | `timestamptz` | `NULL` | | When purge completed (`status = 'purged'`). |
| `auth0_org_id` | `text` | `NULL` | `UNIQUE` partial where not null (`idx_tenants_auth0_org_id`) | Auth0 Organization id (`org_id` claim on customer JWTs); cleared on purge (migration `013`). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Tenant creation timestamp. |

### `blobs`

Content-addressed metadata registry for immutable S3 snapshots (`Properties + Markdown Body`).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `sha256` | `text` | `NOT NULL` | `PK` | Hex SHA-256 digest of the raw uncompressed document payload. |
| `content_type` | `text` | `NOT NULL DEFAULT 'text/markdown'` | | MIME type of the stored payload. |
| `storage_mode` | `text` | `NOT NULL DEFAULT 'snapshot'` | `CHECK (storage_mode IN ('snapshot', 'delta'))` | Full snapshot vs. delta-compacted representation. |
| `base_sha256` | `text` | `NULL` | `FK (tenant_id, base_sha256) -> blobs(tenant_id, sha256)` | Base snapshot hash when `storage_mode = 'delta'`; `NULL` for snapshots. |
| `compression` | `text` | `NOT NULL DEFAULT 'zstd'` | `CHECK (compression IN ('none', 'zstd', 'gzip'))` | Compression codec applied to the stored object. |
| `raw_byte_size` | `bigint` | `NOT NULL` | `CHECK (raw_byte_size >= 0)` | Uncompressed payload size in bytes. |
| `stored_byte_size` | `bigint` | `NOT NULL` | `CHECK (stored_byte_size >= 0)` | Compressed payload size in bytes. |
| `storage_uri` | `text` | `NOT NULL` | | Object store URI (e.g. `s3://<bucket>/<tenant_id>/blobs/<sha256>.zst` or `inline://<sha256>` in local tests). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | First-write timestamp for this `(tenant_id, sha256)` blob. |

---

## 2. Contexts, Versions, Lineage, Retrieval & CRM Projections

### `contexts`

Unified hierarchy for canvas context nodes (`document`, `collection`, `guidance`) and child items inside collections (`parent_context_id IS NOT NULL`).

- **RLS:** Tenant-isolated (`tenant_id`).
- **Invariants:**
  - `node_kind = 'collection'` requires `current_version_id IS NULL` and `collection_mode IN ('append_only', 'keyed')`.
  - `node_kind IN ('document', 'guidance')` requires `collection_mode IS NULL`.
  - `guidance` contexts are human-authored only (DB trigger `trg_agent_version_outputs_validate` rejects any upstream agent writer in `agent_version_outputs`).
  - Top-level `document` contexts allow at most one writer agent in `agent_version_outputs`.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 context identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `parent_context_id` | `uuid` | `NULL` | `FK -> contexts(id) ON DELETE CASCADE` | Parent `collection` context ID when this row is a collection child item; `NULL` for top-level canvas nodes. |
| `node_kind` | `text` | `NOT NULL` | `CHECK (node_kind IN ('document', 'collection', 'guidance'))` | Context archetype: agent-written `document`, multi-item `collection`, or human-only `guidance`. |
| `collection_mode` | `text` | `NULL` | `CHECK (collection_mode IS NULL OR collection_mode IN ('append_only', 'keyed'))` | Write semantics for collections: `append_only` (immutable event logs like Calls/Meetings) or `keyed` (in-place versioned records like PRDs, Bugs, Stories, Issues, Accounts, Opportunities). |
| `path` | `text` | `NOT NULL` | `UNIQUE (tenant_id, path)` | Canonical hierarchical slug/path (e.g. `raw/prospect-calls`, `product/prds`). |
| `title` | `text` | `NOT NULL` | | Human-readable node or item title. |
| `description` | `text` | `NOT NULL DEFAULT ''` | | Canvas subtitle / plain-language summary of the context's purpose. |
| `department` | `text` | `NOT NULL DEFAULT 'unassigned'` | | Swimlane department (`sales`, `marketing`, `product`, `engineering`, `cx`, `operations`, `unassigned`); inherited by collection children. |
| `is_enabled` | `boolean` | `NOT NULL DEFAULT true` | | Whether this context node is active on the org graph. |
| `index_for_retrieval` | `boolean` | `NOT NULL DEFAULT false` | | When `true`, committed versions are chunked and indexed into `context_chunks` for hybrid FTS + vector retrieval. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | GIN (`jsonb_path_ops`) | Structured **Properties** header fields (also serialized with the Markdown body in the version blob). |
| `schema_ref` | `text` | `NULL` | | Optional typed property schema identifier (e.g. `specialist.crm_account`, `specialist.crm_opportunity`). |
| `current_version_id` | `uuid` | `NULL` | `FK -> context_versions(id)` | Pointer to the head `context_versions` row (`NULL` for `collection` container rows). |
| `is_archived` | `boolean` | `NOT NULL DEFAULT false` | | Soft-delete flag hiding the context from active graph/queries while preserving lineage. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last metadata or head-version update timestamp. |

### `context_versions`

Append-only version history for every `document`, `guidance`, and collection child item.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 version identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `context_id` | `uuid` | `NOT NULL` | `FK -> contexts(id) ON DELETE CASCADE` | Context this version belongs to. |
| `version_num` | `integer` | `NOT NULL` | `UNIQUE (tenant_id, context_id, version_num)`, `CHECK (version_num > 0)` | Monotonically increasing 1-based version number per context. |
| `parent_version_id` | `uuid` | `NULL` | `FK -> context_versions(id)` | Prior head version at the time of commit (`NULL` for version 1). |
| `reverted_to_version_id` | `uuid` | `NULL` | `FK -> context_versions(id)` | Populated when this version was created by reverting to an earlier version. |
| `blob_sha256` | `text` | `NOT NULL` | `FK (tenant_id, blob_sha256) -> blobs(tenant_id, sha256)` | Content-addressed snapshot hash in `blobs`. |
| `actor_type` | `text` | `NOT NULL` | `CHECK (actor_type IN ('agent', 'human', 'connector'))` | Kind of actor that committed the version. |
| `actor_id` | `text` | `NOT NULL` | | Identifier of the committing agent, user, or connector. |
| `agent_version_id` | `uuid` | `NULL` | `FK -> agent_versions(id)` | Exact `agent_versions` row that produced this commit when `actor_type = 'agent'`. |
| `run_id` | `uuid` | `NULL` | `FK -> agent_runs(id)` | Execution run (`agent_runs.id`) that produced this version. |
| `change_summary` | `text` | `NOT NULL DEFAULT ''` | | Short human/AI summary of what changed in this version. |
| `reviewed_at` | `timestamptz` | `NULL` | | Timestamp when a human reviewed/acknowledged an agent-authored version. |
| `reviewed_by` | `text` | `NULL` | | User ID of the human reviewer. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Commit timestamp. |

### `version_sources`

Normalized causal lineage recording the exact upstream `context_versions` read to produce a downstream `context_version`.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `context_version_id` | `uuid` | `NOT NULL` | `PK`, `FK -> context_versions(id) ON DELETE CASCADE` | Downstream version that was produced. |
| `source_version_id` | `uuid` | `NOT NULL` | `PK`, `FK -> context_versions(id) ON DELETE RESTRICT` | Upstream source version that was read as input. |

### `context_chunks`

Hybrid search index (`pgvector` HNSW + PostgreSQL Full-Text Search + JSONB metadata) over versions of contexts with `index_for_retrieval = true`.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 chunk identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `context_id` | `uuid` | `NOT NULL` | `FK -> contexts(id) ON DELETE CASCADE` | Parent context of the chunk. |
| `context_version_id` | `uuid` | `NOT NULL` | `FK -> context_versions(id) ON DELETE CASCADE` | Specific context version this chunk was extracted from. |
| `chunk_index` | `integer` | `NOT NULL` | `UNIQUE (tenant_id, context_version_id, chunk_index)`, `CHECK (chunk_index >= 0)` | 0-based sequential position of the chunk within the document. |
| `content` | `text` | `NOT NULL` | | Raw text of the chunk. |
| `tsv` | `tsvector` | `GENERATED ALWAYS` | GIN index | Generated English full-text search vector (`to_tsvector('english', content)`). |
| `embedding` | `vector(1536)` | `NULL` | HNSW (`vector_cosine_ops`) | Dense vector embedding for semantic similarity search. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | GIN (`jsonb_path_ops`) | Denormalized context metadata plus chunk-specific fields (speaker, timestamps, section headers). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Chunk indexing timestamp. |

### `version_citations`

Fine-grained evidence quotes linking claims in a downstream `context_version` to specific upstream `context_versions` and `context_chunks`.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 citation identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `context_version_id` | `uuid` | `NOT NULL` | `FK -> context_versions(id) ON DELETE CASCADE` | Downstream version containing the cited claim. |
| `source_version_id` | `uuid` | `NOT NULL` | `FK -> context_versions(id) ON DELETE RESTRICT` | Upstream version being cited. |
| `source_chunk_id` | `uuid` | `NULL` | `FK -> context_chunks(id) ON DELETE SET NULL` | Specific chunk within `source_version_id` (if chunked). |
| `quote` | `text` | `NULL` | | Verbatim supporting quote from the source. |
| `note` | `text` | `NULL` | | Optional annotation explaining how the citation supports the claim. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Citation creation timestamp. |

### `crm_accounts`

Typed 1:1 relational projection for child documents inside the `Accounts` collection (`schema_ref = 'specialist.crm_account'`), enabling fast SQL filtering and ARR rollups while the underlying context remains a normal versioned document.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `context_id` | `uuid` | `NOT NULL` | `PK`, `FK -> contexts(id) ON DELETE CASCADE` | 1:1 reference to the account's `contexts` row. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `name` | `text` | `NOT NULL` | | Company / account name. |
| `domain` | `text` | `NULL` | Indexed on `(tenant_id, lower(domain))` | Primary web domain (e.g. `acme.com`). |
| `lifecycle_stage` | `text` | `NOT NULL DEFAULT 'prospect'` | `CHECK (lifecycle_stage IN ('prospect', 'customer', 'churned', 'disqualified'))` | Account lifecycle stage. |
| `owner` | `text` | `NULL` | | Assigned AE / AM owner. |
| `arr_cents` | `bigint` | `NOT NULL DEFAULT 0` | `CHECK (arr_cents >= 0)` | Annual recurring revenue in USD cents. |
| `renewal_date` | `date` | `NULL` | | Next contract renewal date. |
| `commercial_source` | `text` | `NOT NULL DEFAULT 'aiorg'` | `CHECK (commercial_source IN ('aiorg', 'salesforce'))` | Authority for commercial fields (`aiorg` vs. synced `salesforce`). |
| `relationship_status` | `text` | `NOT NULL DEFAULT 'new'` | | Qualitative relationship status maintained by `Account Updater`. |
| `health_score` | `integer` | `NULL` | `CHECK (health_score IS NULL OR (health_score >= 0 AND health_score <= 100))` | 0–100 account health score. |
| `next_step` | `text` | `NOT NULL DEFAULT ''` | | Next recommended or scheduled action for the account. |
| `summary` | `text` | `NOT NULL DEFAULT ''` | | Distilled executive summary of the account relationship. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last projection sync timestamp. |

### `crm_opportunities`

Typed 1:1 relational projection for child documents inside the `Opportunities` collection (`schema_ref = 'specialist.crm_opportunity'`).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `context_id` | `uuid` | `NOT NULL` | `PK`, `FK -> contexts(id) ON DELETE CASCADE` | 1:1 reference to the opportunity's `contexts` row. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `account_context_id` | `uuid` | `NOT NULL` | `FK -> crm_accounts(context_id) ON DELETE CASCADE` | Parent CRM account context. |
| `name` | `text` | `NOT NULL` | | Opportunity / deal name. |
| `stage` | `text` | `NOT NULL DEFAULT 'discovery'` | | Pipeline stage (e.g. `discovery`, `evaluation`, `proposal`, `closed_won`, `closed_lost`). |
| `amount_cents` | `bigint` | `NOT NULL DEFAULT 0` | `CHECK (amount_cents >= 0)` | Deal value in USD cents. |
| `probability_pct` | `integer` | `NOT NULL DEFAULT 0` | `CHECK (probability_pct >= 0 AND probability_pct <= 100)` | Win probability percentage (0–100). |
| `close_date` | `date` | `NULL` | | Expected or actual close date. |
| `is_closed` | `boolean` | `NOT NULL DEFAULT false` | `CHECK (NOT is_won OR is_closed)` | Whether the deal is closed. |
| `is_won` | `boolean` | `NOT NULL DEFAULT false` | `CHECK (NOT is_won OR is_closed)` | Whether the deal was won. |
| `owner` | `text` | `NULL` | | Assigned AE owner. |
| `commercial_source` | `text` | `NOT NULL DEFAULT 'aiorg'` | `CHECK (commercial_source IN ('aiorg', 'salesforce'))` | Commercial field authority. |
| `qualification_framework` | `text` | `NULL` | | Qualification framework used (e.g. `SPICED`, `BANT`, `MEDDIC`). |
| `qualification_summary` | `text` | `NOT NULL DEFAULT ''` | | Distilled qualification notes from calls. |
| `next_step` | `text` | `NOT NULL DEFAULT ''` | | Next deal progression step. |
| `blockers` | `text` | `NOT NULL DEFAULT ''` | | Active deal blockers or risks. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last projection sync timestamp. |

### `crm_contacts`

Typed 1:1 relational projection for stakeholder contact contexts linked to a `crm_accounts` row (`schema_ref = 'specialist.crm_contact'`).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `context_id` | `uuid` | `NOT NULL` | `PK`, `FK -> contexts(id) ON DELETE CASCADE` | 1:1 reference to the contact's `contexts` row. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `account_context_id` | `uuid` | `NOT NULL` | `FK -> crm_accounts(context_id) ON DELETE CASCADE` | Parent CRM account context. |
| `full_name` | `text` | `NOT NULL` | | Contact's full name. |
| `email` | `text` | `NULL` | `UNIQUE (tenant_id, lower(email)) WHERE email IS NOT NULL` | Contact email address. |
| `title` | `text` | `NULL` | | Job title. |
| `phone` | `text` | `NULL` | | Phone number. |
| `role` | `text` | `NOT NULL DEFAULT ''` | | Buying/account role (e.g. `champion`, `economic_buyer`, `end_user`). |
| `sentiment` | `text` | `NOT NULL DEFAULT ''` | | Observed sentiment toward the product/company. |
| `commercial_source` | `text` | `NOT NULL DEFAULT 'aiorg'` | `CHECK (commercial_source IN ('aiorg', 'salesforce'))` | Commercial field authority. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last projection sync timestamp. |

### `context_entity_links`

Cross-links operational contexts (calls, issues, product gaps, PRDs, bugs) to CRM `account` and `opportunity` contexts for revenue-weighted rollups.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 link identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `source_context_id` | `uuid` | `NOT NULL` | `FK -> contexts(id) ON DELETE CASCADE`, `UNIQUE (tenant_id, source_context_id, entity_context_id, link_kind)` | Operational context (e.g. product gap, call, issue) referencing the CRM entity. |
| `entity_context_id` | `uuid` | `NOT NULL` | `FK -> contexts(id) ON DELETE CASCADE` | Target `crm_accounts` or `crm_opportunities` context. |
| `entity_kind` | `text` | `NOT NULL` | `CHECK (entity_kind IN ('account', 'opportunity'))` | Type of the linked CRM entity. |
| `link_kind` | `text` | `NOT NULL` | | Semantic relationship (e.g. `mentioned_in`, `blocks_deal`, `requested_by`). |
| `confidence` | `numeric(4,3)` | `NULL` | `CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1))` | Extraction confidence score (0.000–1.000). |
| `source_version_id` | `uuid` | `NULL` | `FK -> context_versions(id) ON DELETE SET NULL` | Context version that established this link. |
| `note` | `text` | `NOT NULL DEFAULT ''` | | Supporting snippet or explanation for the link. |
| `created_by` | `text` | `NOT NULL` | | Agent or user ID that created the link. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Link creation timestamp. |

---

## 3. Agents, Versions, Relational Graph Edges & Templates

### `agents`

Identity and active configuration pointer for every executable canvas node (`llm` agent, `python_connector`, or `specialist` agent).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 agent identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `slug` | `text` | `NOT NULL` | `UNIQUE (tenant_id, slug)` | Stable slug per tenant (e.g. `inbound-sdr`, `product-researcher`, `gong-pull`). |
| `name` | `text` | `NOT NULL` | | Display title on the canvas. |
| `description` | `text` | `NOT NULL DEFAULT ''` | | Canvas subtitle / summary of the agent's responsibility. |
| `department` | `text` | `NOT NULL` | | Swimlane department (`sales`, `marketing`, `product`, `engineering`, `cx`, `operations`). |
| `active_version_id` | `uuid` | `NULL` | `FK -> agent_versions(id)` | Currently active immutable `agent_versions` row. |
| `is_enabled` | `boolean` | `NOT NULL DEFAULT true` | | Whether the agent is enabled for reactive/scheduled execution. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last update timestamp. |

### `agent_versions`

Immutable versioned configuration of an agent's executor, prompt/model or handler/connection, and trigger policy.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 agent version identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_id` | `uuid` | `NOT NULL` | `FK -> agents(id) ON DELETE CASCADE` | Parent agent. |
| `version_num` | `integer` | `NOT NULL` | `UNIQUE (tenant_id, agent_id, version_num)`, `CHECK (version_num > 0)` | Monotonically increasing 1-based version number per agent. |
| `executor_kind` | `text` | `NOT NULL DEFAULT 'llm'` | `CHECK (executor_kind IN ('llm', 'python_connector', 'specialist'))` | Execution engine: standard `llm`, external `python_connector`, or interactive/system `specialist`. |
| `prompt` | `text` | `NULL` | `CHECK (executor_kind = 'llm' -> prompt IS NOT NULL)` | System/task prompt for `llm` agents. |
| `model` | `text` | `NULL` | `CHECK (executor_kind = 'llm' -> model IS NOT NULL)` | Model identifier for `llm` agents (e.g. `claude-sonnet-4-6`, `gemini-2.5-pro`). |
| `allow_internet_access` | `boolean` | `NOT NULL DEFAULT false` | | Enables provider web-search/grounding tool during `llm` execution. |
| `template_ref` | `text` | `NULL` | `FK -> node_templates(slug)` | Slug of the `node_templates` preset materialized into this version, if any. |
| `handler_ref` | `text` | `NULL` | `CHECK (executor_kind IN ('python_connector', 'specialist') -> handler_ref IS NOT NULL)` | Python handler entrypoint for connectors and specialist agents (e.g. `specialist.tavus_sdr`, `specialist.agent_supervisor`). |
| `connection_id` | `uuid` | `NULL` | `FK -> connector_connections(id) ON DELETE RESTRICT` | Bound credential reference in `connector_connections`. |
| `config` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Non-secret executor configuration (e.g. Tavus A/B variants, connector sync filters). Never stores graph edges. |
| `trigger_mode` | `text` | `NOT NULL DEFAULT 'reactive'` | `CHECK (trigger_mode IN ('reactive', 'scheduled', 'webhook', 'manual'))` | How runs of this agent are initiated. |
| `debounce_seconds` | `integer` | `NOT NULL DEFAULT 60` | `CHECK (debounce_seconds >= 0)` | Quiet-window delay after an upstream commit before a reactive run becomes eligible. |
| `max_wait_seconds` | `integer` | `NOT NULL DEFAULT 900` | `CHECK (max_wait_seconds >= debounce_seconds)` | Maximum total wait time from `first_marked_at` under continuous upstream commits. |
| `schedule_cron` | `text` | `NULL` | | Cron expression when `trigger_mode = 'scheduled'`. |
| `created_by` | `text` | `NOT NULL` | | User ID or `'seed'` that created this version. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Version creation timestamp. |

### `agent_version_sources`

Relational `Context -> Agent` input edges for a specific `agent_version`.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 source binding identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_version_id` | `uuid` | `NOT NULL` | `FK -> agent_versions(id) ON DELETE CASCADE` | Agent version that reads this source. |
| `source_context_id` | `uuid` | `NOT NULL` | `FK -> contexts(id) ON DELETE RESTRICT`, `UNIQUE (tenant_id, agent_version_id, source_context_id, metadata_filter)` | Upstream `contexts` node (`document`, `collection`, or `guidance`) read by the agent. |
| `slot_name` | `text` | `NULL` | | Logical input slot name (e.g. `enablement_context`, `docs`, `issues`). |
| `metadata_filter` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Optional JSONB containment (`@>`) filter applied when reading collection children. |
| `read_mode` | `text` | `NOT NULL DEFAULT 'full_doc'` | `CHECK (read_mode IN ('full_doc', 'retrieval'))` | Whether the agent reads whole documents (`full_doc`) or queries `context_chunks` (`retrieval`). |
| `triggers_run` | `boolean` | `NOT NULL DEFAULT true` | | Whether commits to `source_context_id` enqueue a reactive run (`false` for static reference reads). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Binding creation timestamp. |

### `agent_version_outputs`

Relational `Agent -> Context` and `Agent -> Agent` (e.g. MCP connector boundary) output edges for a specific `agent_version`.

- **RLS:** Tenant-isolated (`tenant_id`).
- **Invariants:**
  - `CHECK (num_nonnulls(target_context_id, target_agent_id) = 1)` ensures every row targets either a `contexts` row or an `agents` row.
  - Trigger `trg_agent_version_outputs_validate` rejects `target_context_id` pointing to a `guidance` context (`23514`), rejects a second distinct writer agent on a `document` context (`23505`), and allows multiple writer agents on `collection` contexts.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 output binding identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_version_id` | `uuid` | `NOT NULL` | `FK -> agent_versions(id) ON DELETE CASCADE` | Agent version emitting this output edge. |
| `target_context_id` | `uuid` | `NULL` | `FK -> contexts(id) ON DELETE RESTRICT`, `UNIQUE (tenant_id, agent_version_id, target_context_id) WHERE target_context_id IS NOT NULL` | Downstream `document` or `collection` context written by this agent version. |
| `target_agent_id` | `uuid` | `NULL` | `FK -> agents(id) ON DELETE RESTRICT`, `UNIQUE (tenant_id, agent_version_id, target_agent_id) WHERE target_agent_id IS NOT NULL` | Downstream agent or MCP connector targeted by this agent version. |
| `slot_name` | `text` | `NULL` | | Optional output slot label. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Binding creation timestamp. |

### `agent_dependencies`

Materialized directed agent-to-agent dependency edges derived from active `agent_version_outputs` joined to `agent_version_sources` (plus direct `target_agent_id` edges, excluding `python_connector` MCP hub nodes from propagating reactive cycles), cycle-checked on version activation and used for glitch-free wave scheduling.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `upstream_agent_id` | `uuid` | `NOT NULL` | `PK`, `FK -> agents(id) ON DELETE CASCADE`, `CHECK (upstream_agent_id <> downstream_agent_id)` | Upstream producer agent. |
| `downstream_agent_id` | `uuid` | `NOT NULL` | `PK`, `FK -> agents(id) ON DELETE CASCADE` | Downstream consumer agent that must wait for `upstream_agent_id` in a wave. |

### `node_templates`

Global catalog for the Node Creation Wizard and seed materialization: **agent** templates (`llm`, `specialist`, directional `python_connector` and paired-agent presets), **context** templates (`guidance`, `document`, `collection`), and opinionated `recommended_input_paths` / `recommended_output_paths` for wizard Context auto-selection.

- **RLS:** Global read-only catalog (no `tenant_id`).
- **Invariants (`node_templates_kind_check`):**
  - `target_type = 'agent'` requires non-null `executor_kind` and `context_node_kind IS NULL`.
  - `target_type = 'context'` requires non-null `context_node_kind` and `executor_kind IS NULL`.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `slug` | `text` | `NOT NULL` | `PK` | Unique template identifier (e.g. `engineering-manager-cursor`, `tavus-inbound-sdr`, `zendesk-pull-agent`). |
| `name` | `text` | `NOT NULL` | | Human-readable template name. |
| `description` | `text` | `NOT NULL DEFAULT ''` | | Summary of when and how to use this template. |
| `target_type` | `text` | `NOT NULL DEFAULT 'agent'` | `CHECK (target_type IN ('agent', 'context'))` | Whether this row templates an agent/connector/specialist (`agent`) or a context node (`context`). |
| `executor_kind` | `text` | `NULL` | `CHECK (executor_kind IS NULL OR executor_kind IN ('llm', 'python_connector', 'specialist'))` | Required when `target_type = 'agent'`; must be `NULL` for context templates. |
| `context_node_kind` | `text` | `NULL` | `CHECK (context_node_kind IS NULL OR context_node_kind IN ('document', 'collection', 'guidance'))` | Required when `target_type = 'context'`; must be `NULL` for agent templates. |
| `target_connector_type` | `text` | `NULL` | | Optional provider pairing for connector or paired-agent templates (`gong`, `zoom`, `salesforce`, `zendesk`, `jira`, `notion`, `github`, `cursor`). |
| `direction` | `text` | `NULL` | `CHECK (direction IS NULL OR direction IN ('pull', 'push'))` | Integration direction for connector / paired-agent templates (`pull` inbound sync, `push` outbound MCP handoff). |
| `handler_ref` | `text` | `NULL` | | Default Python handler when materializing `python_connector` or `specialist` agent templates (e.g. `connector.gong`, `specialist.tavus_sdr`). |
| `default_model` | `text` | `NULL` | | Default LLM model slug when materializing `llm` templates. |
| `default_prompt` | `text` | `NULL` | | Default system/task prompt when materializing agent templates. |
| `default_allow_internet_access` | `boolean` | `NOT NULL DEFAULT false` | | Default `allow_internet_access` for `llm` templates. |
| `default_config` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Default JSONB `config` when materializing agent templates. |
| `default_collection_mode` | `text` | `NULL` | `CHECK (default_collection_mode IS NULL OR default_collection_mode IN ('append_only', 'keyed'))` | Default `collection_mode` when materializing `collection` context templates. |
| `default_schema_ref` | `text` | `NULL` | | Default `schema_ref` for context templates. |
| `default_markdown` | `text` | `NULL` | | Starter Markdown body for context templates. |
| `default_properties` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Starter Properties header for context templates. |
| `recommended_input_paths` | `text[]` | `NOT NULL DEFAULT '{}'` | | Context `path` values the wizard should prefer for upstream wiring when present on the graph. |
| `recommended_output_paths` | `text[]` | `NOT NULL DEFAULT '{}'` | | Context `path` values the wizard should prefer for downstream wiring when present on the graph. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Template creation timestamp. |

---

## 4. Execution Runs, Specialist Surfaces/Sessions & Usage Metering

### `agent_runs`

Glitch-free wave execution queue and immutable run audit log.

- **RLS:** Tenant-isolated (`tenant_id`).
- **Invariants:** Partial unique indexes enforce at most one `pending` run and at most one `running` run per `(tenant_id, agent_id)` at any time.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 run identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_id` | `uuid` | `NOT NULL` | `FK -> agents(id) ON DELETE CASCADE` | Agent being executed. |
| `agent_version_id` | `uuid` | `NOT NULL` | `FK -> agent_versions(id)` | Pinned agent version for this run. |
| `status` | `text` | `NOT NULL` | `CHECK (status IN ('pending', 'running', 'succeeded', 'skipped_noop', 'failed', 'blocked_upstream', 'cancelled'))` | Lifecycle status of the run; `cancelled` when tenant is flagged for deletion or stopped by operator. |
| `trigger_reason` | `text` | `NOT NULL` | `CHECK (trigger_reason IN ('commit', 'upstream_wave', 'scheduled', 'webhook', 'manual', 'replay'))` | What enqueued the run. |
| `has_direct_change` | `boolean` | `NOT NULL DEFAULT false` | | `false` when enqueued only as a downstream wave waiter; flipped to `true` once a direct source context commits. If still `false` when claimed, short-circuits to `skipped_noop`. |
| `run_after` | `timestamptz` | `NOT NULL DEFAULT now()` | | Earliest timestamp the run may be claimed (debounce window). |
| `first_marked_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | When this coalesced pending run was first enqueued (caps debounce extensions at `max_wait_seconds`). |
| `idempotency_key` | `text` | `NULL` | Indexed on `(tenant_id, idempotency_key)` | Hash of `(tenant_id, agent_version_id, sorted source_version_ids)` to avoid duplicate work. |
| `blocked_by_run_id` | `uuid` | `NULL` | `FK -> agent_runs(id)` | Upstream failed run ID when `status = 'blocked_upstream'`. |
| `worker_id` | `text` | `NULL` | | Identifier of the worker process/Lambda that claimed the run. |
| `attempt_count` | `integer` | `NOT NULL DEFAULT 0` | | Number of execution attempts made for this run. |
| `model` | `text` | `NULL` | | Actual LLM model invoked during execution. |
| `input_tokens` | `bigint` | `NOT NULL DEFAULT 0` | | Total prompt/input tokens consumed across the run's nodelets. |
| `output_tokens` | `bigint` | `NOT NULL DEFAULT 0` | | Total completion/output tokens generated across the run's nodelets. |
| `cost_usd` | `numeric(12,6)` | `NOT NULL DEFAULT 0` | | Total estimated USD cost for the run. |
| `langfuse_trace_id` | `text` | `NULL` | | Correlating trace ID in Langfuse observability. |
| `nodelet_count` | `integer` | `NOT NULL DEFAULT 1` | `CHECK (nodelet_count > 0)` | Number of parallel internal sub-tasks (nodelets) spawned by this run. |
| `completed_nodelet_count` | `integer` | `NOT NULL DEFAULT 0` | `CHECK (completed_nodelet_count >= 0)` | Number of nodelets completed so far. |
| `error_message` | `text` | `NULL` | | Error diagnostic when `status = 'failed'`, transient activity/retry detail while `running`/`pending`, or stop reason (`Stopped by user`, `Stopped (node disabled)`) when `skipped_noop`. |
| `started_at` | `timestamptz` | `NULL` | | Timestamp when a worker transitioned the run to `running`. |
| `finished_at` | `timestamptz` | `NULL` | | Timestamp when the run reached a terminal status. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Row creation timestamp. |

### `agent_surfaces`

Public embed and webhook entrypoints for interactive specialist agents (`Inbound SDR`, `In-App AI Support`) so browser embeds never hold provider API keys.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 surface identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_id` | `uuid` | `NOT NULL` | `FK -> agents(id) ON DELETE CASCADE` | Specialist agent exposed by this surface. |
| `public_key` | `text` | `NOT NULL` | `UNIQUE`, `UNIQUE (tenant_id, public_key)` | Public embed key passed by browser clients (e.g. `pk_dogfood_inbound_sdr`). |
| `allowed_origins` | `text[]` | `NOT NULL DEFAULT '{}'` | | CORS origin allowlist for browser embed requests. |
| `rate_limit_config` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Per-surface rate limit rules. |
| `is_enabled` | `boolean` | `NOT NULL DEFAULT true` | | Whether new sessions can be started through this surface. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last update timestamp. |

### `agent_sessions`

Live interactive session state and provenance pinning for specialist agents (e.g. Tavus video conversations).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 session identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_id` | `uuid` | `NOT NULL` | `FK -> agents(id) ON DELETE CASCADE` | Specialist agent hosting the session. |
| `agent_version_id` | `uuid` | `NOT NULL` | `FK -> agent_versions(id)` | Agent version active when the session started. |
| `surface_id` | `uuid` | `NULL` | `FK -> agent_surfaces(id) ON DELETE SET NULL` | Embed surface that initiated the session. |
| `variant_key` | `text` | `NULL` | | Selected A/B variant key (e.g. `'A'` or `'B'`). |
| `external_session_id` | `text` | `NULL` | `UNIQUE (tenant_id, external_session_id) WHERE external_session_id IS NOT NULL` | External provider conversation/session ID (e.g. Tavus `conversation_id`). |
| `pinned_source_version_ids` | `jsonb` | `NOT NULL DEFAULT '[]'::jsonb` | | Array of upstream `context_versions.id` UUIDs read when initializing the session (for transcript lineage). |
| `status` | `text` | `NOT NULL DEFAULT 'pending'` | `CHECK (status IN ('pending', 'active', 'completed', 'failed', 'cancelled'))` | Session lifecycle state. |
| `duration_sec` | `integer` | `NULL` | `CHECK (duration_sec IS NULL OR duration_sec >= 0)` | Completed call/session duration in seconds. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Provider session details and committed output `context_id`. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Session start timestamp. |
| `ended_at` | `timestamptz` | `NULL` | | Session completion/termination timestamp. |

### `usage_events`

Append-only usage and cost ledger across LLM runs, specialist sessions, chat, MCP, document commits, compute, and embeddings.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 usage event identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_id` | `uuid` | `NULL` | `FK -> agents(id) ON DELETE SET NULL` | Associated agent (`NULL` for tenant-wide metering). |
| `agent_version_id` | `uuid` | `NULL` | `FK -> agent_versions(id) ON DELETE SET NULL` | Associated agent version. |
| `source_type` | `text` | `NOT NULL` | `CHECK (source_type IN ('agent_run', 'agent_session', 'embedding', 'mcp_tool', 'chat_turn', 'document_commit', 'compute'))` | Subsystem that generated the usage event. |
| `source_id` | `uuid` | `NULL` | | ID of the originating run, session, thread turn, version commit, etc. |
| `provider` | `text` | `NOT NULL` | | Provider name (`anthropic`, `google`, `bedrock`, `tavus`, `aws`, `aiorg_mcp`, …). |
| `meter_kind` | `text` | `NOT NULL` | | Metered resource (`llm_input_tokens`, `video_seconds`, `lambda_gb_seconds`, `document_commit`, …). |
| `quantity` | `numeric(20,6)` | `NOT NULL` | `CHECK (quantity >= 0)` | Consumed quantity in `unit`. |
| `unit` | `text` | `NOT NULL` | | Measurement unit (`token`, `second`, `kilobyte`, `commit`, `gb_second`, `request`). |
| `unit_cost_usd` | `numeric(12,6)` | `NOT NULL DEFAULT 0` | | Billed USD rate per unit after margin. |
| `cost_usd` | `numeric(12,6)` | `NOT NULL DEFAULT 0` | | Total billed USD for the row (customer price). |
| `raw_cost_usd` | `numeric(12,6)` | `NOT NULL DEFAULT 0` | | Vendor COGS (`quantity *` unit rate from `provider_base_costs` when applicable). |
| `aiorg_tokens` | `numeric(18,2)` | `NOT NULL DEFAULT 0` | | Customer burn in **AIOrg Tokens** (`cost_usd * 10000`). |
| `margin_pct` | `numeric(5,2)` | `NOT NULL DEFAULT 30.00` | | Margin snapshot used when the event was recorded. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Additional attribution metadata (e.g. `variant_key`, `model`, `category`). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Event recording timestamp. |

### `platform_billing_settings`

Singleton global default for cost+ margin (migration `011`).

- **RLS:** Global table (no `tenant_id`); `GRANT SELECT` to `app_user`.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `boolean` | `NOT NULL DEFAULT true` | `PK`, `CHECK (id)` | Forced singleton row (`true`). |
| `default_margin_pct` | `numeric(5,2)` | `NOT NULL DEFAULT 30.00` | `CHECK (default_margin_pct >= 0 AND default_margin_pct < 100)` | Platform-wide default margin when `tenants.margin_pct` is `NULL`. |
| `default_starter_tokens` | `numeric(18,2)` | `NOT NULL DEFAULT 1000000.00` | `CHECK (default_starter_tokens >= 0)` | Starter **AIOrg Token** grant for new tenants (EA backoffice create and self-serve when enabled; migration `013`). |
| `allow_self_signup` | `boolean` | `NOT NULL DEFAULT false` | | When `true`, `create_self_serve_tenant` may insert tenants; when `false`, raises `self_signup_disabled`. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last update timestamp. |
| `updated_by` | `text` | `NULL` | | Staff actor that last changed the default (backoffice). |

### `provider_base_costs`

Materialized vendor unit-rate catalog keyed by `meter_key` (migration `011`).

- **RLS:** Global read catalog (no `tenant_id`); `GRANT SELECT` to `app_user`.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `meter_key` | `text` | `NOT NULL` | `PK` | Stable key (e.g. `anthropic:claude-sonnet-4-6:input`, `aws:lambda_gb_seconds`). |
| `provider` | `text` | `NOT NULL` | | Provider namespace (`anthropic`, `google`, `tavus`, `aws`). |
| `meter_kind` | `text` | `NOT NULL` | | Normalized meter (`llm_input_tokens`, `video_seconds`, …). |
| `unit` | `text` | `NOT NULL` | | Storage unit for `raw_unit_cost_usd`. |
| `display_unit` | `text` | `NOT NULL` | | Human label for backoffice UI (e.g. `1M tokens`). |
| `display_multiplier` | `numeric(18,6)` | `NOT NULL DEFAULT 1` | | Multiplier from `unit` to `display_unit`. |
| `raw_unit_cost_usd` | `numeric(18,10)` | `NOT NULL` | `CHECK (raw_unit_cost_usd >= 0)` | Vendor COGS per `unit`. |
| `source` | `text` | `NOT NULL DEFAULT 'catalog'` | | Provenance (`catalog`, `sync`, `manual`). |
| `last_synced_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last provider sync timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last row update timestamp. |

### `billing_ledger_entries`

Tenant-visible append-only ledger of token credits and debits (migration `011`).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 ledger row id. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `entry_type` | `text` | `NOT NULL` | `CHECK (entry_type IN ('seed_grant', 'checkout_purchase', 'auto_reload', 'manual_adjustment', 'usage_debit', 'refund'))` | Ledger event kind. |
| `amount_tokens` | `numeric(18,2)` | `NOT NULL` | | Signed token delta for this entry (debits negative). |
| `balance_after_tokens` | `numeric(18,2)` | `NOT NULL` | | `tenants.token_balance` after applying this entry. |
| `paid_amount_usd` | `numeric(14,6)` | `NOT NULL DEFAULT 0` | | Cash collected from Stripe for purchase/reload rows. |
| `bonus_pct` | `numeric(5,2)` | `NOT NULL DEFAULT 0` | | Pack bonus percentage applied on purchase. |
| `pack_id` | `text` | `NULL` | | Token pack slug when applicable. |
| `stripe_event_id` | `text` | `NULL` | `UNIQUE` | Stripe webhook event idempotency key. |
| `stripe_checkout_session_id` | `text` | `NULL` | unique partial where not null | Checkout session deduplication. |
| `stripe_invoice_id` | `text` | `NULL` | unique partial where not null | Invoice deduplication (auto-reload). |
| `stripe_payment_intent_id` | `text` | `NULL` | | Optional Stripe PaymentIntent reference. |
| `invoice_pdf_url` | `text` | `NULL` | | Stripe invoice PDF URL. |
| `hosted_invoice_url` | `text` | `NULL` | | Stripe hosted invoice page URL. |
| `usage_event_id` | `uuid` | `NULL` | `FK -> usage_events(id) ON DELETE SET NULL` | Linked usage row for `usage_debit` entries. |
| `description` | `text` | `NOT NULL DEFAULT ''` | | Human-readable ledger line description. |
| `actor_id` | `text` | `NULL` | | User or staff id for adjustments. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Structured metadata (pack breakdown, staff reason refs, …). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Entry timestamp. |

### `backoffice_staff`

Ception Labs staff allowlist for `/v1/backoffice/*` (migration `011`). Not granted to `app_user` on the table; verified via `backoffice_verify_staff`.

- **RLS:** Global (no `tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `email` | `text` | `NOT NULL` | `PK` | Staff email or dev id (`brooks@ceptionlabs.ai`, `dev-staff`). |
| `display_name` | `text` | `NOT NULL` | | Display name in backoffice UI. |
| `role` | `text` | `NOT NULL DEFAULT 'founder'` | | Staff role label. |
| `is_active` | `boolean` | `NOT NULL DEFAULT true` | | Inactive rows cannot authenticate. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Row creation timestamp. |

### `backoffice_audit_log`

Append-only staff action audit trail (migration `011`). Mutations require a non-empty `reason`. Not granted to `app_user` on the table.

- **RLS:** Global cross-tenant log (no `tenant_id` column; `target_tenant_id` optional).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 audit event id. |
| `actor_id` | `text` | `NOT NULL` | | Staff email / id. |
| `action` | `text` | `NOT NULL` | | Action slug (rate edit, margin change, token adjust, flag/restore/purge, …). |
| `target_tenant_id` | `uuid` | `NULL` | | Tenant affected when applicable. |
| `resource_id` | `text` | `NULL` | | Secondary resource id (meter_key, ledger id, …). |
| `reason` | `text` | `NOT NULL` | | Mandatory human justification. |
| `before_state` | `jsonb` | `NULL` | | JSON snapshot before change. |
| `after_state` | `jsonb` | `NULL` | | JSON snapshot after change. |
| `ip_address` | `text` | `NULL` | | Request source IP when captured. |
| `request_id` | `text` | `NULL` | | Correlation id with API logs / `aiorg-prod-security-audit`. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Event timestamp. |

---

## 5. Node Flags & 4-Level Group RBAC

### `node_flags`

Actionable Red Flags attached to either an `agents` row or a `contexts` row (authored by `Agent Supervisor` AI or by humans) with an explicit address/resolve lifecycle.

- **RLS:** Tenant-isolated (`tenant_id`).
- **Invariants:** `CHECK (num_nonnulls(agent_id, context_id) = 1)` guarantees every flag references exactly one real `agents` FK or `contexts` FK.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 flag identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `agent_id` | `uuid` | `NULL` | `FK -> agents(id) ON DELETE CASCADE`, `CHECK (num_nonnulls(agent_id, context_id) = 1)` | Target agent when flagging an agent/connector node. |
| `context_id` | `uuid` | `NULL` | `FK -> contexts(id) ON DELETE CASCADE`, `CHECK (num_nonnulls(agent_id, context_id) = 1)` | Target context when flagging a context node. |
| `concern` | `text` | `NOT NULL` | | Description of the drift, conflict, or issue raised on the node. |
| `suggested_template_ref` | `text` | `NULL` | `FK -> node_templates(slug)` | Optional recommended template fix. |
| `author_type` | `text` | `NOT NULL` | `CHECK (author_type IN ('agent', 'human'))` | Whether the flag was raised by an AI agent (`Agent Supervisor`) or a human. |
| `author_id` | `text` | `NOT NULL` | | Agent slug/ID or user ID that raised the flag. |
| `addressed` | `boolean` | `NOT NULL DEFAULT false` | | `false` while active (renders red badge on canvas); `true` once resolved. |
| `addressed_by` | `text` | `NULL` | | User ID that marked the flag addressed. |
| `addressed_at` | `timestamptz` | `NULL` | | Timestamp when the flag was marked addressed. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Flag creation timestamp. |

### `rbac_groups`

Tenant-scoped access-control groups (optionally mapped from Auth0 Organization / SSO IdP group claims).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 group identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `slug` | `text` | `NOT NULL` | `UNIQUE (tenant_id, slug)` | Stable group slug (e.g. `admins`, `sales`, `engineering`, `everyone`). |
| `name` | `text` | `NOT NULL` | | Display name of the group. |
| `description` | `text` | `NOT NULL DEFAULT ''` | | Purpose of the group. |
| `idp_group_name` | `text` | `NULL` | | Optional external IdP/Auth0 group claim name that auto-syncs membership. |
| `is_tenant_admin` | `boolean` | `NOT NULL DEFAULT false` | | Grants `Users & Access` and tenant-wide admin capabilities (implies `can_manage_secrets`). |
| `can_manage_secrets` | `boolean` | `NOT NULL DEFAULT false` | | Grants access to `Connection Secrets` (`POST`/`PATCH`/`DELETE /v1/secrets` and full `GET /v1/secrets` payload). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Group creation timestamp. |

### `rbac_group_members`

Membership mapping between tenant users and `rbac_groups`.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `group_id` | `uuid` | `NOT NULL` | `PK`, `FK -> rbac_groups(id) ON DELETE CASCADE` | Group ID. |
| `user_id` | `text` | `NOT NULL` | `PK` | Auth0 `sub` or local dev user identifier. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Membership grant timestamp. |

### `rbac_swimlane_permissions`

Department swimlane default permission levels (`minimum` < `view` < `edit` < `admin`) for an `rbac_groups` row.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `group_id` | `uuid` | `NOT NULL` | `PK`, `FK -> rbac_groups(id) ON DELETE CASCADE` | Group ID. |
| `department` | `text` | `NOT NULL` | `PK` | Swimlane department (`sales`, `marketing`, `product`, `engineering`, `cx`, `operations`, or `*` for all swimlanes). |
| `permission_level` | `text` | `NOT NULL` | `CHECK (permission_level IN ('minimum', 'view', 'edit', 'admin'))` | Granted access level (`minimum` = canvas card metadata only; `view` = read content/runs; `edit` = edit content/config/flags; `admin` = manage permissions/connections). |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last permission update timestamp. |

### `rbac_node_permissions`

Node-specific permission overrides for an `rbac_groups` row. More specific node rules override `rbac_swimlane_permissions`; across multiple groups a user belongs to, the highest resolved permission level wins.

- **RLS:** Tenant-isolated (`tenant_id`).
- **Invariants:** `CHECK (num_nonnulls(agent_id, context_id) = 1)` guarantees every rule targets either an `agents` row or a `contexts` row via real foreign keys.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 permission rule identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `group_id` | `uuid` | `NOT NULL` | `FK -> rbac_groups(id) ON DELETE CASCADE` | Group ID. |
| `agent_id` | `uuid` | `NULL` | `FK -> agents(id) ON DELETE CASCADE`, `UNIQUE (tenant_id, group_id, agent_id) WHERE agent_id IS NOT NULL` | Target agent node override. |
| `context_id` | `uuid` | `NULL` | `FK -> contexts(id) ON DELETE CASCADE`, `UNIQUE (tenant_id, group_id, context_id) WHERE context_id IS NOT NULL` | Target context node override. |
| `permission_level` | `text` | `NOT NULL` | `CHECK (permission_level IN ('minimum', 'view', 'edit', 'admin'))` | Override permission level for this node. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last permission update timestamp. |

---

## 6. Connectors, Secret Vault & External Sync

### `connector_connections`

Provider-scoped credential metadata and secret references backing the tenant-admin **Connection Secrets** view and connector node dropdowns. Never stores raw plaintext secrets.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 connection identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `connector_type` | `text` | `NOT NULL` | Indexed on `(tenant_id, connector_type)` | Provider type (`gong`, `zoom`, `salesforce`, `zendesk`, `jira`, `notion`, `github`, `cursor`, `tavus`). |
| `name` | `text` | `NOT NULL` | `UNIQUE (tenant_id, name)` | Human-readable label shown in UI dropdowns (e.g. `Prod Salesforce`, `tavus-platform`). |
| `secret_ref` | `text` | `NOT NULL` | | Pointer to the secret store (`arn:aws:secretsmanager:...`, `vault:<id>`, or `env:<VAR>`). |
| `masked_hint` | `text` | `NOT NULL DEFAULT ''` | | Masked tail hint for UI display (e.g. `••••4f9a`); plaintext is write-only and never returned. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Non-secret connection parameters (e.g. instance URL, workspace slug). |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last update timestamp. |

### `secret_vault_entries`

Encrypted secret storage backing `vault:<id>` references in local/self-hosted environments when AWS Secrets Manager is not configured.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 vault entry identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `secret_ref` | `text` | `NOT NULL` | `UNIQUE` | Reference URI (`vault:<id>`) matched by `connector_connections.secret_ref`. |
| `ciphertext_b64` | `text` | `NOT NULL` | | Envelope-encrypted (Fernet / AES-GCM) secret payload encoded as base64. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last rotation timestamp. |

### `connector_cursors`

Incremental polling checkpoints for inbound `python_connector` sync agents.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 cursor identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `connection_id` | `uuid` | `NOT NULL` | `FK -> connector_connections(id) ON DELETE CASCADE`, `UNIQUE (tenant_id, connection_id, agent_id)` | Connection used for polling. |
| `agent_id` | `uuid` | `NOT NULL` | `FK -> agents(id) ON DELETE CASCADE` | Connector sync agent owning the cursor. |
| `cursor_state` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Provider-specific watermark/pagination state (e.g. `last_updated_iso`, `page_token`). |
| `last_synced_at` | `timestamptz` | `NULL` | | Timestamp of the last successful poll. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last cursor update timestamp. |

### `external_object_links`

Bidirectional identity mapping between internal `contexts` rows and external SaaS records (Gong calls, Zendesk tickets, Jira issues, Salesforce accounts/opportunities, Tavus conversations) for idempotent dedupe and in-place updates.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 link identifier. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `connection_id` | `uuid` | `NOT NULL` | `FK -> connector_connections(id) ON DELETE CASCADE`, `UNIQUE (tenant_id, connection_id, external_type, external_id)` | Connection through which the external object is accessed. |
| `context_id` | `uuid` | `NOT NULL` | `FK -> contexts(id) ON DELETE CASCADE` | Mapped internal `contexts` row. |
| `external_system` | `text` | `NOT NULL` | | External system slug (`gong`, `zendesk`, `jira`, `salesforce`, `notion`, `tavus`). |
| `external_type` | `text` | `NOT NULL` | | External object type (`call`, `ticket`, `issue`, `account`, `opportunity`, `conversation`). |
| `external_id` | `text` | `NOT NULL` | | External record ID in the remote system (e.g. `ENG-412`, `0065e00000...`). |
| `direction` | `text` | `NOT NULL` | `CHECK (direction IN ('inbound', 'outbound', 'bidirectional'))` | Sync direction for this mapping. |
| `last_synced_version_id` | `uuid` | `NULL` | `FK -> context_versions(id) ON DELETE SET NULL` | Last `context_versions` row synced to/from the external record. |
| `last_synced_at` | `timestamptz` | `NULL` | | Timestamp of the last sync operation. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | External URL, remote ETag, or remote `updated_at`. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last update timestamp. |

---

## 7. Canvas Layout & Edge Routing (UI Only)

### `graph_node_positions`

Decoupled `(x, y)` canvas coordinates for top-level contexts and agents so dragging nodes on the canvas never mutates `agent_versions` or triggers DAG runs.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `layout_name` | `text` | `NOT NULL DEFAULT 'default'` | `PK` | Named layout preset (`default`). |
| `node_type` | `text` | `NOT NULL` | `PK`, `CHECK (node_type IN ('context', 'agent'))` | Discriminator for the canvas node (`context` or `agent`). |
| `node_id` | `uuid` | `NOT NULL` | `PK` | UUID of the `contexts` or `agents` row. |
| `x` | `double precision` | `NOT NULL` | | Horizontal canvas coordinate. |
| `y` | `double precision` | `NOT NULL` | | Vertical canvas coordinate. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last position save timestamp. |

### `graph_edge_routes`

Custom orthogonal/waypoint control points for canvas edges. Purely visual; DAG topology is defined exclusively by `agent_version_sources` and `agent_version_outputs`.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `layout_name` | `text` | `NOT NULL DEFAULT 'default'` | `PK` | Named layout preset (`default`). |
| `source_node_id` | `uuid` | `NOT NULL` | `PK` | Source canvas node UUID (`contexts.id` or `agents.id`). |
| `target_node_id` | `uuid` | `NOT NULL` | `PK` | Target canvas node UUID (`contexts.id` or `agents.id`). |
| `points` | `jsonb` | `NOT NULL DEFAULT '[]'::jsonb` | `CHECK (jsonb_typeof(points) = 'array')` | Ordered array of `{"x": number, "y": number}` bend/waypoint coordinates. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last route save timestamp. |

---

## 8. Auth0 mapping, membership, invitations & Enterprise SSO

Migration `013_auth0_and_tenant_onboarding.sql`. Tenant directory rows complement Auth0 Organizations (`tenants.auth0_org_id`) and Postgres RBAC (`rbac_groups` / `rbac_group_members`).

### `tenant_users`

Per-tenant Auth0 user directory and login telemetry (`user_id` = JWT `sub`).

- **RLS:** Tenant-isolated (`tenant_id`); `ENABLE` + `FORCE ROW LEVEL SECURITY`.

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `tenant_id` | `uuid` | `NOT NULL` | `PK`, `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `user_id` | `text` | `NOT NULL` | `PK` | Auth0 `sub` (or local dev user id). |
| `email` | `text` | `NOT NULL` | Indexed `(tenant_id, lower(email))` | Last known email from the identity provider. |
| `display_name` | `text` | `NULL` | | Optional display name. |
| `status` | `text` | `NOT NULL DEFAULT 'active'` | `CHECK (status IN ('active', 'suspended'))` | `suspended` users are rejected at login (`403`). |
| `first_seen_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | First login / upsert timestamp. |
| `last_seen_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Updated on each successful auth. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Row creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last profile/status update. |

### `tenant_invitations`

Email invitations into RBAC groups (Auth0 Organization invitation when Management API credentials are configured).

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 invitation id. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `email` | `text` | `NOT NULL` | `UNIQUE (tenant_id, lower(email)) WHERE status = 'pending'` | Invitee email. |
| `group_ids` | `uuid[]` | `NOT NULL DEFAULT '{}'` | | Target `rbac_groups.id` values to grant on accept. |
| `auth0_invitation_id` | `text` | `NULL` | | Auth0 Organization invitation id when provisioned. |
| `invite_url` | `text` | `NULL` | | Universal Login invitation URL for the invitee. |
| `invited_by` | `text` | `NOT NULL` | | Inviting user id (`actor_id`). |
| `status` | `text` | `NOT NULL DEFAULT 'pending'` | `CHECK (status IN ('pending', 'accepted', 'revoked', 'expired'))` | Invitation lifecycle. |
| `expires_at` | `timestamptz` | `NOT NULL DEFAULT now() + 7 days` | | Expiration (default seven days). |
| `accepted_by_user_id` | `text` | `NULL` | | Auth0 `sub` that accepted the invite. |
| `accepted_at` | `timestamptz` | `NULL` | | Acceptance timestamp. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last status update. |

### `tenant_sso_connections`

Per-tenant Enterprise SSO connection metadata (OIDC/SAML/Okta/Azure AD/Google Workspace); `auth0_connection_id` links to Auth0 when provisioned via Management API.

- **RLS:** Tenant-isolated (`tenant_id`).

| Column | Type | Nullable / Default | Keys & Constraints | Description |
|---|---|---|---|---|
| `id` | `uuid` | `NOT NULL` | `PK` | UUIDv7 connection row id. |
| `tenant_id` | `uuid` | `NOT NULL` | `FK -> tenants(id) ON DELETE CASCADE` | Owning tenant. |
| `name` | `text` | `NOT NULL` | `UNIQUE (tenant_id, name)` | Stable slug per tenant. |
| `display_name` | `text` | `NOT NULL` | | Label shown on the login button. |
| `strategy` | `text` | `NOT NULL` | `CHECK (strategy IN ('oidc', 'samlp', 'waad', 'google-apps', 'okta'))` | Auth0 connection strategy. |
| `auth0_connection_id` | `text` | `NULL` | `UNIQUE` where set | Auth0 connection id. |
| `status` | `text` | `NOT NULL DEFAULT 'pending_setup'` | `CHECK (status IN ('pending_setup', 'active', 'disabled'))` | Provisioning / enablement state. |
| `domains` | `text[]` | `NOT NULL DEFAULT '{}'` | | Email domains routed to this connection. |
| `show_as_button` | `boolean` | `NOT NULL DEFAULT true` | | Whether to show as a dedicated login button. |
| `assign_membership_on_login` | `boolean` | `NOT NULL DEFAULT true` | | Auto-add users to the Auth0 Organization on SSO login. |
| `ticket_url` | `text` | `NULL` | | Auth0 self-service SSO setup ticket URL when used. |
| `ticket_expires_at` | `timestamptz` | `NULL` | | Ticket expiry. |
| `metadata` | `jsonb` | `NOT NULL DEFAULT '{}'::jsonb` | | Non-secret IdP configuration hints. |
| `created_by` | `text` | `NOT NULL` | | User id that created the connection. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Creation timestamp. |
| `updated_at` | `timestamptz` | `NOT NULL DEFAULT now()` | | Last update timestamp. |
