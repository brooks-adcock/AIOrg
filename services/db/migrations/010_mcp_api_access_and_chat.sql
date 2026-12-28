-- MCP OAuth, Personal API Keys, in-app chat, and usage_events source types.

-- ============================================================================
-- 1. tenants: MCP / API access policies
-- ============================================================================

alter table tenants
  add column if not exists mcp_policy text not null default 'read_write';

alter table tenants
  add column if not exists api_policy text not null default 'read_write';

alter table tenants drop constraint if exists tenants_mcp_policy_check;
alter table tenants add constraint tenants_mcp_policy_check
  check (mcp_policy in ('disabled', 'read_only', 'read_write'));

alter table tenants drop constraint if exists tenants_api_policy_check;
alter table tenants add constraint tenants_api_policy_check
  check (api_policy in ('disabled', 'read_only', 'read_write'));

-- ============================================================================
-- 2. mcp_oauth_clients (global, no RLS)
-- ============================================================================

create table if not exists mcp_oauth_clients (
  id uuid primary key,
  client_id text not null unique,
  client_name text not null,
  redirect_uris text[] not null default '{}',
  created_at timestamptz not null default now()
);

grant select, insert, update, delete on mcp_oauth_clients to app_user;

-- ============================================================================
-- 3. mcp_oauth_codes
-- ============================================================================

