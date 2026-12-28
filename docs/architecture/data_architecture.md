# Data Architecture

PostgreSQL 17 (`pgvector`) + S3 data architecture for AIOrg's versioned context graph, glitch-free DAG execution, hybrid retrieval, graph-editor UX, and multi-tenant isolation.

Designed to stay modular (no monolithic server requirement) while keeping Postgres deployment-agnostic: identical DDL runs on local Docker `postgres:17`, managed RDS PostgreSQL, Neon, or Aurora Serverless v2.

---

## 1. Design Decisions

| Area | Decision | Rationale |
|---|---|---|
| **Context model** | Unified `contexts` tree (`node_kind`: `document`, `collection`, or `guidance`, linked via `parent_context_id`); universal **Properties + Markdown Body** item shape; `collection_mode` (`append_only` \| `keyed`) and optional `schema_ref` | Every standalone document, human-owned guidance doc (`inputs = []`), and collection child item shares one versioned `Properties + Markdown Body` structure; `append_only` collections (`Conversations`, `Meetings`) take immutable event items from multiple writers while `keyed` collections (`PRDs`, `Bugs`, `Stories`, `Issues`, `Accounts`, `Opportunities`) upsert/version items in place by key/ID. |
| **Graph-editor wiring** | Relational `agent_version_sources` for `Context → Agent` inputs and `agent_version_outputs` for `Agent → Context` / `Agent → Agent` outputs (with DB triggers enforcing single-writer on `document` and zero-writer on `guidance`) | Single `document` nodes keep single-writer ownership while multiple agents/connectors can write to the same `collection` (or target MCP connectors) without a redundant `agents.output_context_id` column or JSON config hacks. |
| **Executors & templates** | Unified `agents` / `agent_versions` (`executor_kind`: `llm`, `python_connector`, or `specialist`), `allow_internet_access` on `llm`, plus extended global `node_templates` (agent + context catalogs, Pull/Push connector templates, recommended Context paths) and global chat co-editing | Standard `llm` agents cover distillation, web-enabled research (`allow_internet_access`), and tool handoffs via materialized best-practice templates; `specialist` is reserved for live Tavus Conversation embeds (`Inbound SDR`, `In-App AI Support`) and `Agent Supervisor`; the Node Creation Wizard filters `node_templates` by `target_type`, kind, provider, and `direction`; accepting a co-edited draft creates a new `agent_version`. |
| **Node flags & RBAC** | `node_flags` (AI/human red flags with address lifecycle) + 4-level group RBAC (`minimum` \| `view` \| `edit` \| `admin`) on department swimlanes or individual nodes (more specific wins) | `Agent Supervisor` and humans attach actionable concerns directly to nodes; swimlane defaults avoid per-node ACL drudgery while node overrides handle sensitive contexts or connectors. |
| **Specialist agent surfaces & sessions** | `agent_surfaces` (public embed keys) + `agent_sessions` (live external correlation) | Interactive specialist agents expose embeds/webhooks without putting Tavus/provider keys in the browser; sessions pin `agent_version_id`, `variant_key`, and upstream `source_version_ids` for provenance. |
| **Usage metering & billing** | Holistic **AIOrg Token** currency (`10,000 AIOrg Tokens = $1.00`) on `tenants.token_balance`; materialized `provider_base_costs`; append-only `usage_events` + RLS `billing_ledger_entries`; cost+ margin via `coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)` | One ledger covers LLM, chat, MCP, Tavus, document commits, embeddings, and Lambda compute; `UsageMeter.check_allowance` gates on `status = 'active'`, `token_balance > 0`, and `monthly_token_budget` (`402`); Stripe credits via webhook-idempotent ledger rows. |
| **Canvas layout** | Separate `graph_node_positions` table | Moving boxes on the canvas persists layout without creating new `agent_versions` or triggering runs. |
| **Versioning & lineage** | Append-only `context_versions` + normalized `version_sources` (no branching) | Full time-travel, diffs, blame, and replay in simple relational tables without reinventing Git branching/merging. |
| **Blob storage** | Immutable `zstd`-compressed full snapshots in S3 keyed by `sha256` | O(1) reads, tiny cost for right-sized whole docs, keeps Postgres lean; `storage_mode` allows transparent background delta compaction later if needed. |
| **Human review** | Auto-publish with `change_summary` and `reviewed_at`; edits/reverts append new versions | Unblocks autonomous operations while preserving auditability and easy rollback; prompt tuning stays orthogonal (`agent_versions`). |
| **DAG propagation** | Glitch-free "update is coming" wave marking via `agent_dependencies` + `agent_runs` | Diamond joins (`A -> B, C -> D`) wait automatically for in-flight ancestors without stalling on unrelated quiet branches; no-ops short-circuit cleanly. |
| **Retrieval** | Per-context `index_for_retrieval` flag populating `context_chunks` (`pgvector` + FTS + JSONB) | Hybrid search over raw transcripts (and optionally distilled docs for UI search) while agents read distilled contexts as whole documents. |
| **Multi-tenancy** | Shared schema with `tenant_id` + enforced Postgres RLS | Database-enforced tenant isolation at $0 per-tenant infra overhead. |
| **External API & MCP access** | `tenants.mcp_policy` / `tenants.api_policy` ceilings (`disabled \| read_only \| read_write`); `mcp_oauth_*` + `api_keys` with hashed tokens; `SECURITY DEFINER` resolvers for bearer lookup | OAuth 2.1 + PKCE and Personal API Keys authenticate without a session JWT; tenant policy caps effective token scope and can disable channels entirely. |
| **In-app chat** | Per-user `chat_threads` / `chat_messages` with tool-loop persistence (`thinking_steps`, `tool_calls`, `ui_cards`, `ui_effects`) | Chat reuses the same MCP tool catalog and SME assessment gates as `/mcp`; turns record `usage_events.source_type = 'chat_turn'`. |
| **Keys & types** | App-generated time-ordered **UUIDv7** PKs, `text`, `timestamptz`, `bigint`, `numeric(12,6)` | Avoids B-tree index fragmentation of UUIDv4 with zero extra DB extensions required on PG 17. |

---

## 2. Entity Relationship Overview

