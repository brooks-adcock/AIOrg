-- Usage metering, token balances, Stripe billing metadata, and tenant billing helpers.

-- ============================================================================
-- 1. tenants: token balance, margin, Stripe, auto-reload, lifecycle status
-- ============================================================================

alter table tenants
  add column if not exists token_balance numeric(18, 2) not null default 0,
  add column if not exists margin_pct numeric(5, 2),
  add column if not exists stripe_customer_id text,
  add column if not exists stripe_default_payment_method_id text,
  add column if not exists payment_method_brand text,
  add column if not exists payment_method_last4 text,
  add column if not exists payment_method_exp_month integer,
  add column if not exists payment_method_exp_year integer,
  add column if not exists auto_reload_enabled boolean not null default false,
  add column if not exists auto_reload_threshold_tokens numeric(18, 2) not null default 500000.00,
  add column if not exists auto_reload_pack_id text not null default 'growth_500',
  add column if not exists billing_email text,
  add column if not exists status text not null default 'active',
  add column if not exists flagged_for_deletion_at timestamptz,
  add column if not exists purge_scheduled_at timestamptz,
  add column if not exists purged_at timestamptz;

alter table tenants drop constraint if exists tenants_margin_pct_check;
alter table tenants add constraint tenants_margin_pct_check
  check (margin_pct is null or (margin_pct >= 0 and margin_pct < 100));

alter table tenants drop constraint if exists tenants_auto_reload_threshold_check;
alter table tenants add constraint tenants_auto_reload_threshold_check
  check (auto_reload_threshold_tokens >= 0);

alter table tenants drop constraint if exists tenants_status_check;
alter table tenants add constraint tenants_status_check
  check (status in ('active', 'flagged_for_deletion', 'purged'));

drop index if exists tenants_stripe_customer_id_uidx;
create unique index tenants_stripe_customer_id_uidx
  on tenants (stripe_customer_id)
  where stripe_customer_id is not null;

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
    'agent_run', 'agent_session', 'embedding',
    'mcp_tool', 'chat_turn', 'document_commit', 'compute'
  ));

alter table usage_events
  add column if not exists raw_cost_usd numeric(12, 6) not null default 0,
  add column if not exists aiorg_tokens numeric(18, 2) not null default 0,
  add column if not exists margin_pct numeric(5, 2) not null default 30.00;

-- ============================================================================
-- 5. billing_ledger_entries
-- ============================================================================

create table if not exists billing_ledger_entries (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  entry_type text not null check (entry_type in (
    'seed_grant', 'checkout_purchase', 'auto_reload',
    'manual_adjustment', 'usage_debit', 'refund'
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
-- 6. backoffice_staff & backoffice_audit_log (no direct app_user table access)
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

alter table agent_runs drop constraint if exists agent_runs_status_check;
alter table agent_runs add constraint agent_runs_status_check
  check (status in (
    'pending', 'running', 'succeeded', 'skipped_noop', 'failed',
    'blocked_upstream', 'cancelled'
  ));

-- ============================================================================
-- 7. Tenant billing & worker SECURITY DEFINER helpers
-- ============================================================================

create or replace function platform_default_margin_pct()
returns numeric
language sql
security definer
set search_path = public
as $$
  select coalesce(
    (select pbs.default_margin_pct from platform_billing_settings pbs where pbs.id = true),
    30.00
  );
$$;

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

create or replace function get_tenant_effective_margin(p_tenant_id uuid)
returns numeric
language plpgsql
security definer
set search_path = public
as $$
declare
  v_ctx_tenant uuid;
  v_margin numeric(5, 2);
begin
  v_ctx_tenant := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_ctx_tenant is not null and p_tenant_id is distinct from v_ctx_tenant then
    raise exception 'tenant context mismatch';
  end if;

  select coalesce(t.margin_pct, platform_default_margin_pct())
    into v_margin
  from tenants t
  where t.id = p_tenant_id;

  return coalesce(v_margin, platform_default_margin_pct());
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
  v_default_margin numeric(5, 2) := platform_default_margin_pct();
begin
  v_ctx_tenant := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_ctx_tenant is not null and p_tenant_id is distinct from v_ctx_tenant then
    raise exception 'tenant context mismatch';
  end if;

  return query
  select
    t.id, t.slug, t.name, t.status, t.token_balance,
    t.margin_pct, v_default_margin, coalesce(t.margin_pct, v_default_margin),
    t.monthly_token_budget, t.stripe_customer_id, t.stripe_default_payment_method_id,
    t.payment_method_brand, t.payment_method_last4,
    t.payment_method_exp_month, t.payment_method_exp_year,
    t.auto_reload_enabled, t.auto_reload_threshold_tokens, t.auto_reload_pack_id,
    t.billing_email, t.flagged_for_deletion_at, t.purge_scheduled_at, t.purged_at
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

  select t.token_balance into v_prev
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
    v_prev, v_after, t.auto_reload_enabled, t.auto_reload_threshold_tokens,
    t.auto_reload_pack_id, t.stripe_customer_id,
    t.stripe_default_payment_method_id, t.status
  from tenants t
  where t.id = p_tenant_id;
end;
$$;

drop function if exists update_tenant_billing_settings(uuid, boolean, numeric, text, text, bigint, boolean);
create or replace function update_tenant_billing_settings(
  p_tenant_id uuid,
  p_auto_reload_enabled boolean,
  p_auto_reload_threshold_tokens numeric,
  p_auto_reload_pack_id text,
  p_billing_email text,
  p_monthly_token_budget bigint,
  p_clear_monthly_token_budget boolean default false,
  p_clear_billing_email boolean default false
)
returns void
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
    billing_email = case
      when p_clear_billing_email then null
      else coalesce(p_billing_email, t.billing_email)
    end,
    monthly_token_budget = case
      when p_clear_monthly_token_budget then null
      else coalesce(p_monthly_token_budget, t.monthly_token_budget)
    end
  where t.id = p_tenant_id;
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
declare
  v_ctx_tenant uuid;
begin
  v_ctx_tenant := nullif(current_setting('app.current_tenant_id', true), '')::uuid;
  if v_ctx_tenant is not null and p_tenant_id is distinct from v_ctx_tenant then
    raise exception 'tenant context mismatch';
  end if;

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
  select t.id from tenants t where t.stripe_customer_id = p_stripe_customer_id limit 1;
$$;

grant execute on function platform_default_margin_pct() to app_user;
grant execute on function claim_ready_agent_runs(integer, text) to app_user;
grant execute on function get_tenant_effective_margin(uuid) to app_user;
grant execute on function get_tenant_billing_state(uuid) to app_user;
grant execute on function apply_tenant_token_delta(uuid, numeric) to app_user;
grant execute on function update_tenant_billing_settings(uuid, boolean, numeric, text, text, bigint, boolean, boolean) to app_user;
grant execute on function update_tenant_stripe_metadata(uuid, text, text, text, text, integer, integer) to app_user;
grant execute on function resolve_tenant_by_stripe_customer(text) to app_user;
