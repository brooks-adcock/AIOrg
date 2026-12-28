-- Usage metering, token balances, Stripe billing metadata, and backoffice control-plane helpers.

-- ============================================================================
-- 1. tenants: token balance, margin, Stripe, auto-reload, lifecycle status
-- ============================================================================

alter table tenants
  add column if not exists token_balance numeric(18, 2) not null default 0;

alter table tenants
  add column if not exists margin_pct numeric(5, 2);

alter table tenants drop constraint if exists tenants_margin_pct_check;
alter table tenants add constraint tenants_margin_pct_check
  check (margin_pct is null or (margin_pct >= 0 and margin_pct < 100));

alter table tenants
  add column if not exists stripe_customer_id text;

drop index if exists tenants_stripe_customer_id_uidx;
create unique index tenants_stripe_customer_id_uidx
  on tenants (stripe_customer_id)
  where stripe_customer_id is not null;

alter table tenants
  add column if not exists stripe_default_payment_method_id text;

alter table tenants
  add column if not exists payment_method_brand text;

alter table tenants
  add column if not exists payment_method_last4 text;

alter table tenants
  add column if not exists payment_method_exp_month integer;

alter table tenants
  add column if not exists payment_method_exp_year integer;

alter table tenants
  add column if not exists auto_reload_enabled boolean not null default false;

alter table tenants
  add column if not exists auto_reload_threshold_tokens numeric(18, 2) not null default 500000.00;

alter table tenants drop constraint if exists tenants_auto_reload_threshold_check;
alter table tenants add constraint tenants_auto_reload_threshold_check
  check (auto_reload_threshold_tokens >= 0);

alter table tenants
  add column if not exists auto_reload_pack_id text not null default 'growth_500';

alter table tenants
  add column if not exists billing_email text;

alter table tenants
  add column if not exists status text not null default 'active';

alter table tenants drop constraint if exists tenants_status_check;
alter table tenants add constraint tenants_status_check
  check (status in ('active', 'flagged_for_deletion', 'purged'));

alter table tenants
  add column if not exists flagged_for_deletion_at timestamptz;

alter table tenants
  add column if not exists purge_scheduled_at timestamptz;

alter table tenants
  add column if not exists purged_at timestamptz;

-- ============================================================================
-- 2. platform_billing_settings (singleton)
-- ============================================================================

create table if not exists platform_billing_settings (
  id boolean primary key default true check (id),
  default_margin_pct numeric(5, 2) not null default 30.00
    check (default_margin_pct >= 0 and default_margin_pct < 100),
  updated_at timestamptz not null default now(),
  updated_by text
);

insert into platform_billing_settings (id, default_margin_pct)
values (true, 30.00)
on conflict (id) do nothing;

grant select on platform_billing_settings to app_user;

-- ============================================================================
-- 3. provider_base_costs (materialized catalog)
-- ============================================================================

