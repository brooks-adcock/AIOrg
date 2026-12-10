-- AIOrg initial schema (from docs/architecture/data_architecture.md)
-- Applied via /docker-entrypoint-initdb.d on first boot.

create extension if not exists vector;

-- ============================================================================
-- 1. Tenants & Content-Addressed Blobs
-- ============================================================================

create table tenants (
  id uuid primary key, -- UUIDv7
  slug text not null unique,
  name text not null,
  monthly_token_budget bigint,
  max_concurrent_runs integer not null default 5 check (max_concurrent_runs > 0),
  created_at timestamptz not null default now()
);

create table blobs (
  tenant_id uuid not null references tenants(id) on delete cascade,
  sha256 text not null,
  content_type text not null default 'text/markdown',
  storage_mode text not null default 'snapshot' check (storage_mode in ('snapshot', 'delta')),
  base_sha256 text, -- null for snapshots; populated only if compacted to delta later
  compression text not null default 'zstd' check (compression in ('none', 'zstd', 'gzip')),
  raw_byte_size bigint not null check (raw_byte_size >= 0),
  stored_byte_size bigint not null check (stored_byte_size >= 0),
  storage_uri text not null, -- e.g. s3://<bucket>/<tenant_id>/blobs/<sha256>.zst
  created_at timestamptz not null default now(),
  primary key (tenant_id, sha256),
  foreign key (tenant_id, base_sha256) references blobs(tenant_id, sha256)
);

-- ============================================================================
-- 2. Contexts (Documents & Collections)
-- ============================================================================

create table contexts (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  parent_context_id uuid references contexts(id) on delete cascade, -- non-null for docs inside a collection
  node_kind text not null check (node_kind in ('document', 'collection', 'guidance')),
  path text not null, -- human-readable slug/path, e.g. 'raw/calls', 'research/product-gaps', 'product/prds/billing'
  title text not null,
  index_for_retrieval boolean not null default false,
  metadata jsonb not null default '{}'::jsonb, -- e.g. {"call_type": "prospect", "account": "acme", "source": "gong"}
  current_version_id uuid, -- null for collections; FK added after context_versions creation
  is_archived boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, path),
  check (node_kind in ('document', 'guidance') or current_version_id is null)
);

create index contexts_tenant_parent_idx
  on contexts (tenant_id, parent_context_id)
  where parent_context_id is not null and not is_archived;

create index contexts_tenant_metadata_gin_idx
  on contexts using gin (metadata jsonb_path_ops);

-- ============================================================================
-- 3. Connector Connections, Agents (LLM, Python Connectors, Custom) & DAG Edges
-- ============================================================================

-- Stores credential references (e.g. AWS Secrets Manager ARN), never raw secrets,
-- keeping versioned agent_versions.config safe to inspect and replay.
create table connector_connections (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  connector_type text not null, -- 'gong', 'google_meet', 'salesforce', 'jira', 'custom'
  name text not null,
  secret_ref text not null, -- e.g. AWS Secrets Manager ARN
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, name)
);

create index connector_connections_tenant_type_idx
  on connector_connections (tenant_id, connector_type);

create table agents (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  slug text not null, -- e.g. 'gong-sync', 'product-researcher', 'jira-story-writer'
  name text not null,
  department text not null, -- e.g. 'sales', 'marketing', 'product', 'engineering', 'cx'
  -- Auto-provisioned for LLM agents and inbound connectors ('document' or 'collection').
  -- Nullable for pure outbound sink connectors (e.g. push to Salesforce/Jira).
  output_context_id uuid references contexts(id),
  active_version_id uuid, -- FK added after agent_versions creation
  is_enabled boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, slug)
);

create unique index agents_output_context_idx
  on agents (tenant_id, output_context_id)
  where output_context_id is not null;