```
tenants (auth0_org_id, mcp_policy, api_policy, token_balance, margin_pct, Stripe metadata, auto_reload, status lifecycle)
 ├── platform_billing_settings (singleton default_margin_pct, default_starter_tokens, allow_self_signup)
 ├── tenant_users | tenant_invitations | tenant_sso_connections (Auth0 directory + Enterprise SSO; tenant RLS)
 ├── provider_base_costs (meter_key → raw_unit_cost_usd)
 ├── billing_ledger_entries (token credits/debits, Stripe idempotency keys)
 ├── backoffice_staff | backoffice_audit_log (staff-only; no app_user table grants)
 ├── mcp_oauth_clients (global, no RLS) ──► referenced by mcp_oauth_codes / grants
 ├── mcp_oauth_codes (PKCE authorization codes, tenant RLS)
 ├── mcp_oauth_grants (access + refresh token hashes, tenant RLS)
 ├── api_keys (personal API key hashes, tenant RLS)
 ├── chat_threads ──► chat_messages (per-user assistant turns + UI payloads)
 ├── blobs (tenant_id, sha256) ──────────────────────────► S3: <tenant_id>/blobs/<sha256>.zst
 ├── contexts (node_kind: document|collection|guidance, collection_mode: append_only|keyed, parent_context_id, current_version_id, schema_ref, department, is_enabled, index_for_retrieval)
 │    ├── context_versions (version_num, blob_sha256 [Properties + Markdown Body], actor, run_id, change_summary, reviewed_at)
 │    ├── crm_accounts | crm_opportunities | crm_contacts (context_id PK/FK, tenant-scoped projections)
 │    └── context_entity_links (source_context_id → account/opportunity context for revenue rollups)
 │         ├── version_sources (context_version_id ──► source_version_id)
 │         ├── version_citations (source_version_id, chunk_id, quote)
 │         └── context_chunks (content, tsv, embedding, metadata)
 ├── agents (description, department, active_version_id, is_enabled)
 │    ├── agent_versions (executor_kind: llm|python_connector|specialist, prompt/model/allow_internet_access OR handler_ref/config, template_ref, trigger_policy)
 │    │    ├── agent_version_sources (source_context_id, slot_name, metadata_filter, read_mode, triggers_run)
 │    │    └── agent_version_outputs (target_context_id OR target_agent_id)
 │    ├── agent_dependencies (upstream_agent_id ──► downstream_agent_id)  [validated acyclic]
 │    ├── agent_runs (pending | running | succeeded | skipped_noop | failed | blocked_upstream)
 │    ├── agent_surfaces (public_key, allowed_origins)  [embed / public entrypoints for specialist agents]
 │    └── agent_sessions (variant_key, external_session_id, pinned_source_version_ids)
 ├── node_templates (target_type agent|context, executor_kind|null, context_node_kind|null, direction pull|push, handler_ref, defaults + recommended_input_paths/output_paths)
 ├── node_flags (agent_id OR context_id, concern, author_type, author_id, addressed, addressed_by, addressed_at)
 ├── rbac_groups ──► rbac_swimlane_permissions (department, permission_level) & rbac_node_permissions (agent_id OR context_id, permission_level)
 ├── usage_events (source_type: agent_run | agent_session | embedding | mcp_tool | chat_turn | document_commit | compute; raw_cost_usd, aiorg_tokens, margin_pct)
 ├── connector_connections (secret_ref ──► AWS Secrets Manager / platform env)
 │    ├── connector_cursors (polling checkpoints)
 │    └── external_object_links (context_id ◄──► external_system/external_id, last_synced_version_id)
 └── graph_node_positions (layout_name, node_type: context|agent, node_id, x, y)
```

---

## 3. PostgreSQL 17 Schema (DDL)

