-- Relational graph output and agent-to-agent edges (agent_version_outputs).
-- Retires agents.output_context_id, agents_output_context_idx, and
-- canvas_output_context_id / canvas_output_context_ids / canvas_source_agent_ids JSONB edge hacks.

drop index if exists agents_output_context_idx;
drop trigger if exists trg_agents_validate_output_context on agents;
drop function if exists validate_agent_output_context();

create table if not exists agent_version_outputs (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  agent_version_id uuid not null references agent_versions(id) on delete cascade,
  target_context_id uuid references contexts(id) on delete restrict,
  target_agent_id uuid references agents(id) on delete restrict,
  slot_name text,
  created_at timestamptz not null default now(),
  check (num_nonnulls(target_context_id, target_agent_id) = 1)
);

create index if not exists agent_version_outputs_version_idx
  on agent_version_outputs (tenant_id, agent_version_id);

create unique index if not exists agent_version_outputs_context_idx
  on agent_version_outputs (tenant_id, agent_version_id, target_context_id)
  where target_context_id is not null;

create unique index if not exists agent_version_outputs_agent_idx
  on agent_version_outputs (tenant_id, agent_version_id, target_agent_id)
  where target_agent_id is not null;

create index if not exists agent_version_outputs_target_context_idx
  on agent_version_outputs (tenant_id, target_context_id)
  where target_context_id is not null;

create index if not exists agent_version_outputs_target_agent_idx
  on agent_version_outputs (tenant_id, target_agent_id)
  where target_agent_id is not null;

-- Enforce context write rules on agent_version_outputs:
-- 1) guidance contexts are human-authored only (zero upstream agent writers)
-- 2) document contexts enforce single-writer ownership (at most one writer agent)
-- 3) collection contexts allow multiple writer agents
create or replace function validate_agent_version_output()
returns trigger
language plpgsql
as $$
declare
  v_kind text;
  v_agent_id uuid;
begin
  if new.target_context_id is null then
    return new;
  end if;

  select node_kind into v_kind
  from contexts
  where tenant_id = new.tenant_id and id = new.target_context_id;

  if v_kind = 'guidance' then
    raise exception 'guidance contexts cannot have upstream agent writers'
      using errcode = '23514';
  elsif v_kind = 'document' then
    select agent_id into v_agent_id
    from agent_versions
    where tenant_id = new.tenant_id and id = new.agent_version_id;

    if exists (
      select 1
      from agent_version_outputs avo
      join agent_versions av on av.id = avo.agent_version_id
      where avo.tenant_id = new.tenant_id
        and avo.target_context_id = new.target_context_id
        and av.agent_id <> v_agent_id
        and avo.id <> new.id
    ) then
      raise exception 'document context % already has an owning writer agent', new.target_context_id
        using errcode = '23505';
    end if;
  end if;

  return new;
end;
$$;

drop trigger if exists trg_agent_version_outputs_validate on agent_version_outputs;
create trigger trg_agent_version_outputs_validate
  before insert or update on agent_version_outputs
  for each row
  execute function validate_agent_version_output();

alter table agent_version_outputs enable row level security;
alter table agent_version_outputs force row level security;

drop policy if exists tenant_isolation_policy on agent_version_outputs;
create policy tenant_isolation_policy on agent_version_outputs
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on agent_version_outputs to app_user;

-- Backfill existing agents.output_context_id edges onto agent_version_outputs before dropping the column.
do $$
begin
  if exists (
    select 1
    from information_schema.columns
    where table_schema = 'public'
      and table_name = 'agents'
      and column_name = 'output_context_id'
  ) then
    execute $sql$
      insert into agent_version_outputs (id, tenant_id, agent_version_id, target_context_id, slot_name)
      select gen_random_uuid(), a.tenant_id, av.id, a.output_context_id, 'output'
      from agents a
      join agent_versions av on av.agent_id = a.id and av.tenant_id = a.tenant_id
      where a.output_context_id is not null
      on conflict do nothing
    $sql$;
  end if;
end;
$$;

-- Backfill legacy canvas_output_context_id from agent_versions.config.
insert into agent_version_outputs (id, tenant_id, agent_version_id, target_context_id, slot_name)
select gen_random_uuid(), av.tenant_id, av.id, (av.config->>'canvas_output_context_id')::uuid, 'output'
from agent_versions av
join contexts c
  on c.tenant_id = av.tenant_id
 and c.id = (av.config->>'canvas_output_context_id')::uuid
where av.config ? 'canvas_output_context_id'
  and nullif(av.config->>'canvas_output_context_id', '') is not null
on conflict do nothing;

-- Backfill legacy canvas_output_context_ids array from agent_versions.config.
insert into agent_version_outputs (id, tenant_id, agent_version_id, target_context_id, slot_name)
select gen_random_uuid(), av.tenant_id, av.id, elem.val::uuid, 'output'
from agent_versions av
cross join lateral jsonb_array_elements_text(av.config->'canvas_output_context_ids') as elem(val)
join contexts c
  on c.tenant_id = av.tenant_id
 and c.id = elem.val::uuid
where jsonb_typeof(av.config->'canvas_output_context_ids') = 'array'
on conflict do nothing;

-- Backfill legacy canvas_source_agent_ids (stored on target agent, representing source_agent -> target_agent).
insert into agent_version_outputs (id, tenant_id, agent_version_id, target_agent_id, slot_name)
select gen_random_uuid(), src.tenant_id, src.active_version_id, tgt.id, tgt.slug
from agents tgt
join agent_versions tgt_av on tgt_av.id = tgt.active_version_id
cross join lateral jsonb_array_elements_text(tgt_av.config->'canvas_source_agent_ids') as elem(val)
join agents src
  on src.tenant_id = tgt.tenant_id
 and src.id = elem.val::uuid
where jsonb_typeof(tgt_av.config->'canvas_source_agent_ids') = 'array'
  and src.active_version_id is not null
on conflict do nothing;

-- Strip retired canvas_* edge keys from agent_versions.config.
update agent_versions
set config = config - 'canvas_output_context_id' - 'canvas_output_context_ids' - 'canvas_source_agent_ids'
where config ?| array['canvas_output_context_id', 'canvas_output_context_ids', 'canvas_source_agent_ids'];

-- Drop the redundant agents.output_context_id column.
alter table agents drop column if exists output_context_id;