create table agent_versions (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  version_num integer not null check (version_num > 0),
  executor_kind text not null default 'llm' check (executor_kind in ('llm', 'python_connector', 'specialist')),
  -- LLM executor fields
  prompt text,
  model text,
  -- Python connector / custom agent handler fields
  handler_ref text, -- e.g. 'connectors.gong.sync_calls' or 'specialist.tavus_sdr'
  connection_id uuid references connector_connections(id) on delete restrict,
  config jsonb not null default '{}'::jsonb, -- non-secret config (filters, A/B variants, field mappings)
  trigger_mode text not null default 'reactive' check (trigger_mode in ('reactive', 'scheduled', 'webhook', 'manual')),
  debounce_seconds integer not null default 60 check (debounce_seconds >= 0),
  max_wait_seconds integer not null default 900 check (max_wait_seconds >= debounce_seconds),
  schedule_cron text, -- populated when trigger_mode = 'scheduled'
  created_by text not null,
  created_at timestamptz not null default now(),
  unique (tenant_id, agent_id, version_num),
  check (
    (executor_kind = 'llm' and prompt is not null and model is not null)
    or (executor_kind in ('python_connector', 'specialist') and handler_ref is not null)
  )
);

create index agent_versions_tenant_agent_idx
  on agent_versions (tenant_id, agent_id, version_num desc);

create index agent_versions_connection_idx
  on agent_versions (tenant_id, connection_id)
  where connection_id is not null;

alter table agents
  add constraint agents_active_version_fk
  foreign key (active_version_id) references agent_versions(id);

create index agents_active_version_idx on agents (active_version_id);

-- Stable ID-based input edges: renaming a context node never breaks DAG wiring.
create table agent_version_sources (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_version_id uuid not null references agent_versions(id) on delete cascade,
  source_context_id uuid not null references contexts(id) on delete restrict,
  slot_name text, -- named input role for custom/LLM agents, e.g. 'enablement_context'
  metadata_filter jsonb not null default '{}'::jsonb, -- JSONB containment (@>) filter for collection children
  read_mode text not null default 'full_doc' check (read_mode in ('full_doc', 'retrieval')),
  triggers_run boolean not null default true, -- false for static refs / feedback-loop reads (e.g. SDR enablement)
  created_at timestamptz not null default now(),
  unique (tenant_id, agent_version_id, source_context_id, metadata_filter)
);

create index agent_version_sources_version_idx
  on agent_version_sources (tenant_id, agent_version_id);

create index agent_version_sources_source_idx
  on agent_version_sources (tenant_id, source_context_id);

-- Materialized directed edges between active agents, derived by joining
-- upstream.output_context_id = downstream_source.source_context_id and cycle-checked on save.
create table agent_dependencies (
  tenant_id uuid not null references tenants(id) on delete cascade,
  upstream_agent_id uuid not null references agents(id) on delete cascade,
  downstream_agent_id uuid not null references agents(id) on delete cascade,
  primary key (tenant_id, upstream_agent_id, downstream_agent_id),
  check (upstream_agent_id <> downstream_agent_id)
);

create index agent_dependencies_downstream_idx
  on agent_dependencies (tenant_id, downstream_agent_id);

-- ============================================================================
-- 4. Execution Runs (Glitch-Free Queue + Audit Log)
-- ============================================================================

create table agent_runs (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  agent_version_id uuid not null references agent_versions(id),
  status text not null check (
    status in ('pending', 'running', 'succeeded', 'skipped_noop', 'failed', 'blocked_upstream')
  ),
  trigger_reason text not null check (
    trigger_reason in ('commit', 'upstream_wave', 'scheduled', 'webhook', 'manual', 'replay')
  ),
  -- False if marked pending only as a downstream waiter ("update is coming").
  -- Flipped to true once any direct source context actually commits a new version.
  has_direct_change boolean not null default false,
  run_after timestamptz not null default now(),
  first_marked_at timestamptz not null default now(), -- enforces max_wait_seconds cap
  idempotency_key text, -- hash(tenant_id, agent_version_id, sorted pinned source_version_ids)
  blocked_by_run_id uuid references agent_runs(id),
  worker_id text,
  attempt_count integer not null default 0,
  model text,
  input_tokens bigint not null default 0,
  output_tokens bigint not null default 0,
  cost_usd numeric(12, 6) not null default 0,
  error_message text,
  started_at timestamptz,
  finished_at timestamptz,
  created_at timestamptz not null default now()
);