```sql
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
  mcp_policy text not null default 'read_write'
    check (mcp_policy in ('disabled', 'read_only', 'read_write')),
  api_policy text not null default 'read_write'
    check (api_policy in ('disabled', 'read_only', 'read_write')),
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
  collection_mode text check (collection_mode is null or collection_mode in ('append_only', 'keyed')),
  path text not null, -- human-readable slug/path, e.g. 'raw/calls', 'research/product-gaps', 'product/prds/billing'
  title text not null,
  description text not null default '', -- canvas subtitle / context summary
  department text not null default 'unassigned', -- e.g. 'sales', 'marketing', 'product', 'engineering', 'cx', 'operations'
  is_enabled boolean not null default true,
  index_for_retrieval boolean not null default false,
  metadata jsonb not null default '{}'::jsonb, -- Structured Properties header fields (merged with Markdown Body in blob)
  schema_ref text, -- e.g. 'specialist.crm_account'; defines typed property schema for collection items or documents
  current_version_id uuid, -- null for collections; FK added after context_versions creation
  is_archived boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, path),
  check (node_kind in ('document', 'guidance') or current_version_id is null),
  check ((node_kind = 'collection' and collection_mode is not null) or (node_kind <> 'collection' and collection_mode is null))
);

create index contexts_tenant_parent_idx
  on contexts (tenant_id, parent_context_id)
  where parent_context_id is not null and not is_archived;

create index contexts_tenant_metadata_gin_idx
  on contexts using gin (metadata jsonb_path_ops);

create index contexts_tenant_schema_ref_idx
  on contexts (tenant_id, schema_ref)
  where schema_ref is not null;

-- Typed projections for specialist CRM contexts (1:1 with context documents).
create table crm_accounts (
  context_id uuid primary key references contexts(id) on delete cascade,
  tenant_id uuid not null references tenants(id) on delete cascade,
  name text not null,
  domain text,
  lifecycle_stage text not null default 'prospect'
    check (lifecycle_stage in ('prospect', 'customer', 'churned', 'disqualified')),
  owner text,
  arr_cents bigint not null default 0 check (arr_cents >= 0),
  renewal_date date,
  commercial_source text not null default 'aiorg'
    check (commercial_source in ('aiorg', 'salesforce')),
  relationship_status text not null default 'new',
  health_score integer check (health_score is null or (health_score >= 0 and health_score <= 100)),
  next_step text not null default '',
  summary text not null default '',
  updated_at timestamptz not null default now()
);

create index crm_accounts_tenant_lifecycle_idx
  on crm_accounts (tenant_id, lifecycle_stage);

create index crm_accounts_tenant_domain_idx
  on crm_accounts (tenant_id, lower(domain))
  where domain is not null;

create table crm_opportunities (
  context_id uuid primary key references contexts(id) on delete cascade,
  tenant_id uuid not null references tenants(id) on delete cascade,
  account_context_id uuid not null references crm_accounts(context_id) on delete cascade,
  name text not null,
  stage text not null default 'discovery',
  amount_cents bigint not null default 0 check (amount_cents >= 0),
  probability_pct integer not null default 0
    check (probability_pct >= 0 and probability_pct <= 100),
  close_date date,
  is_closed boolean not null default false,
  is_won boolean not null default false,
  owner text,
  commercial_source text not null default 'aiorg'
    check (commercial_source in ('aiorg', 'salesforce')),
  qualification_framework text,
  qualification_summary text not null default '',
  next_step text not null default '',
  blockers text not null default '',
  updated_at timestamptz not null default now(),
  check (not is_won or is_closed)
);

create index crm_opportunities_tenant_account_idx
  on crm_opportunities (tenant_id, account_context_id);

create index crm_opportunities_tenant_open_idx
  on crm_opportunities (tenant_id, is_closed);

create table crm_contacts (
  context_id uuid primary key references contexts(id) on delete cascade,
  tenant_id uuid not null references tenants(id) on delete cascade,
  account_context_id uuid not null references crm_accounts(context_id) on delete cascade,
  full_name text not null,
  email text,
  title text,
  phone text,
  role text not null default '',
  sentiment text not null default '',
  commercial_source text not null default 'aiorg'
    check (commercial_source in ('aiorg', 'salesforce')),
  updated_at timestamptz not null default now()
);

create unique index crm_contacts_tenant_email_idx
  on crm_contacts (tenant_id, lower(email))
  where email is not null;

create index crm_contacts_tenant_account_idx
  on crm_contacts (tenant_id, account_context_id);

-- ============================================================================
-- 3. Connector Connections, Agents (LLM, Python Connectors, Specialist) & DAG Edges
-- ============================================================================

-- Stores provider-scoped credential references (e.g. AWS Secrets Manager ARN or local vault ref),
-- never raw secrets, backing the tenant-admin "Connection Secrets" view and connector dropdowns.
create table connector_connections (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  connector_type text not null, -- provider scope: 'gong', 'zoom', 'salesforce', 'zendesk', 'jira', 'notion', 'github', 'cursor', 'tavus'
  name text not null, -- human label shown in Connection Secrets & connector Configure dropdown, e.g. 'Prod Salesforce'
  secret_ref text not null, -- AWS Secrets Manager ARN, 'vault:<id>', or 'env:<VAR>'
  masked_hint text not null default '', -- e.g. '••••4f9a' (write-only secret values are never returned by API)
  metadata jsonb not null default '{}'::jsonb, -- non-secret provider fields (e.g. subdomain, instance_url)
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, name)
);

create index connector_connections_tenant_type_idx
  on connector_connections (tenant_id, connector_type);

create table agents (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  slug text not null, -- e.g. 'gong-pull', 'product-researcher', 'jira-push'
  name text not null,
  description text not null default '', -- canvas subtitle / agent responsibility summary
  department text not null, -- e.g. 'sales', 'marketing', 'product', 'engineering', 'cx', 'operations'
  active_version_id uuid, -- FK added after agent_versions creation
  is_enabled boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, slug)
);

create table agent_versions (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  version_num integer not null check (version_num > 0),
  executor_kind text not null default 'llm' check (executor_kind in ('llm', 'python_connector', 'specialist')),
  -- LLM executor fields
  prompt text,
  model text,
  allow_internet_access boolean not null default false,
  template_ref text, -- materialized best-practice template slug when initialized/applied from a template
  -- Python connector / specialist agent handler fields
  handler_ref text, -- e.g. 'connectors.gong.sync_calls', 'specialist.tavus_sdr', 'specialist.agent_supervisor'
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
  slot_name text, -- named input role for specialist/LLM agents, e.g. 'enablement_context'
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

-- Stable ID-based output edges (0..n): supports multi-writer collections, multi-context syncs
-- (e.g. Salesforce Pull -> Accounts + Opportunities), and agent -> MCP-connector edges.
create table agent_version_outputs (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_version_id uuid not null references agent_versions(id) on delete cascade,
  target_context_id uuid references contexts(id) on delete restrict,
  target_agent_id uuid references agents(id) on delete restrict, -- MCP boundary connector target
  slot_name text,
  created_at timestamptz not null default now(),
  check (num_nonnulls(target_context_id, target_agent_id) = 1)
);

create index agent_version_outputs_version_idx
  on agent_version_outputs (tenant_id, agent_version_id);

create unique index agent_version_outputs_context_idx
  on agent_version_outputs (tenant_id, agent_version_id, target_context_id)
  where target_context_id is not null;

create unique index agent_version_outputs_agent_idx
  on agent_version_outputs (tenant_id, agent_version_id, target_agent_id)
  where target_agent_id is not null;

create index agent_version_outputs_target_context_idx
  on agent_version_outputs (tenant_id, target_context_id)
  where target_context_id is not null;

create index agent_version_outputs_target_agent_idx
  on agent_version_outputs (tenant_id, target_agent_id)
  where target_agent_id is not null;

-- Global wizard + seed catalog: agent templates (llm, specialist, python_connector), context templates,
-- and directional connector / paired-agent presets (Pull / Push) with recommended Context wiring paths.
create table node_templates (
  slug text primary key,
  name text not null,
  description text not null default '',
  target_type text not null default 'agent' check (target_type in ('agent', 'context')),
  executor_kind text check (executor_kind is null or executor_kind in ('llm', 'python_connector', 'specialist')),
  context_node_kind text check (context_node_kind is null or context_node_kind in ('document', 'collection', 'guidance')),
  target_connector_type text, -- optional provider pairing (e.g. 'cursor', 'zendesk', 'salesforce', 'gong')
  direction text check (direction is null or direction in ('pull', 'push')),
  handler_ref text,
  default_model text,
  default_prompt text,
  default_allow_internet_access boolean not null default false,
  default_config jsonb not null default '{}'::jsonb,
  default_collection_mode text check (
    default_collection_mode is null or default_collection_mode in ('append_only', 'keyed')
  ),
  default_schema_ref text,
  default_markdown text,
  default_properties jsonb not null default '{}'::jsonb,
  recommended_input_paths text[] not null default '{}',
  recommended_output_paths text[] not null default '{}',
  created_at timestamptz not null default now(),
  check (
    (target_type = 'agent'
      and executor_kind is not null
      and context_node_kind is null)
    or (target_type = 'context'
      and context_node_kind is not null
      and executor_kind is null)
  )
);

-- First-class Red Flags on any canvas node (authored primarily by Agent Supervisor AI, or by humans).
create table node_flags (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid references agents(id) on delete cascade,
  context_id uuid references contexts(id) on delete cascade,
  concern text not null,
  suggested_template_ref text references node_templates(slug),
  author_type text not null check (author_type in ('agent', 'human')),
  author_id text not null,
  addressed boolean not null default false,
  addressed_by text,
  addressed_at timestamptz,
  created_at timestamptz not null default now(),
  check (num_nonnulls(agent_id, context_id) = 1)
);

create index node_flags_agent_idx
  on node_flags (tenant_id, agent_id, addressed)
  where agent_id is not null;

create index node_flags_context_idx
  on node_flags (tenant_id, context_id, addressed)
  where context_id is not null;

-- 4-level Group RBAC on department swimlanes and individual nodes (more specific node rule overrides swimlane).
create table rbac_groups (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  slug text not null,
  name text not null,
  description text not null default '',
  idp_group_name text, -- optional SSO/IdP group claim mapping from Auth0 Organization connection
  is_tenant_admin boolean not null default false, -- grants Users & Access / org-admin (implies can_manage_secrets)
  can_manage_secrets boolean not null default false, -- grants Connection Secrets management
  created_at timestamptz not null default now(),
  unique (tenant_id, slug)
);

create table rbac_group_members (
  tenant_id uuid not null references tenants(id) on delete cascade,
  group_id uuid not null references rbac_groups(id) on delete cascade,
  user_id text not null, -- Auth0 sub (or local dev user id)
  created_at timestamptz not null default now(),
  primary key (tenant_id, group_id, user_id)
);

create table rbac_swimlane_permissions (
  tenant_id uuid not null references tenants(id) on delete cascade,
  group_id uuid not null references rbac_groups(id) on delete cascade,
  department text not null,
  permission_level text not null check (permission_level in ('minimum', 'view', 'edit', 'admin')),
  updated_at timestamptz not null default now(),
  primary key (tenant_id, group_id, department)
);

create table rbac_node_permissions (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  group_id uuid not null references rbac_groups(id) on delete cascade,
  agent_id uuid references agents(id) on delete cascade,
  context_id uuid references contexts(id) on delete cascade,
  permission_level text not null check (permission_level in ('minimum', 'view', 'edit', 'admin')),
  updated_at timestamptz not null default now(),
  check (num_nonnulls(agent_id, context_id) = 1)
);

create unique index rbac_node_permissions_agent_idx
  on rbac_node_permissions (tenant_id, group_id, agent_id)
  where agent_id is not null;

create unique index rbac_node_permissions_context_idx
  on rbac_node_permissions (tenant_id, group_id, context_id)
  where context_id is not null;

-- Materialized directed edges between active agents, derived by joining
-- active agent_version_outputs to downstream agent_version_sources (or direct target_agent_id) and cycle-checked on save.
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
  langfuse_trace_id text, -- correlates run/nodelets with Langfuse observability traces
  nodelet_count integer not null default 1 check (nodelet_count > 0),
  completed_nodelet_count integer not null default 0 check (completed_nodelet_count >= 0),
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

-- Public embed / webhook entrypoints for interactive specialist agents.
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

-- Live interactive sessions for specialist agents (e.g. Tavus conversations).
create table agent_sessions (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid not null references agents(id) on delete cascade,
  agent_version_id uuid not null references agent_versions(id),
  surface_id uuid references agent_surfaces(id) on delete set null,
  variant_key text, -- e.g. 'A' | 'B' for A/B specialist agents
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

-- Unified usage ledger for LLM runs and specialist sessions (billing / caps).
create table usage_events (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_id uuid references agents(id) on delete set null,
  agent_version_id uuid references agent_versions(id) on delete set null,
  source_type text not null check (source_type in (
    'agent_run', 'agent_session', 'embedding', 'mcp_tool', 'chat_turn'
  )),
  source_id uuid,
  provider text not null, -- e.g. 'anthropic', 'google', 'bedrock', 'tavus'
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

-- Links operational contexts (e.g. product gaps) to CRM account/opportunity contexts for SQL rollups.
create table context_entity_links (
  id uuid primary key, -- UUIDv7
  tenant_id uuid not null references tenants(id) on delete cascade,
  source_context_id uuid not null references contexts(id) on delete cascade,
  entity_context_id uuid not null references contexts(id) on delete cascade,
  entity_kind text not null check (entity_kind in ('account', 'opportunity')),
  link_kind text not null,
  confidence numeric(4, 3) check (confidence is null or (confidence >= 0 and confidence <= 1)),
  source_version_id uuid references context_versions(id) on delete set null,
  note text not null default '',
  created_by text not null,
  created_at timestamptz not null default now(),
  unique (tenant_id, source_context_id, entity_context_id, link_kind)
);

create index context_entity_links_source_idx
  on context_entity_links (tenant_id, source_context_id);

create index context_entity_links_entity_idx
  on context_entity_links (tenant_id, entity_context_id);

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
```

