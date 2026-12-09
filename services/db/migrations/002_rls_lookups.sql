-- Narrow SECURITY DEFINER helpers so app_user can resolve tenants for
-- unauthenticated embed/webhook entrypoints and the worker claim loop
-- without bypassing RLS for ordinary table access.

create or replace function resolve_surface_tenant(p_public_key text)
returns uuid
language sql
security definer
set search_path = public
as $$
  select tenant_id
  from agent_surfaces
  where public_key = p_public_key
    and is_enabled = true
  limit 1;
$$;

create or replace function resolve_session_tenant(p_session_id uuid)
returns uuid
language sql
security definer
set search_path = public
as $$
  select tenant_id
  from agent_sessions
  where id = p_session_id
  limit 1;
$$;

create or replace function resolve_external_session_tenant(p_external_session_id text)
returns uuid
language sql
security definer
set search_path = public
as $$
  select tenant_id
  from agent_sessions
  where external_session_id = p_external_session_id
  order by created_at desc
  limit 1;
$$;

-- Cross-tenant claim helper for the worker dispatcher (returns claimed rows).
create or replace function claim_ready_agent_runs(p_limit integer, p_worker_id text)
returns setof agent_runs
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  with ready as (
    select r.id
    from agent_runs r
    join tenants t on t.id = r.tenant_id
    where r.status = 'pending'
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
    limit greatest(p_limit, 1)
    for update of r skip locked
  )
  update agent_runs r
  set status = 'running',
      worker_id = p_worker_id,
      started_at = now(),
      attempt_count = r.attempt_count + 1
  from ready
  where r.id = ready.id
  returning r.*;
end;
$$;

grant execute on function resolve_surface_tenant(text) to app_user;
grant execute on function resolve_session_tenant(uuid) to app_user;
grant execute on function resolve_external_session_tenant(text) to app_user;
grant execute on function claim_ready_agent_runs(integer, text) to app_user;