create table if not exists mcp_oauth_codes (
  code_hash text primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  client_id text not null references mcp_oauth_clients(client_id) on delete cascade,
  user_id text not null,
  group_slugs text[] not null default '{}',
  scope text not null check (scope in ('read_only', 'read_write')),
  code_challenge text not null,
  code_challenge_method text not null default 'S256'
    check (code_challenge_method = 'S256'),
  redirect_uri text not null,
  expires_at timestamptz not null,
  used_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists mcp_oauth_codes_tenant_expires_idx
  on mcp_oauth_codes (tenant_id, expires_at);

alter table mcp_oauth_codes enable row level security;
alter table mcp_oauth_codes force row level security;

drop policy if exists tenant_isolation_policy on mcp_oauth_codes;
create policy tenant_isolation_policy on mcp_oauth_codes
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on mcp_oauth_codes to app_user;

-- ============================================================================
-- 4. mcp_oauth_grants
-- ============================================================================

create table if not exists mcp_oauth_grants (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  client_id text not null,
  client_name text not null,
  user_id text not null,
  group_slugs text[] not null default '{}',
  scope text not null check (scope in ('read_only', 'read_write')),
  access_token_hash text not null unique,
  refresh_token_hash text not null unique,
  masked_hint text not null,
  last_used_at timestamptz,
  expires_at timestamptz not null,
  revoked_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists mcp_oauth_grants_tenant_user_created_idx
  on mcp_oauth_grants (tenant_id, user_id, created_at desc);

create index if not exists mcp_oauth_grants_access_token_hash_idx
  on mcp_oauth_grants (access_token_hash);

create index if not exists mcp_oauth_grants_refresh_token_hash_idx
  on mcp_oauth_grants (refresh_token_hash);

alter table mcp_oauth_grants enable row level security;
alter table mcp_oauth_grants force row level security;

drop policy if exists tenant_isolation_policy on mcp_oauth_grants;
create policy tenant_isolation_policy on mcp_oauth_grants
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on mcp_oauth_grants to app_user;

-- ============================================================================
-- 5. api_keys
-- ============================================================================

create table if not exists api_keys (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  user_id text not null,
  group_slugs text[] not null default '{}',
  name text not null,
  scope text not null check (scope in ('read_only', 'read_write')),
  token_hash text not null unique,
  masked_hint text not null,
  last_used_at timestamptz,
  expires_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists api_keys_tenant_user_created_idx
  on api_keys (tenant_id, user_id, created_at desc);

create index if not exists api_keys_token_hash_idx
  on api_keys (token_hash);

alter table api_keys enable row level security;
alter table api_keys force row level security;

drop policy if exists tenant_isolation_policy on api_keys;
create policy tenant_isolation_policy on api_keys
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on api_keys to app_user;

-- ============================================================================
-- 6. chat_threads
-- ============================================================================

create table if not exists chat_threads (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  user_id text not null,
  title text not null default 'New chat',
  model text not null default 'claude-sonnet-4-6',
  context_tokens integer not null default 0,
  context_window_tokens integer not null default 200000,
  total_input_tokens integer not null default 0,
  total_output_tokens integer not null default 0,
  total_cost_usd numeric(12, 6) not null default 0,
  summary text,
  parent_thread_id uuid references chat_threads(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists chat_threads_tenant_user_updated_idx
  on chat_threads (tenant_id, user_id, updated_at desc);

alter table chat_threads enable row level security;
alter table chat_threads force row level security;

drop policy if exists tenant_isolation_policy on chat_threads;
create policy tenant_isolation_policy on chat_threads
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on chat_threads to app_user;

-- ============================================================================
-- 7. chat_messages
-- ============================================================================

create table if not exists chat_messages (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  thread_id uuid not null references chat_threads(id) on delete cascade,
  role text not null check (role in ('user', 'assistant')),
  content text not null default '',
  thinking_steps jsonb not null default '[]'::jsonb,
  tool_calls jsonb not null default '[]'::jsonb,
  ui_cards jsonb not null default '[]'::jsonb,
  ui_effects jsonb not null default '{}'::jsonb,
  referenced_thread_ids uuid[] not null default '{}',
  input_tokens integer not null default 0,
  output_tokens integer not null default 0,
  cost_usd numeric(12, 6) not null default 0,
  created_at timestamptz not null default now()
);

create index if not exists chat_messages_tenant_thread_created_idx
  on chat_messages (tenant_id, thread_id, created_at asc);

alter table chat_messages enable row level security;
alter table chat_messages force row level security;

drop policy if exists tenant_isolation_policy on chat_messages;
create policy tenant_isolation_policy on chat_messages
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on chat_messages to app_user;

-- ============================================================================
-- 8. usage_events: extend source_type
-- ============================================================================

alter table usage_events drop constraint if exists usage_events_source_type_check;
alter table usage_events add constraint usage_events_source_type_check
  check (source_type in (
    'agent_run',
    'agent_session',
    'embedding',
    'mcp_tool',
    'chat_turn'
  ));

-- ============================================================================
-- 9. SECURITY DEFINER resolvers (cross-tenant token/code lookup)
-- ============================================================================

create or replace function resolve_mcp_oauth_code_by_hash(p_hash text)
returns table (
  code_hash text,
  tenant_id uuid,
  tenant_slug text,
  client_id text,
  client_name text,
  user_id text,
  group_slugs text[],
  scope text,
  code_challenge text,
  code_challenge_method text,
  redirect_uri text,
  expires_at timestamptz,
  used_at timestamptz,
  mcp_policy text
)
language sql
security definer
set search_path = public
as $$
  select
    c.code_hash,
    c.tenant_id,
    t.slug as tenant_slug,
    c.client_id,
    cl.client_name,
    c.user_id,
    c.group_slugs,
    c.scope,
    c.code_challenge,
    c.code_challenge_method,
    c.redirect_uri,
    c.expires_at,
    c.used_at,
    t.mcp_policy
  from mcp_oauth_codes c
  join tenants t on t.id = c.tenant_id
  join mcp_oauth_clients cl on cl.client_id = c.client_id
  where c.code_hash = p_hash
  limit 1;
$$;

create or replace function resolve_mcp_oauth_grant_by_access_hash(p_hash text)
returns table (
  id uuid,
  tenant_id uuid,
  tenant_slug text,
  client_id text,
  client_name text,
  user_id text,
  group_slugs text[],
  scope text,
  mcp_policy text,
  expires_at timestamptz,
  revoked_at timestamptz
)
language sql
security definer
set search_path = public
as $$
  select
    g.id,
    g.tenant_id,
    t.slug as tenant_slug,
    g.client_id,
    g.client_name,
    g.user_id,
    g.group_slugs,
    g.scope,
    t.mcp_policy,
    g.expires_at,
    g.revoked_at
  from mcp_oauth_grants g
  join tenants t on t.id = g.tenant_id
  where g.access_token_hash = p_hash
  limit 1;
$$;

create or replace function resolve_mcp_oauth_grant_by_refresh_hash(p_hash text)
returns table (
  id uuid,
  tenant_id uuid,
  tenant_slug text,
  client_id text,
  client_name text,
  user_id text,
  group_slugs text[],
  scope text,
  mcp_policy text,
  expires_at timestamptz,
  revoked_at timestamptz
)
language sql
security definer
set search_path = public
as $$
  select
    g.id,
    g.tenant_id,
    t.slug as tenant_slug,
    g.client_id,
    g.client_name,
    g.user_id,
    g.group_slugs,
    g.scope,
    t.mcp_policy,
    g.expires_at,
    g.revoked_at
  from mcp_oauth_grants g
  join tenants t on t.id = g.tenant_id
  where g.refresh_token_hash = p_hash
  limit 1;
$$;

create or replace function resolve_api_key_by_hash(p_hash text)
returns table (
  id uuid,
  tenant_id uuid,
  tenant_slug text,
  user_id text,
  group_slugs text[],
  name text,
  scope text,
  api_policy text,
  expires_at timestamptz,
  revoked_at timestamptz
)
language sql
security definer
set search_path = public
as $$
  select
    k.id,
    k.tenant_id,
    t.slug as tenant_slug,
    k.user_id,
    k.group_slugs,
    k.name,
    k.scope,
    t.api_policy,
    k.expires_at,
    k.revoked_at
  from api_keys k
  join tenants t on t.id = k.tenant_id
  where k.token_hash = p_hash
  limit 1;
$$;

create or replace function update_tenant_access_policies(
  p_tenant_id uuid,
  p_mcp_policy text,
  p_api_policy text
)
returns table (mcp_policy text, api_policy text)
language plpgsql
security definer
set search_path = public
as $$
begin
  if p_tenant_id is distinct from nullif(current_setting('app.current_tenant_id', true), '')::uuid then
    raise exception 'tenant context mismatch';
  end if;

  return query
  update tenants t
  set
    mcp_policy = coalesce(p_mcp_policy, t.mcp_policy),
    api_policy = coalesce(p_api_policy, t.api_policy)
  where t.id = p_tenant_id
  returning t.mcp_policy, t.api_policy;
end;
$$;

grant execute on function resolve_mcp_oauth_code_by_hash(text) to app_user;
grant execute on function resolve_mcp_oauth_grant_by_access_hash(text) to app_user;
grant execute on function resolve_mcp_oauth_grant_by_refresh_hash(text) to app_user;
grant execute on function resolve_api_key_by_hash(text) to app_user;
grant execute on function update_tenant_access_policies(uuid, text, text) to app_user;