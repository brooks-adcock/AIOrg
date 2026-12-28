-- Auth0 org mapping, tenant onboarding tables, signup settings, and related RPCs.

-- ============================================================================
-- 1. tenants: Auth0 organization id
-- ============================================================================

alter table tenants add column if not exists auth0_org_id text;

drop index if exists idx_tenants_auth0_org_id;
create unique index idx_tenants_auth0_org_id on tenants (auth0_org_id) where auth0_org_id is not null;

-- ============================================================================
-- 2. platform_billing_settings: self-serve signup
-- ============================================================================

alter table platform_billing_settings
  add column if not exists default_starter_tokens numeric(18, 2) not null default 1000000.00;

alter table platform_billing_settings
  add column if not exists allow_self_signup boolean not null default false;

alter table platform_billing_settings
  drop constraint if exists platform_billing_settings_default_starter_tokens_check;
alter table platform_billing_settings
  add constraint platform_billing_settings_default_starter_tokens_check
  check (default_starter_tokens >= 0);

-- ============================================================================
-- 3. Tenant-scoped auth / membership tables
-- ============================================================================

create table if not exists tenant_users (
  tenant_id uuid not null references tenants(id) on delete cascade,
  user_id text not null,
  email text not null,
  display_name text,
  status text not null default 'active' check (status in ('active', 'suspended')),
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (tenant_id, user_id)
);

create index if not exists idx_tenant_users_email on tenant_users (tenant_id, lower(email));

alter table tenant_users enable row level security;
alter table tenant_users force row level security;

drop policy if exists tenant_isolation_policy on tenant_users;
create policy tenant_isolation_policy on tenant_users
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on tenant_users to app_user;

