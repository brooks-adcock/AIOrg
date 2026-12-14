-- Node architecture: context modes, templates, flags, RBAC, secret vault, run observability.

-- ============================================================================
-- 1. contexts: description, is_enabled, collection_mode
-- ============================================================================

alter table contexts
  add column if not exists description text not null default '',
  add column if not exists is_enabled boolean not null default true,
  add column if not exists collection_mode text;

update contexts
set description = coalesce(nullif(description, ''), metadata->>'canvas_subtitle', '');

update contexts
set collection_mode = 'append_only'
where node_kind = 'collection'
  and path in (
    'raw/prospect-calls',
    'raw/meeting-transcripts',
    'engineering/release-notes',
    'sales/closed-won-handoffs'
  );

update contexts
set collection_mode = 'keyed'
where node_kind = 'collection'
  and collection_mode is null;

update contexts
set collection_mode = null
where node_kind in ('document', 'guidance');

alter table contexts drop constraint if exists contexts_collection_mode_check;
alter table contexts add constraint contexts_collection_mode_check
  check (
    (node_kind = 'collection' and collection_mode in ('append_only', 'keyed'))
    or (node_kind in ('document', 'guidance') and collection_mode is null)
  );

-- ============================================================================
-- 2. node_templates (global catalog)
-- ============================================================================