create table if not exists provider_base_costs (
  meter_key text primary key,
  provider text not null,
  meter_kind text not null,
  unit text not null,
  display_unit text not null,
  display_multiplier numeric(18, 6) not null default 1,
  raw_unit_cost_usd numeric(18, 10) not null check (raw_unit_cost_usd >= 0),
  source text not null default 'catalog',
  last_synced_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

grant select on provider_base_costs to app_user;

insert into provider_base_costs (
  meter_key, provider, meter_kind, unit, display_unit, display_multiplier,
  raw_unit_cost_usd, source
)
values
  ('anthropic:claude-sonnet-4-6:input', 'anthropic', 'llm_input_tokens', 'token', '1M tokens', 1000000, 0.0000030000, 'catalog'),
  ('anthropic:claude-sonnet-4-6:output', 'anthropic', 'llm_output_tokens', 'token', '1M tokens', 1000000, 0.0000150000, 'catalog'),
  ('anthropic:claude-opus-4-6:input', 'anthropic', 'llm_input_tokens', 'token', '1M tokens', 1000000, 0.0000150000, 'catalog'),
  ('anthropic:claude-opus-4-6:output', 'anthropic', 'llm_output_tokens', 'token', '1M tokens', 1000000, 0.0000750000, 'catalog'),
  ('google:gemini-2.5-pro:input', 'google', 'llm_input_tokens', 'token', '1M tokens', 1000000, 0.0000012500, 'catalog'),
  ('google:gemini-2.5-pro:output', 'google', 'llm_output_tokens', 'token', '1M tokens', 1000000, 0.0000100000, 'catalog'),
  ('google:gemini-2.5-flash:input', 'google', 'llm_input_tokens', 'token', '1M tokens', 1000000, 0.0000003000, 'catalog'),
  ('google:gemini-2.5-flash:output', 'google', 'llm_output_tokens', 'token', '1M tokens', 1000000, 0.0000025000, 'catalog'),
  ('tavus:video_seconds', 'tavus', 'video_seconds', 'second', 'minute', 60, 0.0055000000, 'catalog'),
  ('aws:lambda_gb_seconds', 'aws', 'lambda_gb_seconds', 'gb_second', '1,000 GB-sec', 1000, 0.0000166667, 'catalog'),
  ('aws:document_commit', 'aws', 'document_commit', 'commit', '1,000 commits', 1000, 0.0000100000, 'catalog'),
  ('aws:document_kilobytes', 'aws', 'document_kilobytes', 'kilobyte', '1 MB', 1024, 0.0000002500, 'catalog'),
  ('aws:embedding_tokens', 'aws', 'embedding_tokens', 'token', '1M tokens', 1000000, 0.0000001000, 'catalog'),
  ('aws:aurora_data_api_request', 'aws', 'aurora_data_api_request', 'request', '1M requests', 1000000, 0.0000003500, 'catalog')
on conflict (meter_key) do nothing;

-- ============================================================================
-- 4. usage_events: extend source_type and cost columns
-- ============================================================================

alter table usage_events drop constraint if exists usage_events_source_type_check;
alter table usage_events add constraint usage_events_source_type_check
  check (source_type in (
    'agent_run',
    'agent_session',
    'embedding',
    'mcp_tool',
    'chat_turn',
    'document_commit',
    'compute'
  ));

alter table usage_events
  add column if not exists raw_cost_usd numeric(12, 6) not null default 0;

alter table usage_events
  add column if not exists aiorg_tokens numeric(18, 2) not null default 0;

alter table usage_events
  add column if not exists margin_pct numeric(5, 2) not null default 30.00;

-- ============================================================================
-- 5. billing_ledger_entries
-- ============================================================================

create table if not exists billing_ledger_entries (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  entry_type text not null check (entry_type in (
    'seed_grant',
    'checkout_purchase',
    'auto_reload',
    'manual_adjustment',
    'usage_debit',
    'refund'
  )),
  amount_tokens numeric(18, 2) not null,
  balance_after_tokens numeric(18, 2) not null,
  paid_amount_usd numeric(14, 6) not null default 0,
  bonus_pct numeric(5, 2) not null default 0,
  pack_id text,
  stripe_event_id text unique,
  stripe_checkout_session_id text,
  stripe_invoice_id text,
  stripe_payment_intent_id text,
  invoice_pdf_url text,
  hosted_invoice_url text,
  usage_event_id uuid references usage_events(id) on delete set null,
  description text not null default '',
  actor_id text,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists billing_ledger_entries_tenant_created_idx
  on billing_ledger_entries (tenant_id, created_at desc);

create unique index if not exists billing_ledger_entries_stripe_invoice_uidx
  on billing_ledger_entries (stripe_invoice_id)
  where stripe_invoice_id is not null;

create unique index if not exists billing_ledger_entries_stripe_checkout_uidx
  on billing_ledger_entries (stripe_checkout_session_id)
  where stripe_checkout_session_id is not null;

alter table billing_ledger_entries enable row level security;
alter table billing_ledger_entries force row level security;

drop policy if exists tenant_isolation_policy on billing_ledger_entries;
create policy tenant_isolation_policy on billing_ledger_entries
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on billing_ledger_entries to app_user;

-- ============================================================================
-- 6. backoffice_staff (no direct app_user table access)
-- ============================================================================

create table if not exists backoffice_staff (
  email text primary key,
  display_name text not null,
  role text not null default 'founder',
  is_active boolean not null default true,
  created_at timestamptz not null default now()
);

insert into backoffice_staff (email, display_name, role, is_active)
values
  ('brooks@ceptionlabs.ai', 'Brooks Adcock', 'founder', true),
  ('dev-staff', 'Local Dev Staff', 'founder', true)
on conflict (email) do nothing;

-- ============================================================================
-- 7. backoffice_audit_log (no direct app_user table access)
-- ============================================================================

create table if not exists backoffice_audit_log (
  id uuid primary key,
  actor_id text not null,
  action text not null,
  target_tenant_id uuid,
  resource_id text,
  reason text not null,
  before_state jsonb,
  after_state jsonb,
  ip_address text,
  request_id text,
  created_at timestamptz not null default now()
);

create index if not exists backoffice_audit_log_created_idx
  on backoffice_audit_log (created_at desc);

create index if not exists backoffice_audit_log_tenant_created_idx
  on backoffice_audit_log (target_tenant_id, created_at desc);

-- ============================================================================
-- 8. SECURITY DEFINER functions
-- ============================================================================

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

create or replace function get_tenant_billing_state(p_tenant_id uuid)
returns table (
  tenant_id uuid,
  slug text,
  name text,
  status text,
  token_balance numeric,
  margin_pct numeric,
  default_margin_pct numeric,
  effective_margin_pct numeric,
  monthly_token_budget bigint,
  stripe_customer_id text,
  stripe_default_payment_method_id text,
  payment_method_brand text,
  payment_method_last4 text,
  payment_method_exp_month integer,
  payment_method_exp_year integer,
  auto_reload_enabled boolean,
  auto_reload_threshold_tokens numeric,
  auto_reload_pack_id text,
  billing_email text,
  flagged_for_deletion_at timestamptz,
  purge_scheduled_at timestamptz,
  purged_at timestamptz
)
language plpgsql
security definer
set search_path = public
as $$
declare
  v_ctx_tenant uuid;
  v_default_margin numeric(5, 2);
begin
  v_ctx_tenant := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_ctx_tenant is not null and p_tenant_id is distinct from v_ctx_tenant then
    raise exception 'tenant context mismatch';
  end if;

  v_default_margin := coalesce(
    (select pbs.default_margin_pct from platform_billing_settings pbs where pbs.id = true),
    30.00
  );

  return query
  select
    t.id,
    t.slug,
    t.name,
    t.status,
    t.token_balance,
    t.margin_pct,
    v_default_margin,
    coalesce(t.margin_pct, v_default_margin),
    t.monthly_token_budget,
    t.stripe_customer_id,
    t.stripe_default_payment_method_id,
    t.payment_method_brand,
    t.payment_method_last4,
    t.payment_method_exp_month,
    t.payment_method_exp_year,
    t.auto_reload_enabled,
    t.auto_reload_threshold_tokens,
    t.auto_reload_pack_id,
    t.billing_email,
    t.flagged_for_deletion_at,
    t.purge_scheduled_at,
    t.purged_at
  from tenants t
  where t.id = p_tenant_id;
end;
$$;

create or replace function apply_tenant_token_delta(p_tenant_id uuid, p_delta_tokens numeric)
returns table (
  previous_balance_tokens numeric,
  balance_after_tokens numeric,
  auto_reload_enabled boolean,
  auto_reload_threshold_tokens numeric,
  auto_reload_pack_id text,
  stripe_customer_id text,
  stripe_default_payment_method_id text,
  status text
)
language plpgsql
security definer
set search_path = public
as $$
declare
  v_ctx_tenant uuid;
  v_prev numeric(18, 2);
  v_after numeric(18, 2);
begin
  v_ctx_tenant := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_ctx_tenant is not null and p_tenant_id is distinct from v_ctx_tenant then
    raise exception 'tenant context mismatch';
  end if;

  select t.token_balance
    into v_prev
  from tenants t
  where t.id = p_tenant_id
  for update;

  if not found then
    raise exception 'tenant not found';
  end if;

  update tenants t
  set token_balance = round(t.token_balance + p_delta_tokens, 2)
  where t.id = p_tenant_id
  returning t.token_balance into v_after;

  return query
  select
    v_prev,
    v_after,
    t.auto_reload_enabled,
    t.auto_reload_threshold_tokens,
    t.auto_reload_pack_id,
    t.stripe_customer_id,
    t.stripe_default_payment_method_id,
    t.status
  from tenants t
  where t.id = p_tenant_id;
end;
$$;

create or replace function update_tenant_billing_settings(
  p_tenant_id uuid,
  p_auto_reload_enabled boolean,
  p_auto_reload_threshold_tokens numeric,
  p_auto_reload_pack_id text,
  p_billing_email text,
  p_monthly_token_budget bigint,
  p_clear_monthly_token_budget boolean default false
)
returns table (
  tenant_id uuid,
  slug text,
  name text,
  status text,
  token_balance numeric,
  margin_pct numeric,
  default_margin_pct numeric,
  effective_margin_pct numeric,
  monthly_token_budget bigint,
  stripe_customer_id text,
  stripe_default_payment_method_id text,
  payment_method_brand text,
  payment_method_last4 text,
  payment_method_exp_month integer,
  payment_method_exp_year integer,
  auto_reload_enabled boolean,
  auto_reload_threshold_tokens numeric,
  auto_reload_pack_id text,
  billing_email text,
  flagged_for_deletion_at timestamptz,
  purge_scheduled_at timestamptz,
  purged_at timestamptz
)
language plpgsql
security definer
set search_path = public
as $$
declare
  v_ctx_tenant uuid;
begin
  v_ctx_tenant := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_ctx_tenant is null or p_tenant_id is distinct from v_ctx_tenant then
    raise exception 'tenant context mismatch';
  end if;

  update tenants t
  set
    auto_reload_enabled = coalesce(p_auto_reload_enabled, t.auto_reload_enabled),
    auto_reload_threshold_tokens = coalesce(p_auto_reload_threshold_tokens, t.auto_reload_threshold_tokens),
    auto_reload_pack_id = coalesce(p_auto_reload_pack_id, t.auto_reload_pack_id),
    billing_email = coalesce(p_billing_email, t.billing_email),
    monthly_token_budget = case
      when p_clear_monthly_token_budget then null
      else coalesce(p_monthly_token_budget, t.monthly_token_budget)
    end
  where t.id = p_tenant_id;

  return query
  select * from get_tenant_billing_state(p_tenant_id);
end;
$$;

create or replace function update_tenant_stripe_metadata(
  p_tenant_id uuid,
  p_stripe_customer_id text,
  p_stripe_default_payment_method_id text,
  p_payment_method_brand text,
  p_payment_method_last4 text,
  p_payment_method_exp_month integer,
  p_payment_method_exp_year integer
)
returns void
language plpgsql
security definer
set search_path = public
as $$
begin
  update tenants t
  set
    stripe_customer_id = coalesce(p_stripe_customer_id, t.stripe_customer_id),
    stripe_default_payment_method_id = coalesce(p_stripe_default_payment_method_id, t.stripe_default_payment_method_id),
    payment_method_brand = coalesce(p_payment_method_brand, t.payment_method_brand),
    payment_method_last4 = coalesce(p_payment_method_last4, t.payment_method_last4),
    payment_method_exp_month = coalesce(p_payment_method_exp_month, t.payment_method_exp_month),
    payment_method_exp_year = coalesce(p_payment_method_exp_year, t.payment_method_exp_year)
  where t.id = p_tenant_id;
end;
$$;

create or replace function resolve_tenant_by_stripe_customer(p_stripe_customer_id text)
returns uuid
language sql
security definer
set search_path = public
as $$
  select t.id
  from tenants t
  where t.stripe_customer_id = p_stripe_customer_id
  limit 1;
$$;

create or replace function backoffice_verify_staff(p_email text)
returns table (
  email text,
  display_name text,
  role text,
  is_active boolean
)
language sql
security definer
set search_path = public
as $$
  select s.email, s.display_name, s.role, s.is_active
  from backoffice_staff s
  where lower(s.email) = lower(p_email)
    and s.is_active = true;
$$;

create or replace function backoffice_list_tenants()
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_default_margin numeric(5, 2);
begin
  v_default_margin := coalesce(
    (select pbs.default_margin_pct from platform_billing_settings pbs where pbs.id = true),
    30.00
  );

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
        'total_aiorg_tokens_burned', coalesce(u.total_aiorg_tokens, 0),
        'total_raw_cost_usd', coalesce(u.total_raw_cost_usd, 0),
        'total_paid_usd', coalesce(l.total_paid_usd, 0),
        'ledger_entry_count', coalesce(l.ledger_entry_count, 0)
      ) as row_data
      from tenants t
      left join lateral (
        select
          sum(ue.aiorg_tokens) as total_aiorg_tokens,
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
  v_default_margin numeric(5, 2);
  v_tenant jsonb;
begin
  v_default_margin := coalesce(
    (select pbs.default_margin_pct from platform_billing_settings pbs where pbs.id = true),
    30.00
  );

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
    'purged_at', t.purged_at
  )
  into v_tenant
  from tenants t
  where t.id = p_tenant_id;

  if v_tenant is null then
    return null;
  end if;

  return v_tenant
    || jsonb_build_object(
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
          select *
          from billing_ledger_entries
          where tenant_id = p_tenant_id
          order by created_at desc
          limit 50
        ) ble
      ), '[]'::jsonb),
      'recent_audit_log', coalesce((
        select jsonb_agg(to_jsonb(a.*) order by a.created_at desc)
        from (
          select *
          from backoffice_audit_log
          where target_tenant_id = p_tenant_id
          order by created_at desc
          limit 50
        ) a
      ), '[]'::jsonb)
    );