### 3.1 Additive migration: `services/db/migrations/010_mcp_api_access_and_chat.sql`

Shipped in change `26_12_16_mcp` (Phase 6C). Extends tenants, adds MCP OAuth + Personal API Key storage, in-app chat tables, broadens `usage_events.source_type`, and installs cross-tenant `SECURITY DEFINER` resolvers granted to `app_user`.

#### Tenant policy ceilings (`tenants`)

| Column | Type | Default | Constraint |
|---|---|---|---|
| `mcp_policy` | `text` | `'read_write'` | `disabled \| read_only \| read_write` — caps MCP OAuth consent scopes and downgrades MCP bearer effective scope |
| `api_policy` | `text` | `'read_write'` | same enum — caps Personal API Key issuance and downgrades PAT bearer effective scope |

Updates run through `update_tenant_access_policies(p_tenant_id, p_mcp_policy, p_api_policy)` (`SECURITY DEFINER`), which raises `tenant context mismatch` unless `p_tenant_id` matches `current_setting('app.current_tenant_id')`.

#### `mcp_oauth_clients` (global registry, **no RLS**)

| Column | Notes |
|---|---|
| `id` | `uuid` PK |
| `client_id` | `text` unique (`mcp_client_…` issued by API) |
| `client_name` | `text` |
| `redirect_uris` | `text[]` |
| `created_at` | `timestamptz` |

`GRANT select, insert, update, delete` to `app_user`.

#### `mcp_oauth_codes` (tenant RLS)

PK `code_hash` (`sha256` of one-time authorization code). FK `tenant_id → tenants`, `client_id → mcp_oauth_clients(client_id)`. Stores consenting `user_id`, snapshot `group_slugs[]`, granted `scope` (`read_only \| read_write`), PKCE `code_challenge` + `code_challenge_method` (check: `S256` only), `redirect_uri`, `expires_at`, optional `used_at`.

Index: `(tenant_id, expires_at)`. Policy `tenant_isolation_policy` on `tenant_id = current_setting('app.current_tenant_id')::uuid`.

#### `mcp_oauth_grants` (tenant RLS)