-- Guarantees at most ONE coalesced pending run per agent at any moment.
create unique index agent_runs_one_pending_per_agent_idx
  on agent_runs (tenant_id, agent_id)
  where status = 'pending';

-- Guarantees at most ONE running execution per agent at any moment.
create unique index agent_runs_one_running_per_agent_idx
  on agent_runs (tenant_id, agent_id)
  where status = 'running';

-- Fast polling / dispatch for due pending runs
create index agent_runs_pending_due_idx
  on agent_runs (status, run_after, tenant_id)
  where status = 'pending';

-- Fast lookup for per-tenant concurrency & audit views
create index agent_runs_tenant_agent_created_idx
  on agent_runs (tenant_id, agent_id, created_at desc);

create index agent_runs_idempotency_idx
  on agent_runs (tenant_id, idempotency_key)
  where idempotency_key is not null;

create index agent_runs_blocked_by_idx
  on agent_runs (blocked_by_run_id)
  where blocked_by_run_id is not null;

-- Public embed / webhook entrypoints for interactive custom agents.
create table agent_surfaces (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  public_key text not null, -- embed key shown to browsers; never a provider API key
  allowed_origins text[] not null default '{}',
  rate_limit_config jsonb not null default '{}'::jsonb,
  is_enabled boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, public_key)
);

create index agent_surfaces_agent_idx
  on agent_surfaces (tenant_id, agent_id);

create unique index agent_surfaces_public_key_idx
  on agent_surfaces (public_key);

-- Live interactive sessions for custom agents (e.g. Tavus conversations).
create table agent_sessions (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  agent_version_id uuid not null references agent_versions(id),
  surface_id uuid references agent_surfaces(id) on delete set null,
  variant_key text, -- e.g. 'A' | 'B' for A/B custom agents
  external_session_id text, -- provider conversation/session id
  pinned_source_version_ids jsonb not null default '[]'::jsonb,
  status text not null default 'pending' check (
    status in ('pending', 'active', 'completed', 'failed', 'cancelled')
  ),
  duration_sec integer check (duration_sec is null or duration_sec >= 0),
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  ended_at timestamptz
);

create index agent_sessions_agent_created_idx
  on agent_sessions (tenant_id, agent_id, created_at desc);

create unique index agent_sessions_external_idx
  on agent_sessions (tenant_id, external_session_id)
  where external_session_id is not null;

-- Unified usage ledger for LLM runs and custom sessions (billing / caps).
create table usage_events (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid references agents(id) on delete set null,
  agent_version_id uuid references agent_versions(id) on delete set null,
  source_type text not null check (source_type in ('agent_run', 'agent_session', 'embedding')),
  source_id uuid,
  provider text not null, -- e.g. 'gemini', 'tavus', 'openai'
  meter_kind text not null, -- e.g. 'llm_input_tokens', 'llm_output_tokens', 'video_seconds'
  quantity numeric(20, 6) not null check (quantity >= 0),
  unit text not null, -- e.g. 'token', 'second'
  unit_cost_usd numeric(12, 6) not null default 0,
  cost_usd numeric(12, 6) not null default 0,
  metadata jsonb not null default '{}'::jsonb, -- e.g. {"variant_key":"A"}
  created_at timestamptz not null default now()
);

create index usage_events_tenant_created_idx
  on usage_events (tenant_id, created_at desc);

create index usage_events_tenant_agent_idx
  on usage_events (tenant_id, agent_id, created_at desc)
  where agent_id is not null;

-- ============================================================================
-- 5. Context Versions, Lineage & Citations
-- ============================================================================