create table if not exists tenant_invitations (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  email text not null,
  group_ids uuid[] not null default '{}',
  auth0_invitation_id text,
  invite_url text,
  invited_by text not null,
  status text not null default 'pending' check (status in ('pending', 'accepted', 'revoked', 'expired')),
  expires_at timestamptz not null default (now() + interval '7 days'),
  accepted_by_user_id text,
  accepted_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop index if exists idx_tenant_invitations_pending_email;
create unique index idx_tenant_invitations_pending_email
  on tenant_invitations (tenant_id, lower(email))
  where status = 'pending';

alter table tenant_invitations enable row level security;
alter table tenant_invitations force row level security;

drop policy if exists tenant_isolation_policy on tenant_invitations;
create policy tenant_isolation_policy on tenant_invitations
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on tenant_invitations to app_user;

create table if not exists tenant_sso_connections (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  name text not null,
  display_name text not null,
  strategy text not null check (strategy in ('oidc', 'samlp', 'waad', 'google-apps', 'okta')),
  auth0_connection_id text unique,
  status text not null default 'pending_setup' check (status in ('pending_setup', 'active', 'disabled')),
  domains text[] not null default '{}',
  show_as_button boolean not null default true,
  assign_membership_on_login boolean not null default true,
  ticket_url text,
  ticket_expires_at timestamptz,
  metadata jsonb not null default '{}'::jsonb,
  created_by text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (tenant_id, name)
);

alter table tenant_sso_connections enable row level security;
alter table tenant_sso_connections force row level security;

drop policy if exists tenant_isolation_policy on tenant_sso_connections;
create policy tenant_isolation_policy on tenant_sso_connections
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on tenant_sso_connections to app_user;

-- ============================================================================
-- 4. SECURITY DEFINER RPCs
-- ============================================================================

create or replace function resolve_tenant_by_auth0_org_id(p_auth0_org_id text)
returns table(id uuid, slug text, name text, status text)
language sql
security definer
set search_path = public
as $$
  select t.id, t.slug, t.name, t.status
  from tenants t
  where t.auth0_org_id = p_auth0_org_id
  limit 1;
$$;

create or replace function set_tenant_auth0_org_id(p_tenant_id uuid, p_auth0_org_id text)
returns void
language plpgsql
security definer
set search_path = public
as $$
declare
  v_current uuid;
begin
  v_current := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_current is not null and v_current <> p_tenant_id then
    raise exception 'tenant context mismatch';
  end if;

  update tenants
  set auth0_org_id = p_auth0_org_id
  where id = p_tenant_id;
end;
$$;

create or replace function get_public_signup_settings()
returns table(allow_self_signup boolean, default_starter_tokens numeric(18, 2))
language sql
security definer
set search_path = public
as $$
  select pbs.allow_self_signup, pbs.default_starter_tokens
  from platform_billing_settings pbs
  where pbs.id = true;
$$;

create or replace function backoffice_get_signup_settings()
returns table(
  default_starter_tokens numeric(18, 2),
  allow_self_signup boolean,
  updated_by text,
  updated_at timestamptz
)
language sql
security definer
set search_path = public
as $$
  select pbs.default_starter_tokens, pbs.allow_self_signup, pbs.updated_by, pbs.updated_at
  from platform_billing_settings pbs
  where pbs.id = true;
$$;

create or replace function backoffice_update_signup_settings(
  p_default_starter_tokens numeric(18, 2),
  p_allow_self_signup boolean,
  p_staff_email text
)
returns table(
  default_starter_tokens numeric(18, 2),
  allow_self_signup boolean,
  updated_by text,
  updated_at timestamptz
)
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  update platform_billing_settings pbs
  set default_starter_tokens = coalesce(p_default_starter_tokens, pbs.default_starter_tokens),
      allow_self_signup = coalesce(p_allow_self_signup, pbs.allow_self_signup),
      updated_by = p_staff_email,
      updated_at = now()
  where pbs.id = true
  returning pbs.default_starter_tokens, pbs.allow_self_signup, pbs.updated_by, pbs.updated_at;
end;
$$;

create or replace function backoffice_create_tenant(
  p_id uuid,
  p_slug text,
  p_name text,
  p_auth0_org_id text
)
returns table(
  id uuid,
  slug text,
  name text,
  status text,
  auth0_org_id text,
  token_balance numeric(18, 2),
  created_at timestamptz
)
language plpgsql
security definer
set search_path = public
as $$
begin
  return query
  insert into tenants (id, slug, name, auth0_org_id, status, token_balance)
  values (coalesce(p_id, gen_random_uuid()), p_slug, p_name, p_auth0_org_id, 'active', 0)
  returning tenants.id, tenants.slug, tenants.name, tenants.status, tenants.auth0_org_id,
            tenants.token_balance, tenants.created_at;
end;
$$;

create or replace function create_self_serve_tenant(
  p_id uuid,
  p_slug text,
  p_name text,
  p_auth0_org_id text
)
returns table(
  id uuid,
  slug text,
  name text,
  status text,
  auth0_org_id text,
  token_balance numeric(18, 2),
  created_at timestamptz
)
language plpgsql
security definer
set search_path = public
as $$
declare
  v_allowed boolean;
begin
  select pbs.allow_self_signup into v_allowed
  from platform_billing_settings pbs
  where pbs.id = true;

  if not coalesce(v_allowed, false) then
    raise exception 'self_signup_disabled';
  end if;

  return query
  insert into tenants (id, slug, name, auth0_org_id, status, token_balance)
  values (coalesce(p_id, gen_random_uuid()), p_slug, p_name, p_auth0_org_id, 'active', 0)
  returning tenants.id, tenants.slug, tenants.name, tenants.status, tenants.auth0_org_id,
            tenants.token_balance, tenants.created_at;
end;
$$;

create or replace function grant_tenant_starter_tokens(
  p_tenant_id uuid,
  p_amount_tokens numeric(18, 2),
  p_ledger_entry_id uuid,
  p_actor_id text,
  p_description text
)
returns table(token_balance numeric(18, 2), ledger_entry_id uuid)
language plpgsql
security definer
set search_path = public
as $$
declare
  v_amount numeric(18, 2);
  v_ledger_id uuid;
  v_existing billing_ledger_entries%rowtype;
begin
  if p_ledger_entry_id is not null then
    select * into v_existing from billing_ledger_entries ble where ble.id = p_ledger_entry_id;
    if found then
      return query select v_existing.balance_after_tokens, v_existing.id;
      return;
    end if;
  end if;

  perform 1 from tenants t where t.id = p_tenant_id for update;
  if not found then
    raise exception 'tenant not found';
  end if;

  v_amount := round(coalesce(p_amount_tokens, 0), 2);

  update tenants t set token_balance = v_amount where t.id = p_tenant_id;

  if v_amount > 0 then
    v_ledger_id := coalesce(p_ledger_entry_id, gen_random_uuid());
    insert into billing_ledger_entries (
      id, tenant_id, entry_type, amount_tokens, balance_after_tokens,
      description, actor_id, metadata
    ) values (
      v_ledger_id, p_tenant_id, 'seed_grant', v_amount, v_amount,
      coalesce(p_description, 'Starter token grant'), p_actor_id, '{}'::jsonb
    );
    return query select v_amount, v_ledger_id;
  else
    return query select v_amount, null::uuid;
  end if;
end;
$$;

create or replace function list_active_tenants_for_dev()
returns table(id uuid, slug text, name text, token_balance numeric(18, 2))
language sql
security definer
set search_path = public
as $$
  select t.id, t.slug, t.name, t.token_balance
  from tenants t
  where t.status = 'active'
  order by t.slug;
$$;

-- ============================================================================
-- 5. Backoffice tenant RPC updates (preserve 012 fields; extend auth0 / purge)
-- ============================================================================

create or replace function backoffice_list_tenants()
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_default_margin numeric(5, 2) := platform_default_margin_pct();
begin
  return coalesce((
    select jsonb_agg(row_data order by row_data->>'slug')
    from (
      select jsonb_build_object(
        'tenant_id', t.id,
        'slug', t.slug,
        'name', t.name,
        'status', t.status,
        'token_balance', t.token_balance,
        'margin_pct', t.margin_pct,
        'effective_margin_pct', coalesce(t.margin_pct, v_default_margin),
        'monthly_token_budget', t.monthly_token_budget,
        'stripe_customer_id', t.stripe_customer_id,
        'auto_reload_enabled', t.auto_reload_enabled,
        'billing_email', t.billing_email,
        'flagged_for_deletion_at', t.flagged_for_deletion_at,
        'purge_scheduled_at', t.purge_scheduled_at,
        'purged_at', t.purged_at,
        'auth0_org_id', t.auth0_org_id,
        'total_tokens_burned', coalesce(u.total_aiorg_tokens, 0),
        'total_earned_revenue_usd', coalesce(u.total_cost_usd, 0),
        'total_metered_cogs_usd', coalesce(u.total_raw_cost_usd, 0),
        'total_prepaid_usd', coalesce(l.total_paid_usd, 0),
        'ledger_entry_count', coalesce(l.ledger_entry_count, 0)
      ) as row_data
      from tenants t
      left join lateral (
        select
          sum(ue.aiorg_tokens) as total_aiorg_tokens,
          sum(ue.cost_usd) as total_cost_usd,
          sum(ue.raw_cost_usd) as total_raw_cost_usd
        from usage_events ue
        where ue.tenant_id = t.id
      ) u on true
      left join lateral (
        select
          sum(ble.paid_amount_usd) as total_paid_usd,
          count(*)::bigint as ledger_entry_count
        from billing_ledger_entries ble
        where ble.tenant_id = t.id
      ) l on true
    ) sub
  ), '[]'::jsonb);
end;
$$;

create or replace function backoffice_get_tenant_detail(p_tenant_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_default_margin numeric(5, 2) := platform_default_margin_pct();
  v_tenant jsonb;
begin
  select jsonb_build_object(
    'tenant_id', t.id, 'slug', t.slug, 'name', t.name, 'status', t.status,
    'token_balance', t.token_balance, 'margin_pct', t.margin_pct,
    'effective_margin_pct', coalesce(t.margin_pct, v_default_margin),
    'monthly_token_budget', t.monthly_token_budget,
    'stripe_customer_id', t.stripe_customer_id,
    'stripe_default_payment_method_id', t.stripe_default_payment_method_id,
    'payment_method_brand', t.payment_method_brand,
    'payment_method_last4', t.payment_method_last4,
    'payment_method_exp_month', t.payment_method_exp_month,
    'payment_method_exp_year', t.payment_method_exp_year,
    'auto_reload_enabled', t.auto_reload_enabled,
    'auto_reload_threshold_tokens', t.auto_reload_threshold_tokens,
    'auto_reload_pack_id', t.auto_reload_pack_id,
    'billing_email', t.billing_email,
    'flagged_for_deletion_at', t.flagged_for_deletion_at,
    'purge_scheduled_at', t.purge_scheduled_at,
    'purged_at', t.purged_at,
    'auth0_org_id', t.auth0_org_id
  )
  into v_tenant
  from tenants t
  where t.id = p_tenant_id;

  if v_tenant is null then
    return null;
  end if;

  return v_tenant || jsonb_build_object(
    'usage_by_source_type', coalesce((
      select jsonb_agg(row_obj order by (row_obj->>'aiorg_tokens')::numeric desc)
      from (
        select jsonb_build_object(
          'source_type', ue.source_type,
          'aiorg_tokens', sum(ue.aiorg_tokens),
          'raw_cost_usd', sum(ue.raw_cost_usd),
          'cost_usd', sum(ue.cost_usd),
          'event_count', count(*)
        ) as row_obj
        from usage_events ue
        where ue.tenant_id = p_tenant_id
        group by ue.source_type
      ) src
    ), '[]'::jsonb),
    'usage_by_provider', coalesce((
      select jsonb_agg(row_obj order by (row_obj->>'raw_cost_usd')::numeric desc)
      from (
        select jsonb_build_object(
          'provider', ue.provider,
          'aiorg_tokens', sum(ue.aiorg_tokens),
          'raw_cost_usd', sum(ue.raw_cost_usd),
          'cost_usd', sum(ue.cost_usd),
          'event_count', count(*)
        ) as row_obj
        from usage_events ue
        where ue.tenant_id = p_tenant_id
        group by ue.provider
      ) prov
    ), '[]'::jsonb),
    'recent_ledger_entries', coalesce((
      select jsonb_agg(to_jsonb(ble.*) order by ble.created_at desc)
      from (
        select * from billing_ledger_entries
        where tenant_id = p_tenant_id
        order by created_at desc
        limit 50
      ) ble
    ), '[]'::jsonb),
    'recent_audit_log', coalesce((
      select jsonb_agg(to_jsonb(a.*) order by a.created_at desc)
      from (
        select * from backoffice_audit_log
        where target_tenant_id = p_tenant_id
        order by created_at desc
        limit 50
      ) a
    ), '[]'::jsonb)
  );
end;
$$;

create or replace function backoffice_mark_tenant_purged(p_tenant_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_status text;
  v_purged_at timestamptz;
begin
  select t.status into v_status from tenants t where t.id = p_tenant_id;
  if not found then return null; end if;

  if v_status <> 'purged' then
    delete from version_citations where tenant_id = p_tenant_id;
    delete from version_sources where tenant_id = p_tenant_id;
    delete from context_chunks where tenant_id = p_tenant_id;
    delete from context_entity_links where tenant_id = p_tenant_id;
    delete from external_object_links where tenant_id = p_tenant_id;
    delete from connector_cursors where tenant_id = p_tenant_id;
    delete from graph_node_positions where tenant_id = p_tenant_id;
    delete from graph_edge_routes where tenant_id = p_tenant_id;
    delete from node_flags where tenant_id = p_tenant_id;
    delete from rbac_node_permissions where tenant_id = p_tenant_id;
    delete from rbac_swimlane_permissions where tenant_id = p_tenant_id;
    delete from rbac_group_members where tenant_id = p_tenant_id;
    delete from rbac_groups where tenant_id = p_tenant_id;
    delete from chat_messages where tenant_id = p_tenant_id;
    delete from chat_threads where tenant_id = p_tenant_id;
    delete from mcp_oauth_codes where tenant_id = p_tenant_id;
    delete from mcp_oauth_grants where tenant_id = p_tenant_id;
    delete from api_keys where tenant_id = p_tenant_id;
    delete from tenant_sso_connections where tenant_id = p_tenant_id;
    delete from tenant_invitations where tenant_id = p_tenant_id;
    delete from tenant_users where tenant_id = p_tenant_id;
    delete from agent_sessions where tenant_id = p_tenant_id;
    delete from agent_surfaces where tenant_id = p_tenant_id;
    delete from crm_contacts where tenant_id = p_tenant_id;
    delete from crm_opportunities where tenant_id = p_tenant_id;
    delete from crm_accounts where tenant_id = p_tenant_id;
    delete from billing_ledger_entries where tenant_id = p_tenant_id;
    delete from usage_events where tenant_id = p_tenant_id;

    update contexts set current_version_id = null where tenant_id = p_tenant_id;
    update agents set active_version_id = null where tenant_id = p_tenant_id;

    delete from agent_runs where tenant_id = p_tenant_id;
    delete from agent_version_outputs where tenant_id = p_tenant_id;
    delete from agent_version_sources where tenant_id = p_tenant_id;
    delete from agent_dependencies where tenant_id = p_tenant_id;
    delete from context_versions where tenant_id = p_tenant_id;
    delete from blobs where tenant_id = p_tenant_id;
    delete from agent_versions where tenant_id = p_tenant_id;
    delete from agents where tenant_id = p_tenant_id;
    delete from contexts where tenant_id = p_tenant_id;
    delete from connector_connections where tenant_id = p_tenant_id;
    delete from secret_vault_entries where tenant_id = p_tenant_id;
  end if;

  update tenants t
  set status = 'purged',
      purged_at = coalesce(t.purged_at, now()),
      token_balance = 0,
      auto_reload_enabled = false,
      stripe_default_payment_method_id = null,
      payment_method_brand = null,
      payment_method_last4 = null,
      payment_method_exp_month = null,
      payment_method_exp_year = null,
      billing_email = null,
      auth0_org_id = null
  where t.id = p_tenant_id
  returning t.status, t.purged_at into v_status, v_purged_at;

  return jsonb_build_object('tenant_id', p_tenant_id, 'status', v_status, 'purged_at', v_purged_at);
end;
$$;

grant execute on function resolve_tenant_by_auth0_org_id(text) to app_user;
grant execute on function set_tenant_auth0_org_id(uuid, text) to app_user;
grant execute on function get_public_signup_settings() to app_user;
grant execute on function backoffice_get_signup_settings() to app_user;
grant execute on function backoffice_update_signup_settings(numeric, boolean, text) to app_user;
grant execute on function backoffice_create_tenant(uuid, text, text, text) to app_user;
grant execute on function create_self_serve_tenant(uuid, text, text, text) to app_user;
grant execute on function grant_tenant_starter_tokens(uuid, numeric, uuid, text, text) to app_user;
grant execute on function list_active_tenants_for_dev() to app_user;
grant execute on function backoffice_list_tenants() to app_user;
grant execute on function backoffice_get_tenant_detail(uuid) to app_user;
grant execute on function backoffice_mark_tenant_purged(uuid) to app_user;