| Column | Notes |
|---|---|
| `id` | `uuid` PK |
| `tenant_id`, `client_id`, `client_name`, `user_id` | Owning user + registering client metadata |
| `group_slugs` | `text[]` snapshot at consent |
| `scope` | `read_only \| read_write` |
| `access_token_hash`, `refresh_token_hash` | unique `sha256` of `aiorg_mcp_…` / `aiorg_mcpr_…` secrets |
| `masked_hint` | display-only prefix/suffix |
| `last_used_at`, `expires_at`, `revoked_at`, `created_at` | rotation + audit |

Indexes: `(tenant_id, user_id, created_at desc)`, `access_token_hash`, `refresh_token_hash`. Same `tenant_isolation_policy` as codes.

#### `api_keys` (tenant RLS)

Per-user Personal API Keys (`aiorg_pat_…` prefix at issuance). Columns: `id`, `tenant_id`, `user_id`, `group_slugs[]`, `name`, `scope` (`read_only \| read_write`), unique `token_hash`, `masked_hint`, `last_used_at`, optional `expires_at`, `revoked_at`, `created_at`. Index `(tenant_id, user_id, created_at desc)` + `token_hash`. Tenant RLS policy.

#### `chat_threads` / `chat_messages` (tenant RLS, per-user rows)

**`chat_threads`:** `id`, `tenant_id`, `user_id`, `title` (default `'New chat'`), `model` (default `'claude-sonnet-4-6'`), rolling `context_tokens`, `context_window_tokens` (default `200000`), `total_input_tokens`, `total_output_tokens`, `total_cost_usd`, optional `summary`, optional `parent_thread_id` (self-FK), `created_at`, `updated_at`. Index `(tenant_id, user_id, updated_at desc)`.

**`chat_messages`:** `id`, `tenant_id`, `thread_id` (FK cascade), `role` (`user \| assistant`), `content`, `thinking_steps jsonb`, `tool_calls jsonb`, `ui_cards jsonb`, `ui_effects jsonb`, `referenced_thread_ids uuid[]`, per-turn `input_tokens` / `output_tokens` / `cost_usd`, `created_at`. Index `(tenant_id, thread_id, created_at asc)`.

API handlers scope reads/writes to `auth.actor_id` in addition to RLS `tenant_id`.

#### `usage_events.source_type`

Check constraint extended to include `'mcp_tool'` (MCP `tools/call` metering, `provider = 'aiorg_mcp'`, `meter_kind = 'mcp_tool_call'`) and `'chat_turn'` (in-app assistant turns).

#### `SECURITY DEFINER` resolver functions (granted `EXECUTE` to `app_user`)

Cross-tenant lookups run on a connection **without** `app.current_tenant_id` set (token endpoint + bearer resolution):

| Function | Purpose |
|---|---|
| `resolve_mcp_oauth_code_by_hash(text)` | Authorization-code exchange; joins `tenants.mcp_policy` |
| `resolve_mcp_oauth_grant_by_access_hash(text)` | MCP access bearer (`aiorg_mcp_…`) |
| `resolve_mcp_oauth_grant_by_refresh_hash(text)` | Refresh rotation (`aiorg_mcpr_…`) |
| `resolve_api_key_by_hash(text)` | PAT bearer; joins `tenants.api_policy` |
| `update_tenant_access_policies(uuid, text, text)` | Admin PATCH for `mcp_policy` / `api_policy` under tenant context |

All resolver functions `SET search_path = public`.

### 3.2 Additive migrations: `011_usage_and_billing.sql` & `012_backoffice_functions.sql`

Shipped in change `26_12_25_billing`. `011_usage_and_billing.sql` extends `tenants` and `usage_events`, adds platform billing catalog tables, tenant-visible ledger, backoffice staff/audit tables, widens `agent_runs.status`, updates `claim_ready_agent_runs`, and installs tenant billing `SECURITY DEFINER` helpers; `012_backoffice_functions.sql` installs the cross-tenant `backoffice_*` `SECURITY DEFINER` RPCs (granted `EXECUTE` to `app_user` where noted).

#### `tenants` — AIOrg Token balance, margin, Stripe, auto-reload, §9.5 lifecycle

| Column | Type | Default / notes |
|---|---|---|
| `token_balance` | `numeric(18, 2)` | `NOT NULL DEFAULT 0` — sole prepaid balance in **AIOrg Tokens** |
| `margin_pct` | `numeric(5, 2)` | `NULL` — per-tenant cost+ margin override; `CHECK` ∈ `[0, 100)` when set |
| `stripe_customer_id` | `text` | unique partial index when not null |
| `stripe_default_payment_method_id`, `payment_method_brand`, `payment_method_last4`, `payment_method_exp_month`, `payment_method_exp_year` | card metadata for UI / off-session auto-reload |
| `auto_reload_enabled` | `boolean` | `NOT NULL DEFAULT false` |
| `auto_reload_threshold_tokens` | `numeric(18, 2)` | `NOT NULL DEFAULT 500000.00`, `>= 0` |
| `auto_reload_pack_id` | `text` | `NOT NULL DEFAULT 'growth_500'` |
| `billing_email` | `text` | optional receipt email |
| `status` | `text` | `NOT NULL DEFAULT 'active'` — `active \| flagged_for_deletion \| purged` |
| `flagged_for_deletion_at`, `purge_scheduled_at`, `purged_at` | `timestamptz` | §9.5 tenant offboarding (`docs/devops_plan.md`) |

Effective sell margin: `coalesce(tenants.margin_pct, platform_billing_settings.default_margin_pct, 30.00)`.

#### `platform_billing_settings` (singleton, **no RLS**)

Single row (`id boolean PRIMARY KEY DEFAULT true CHECK (id)`): `default_margin_pct numeric(5, 2) NOT NULL DEFAULT 30.00`, `updated_at`, `updated_by`. `GRANT SELECT` to `app_user`.

#### `provider_base_costs` (global catalog, **no RLS**)

Materialized vendor unit rates keyed by `meter_key` (e.g. `anthropic:claude-sonnet-4-6:input`, `tavus:video_seconds`, `aws:lambda_gb_seconds`, `aws:document_commit`). Columns: `provider`, `meter_kind`, `unit`, `display_unit`, `display_multiplier`, `raw_unit_cost_usd`, `source`, `last_synced_at`, `updated_at`. Seeded at migration; synced/edited via backoffice. `GRANT SELECT` to `app_user`.

#### `usage_events` extensions