create table context_versions (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  context_id uuid not null references contexts(id) on delete cascade,
  version_num integer not null check (version_num > 0),
  parent_version_id uuid references context_versions(id),
  reverted_to_version_id uuid references context_versions(id),
  blob_sha256 text not null,
  actor_type text not null check (actor_type in ('agent', 'human', 'connector')),
  actor_id text not null, -- agent_id, user_id, or connector_id
  agent_version_id uuid references agent_versions(id),
  run_id uuid references agent_runs(id), -- links multi-context atomic outputs from one run
  change_summary text not null default '',
  reviewed_at timestamptz,
  reviewed_by text,
  created_at timestamptz not null default now(),
  unique (tenant_id, context_id, version_num),
  foreign key (tenant_id, blob_sha256) references blobs(tenant_id, sha256)
);

alter table contexts
  add constraint contexts_current_version_fk
  foreign key (current_version_id) references context_versions(id);

create index contexts_current_version_idx on contexts (current_version_id);

-- Time-travel query: latest version of a context at or before timestamp T
create index context_versions_context_time_idx
  on context_versions (tenant_id, context_id, created_at desc);

-- Unreviewed agent changes inbox
create index context_versions_unreviewed_idx
  on context_versions (tenant_id, created_at desc)
  where actor_type = 'agent' and reviewed_at is null;

create index context_versions_run_idx
  on context_versions (tenant_id, run_id)
  where run_id is not null;

create index context_versions_blob_idx
  on context_versions (tenant_id, blob_sha256);

-- Normalized causal DAG lineage: exact upstream context versions read to produce this version.
create table version_sources (
  tenant_id uuid not null references tenants(id) on delete cascade,
  context_version_id uuid not null references context_versions(id) on delete cascade,
  source_version_id uuid not null references context_versions(id) on delete restrict,
  primary key (tenant_id, context_version_id, source_version_id)
);

-- Reverse lineage ("which downstream PRDs/stories were derived from call X?")
create index version_sources_source_idx
  on version_sources (tenant_id, source_version_id);

-- ============================================================================
-- 6. Hybrid Retrieval Index & Claim Citations
-- ============================================================================

create table context_chunks (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  context_id uuid not null references contexts(id) on delete cascade,
  context_version_id uuid not null references context_versions(id) on delete cascade,
  chunk_index integer not null check (chunk_index >= 0),
  content text not null,
  tsv tsvector generated always as (to_tsvector('english', content)) stored,
  embedding vector(1536), -- adjust dimension to match chosen embedding model
  metadata jsonb not null default '{}'::jsonb, -- denormalized context metadata + speaker/timestamp
  created_at timestamptz not null default now(),
  unique (tenant_id, context_version_id, chunk_index)
);

create index context_chunks_version_idx
  on context_chunks (tenant_id, context_version_id);

create index context_chunks_tsv_gin_idx
  on context_chunks using gin (tsv);

create index context_chunks_metadata_gin_idx
  on context_chunks using gin (metadata jsonb_path_ops);

create index context_chunks_embedding_hnsw_idx
  on context_chunks using hnsw (embedding vector_cosine_ops);

create table version_citations (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  context_version_id uuid not null references context_versions(id) on delete cascade,
  source_version_id uuid not null references context_versions(id) on delete restrict,
  source_chunk_id uuid references context_chunks(id) on delete set null,
  quote text,
  note text,
  created_at timestamptz not null default now()
);

create index version_citations_version_idx
  on version_citations (tenant_id, context_version_id);

create index version_citations_source_idx
  on version_citations (tenant_id, source_version_id);

-- ============================================================================
-- 7. Graph Editor Layout & Connector Sync Cursors
-- ============================================================================

-- Decoupled UI coordinates so dragging nodes never creates agent_versions or triggers runs.
create table graph_node_positions (
  tenant_id uuid not null references tenants(id) on delete cascade,
  layout_name text not null default 'default',
  node_type text not null check (node_type in ('context', 'agent')),
  node_id uuid not null, -- root input contexts.id or agents.id
  x double precision not null,
  y double precision not null,
  updated_at timestamptz not null default now(),
  primary key (tenant_id, layout_name, node_type, node_id)
);

create table connector_cursors (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  connection_id uuid not null references connector_connections(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  cursor_state jsonb not null default '{}'::jsonb,
  last_synced_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, connection_id, agent_id)
);