end;
$$;

create or replace function backoffice_platform_overview(p_days integer default 30)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_days integer := greatest(coalesce(p_days, 30), 1);
  v_since timestamptz := now() - make_interval(days => v_days);
  v_default_margin numeric(5, 2);
  v_prepaid numeric(14, 6);
  v_liability_tokens numeric(18, 2);
  v_liability_usd numeric(18, 6);
  v_earned numeric(14, 6);
  v_burned numeric(18, 2);
  v_cogs numeric(14, 6);
  v_gross numeric(14, 6);
  v_margin_pct numeric(8, 4);
begin
  v_default_margin := coalesce(
    (select pbs.default_margin_pct from platform_billing_settings pbs where pbs.id = true),
    30.00
  );

  select coalesce(sum(ble.paid_amount_usd), 0)
    into v_prepaid
  from billing_ledger_entries ble
  where ble.entry_type in ('checkout_purchase', 'auto_reload')
    and ble.created_at >= v_since;

  select coalesce(sum(t.token_balance), 0)
    into v_liability_tokens
  from tenants t
  where t.status in ('active', 'flagged_for_deletion');

  v_liability_usd := round(v_liability_tokens / 10000.0, 6);

  select
    coalesce(sum(ue.cost_usd), 0),
    coalesce(sum(ue.aiorg_tokens), 0),
    coalesce(sum(ue.raw_cost_usd), 0)
    into v_earned, v_burned, v_cogs
  from usage_events ue
  where ue.created_at >= v_since;

  v_gross := v_earned - v_cogs;
  v_margin_pct := case
    when v_earned > 0 then round((v_gross / v_earned) * 100.0, 4)
    else null
  end;

  return jsonb_build_object(
    'period_days', v_days,
    'prepaid_cash_collected_usd', v_prepaid,
    'unearned_token_liability_tokens', v_liability_tokens,
    'unearned_token_liability_usd', v_liability_usd,
    'earned_revenue_usd', v_earned,
    'total_tokens_burned', v_burned,
    'metered_cogs_usd', v_cogs,
    'gross_profit_usd', v_gross,
    'gross_margin_pct', v_margin_pct,
    'default_margin_pct', v_default_margin,
    'cogs_by_source', coalesce((
      select jsonb_agg(jsonb_build_object(
        'source_type', s.source_type,
        'raw_cost_usd', s.raw_cost_usd,
        'cost_usd', s.cost_usd,
        'aiorg_tokens', s.aiorg_tokens
      ) order by s.raw_cost_usd desc)
      from (
        select
          ue.source_type,
          coalesce(sum(ue.raw_cost_usd), 0) as raw_cost_usd,
          coalesce(sum(ue.cost_usd), 0) as cost_usd,
          coalesce(sum(ue.aiorg_tokens), 0) as aiorg_tokens
        from usage_events ue
        where ue.created_at >= v_since
        group by ue.source_type
      ) s
    ), '[]'::jsonb),
    'cogs_by_provider', coalesce((
      select jsonb_agg(jsonb_build_object(
        'provider', p.provider,
        'raw_cost_usd', p.raw_cost_usd,
        'cost_usd', p.cost_usd,
        'aiorg_tokens', p.aiorg_tokens
      ) order by p.raw_cost_usd desc)
      from (
        select
          ue.provider,
          coalesce(sum(ue.raw_cost_usd), 0) as raw_cost_usd,
          coalesce(sum(ue.cost_usd), 0) as cost_usd,
          coalesce(sum(ue.aiorg_tokens), 0) as aiorg_tokens
        from usage_events ue
        where ue.created_at >= v_since
        group by ue.provider
      ) p
    ), '[]'::jsonb),
    'daily_series', coalesce((
      select jsonb_agg(jsonb_build_object(
        'day', d.day,
        'earned_revenue_usd', d.earned_revenue_usd,
        'metered_cogs_usd', d.metered_cogs_usd,
        'tokens_burned', d.tokens_burned,
        'prepaid_cash_collected_usd', d.prepaid_cash_usd
      ) order by d.day asc)
      from (
        select
          date_trunc('day', x.ts)::date as day,
          coalesce(sum(x.earned_revenue_usd), 0) as earned_revenue_usd,
          coalesce(sum(x.metered_cogs_usd), 0) as metered_cogs_usd,
          coalesce(sum(x.tokens_burned), 0) as tokens_burned,
          coalesce(sum(x.prepaid_cash_usd), 0) as prepaid_cash_usd
        from (
          select ue.created_at as ts,
                 ue.cost_usd as earned_revenue_usd,
                 ue.raw_cost_usd as metered_cogs_usd,
                 ue.aiorg_tokens as tokens_burned,
                 0::numeric as prepaid_cash_usd
          from usage_events ue
          where ue.created_at >= v_since
          union all
          select ble.created_at,
                 0,
                 0,
                 0,
                 ble.paid_amount_usd
          from billing_ledger_entries ble
          where ble.created_at >= v_since
            and ble.entry_type in ('checkout_purchase', 'auto_reload')
        ) x
        group by date_trunc('day', x.ts)::date
      ) d
    ), '[]'::jsonb),
    'tenants', coalesce((
      select jsonb_agg(jsonb_build_object(
        'tenant_id', t.id,
        'slug', t.slug,
        'name', t.name,
        'status', t.status,
        'token_balance', t.token_balance,
        'effective_margin_pct', coalesce(t.margin_pct, v_default_margin),
        'period_aiorg_tokens', coalesce(u.period_aiorg_tokens, 0),
        'period_earned_revenue_usd', coalesce(u.period_earned_revenue_usd, 0),
        'period_metered_cogs_usd', coalesce(u.period_metered_cogs_usd, 0),
        'period_prepaid_usd', coalesce(l.period_prepaid_usd, 0)
      ) order by t.slug)
      from tenants t
      left join lateral (
        select
          sum(ue.aiorg_tokens) as period_aiorg_tokens,
          sum(ue.cost_usd) as period_earned_revenue_usd,
          sum(ue.raw_cost_usd) as period_metered_cogs_usd
        from usage_events ue
        where ue.tenant_id = t.id
          and ue.created_at >= v_since
      ) u on true
      left join lateral (
        select sum(ble.paid_amount_usd) as period_prepaid_usd
        from billing_ledger_entries ble
        where ble.tenant_id = t.id
          and ble.created_at >= v_since
          and ble.entry_type in ('checkout_purchase', 'auto_reload')
      ) l on true
    ), '[]'::jsonb)
  );