- `source_type` check widened to include `'document_commit'` and `'compute'` (alongside `'agent_run'`, `'agent_session'`, `'embedding'`, `'mcp_tool'`, `'chat_turn'`).
- `raw_cost_usd numeric(12, 6) NOT NULL DEFAULT 0` — vendor COGS for the row.
- `aiorg_tokens numeric(18, 2) NOT NULL DEFAULT 0` — customer burn at `10,000` tokens per billed USD.
- `margin_pct numeric(5, 2) NOT NULL DEFAULT 30.00` — margin snapshot used when the row was recorded.

#### `billing_ledger_entries` (tenant RLS)

Append-only tenant ledger for credits and debits: `entry_type` ∈ `seed_grant`, `checkout_purchase`, `auto_reload`, `manual_adjustment`, `usage_debit`, `refund`; `amount_tokens`, `balance_after_tokens`, `paid_amount_usd`, `bonus_pct`, optional `pack_id`, optional `usage_event_id`, `description`, `actor_id`, `metadata`.

Stripe idempotency (multi-key deduplication):

| Key column | Index |
|---|---|
| `stripe_event_id` | `UNIQUE` |
| `stripe_invoice_id` | unique partial where not null |
| `stripe_checkout_session_id` | unique partial where not null |

Also optional `stripe_payment_intent_id`, `invoice_pdf_url`, `hosted_invoice_url`. Policy `tenant_isolation_policy` on `tenant_id`.

#### `backoffice_staff` / `backoffice_audit_log` (staff-only)

- **`backoffice_staff`:** `email` PK, `display_name`, `role` (default `founder`), `is_active`, `created_at`. No `GRANT` to `app_user` — verified via `backoffice_verify_staff`.
- **`backoffice_audit_log`:** append-only `id`, `actor_id`, `action`, `target_tenant_id`, `resource_id`, **`reason` (required)**, `before_state`, `after_state`, `ip_address`, `request_id`, `created_at`. No direct `app_user` table access; written via `backoffice_insert_audit_log`.

#### `agent_runs.status`

Check constraint adds `'cancelled'` (e.g. tenant flag-for-deletion cancels `pending`/`running` runs).

#### `claim_ready_agent_runs(p_limit, p_worker_id)`

`SECURITY DEFINER` claim path joins `tenants t` and requires **`t.status = 'active'`** in addition to existing pending/debounce/upstream/concurrency rules.

#### `SECURITY DEFINER` billing & backoffice functions (granted `EXECUTE` to `app_user`)

| Function | Purpose |
|---|---|
| `get_tenant_billing_state(uuid)` | Billing snapshot + effective margin under tenant context |
| `apply_tenant_token_delta(uuid, numeric)` | Atomic `token_balance` update |
| `update_tenant_billing_settings(...)` | Customer PATCH targets (auto-reload, budget, billing email) |
| `update_tenant_stripe_metadata(...)` | Stripe customer / payment-method metadata |
| `resolve_tenant_by_stripe_customer(text)` | Webhook tenant lookup (no tenant context) |
| `backoffice_verify_staff(text)` | Staff allowlist gate |
| `backoffice_list_tenants()`, `backoffice_get_tenant_detail(uuid)`, `backoffice_platform_overview(integer)` | Cross-tenant P&L and rollups |
| `backoffice_update_provider_base_cost(...)`, `backoffice_upsert_provider_base_cost(...)` | Rate edit / sync |
| `backoffice_update_default_margin(...)`, `backoffice_update_tenant_margin(...)` | Global and per-tenant margin |
| `backoffice_adjust_tenant_tokens(...)` | Manual token grant/debit + ledger row |
| `backoffice_flag_tenant_for_deletion(uuid, integer)`, `backoffice_restore_tenant(uuid)`, `backoffice_list_tenant_purge_artifacts(uuid)`, `backoffice_mark_tenant_purged(uuid)` | §9.5 lifecycle (Postgres tombstone after app-layer S3/vault cleanup) |
| `backoffice_insert_audit_log(...)`, `backoffice_list_audit_log(...)` | Mandatory-reason staff audit trail |

All functions `SET search_path = public`.

### 3.3 Additive migration: `013_auth0_and_tenant_onboarding.sql`

Shipped in change `26_12_27_auth0`. Adds Auth0 Organization mapping on `tenants`, self-serve signup settings on `platform_billing_settings`, RLS-isolated tenant membership/invitation/SSO tables, and `SECURITY DEFINER` helpers for tenant resolution, onboarding, starter-token grants, and extended backoffice tenant RPCs.

#### `tenants.auth0_org_id`

| Column | Type | Index / constraint |
|---|---|---|
| `auth0_org_id` | `text` | `NULL` allowed; unique partial index `idx_tenants_auth0_org_id` on `(auth0_org_id)` where `auth0_org_id is not null` |

Maps each active tenant 1:1 to an Auth0 Organization (`org_id` on customer JWTs). `backoffice_mark_tenant_purged` sets `auth0_org_id = null` on the tombstone row.

#### `platform_billing_settings` — self-serve signup (singleton, **no RLS**)

| Column | Type | Default | Constraint |
|---|---|---|---|
| `default_starter_tokens` | `numeric(18, 2)` | `NOT NULL DEFAULT 1000000.00` | `CHECK (default_starter_tokens >= 0)` |
| `allow_self_signup` | `boolean` | `NOT NULL DEFAULT false` | Governs `create_self_serve_tenant` (`raises self_signup_disabled` when `false`) |

Read via `get_public_signup_settings()` (unauthenticated signup UI) and `backoffice_get_signup_settings()` / `backoffice_update_signup_settings(numeric, boolean, text)` (staff PATCH with audit).

#### `tenant_users` (tenant RLS)

Composite PK `(tenant_id, user_id)`. Columns: `email`, optional `display_name`, `status` (`active` \| `suspended`), `first_seen_at`, `last_seen_at`, `created_at`, `updated_at`. Index `(tenant_id, lower(email))`. `ENABLE` + `FORCE ROW LEVEL SECURITY`; policy `tenant_isolation_policy` on `tenant_id = current_setting('app.current_tenant_id')::uuid`. `GRANT select, insert, update, delete` to `app_user`.

#### `tenant_invitations` (tenant RLS)

PK `id uuid`. FK `tenant_id → tenants`. Columns: `email`, `group_ids uuid[]` (default `{}`), optional `auth0_invitation_id`, `invite_url`, `invited_by`, `status` (`pending` \| `accepted` \| `revoked` \| `expired`), `expires_at` (default `now() + 7 days`), optional `accepted_by_user_id`, `accepted_at`, timestamps. Unique partial index `idx_tenant_invitations_pending_email` on `(tenant_id, lower(email))` where `status = 'pending'`. Same RLS policy and `app_user` grants as `tenant_users`.