-- Maps internal contexts to external records so inbound connectors dedupe imports
-- (e.g. Gong call ID) and outbound connectors update instead of duplicating (e.g. Jira ENG-412, SFDC Opp).
create table external_object_links (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  connection_id uuid not null references connector_connections(id) on delete cascade,
  context_id uuid not null references contexts(id) on delete cascade,
  external_system text not null, -- 'gong', 'salesforce', 'jira'
  external_type text not null, -- 'call', 'opportunity', 'issue'
  external_id text not null, -- e.g. 'ENG-412', '0065e00000...'
  direction text not null check (direction in ('inbound', 'outbound', 'bidirectional')),
  last_synced_version_id uuid references context_versions(id) on delete set null,
  last_synced_at timestamptz,
  metadata jsonb not null default '{}'::jsonb, -- external URL, ETag/remote updated_at
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, connection_id, external_type, external_id)
);

create index external_object_links_context_idx
  on external_object_links (tenant_id, context_id);

create index external_object_links_last_version_idx
  on external_object_links (last_synced_version_id)
  where last_synced_version_id is not null;


-- ============================================================================
-- Row-Level Security
-- ============================================================================

alter table blobs enable row level security;
alter table blobs force row level security;
create policy tenant_isolation_policy on blobs
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table contexts enable row level security;
alter table contexts force row level security;
create policy tenant_isolation_policy on contexts
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table connector_connections enable row level security;
alter table connector_connections force row level security;
create policy tenant_isolation_policy on connector_connections
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agents enable row level security;
alter table agents force row level security;
create policy tenant_isolation_policy on agents
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agent_versions enable row level security;
alter table agent_versions force row level security;
create policy tenant_isolation_policy on agent_versions
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agent_version_sources enable row level security;
alter table agent_version_sources force row level security;
create policy tenant_isolation_policy on agent_version_sources
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agent_dependencies enable row level security;
alter table agent_dependencies force row level security;
create policy tenant_isolation_policy on agent_dependencies
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agent_runs enable row level security;
alter table agent_runs force row level security;
create policy tenant_isolation_policy on agent_runs
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agent_surfaces enable row level security;
alter table agent_surfaces force row level security;
create policy tenant_isolation_policy on agent_surfaces
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table agent_sessions enable row level security;
alter table agent_sessions force row level security;
create policy tenant_isolation_policy on agent_sessions
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table usage_events enable row level security;
alter table usage_events force row level security;
create policy tenant_isolation_policy on usage_events
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table context_versions enable row level security;
alter table context_versions force row level security;
create policy tenant_isolation_policy on context_versions
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table version_sources enable row level security;
alter table version_sources force row level security;
create policy tenant_isolation_policy on version_sources
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table context_chunks enable row level security;
alter table context_chunks force row level security;
create policy tenant_isolation_policy on context_chunks
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table version_citations enable row level security;
alter table version_citations force row level security;
create policy tenant_isolation_policy on version_citations
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table graph_node_positions enable row level security;
alter table graph_node_positions force row level security;
create policy tenant_isolation_policy on graph_node_positions
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table connector_cursors enable row level security;
alter table connector_cursors force row level security;
create policy tenant_isolation_policy on connector_cursors
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table external_object_links enable row level security;
alter table external_object_links force row level security;
create policy tenant_isolation_policy on external_object_links
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

-- ============================================================================
-- Application role (non-superuser; subject to RLS)
-- ============================================================================
do $$
begin
  if not exists (select from pg_roles where rolname = 'app_user') then
    create role app_user login password 'app_user';
  end if;
end $$;

grant usage on schema public to app_user;
grant select, insert, update, delete on all tables in schema public to app_user;
grant usage, select on all sequences in schema public to app_user;
alter default privileges in schema public grant select, insert, update, delete on tables to app_user;
alter default privileges in schema public grant usage, select on sequences to app_user;
-- tenants is looked up before tenant context is set
grant select on tenants to app_user;