end;
$$;

create or replace function backoffice_update_provider_base_cost(
  p_meter_key text,
  p_raw_unit_cost_usd numeric,
  p_source text default 'manual'
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_row provider_base_costs%rowtype;
begin
  update provider_base_costs pbc
  set
    raw_unit_cost_usd = p_raw_unit_cost_usd,
    source = coalesce(p_source, 'manual'),
    updated_at = now()
  where pbc.meter_key = p_meter_key
  returning * into v_row;

  if not found then
    return null;
  end if;

  return to_jsonb(v_row);
end;
$$;

create or replace function backoffice_upsert_provider_base_cost(
  p_meter_key text,
  p_provider text,
  p_meter_kind text,
  p_unit text,
  p_display_unit text,
  p_display_multiplier numeric,
  p_raw_unit_cost_usd numeric,
  p_source text default 'sync'
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_row provider_base_costs%rowtype;
begin
  insert into provider_base_costs (
    meter_key, provider, meter_kind, unit, display_unit, display_multiplier,
    raw_unit_cost_usd, source, last_synced_at, updated_at
  )
  values (
    p_meter_key, p_provider, p_meter_kind, p_unit, p_display_unit, p_display_multiplier,
    p_raw_unit_cost_usd, coalesce(p_source, 'sync'), now(), now()
  )
  on conflict (meter_key) do update
  set
    provider = excluded.provider,
    meter_kind = excluded.meter_kind,
    unit = excluded.unit,
    display_unit = excluded.display_unit,
    display_multiplier = excluded.display_multiplier,
    raw_unit_cost_usd = excluded.raw_unit_cost_usd,
    source = excluded.source,
    last_synced_at = now(),
    updated_at = now()
  returning * into v_row;

  return to_jsonb(v_row);
end;
$$;

create or replace function backoffice_update_default_margin(
  p_default_margin_pct numeric,
  p_updated_by text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_row platform_billing_settings%rowtype;
begin
  update platform_billing_settings pbs
  set
    default_margin_pct = p_default_margin_pct,
    updated_at = now(),
    updated_by = p_updated_by
  where pbs.id = true
  returning * into v_row;

  return to_jsonb(v_row);
end;
$$;

create or replace function backoffice_update_tenant_margin(
  p_tenant_id uuid,
  p_margin_pct numeric
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_row tenants%rowtype;
  v_default_margin numeric(5, 2);
begin
  update tenants t
  set margin_pct = p_margin_pct
  where t.id = p_tenant_id
  returning * into v_row;

  if not found then
    return null;
  end if;

  v_default_margin := coalesce(
    (select pbs.default_margin_pct from platform_billing_settings pbs where pbs.id = true),
    30.00
  );

  return jsonb_build_object(
    'tenant_id', v_row.id,
    'slug', v_row.slug,
    'margin_pct', v_row.margin_pct,
    'effective_margin_pct', coalesce(v_row.margin_pct, v_default_margin)
  );
end;
$$;

create or replace function backoffice_adjust_tenant_tokens(
  p_tenant_id uuid,
  p_ledger_id uuid,
  p_delta_tokens numeric,
  p_description text,
  p_actor_id text,
  p_metadata jsonb default '{}'::jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_prev numeric(18, 2);
  v_after numeric(18, 2);
  v_ledger_id uuid;
  v_existing billing_ledger_entries%rowtype;
begin
  if p_ledger_id is not null then
    select * into v_existing
    from billing_ledger_entries ble
    where ble.id = p_ledger_id;

    if found then
      return jsonb_build_object(
        'previous_balance_tokens', v_existing.balance_after_tokens - v_existing.amount_tokens,
        'balance_after_tokens', v_existing.balance_after_tokens,
        'ledger_id', v_existing.id
      );
    end if;
  end if;

  select t.token_balance into v_prev
  from tenants t
  where t.id = p_tenant_id
  for update;

  if not found then
    raise exception 'tenant not found';
  end if;

  v_after := round(v_prev + p_delta_tokens, 2);
  v_ledger_id := coalesce(p_ledger_id, gen_random_uuid());

  update tenants t
  set token_balance = v_after
  where t.id = p_tenant_id;

  insert into billing_ledger_entries (
    id,
    tenant_id,
    entry_type,
    amount_tokens,
    balance_after_tokens,
    description,
    actor_id,
    metadata
  )
  values (
    v_ledger_id,
    p_tenant_id,
    'manual_adjustment',
    p_delta_tokens,
    v_after,
    coalesce(p_description, ''),
    p_actor_id,
    coalesce(p_metadata, '{}'::jsonb)
  );

  return jsonb_build_object(
    'previous_balance_tokens', v_prev,
    'balance_after_tokens', v_after,
    'ledger_id', v_ledger_id
  );
end;
$$;

alter table agent_runs drop constraint if exists agent_runs_status_check;
alter table agent_runs add constraint agent_runs_status_check
  check (status in (
    'pending', 'running', 'succeeded', 'skipped_noop', 'failed',
    'blocked_upstream', 'cancelled'
  ));

create or replace function backoffice_flag_tenant_for_deletion(
  p_tenant_id uuid,
  p_purge_days integer default 30
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_days integer := greatest(coalesce(p_purge_days, 30), 0);
  v_cancelled bigint;
  v_flagged_at timestamptz := now();
  v_purge_at timestamptz := now() + make_interval(days => v_days);
begin
  update agent_runs r
  set
    status = 'cancelled',
    finished_at = now(),
    error_message = 'Tenant flagged for deletion'
  where r.tenant_id = p_tenant_id
    and r.status in ('pending', 'running');

  get diagnostics v_cancelled = row_count;

  update tenants t
  set
    status = 'flagged_for_deletion',
    flagged_for_deletion_at = v_flagged_at,
    purge_scheduled_at = v_purge_at
  where t.id = p_tenant_id
    and t.status <> 'purged';

  return jsonb_build_object(
    'status', 'flagged_for_deletion',
    'flagged_for_deletion_at', v_flagged_at,
    'purge_scheduled_at', v_purge_at,
    'cancelled_runs_count', v_cancelled
  );
end;
$$;

create or replace function backoffice_restore_tenant(p_tenant_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_row tenants%rowtype;
begin
  update tenants t
  set
    status = 'active',
    flagged_for_deletion_at = null,
    purge_scheduled_at = null
  where t.id = p_tenant_id
    and t.status = 'flagged_for_deletion'
  returning * into v_row;

  if not found then
    return null;
  end if;

  return jsonb_build_object(
    'tenant_id', v_row.id,
    'slug', v_row.slug,
    'status', v_row.status,
    'flagged_for_deletion_at', v_row.flagged_for_deletion_at,
    'purge_scheduled_at', v_row.purge_scheduled_at
  );
end;
$$;

create or replace function backoffice_list_tenant_purge_artifacts(p_tenant_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
begin
  return jsonb_build_object(
    'secret_refs', coalesce((
      select jsonb_agg(distinct ref_val)
      from (
        select cc.secret_ref as ref_val
        from connector_connections cc
        where cc.tenant_id = p_tenant_id
        union
        select sve.secret_ref
        from secret_vault_entries sve
        where sve.tenant_id = p_tenant_id
      ) refs
      where ref_val is not null
    ), '[]'::jsonb),
    'storage_uris', coalesce((
      select jsonb_agg(distinct b.storage_uri order by b.storage_uri)
      from blobs b
      where b.tenant_id = p_tenant_id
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
  select t.status into v_status
  from tenants t
  where t.id = p_tenant_id;

  if not found then
    return null;
  end if;

  if v_status <> 'purged' then
    delete from version_citations vc where vc.tenant_id = p_tenant_id;
    delete from version_sources vs where vs.tenant_id = p_tenant_id;
    delete from context_chunks cc where cc.tenant_id = p_tenant_id;
    delete from context_entity_links cel where cel.tenant_id = p_tenant_id;
    delete from external_object_links eol where eol.tenant_id = p_tenant_id;
    delete from connector_cursors ccur where ccur.tenant_id = p_tenant_id;
    delete from graph_node_positions gnp where gnp.tenant_id = p_tenant_id;
    delete from graph_edge_routes ger where ger.tenant_id = p_tenant_id;
    delete from node_flags nf where nf.tenant_id = p_tenant_id;
    delete from rbac_node_permissions rnp where rnp.tenant_id = p_tenant_id;
    delete from rbac_swimlane_permissions rsp where rsp.tenant_id = p_tenant_id;
    delete from rbac_group_members rgm where rgm.tenant_id = p_tenant_id;
    delete from rbac_groups rg where rg.tenant_id = p_tenant_id;
    delete from chat_messages cm where cm.tenant_id = p_tenant_id;
    delete from chat_threads ct where ct.tenant_id = p_tenant_id;
    delete from mcp_oauth_codes moc where moc.tenant_id = p_tenant_id;
    delete from mcp_oauth_grants mog where mog.tenant_id = p_tenant_id;
    delete from api_keys ak where ak.tenant_id = p_tenant_id;
    delete from agent_sessions asess where asess.tenant_id = p_tenant_id;
    delete from agent_surfaces asurf where asurf.tenant_id = p_tenant_id;
    delete from crm_contacts ctc where ctc.tenant_id = p_tenant_id;
    delete from crm_opportunities cto where cto.tenant_id = p_tenant_id;
    delete from crm_accounts cta where cta.tenant_id = p_tenant_id;
    delete from billing_ledger_entries ble where ble.tenant_id = p_tenant_id;
    delete from usage_events ue where ue.tenant_id = p_tenant_id;

    update contexts c
    set current_version_id = null
    where c.tenant_id = p_tenant_id;

    update agents a
    set active_version_id = null
    where a.tenant_id = p_tenant_id;

    delete from agent_runs ar where ar.tenant_id = p_tenant_id;
    delete from agent_version_outputs avo where avo.tenant_id = p_tenant_id;
    delete from agent_version_sources avs where avs.tenant_id = p_tenant_id;
    delete from agent_dependencies ad where ad.tenant_id = p_tenant_id;
    delete from context_versions cv where cv.tenant_id = p_tenant_id;
    delete from blobs b where b.tenant_id = p_tenant_id;
    delete from agent_versions av where av.tenant_id = p_tenant_id;
    delete from agents ag where ag.tenant_id = p_tenant_id;
    delete from contexts ctx where ctx.tenant_id = p_tenant_id;
    delete from connector_connections cc where cc.tenant_id = p_tenant_id;
    delete from secret_vault_entries sve where sve.tenant_id = p_tenant_id;
  end if;

  update tenants t
  set
    status = 'purged',
    purged_at = coalesce(t.purged_at, now()),
    token_balance = 0,
    auto_reload_enabled = false,
    stripe_default_payment_method_id = null,
    payment_method_brand = null,
    payment_method_last4 = null,
    payment_method_exp_month = null,
    payment_method_exp_year = null,
    billing_email = null
  where t.id = p_tenant_id
  returning t.status, t.purged_at into v_status, v_purged_at;

  return jsonb_build_object(
    'tenant_id', p_tenant_id,
    'status', v_status,
    'purged_at', v_purged_at
  );
end;
$$;

create or replace function backoffice_insert_audit_log(
  p_id uuid,
  p_actor_id text,
  p_action text,
  p_target_tenant_id uuid,
  p_resource_id text,
  p_reason text,
  p_before_state jsonb,
  p_after_state jsonb,
  p_ip_address text,
  p_request_id text
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_id uuid;
  v_row backoffice_audit_log%rowtype;
begin
  v_id := coalesce(p_id, gen_random_uuid());

  insert into backoffice_audit_log (
    id,
    actor_id,
    action,
    target_tenant_id,
    resource_id,
    reason,
    before_state,
    after_state,
    ip_address,
    request_id
  )
  values (
    v_id,
    p_actor_id,
    p_action,
    p_target_tenant_id,
    p_resource_id,
    p_reason,
    p_before_state,
    p_after_state,
    p_ip_address,
    p_request_id
  )
  on conflict (id) do nothing
  returning * into v_row;

  if not found then
    select * into v_row
    from backoffice_audit_log bal
    where bal.id = v_id;
  end if;

  return to_jsonb(v_row);
end;
$$;

create or replace function backoffice_list_audit_log(
  p_limit integer default 100,
  p_target_tenant_id uuid default null
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
begin
  return coalesce((
    select jsonb_agg(to_jsonb(bal.*) order by bal.created_at desc)
    from (
      select *
      from backoffice_audit_log
      where p_target_tenant_id is null or target_tenant_id = p_target_tenant_id
      order by created_at desc
      limit greatest(coalesce(p_limit, 100), 1)
    ) bal
  ), '[]'::jsonb);
end;
$$;

grant execute on function claim_ready_agent_runs(integer, text) to app_user;
grant execute on function get_tenant_billing_state(uuid) to app_user;
grant execute on function apply_tenant_token_delta(uuid, numeric) to app_user;
grant execute on function update_tenant_billing_settings(uuid, boolean, numeric, text, text, bigint, boolean) to app_user;
grant execute on function update_tenant_stripe_metadata(uuid, text, text, text, text, integer, integer) to app_user;
grant execute on function resolve_tenant_by_stripe_customer(text) to app_user;
grant execute on function backoffice_verify_staff(text) to app_user;
grant execute on function backoffice_list_tenants() to app_user;
grant execute on function backoffice_get_tenant_detail(uuid) to app_user;
grant execute on function backoffice_platform_overview(integer) to app_user;
grant execute on function backoffice_update_provider_base_cost(text, numeric, text) to app_user;
grant execute on function backoffice_upsert_provider_base_cost(text, text, text, text, text, numeric, numeric, text) to app_user;
grant execute on function backoffice_update_default_margin(numeric, text) to app_user;
grant execute on function backoffice_update_tenant_margin(uuid, numeric) to app_user;
grant execute on function backoffice_adjust_tenant_tokens(uuid, uuid, numeric, text, text, jsonb) to app_user;
grant execute on function backoffice_flag_tenant_for_deletion(uuid, integer) to app_user;
grant execute on function backoffice_restore_tenant(uuid) to app_user;
grant execute on function backoffice_list_tenant_purge_artifacts(uuid) to app_user;
grant execute on function backoffice_mark_tenant_purged(uuid) to app_user;
grant execute on function backoffice_insert_audit_log(uuid, text, text, uuid, text, text, jsonb, jsonb, text, text) to app_user;
grant execute on function backoffice_list_audit_log(integer, uuid) to app_user;