#### `tenant_sso_connections` (tenant RLS)

PK `id uuid`. FK `tenant_id → tenants`. Columns: `name`, `display_name`, `strategy` (`oidc` \| `samlp` \| `waad` \| `google-apps` \| `okta`), optional unique `auth0_connection_id`, `status` (`pending_setup` \| `active` \| `disabled`), `domains text[]`, `show_as_button`, `assign_membership_on_login`, optional `ticket_url` / `ticket_expires_at`, `metadata jsonb`, `created_by`, timestamps. `UNIQUE (tenant_id, name)`. Same RLS policy and `app_user` grants.

#### `SECURITY DEFINER` Auth0 & onboarding functions (granted `EXECUTE` to `app_user`)

| Function | Purpose |
|---|---|
| `resolve_tenant_by_auth0_org_id(text)` | Cross-tenant lookup of `tenants` by `auth0_org_id` (JWT `org_id` resolution before RLS) |
| `set_tenant_auth0_org_id(uuid, text)` | Bind `auth0_org_id` under tenant context (`raises tenant context mismatch` if `app.current_tenant_id` is set and differs) |
| `get_public_signup_settings()` | Returns `allow_self_signup`, `default_starter_tokens` from singleton row |
| `backoffice_get_signup_settings()` | Staff read of signup settings + `updated_by` / `updated_at` |
| `backoffice_update_signup_settings(numeric, boolean, text)` | Staff PATCH signup settings |
| `backoffice_create_tenant(uuid, text, text, text)` | Insert active tenant with `token_balance = 0` and optional `auth0_org_id` |
| `create_self_serve_tenant(uuid, text, text, text)` | Same insert when `allow_self_signup = true`; else `self_signup_disabled` |
| `grant_tenant_starter_tokens(uuid, numeric, uuid, text, text)` | Sets `tenants.token_balance`, optional idempotent `billing_ledger_entries` row (`entry_type = 'seed_grant'`) |
| `list_active_tenants_for_dev()` | Cross-tenant dev switcher list (`status = 'active'`, ordered by `slug`) |

**Updated backoffice tenant RPCs (preserve migration `012` fields):**

- `backoffice_list_tenants()` — JSON rows now include `auth0_org_id`.
- `backoffice_get_tenant_detail(uuid)` — tenant object includes `auth0_org_id`.
- `backoffice_mark_tenant_purged(uuid)` — before tombstone, deletes `tenant_sso_connections`, `tenant_invitations`, and `tenant_users` for the tenant (alongside existing purge table list); clears `auth0_org_id` on the `purged` tenant row.

All functions `SET search_path = public`.

---

## 4. Row-Level Security (RLS)

Every tenant-scoped table enforces database-level isolation. Wrap `current_setting(...)` in a `SELECT` so Postgres evaluates it once per statement instead of once per row.

```sql
-- Applied to every tenant-owned table:
-- blobs, contexts, connector_connections, agents, agent_versions,
-- agent_version_sources, agent_version_outputs, agent_dependencies,
-- agent_runs, agent_surfaces, agent_sessions, usage_events, billing_ledger_entries,
-- node_flags, rbac_groups, rbac_group_members, rbac_swimlane_permissions, rbac_node_permissions,
-- context_versions, version_sources, context_chunks, version_citations,
-- graph_node_positions, graph_edge_routes, connector_cursors, external_object_links,
-- crm_accounts, crm_opportunities, crm_contacts, context_entity_links,
-- mcp_oauth_codes, mcp_oauth_grants, api_keys, chat_threads, chat_messages,
-- tenant_users, tenant_invitations, tenant_sso_connections
-- (mcp_oauth_clients is intentionally global — no RLS)

alter table contexts enable row level security;
alter table contexts force row level security;

create policy tenant_isolation_policy on contexts
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));
```

Application/Lambda connections run as a non-superuser role (`app_user`) and set the tenant context inside each transaction via `set local app.current_tenant_id = '<tenant_uuid>';`. Background dispatchers that scan across tenants use a dedicated, narrowly scoped `dispatcher_role` or iterate per tenant.

---

## 5. Key Queries & Execution Mechanics

### A. Commit + Glitch-Free "Update Is Coming" Propagation (Single Transaction)

When a new `context_version` is committed on `context_id` (`$2 = context_id`, `$3 = parent_context_id` or null, `$4 = metadata`):

1. Insert `context_versions` row (enforcing expected `parent_version_id` via `UPDATE contexts SET current_version_id = $new WHERE id = $ctx AND current_version_id IS NOT DISTINCT FROM $expected_parent`).
2. Find **direct subscribers** matching either the document itself (`source_context_id = $2`) or its parent collection (`source_context_id = $3`), filtered by `metadata @> metadata_filter`.
3. Walk **transitive downstream dependents** via `agent_dependencies`:

```sql
with recursive direct_agents as (
  select distinct a.id as agent_id
  from agents a
  join agent_versions av on av.id = a.active_version_id
  join agent_version_sources avs on avs.agent_version_id = av.id
  where a.tenant_id = $1
    and a.is_enabled = true
    and av.trigger_mode = 'reactive'
    and avs.triggers_run = true
    and avs.source_context_id in ($2, coalesce($3, $2))
    and $4::jsonb @> avs.metadata_filter
),
wave as (
  select agent_id, true as is_direct from direct_agents
  union
  select d.downstream_agent_id, false as is_direct
  from wave w
  join agent_dependencies d
    on d.tenant_id = $1 and d.upstream_agent_id = w.agent_id
),
deduped_wave as (
  select agent_id, bool_or(is_direct) as is_direct
  from wave
  group by agent_id
)
insert into agent_runs (
  id, tenant_id, agent_id, agent_version_id, status, trigger_reason,
  has_direct_change, run_after, first_marked_at
)
select
  gen_uuid_v7_from_app(), -- supplied per row by application
  $1,
  a.id,
  a.active_version_id,
  'pending',
  case when dw.is_direct then 'commit' else 'upstream_wave' end,
  dw.is_direct,
  now() + make_interval(secs => av.debounce_seconds),
  now()
from deduped_wave dw
join agents a on a.id = dw.agent_id and a.is_enabled = true
join agent_versions av on av.id = a.active_version_id
where av.trigger_mode = 'reactive'
on conflict (tenant_id, agent_id) where (status = 'pending')
do update set
  has_direct_change = agent_runs.has_direct_change or excluded.has_direct_change,
  -- Extend quiet window up to first_marked_at + max_wait_seconds
  run_after = least(
    greatest(agent_runs.run_after, excluded.run_after),
    agent_runs.first_marked_at + make_interval(secs => (
      select max_wait_seconds from agent_versions where id = agent_runs.agent_version_id
    ))
  );
```

