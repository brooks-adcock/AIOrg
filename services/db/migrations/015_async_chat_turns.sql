-- Async chat turns, durable event log, and worker claim helpers.

-- ============================================================================
-- 1. chat_turns
-- ============================================================================

create table if not exists chat_turns (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  thread_id uuid not null references chat_threads(id) on delete cascade,
  user_id text not null,
  user_message_id uuid not null references chat_messages(id) on delete cascade,
  assistant_message_id uuid references chat_messages(id) on delete set null,
  model text not null,
  status text not null check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
  cancel_requested boolean not null default false,
  auth_snapshot jsonb not null default '{}'::jsonb,
  ui_context jsonb not null default '{}'::jsonb,
  referenced_thread_ids uuid[] not null default '{}',
  deterministic boolean not null default false,
  simulate_saturation boolean not null default false,
  thinking_steps jsonb not null default '[]'::jsonb,
  tool_calls jsonb not null default '[]'::jsonb,
  ui_cards jsonb not null default '[]'::jsonb,
  ui_effects jsonb not null default '{}'::jsonb,
  streamed_text text not null default '',
  usage jsonb not null default '{}'::jsonb,
  error_detail text,
  last_seq integer not null default 0,
  worker_id text,
  started_at timestamptz,
  completed_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists chat_turns_tenant_thread_created_idx
  on chat_turns (tenant_id, thread_id, created_at desc);

create index if not exists chat_turns_status_created_idx
  on chat_turns (status, created_at asc)
  where status in ('queued', 'running');

create unique index if not exists chat_turns_one_active_per_thread_idx
  on chat_turns (tenant_id, thread_id)
  where status in ('queued', 'running');

alter table chat_turns enable row level security;
alter table chat_turns force row level security;

drop policy if exists tenant_isolation_policy on chat_turns;
create policy tenant_isolation_policy on chat_turns
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on chat_turns to app_user;

-- ============================================================================
-- 2. chat_turn_events
-- ============================================================================

create table if not exists chat_turn_events (
  turn_id uuid not null references chat_turns(id) on delete cascade,
  tenant_id uuid not null references tenants(id) on delete cascade,
  seq integer not null,
  event_type text not null,
  payload jsonb not null,
  created_at timestamptz not null default now(),
  primary key (turn_id, seq)
);

alter table chat_turn_events enable row level security;
alter table chat_turn_events force row level security;

drop policy if exists tenant_isolation_policy on chat_turn_events;
create policy tenant_isolation_policy on chat_turn_events
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on chat_turn_events to app_user;

-- ============================================================================
-- 3. Worker SECURITY DEFINER functions
-- ============================================================================

create or replace function claim_ready_chat_turns(p_limit integer, p_worker_id text)
returns table (turn_id uuid, tenant_id uuid, thread_id uuid)
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  with ready as (
    select ct.id
    from chat_turns ct
    join tenants t on t.id = ct.tenant_id
    where ct.status = 'queued'
      and t.status = 'active'
    order by ct.created_at asc
    limit greatest(p_limit, 1)
    for update of ct skip locked
  )
  update chat_turns ct
  set status = 'running',
      worker_id = p_worker_id,
      started_at = coalesce(ct.started_at, now()),
      updated_at = now()
  from ready
  where ct.id = ready.id
  returning ct.id, ct.tenant_id, ct.thread_id;
end;
$$;

create or replace function list_orphaned_queued_chat_turns(
  p_limit integer,
  p_min_age_seconds integer default 30
)
returns table (turn_id uuid, tenant_id uuid, thread_id uuid)
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  select ct.id, ct.tenant_id, ct.thread_id
  from chat_turns ct
  join tenants t on t.id = ct.tenant_id
  where ct.status = 'queued'
    and t.status = 'active'
    and ct.created_at < now() - make_interval(secs => greatest(p_min_age_seconds, 1))
  order by ct.created_at asc
  limit greatest(p_limit, 1);
end;
$$;

create or replace function fail_stale_chat_turns(p_stale_minutes integer default 16)
returns table (turn_id uuid, tenant_id uuid, thread_id uuid)
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  with stale as (
    select ct.id
    from chat_turns ct
    where ct.status = 'running'
      and ct.updated_at < now() - make_interval(mins => greatest(p_stale_minutes, 1))
    for update of ct skip locked
  ),
  updated as (
    update chat_turns ct
    set status = 'failed',
        error_detail = 'Chat turn timed out before completing',
        completed_at = now(),
        updated_at = now(),
        last_seq = ct.last_seq + 1
    from stale
    where ct.id = stale.id
    returning ct.id, ct.tenant_id, ct.thread_id, ct.last_seq
  ),
  _events as (
    insert into chat_turn_events (turn_id, tenant_id, seq, event_type, payload)
    select
      u.id,
      u.tenant_id,
      u.last_seq,
      'error',
      jsonb_build_object(
        'type', 'error',
        'seq', u.last_seq,
        'turn_id', u.id::text,
        'detail', 'Chat turn timed out before completing'
      )
    from updated u
    on conflict on constraint chat_turn_events_pkey do nothing
    returning 1
  )
  select u.id, u.tenant_id, u.thread_id
  from updated u;
end;
$$;

revoke all on function claim_ready_chat_turns(integer, text) from public;
grant execute on function claim_ready_chat_turns(integer, text) to app_user;

revoke all on function list_orphaned_queued_chat_turns(integer, integer) from public;
grant execute on function list_orphaned_queued_chat_turns(integer, integer) to app_user;

revoke all on function fail_stale_chat_turns(integer) from public;
grant execute on function fail_stale_chat_turns(integer) to app_user;