create table if not exists node_templates (
  slug text primary key,
  name text not null,
  description text not null default '',
  executor_kind text not null default 'llm'
    check (executor_kind in ('llm', 'python_connector', 'specialist')),
  target_connector_type text,
  default_model text,
  default_prompt text,
  default_allow_internet_access boolean not null default false,
  default_config jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

grant select, insert, update, delete on node_templates to app_user;

insert into node_templates (
  slug,
  name,
  executor_kind,
  target_connector_type,
  default_model,
  default_allow_internet_access,
  default_prompt
)
values
  (
    'competitive-researcher-default',
    'Competitive Researcher (Web Grounded)',
    'llm',
    null,
    'claude-sonnet-4-6',
    true,
    'Compare competitors using Product Documentation, Product Strategy, and live web search. Highlight positioning gaps and pricing shifts.'
  ),
  (
    'support-agent-zendesk',
    'Support Agent → Zendesk',
    'llm',
    'zendesk',
    'claude-sonnet-4-6',
    false,
    'Draft accurate suggested replies and internal triage notes for incoming Zendesk tickets using Product Documentation.'
  ),
  (
    'engineering-planning-default',
    'Engineering Planning (PRDs & Bugs → Stories)',
    'llm',
    null,
    'claude-sonnet-4-6',
    false,
    'Turn prioritized PRDs and triaged bugs into implementation-ready engineering stories that adhere to Architecture Standards.'
  ),
  (
    'engineering-manager-cursor',
    'Engineering Manager → Cursor',
    'llm',
    'cursor',
    'claude-sonnet-4-6',
    false,
    'Dispatch ready engineering stories to Cursor background agents with clear acceptance criteria and test gates.'
  ),
  (
    'engineering-manager-claude',
    'Engineering Manager → Claude',
    'llm',
    'claude',
    'claude-opus-4-6',
    false,
    'Dispatch ready engineering stories to Claude coding agents with architecture context and verification steps.'
  )
on conflict (slug) do update set
  name = excluded.name,
  executor_kind = excluded.executor_kind,
  target_connector_type = excluded.target_connector_type,
  default_model = excluded.default_model,
  default_allow_internet_access = excluded.default_allow_internet_access,
  default_prompt = excluded.default_prompt;

-- ============================================================================
-- 3. agents & agent_versions
-- ============================================================================

alter table agents
  add column if not exists description text not null default '';

update agents a
set description = av.config->>'canvas_subtitle'
from agent_versions av
where av.id = a.active_version_id
  and av.tenant_id = a.tenant_id
  and a.description = ''
  and nullif(av.config->>'canvas_subtitle', '') is not null;

alter table agent_versions
  add column if not exists allow_internet_access boolean not null default false;

alter table agent_versions
  add column if not exists template_ref text;

do $$
begin
  if not exists (
    select 1
    from pg_constraint c
    join pg_class t on t.oid = c.conrelid
    join pg_namespace n on n.oid = t.relnamespace
    where n.nspname = 'public'
      and t.relname = 'agent_versions'
      and c.conname = 'agent_versions_template_ref_fkey'
  ) then
    alter table agent_versions
      add constraint agent_versions_template_ref_fkey
      foreign key (template_ref) references node_templates(slug);
  end if;
end;
$$;

-- ============================================================================
-- 4. agent_runs observability & nodelet progress
-- ============================================================================

alter table agent_runs add column if not exists langfuse_trace_id text;
alter table agent_runs add column if not exists nodelet_count integer not null default 1;
alter table agent_runs add column if not exists completed_nodelet_count integer not null default 0;

alter table agent_runs drop constraint if exists agent_runs_nodelet_count_check;
alter table agent_runs add constraint agent_runs_nodelet_count_check
  check (nodelet_count > 0);

alter table agent_runs drop constraint if exists agent_runs_completed_nodelet_count_check;
alter table agent_runs add constraint agent_runs_completed_nodelet_count_check
  check (completed_nodelet_count >= 0);

-- ============================================================================
-- 5. connector_connections & secret_vault_entries
-- ============================================================================

alter table connector_connections
  add column if not exists masked_hint text not null default '';

create table if not exists secret_vault_entries (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  secret_ref text not null unique,
  ciphertext_b64 text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table secret_vault_entries enable row level security;
alter table secret_vault_entries force row level security;

drop policy if exists tenant_isolation_policy on secret_vault_entries;
create policy tenant_isolation_policy on secret_vault_entries
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on secret_vault_entries to app_user;

-- ============================================================================
-- 6. node_flags
-- ============================================================================

create table if not exists node_flags (
  id uuid primary key,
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

create index if not exists node_flags_tenant_agent_idx
  on node_flags (tenant_id, agent_id)
  where agent_id is not null;

create index if not exists node_flags_tenant_context_idx
  on node_flags (tenant_id, context_id)
  where context_id is not null;

alter table node_flags enable row level security;
alter table node_flags force row level security;

drop policy if exists tenant_isolation_policy on node_flags;
create policy tenant_isolation_policy on node_flags
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on node_flags to app_user;

-- ============================================================================
-- 7. RBAC (4-level group permissions)
-- ============================================================================

create table if not exists rbac_groups (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  slug text not null,
  name text not null,
  description text not null default '',
  idp_group_name text,
  is_tenant_admin boolean not null default false,
  can_manage_secrets boolean not null default false,
  created_at timestamptz not null default now(),
  unique (tenant_id, slug)
);

create table if not exists rbac_group_members (
  tenant_id uuid not null references tenants(id) on delete cascade,
  group_id uuid not null references rbac_groups(id) on delete cascade,
  user_id text not null,
  created_at timestamptz not null default now(),
  primary key (tenant_id, group_id, user_id)
);

create table if not exists rbac_swimlane_permissions (
  tenant_id uuid not null references tenants(id) on delete cascade,
  group_id uuid not null references rbac_groups(id) on delete cascade,
  department text not null,
  permission_level text not null
    check (permission_level in ('minimum', 'view', 'edit', 'admin')),
  updated_at timestamptz not null default now(),
  primary key (tenant_id, group_id, department)
);

create table if not exists rbac_node_permissions (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  group_id uuid not null references rbac_groups(id) on delete cascade,
  agent_id uuid references agents(id) on delete cascade,
  context_id uuid references contexts(id) on delete cascade,
  permission_level text not null
    check (permission_level in ('minimum', 'view', 'edit', 'admin')),
  updated_at timestamptz not null default now(),
  check (num_nonnulls(agent_id, context_id) = 1)
);

create unique index if not exists rbac_node_permissions_agent_idx
  on rbac_node_permissions (tenant_id, group_id, agent_id)
  where agent_id is not null;

create unique index if not exists rbac_node_permissions_context_idx
  on rbac_node_permissions (tenant_id, group_id, context_id)
  where context_id is not null;

alter table rbac_groups enable row level security;
alter table rbac_groups force row level security;
drop policy if exists tenant_isolation_policy on rbac_groups;
create policy tenant_isolation_policy on rbac_groups
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table rbac_group_members enable row level security;
alter table rbac_group_members force row level security;
drop policy if exists tenant_isolation_policy on rbac_group_members;
create policy tenant_isolation_policy on rbac_group_members
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table rbac_swimlane_permissions enable row level security;
alter table rbac_swimlane_permissions force row level security;
drop policy if exists tenant_isolation_policy on rbac_swimlane_permissions;
create policy tenant_isolation_policy on rbac_swimlane_permissions
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

alter table rbac_node_permissions enable row level security;
alter table rbac_node_permissions force row level security;
drop policy if exists tenant_isolation_policy on rbac_node_permissions;
create policy tenant_isolation_policy on rbac_node_permissions
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on rbac_groups to app_user;
grant select, insert, update, delete on rbac_group_members to app_user;
grant select, insert, update, delete on rbac_swimlane_permissions to app_user;
grant select, insert, update, delete on rbac_node_permissions to app_user;