### B. Non-Blocking Claim of Ready Runs (`SKIP LOCKED`)

A `pending` run is eligible **only if zero direct upstream agents** in `agent_dependencies` currently have a `pending` or `running` row (because the entire transitive closure is marked `pending` on commit, checking direct parents guarantees all ancestors in the wave have finished):

```sql
with ready as (
  select r.id
  from agent_runs r
  join tenants t on t.id = r.tenant_id
  where r.status = 'pending'
    and t.status = 'active'
    and r.run_after <= now()
    and not exists (
      select 1
      from agent_dependencies d
      join agent_runs up
        on up.tenant_id = d.tenant_id
       and up.agent_id = d.upstream_agent_id
       and up.status in ('pending', 'running')
      where d.tenant_id = r.tenant_id
        and d.downstream_agent_id = r.agent_id
    )
    and (
      select count(*)
      from agent_runs active
      where active.tenant_id = r.tenant_id
        and active.status = 'running'
    ) < t.max_concurrent_runs
  order by r.run_after asc
  limit $1
  for update of r skip locked
)
update agent_runs r
set status = 'running',
    worker_id = $2,
    started_at = now(),
    attempt_count = r.attempt_count + 1
from ready
where r.id = ready.id
returning r.*;
```

**Short-circuiting no-ops:** When a claimed run has `has_direct_change = false` (meaning all its upstream wave ancestors finished as `skipped_noop` without committing any new versions), the worker immediately marks it `skipped_noop` without invoking an LLM — cascading the clean short-circuit down the rest of the wave at $0 token cost.

**Handling failures:** If a run exhausts retries and transitions to `failed`, its direct and transitive `pending` descendants transition to `blocked_upstream` (`blocked_by_run_id = failed_run.id`) so downstream nodes don't stall silently and can be resumed once the failed run is retried or bypassed.

### C. Time-Travel Read ("What Did We Know on Date T?")

```sql
-- Latest version of a single document or all documents inside a collection ($2) at timestamp $3
select distinct on (c.id)
  c.id,
  c.path,
  v.id as version_id,
  v.version_num,
  v.blob_sha256,
  v.created_at
from contexts c
join context_versions v
  on v.tenant_id = c.tenant_id
 and v.context_id = c.id
where c.tenant_id = $1
  and c.node_kind = 'document'
  and (c.id = $2 or c.parent_context_id = $2)
  and v.created_at <= $3
order by c.id, v.created_at desc, v.version_num desc;
```

### D. Provenance ("Blame" & Forward Impact)

```sql
-- Backward blame: trace a PRD version back to all raw source versions that informed it
with recursive lineage as (
  select source_version_id as version_id, 1 as depth
  from version_sources
  where tenant_id = $1 and context_version_id = $2
  union
  select vs.source_version_id, l.depth + 1
  from lineage l
  join version_sources vs
    on vs.tenant_id = $1 and vs.context_version_id = l.version_id
  where l.depth < 20
)
select distinct c.path, v.id, v.version_num, v.actor_type, v.created_at, l.depth
from lineage l
join context_versions v on v.id = l.version_id
join contexts c on c.id = v.context_id
order by l.depth asc, v.created_at desc;
```

### E. Hybrid Retrieval Over Current Indexed Contexts

```sql
-- Combines pgvector cosine similarity + Postgres FTS + metadata filter,
-- scoped to a collection or single context ($2 = source_context_id).
with scoped_chunks as (
  select ch.id, ch.context_id, ch.context_version_id, ch.content, ch.metadata,
         1 - (ch.embedding <=> $4::vector) as sem_score,
         ts_rank_cd(ch.tsv, websearch_to_tsquery('english', $3)) as fts_score
  from contexts c
  join context_chunks ch
    on ch.tenant_id = c.tenant_id
   and ch.context_version_id = c.current_version_id
  where c.tenant_id = $1
    and c.is_archived = false
    and c.node_kind = 'document'
    and c.index_for_retrieval = true
    and (c.id = $2 or c.parent_context_id = $2)
    and c.metadata @> $5::jsonb
    and (
      ch.tsv @@ websearch_to_tsquery('english', $3)
      or ch.embedding <=> $4::vector < 0.45
    )
)
select *
from scoped_chunks
order by (0.7 * sem_score + 0.3 * least(fts_score, 1.0)) desc
limit 20;
```

---

## 6. S3 Blob Layout & Lifecycle

- **Key structure:** `<tenant_id>/blobs/<sha256>.zst`
- **Write order:** Upload blob to S3 first (idempotent `PutObject` on content hash) -> insert `blobs` + `context_versions` + wave update in one Postgres transaction. An orphaned S3 object from a crashed write is harmless and safe to garbage-collect if unreferenced.
- **Deletion / retention:** `context_versions` are append-only; archiving a context sets `contexts.is_archived = true` while preserving historical provenance. Tenant offboarding (§9.5) flags `tenants.status = 'flagged_for_deletion'`, blocks new work, cancels in-flight runs, then purges S3 prefix `<tenant_id>/`, connector vault secrets, and tenant rows via `backoffice_mark_tenant_purged` (idempotent `purged` tombstone retaining `stripe_customer_id` for audit).

---

## 7. Cycle Validation Invariant

Whenever an agent activates a new `agent_version`:
1. Recompute `agent_dependencies` for the tenant via an exact FK join over `agent_version_outputs` and `agent_version_sources` (excluding `python_connector` MCP hub nodes from propagating reactive cycles back into the graph):
   - `upstream_output.target_context_id = downstream_source.source_context_id` (where `downstream_source.triggers_run = true`), or
   - `upstream_output.target_agent_id = downstream.id` (where both agents are enabled).
2. Run a recursive cycle check over `agent_dependencies` inside the same transaction; reject the activation if any path reaches its starting `agent_id`.

---

## 8. Open Implementation Details (Deferred to Build)

- **Embedding model & vector dimension:** `vector(1536)` is a placeholder; lock dimension to the chosen embedding model before first migration.
- **Dispatcher transport:** On AWS, a lightweight EventBridge Scheduler / SQS consumer triggers the Lambda worker running Query B; locally, `services/worker` (`services/worker/code/main.py`) runs a concurrent `ThreadPoolExecutor` polling loop (`SKIP LOCKED`) invoking the shared `aiorg/executor.py` handler.
- **Connection pooling:** Standard `pgbouncer` / RDS Proxy once Lambda concurrency grows; direct pooled connections suffice for POC.
