-- Ception Labs backoffice SECURITY DEFINER control-plane RPCs.

create or replace function backoffice_verify_staff(p_email text)
returns table (email text, display_name text, role text, is_active boolean)
language sql
security definer
set search_path = public
as $$
  select s.email, s.display_name, s.role, s.is_active
  from backoffice_staff s
  where lower(s.email) = lower(p_email)
    and s.is_active = true;
$$;

create or replace function backoffice_list_tenant_margin_overrides()
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_default_margin numeric(5, 2) := platform_default_margin_pct();
begin
  return coalesce((
    select jsonb_agg(jsonb_build_object(
      'tenant_id', t.id,
      'slug', t.slug,
      'name', t.name,
      'margin_pct', t.margin_pct,
      'effective_margin_pct', coalesce(t.margin_pct, v_default_margin)
    ) order by t.slug)
    from tenants t
    where t.margin_pct is not null
  ), '[]'::jsonb);
end;
$$;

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
    'purged_at', t.purged_at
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

create or replace function backoffice_platform_overview(p_days integer default 30)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_days integer := greatest(coalesce(p_days, 30), 1);
  v_since timestamptz := now() - make_interval(days => v_days);
  v_default_margin numeric(5, 2) := platform_default_margin_pct();
  v_prepaid numeric(14, 6);
  v_liability_tokens numeric(18, 2);
  v_liability_usd numeric(18, 6);
  v_earned numeric(14, 6);
  v_burned numeric(18, 2);
  v_cogs numeric(14, 6);
  v_gross numeric(14, 6);
  v_margin_pct numeric(8, 4);
begin
  select coalesce(sum(ble.paid_amount_usd), 0) into v_prepaid
  from billing_ledger_entries ble
  where ble.entry_type in ('checkout_purchase', 'auto_reload')
    and ble.created_at >= v_since;

  select coalesce(sum(t.token_balance), 0) into v_liability_tokens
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
  v_margin_pct := case when v_earned > 0 then round((v_gross / v_earned) * 100.0, 4) else null end;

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
        'source_type', s.source_type, 'raw_cost_usd', s.raw_cost_usd,
        'cost_usd', s.cost_usd, 'aiorg_tokens', s.aiorg_tokens
      ) order by s.raw_cost_usd desc)
      from (
        select ue.source_type,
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
        'provider', p.provider, 'raw_cost_usd', p.raw_cost_usd,
        'cost_usd', p.cost_usd, 'aiorg_tokens', p.aiorg_tokens
      ) order by p.raw_cost_usd desc)
      from (
        select ue.provider,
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
        'day', d.day, 'earned_revenue_usd', d.earned_revenue_usd,
        'metered_cogs_usd', d.metered_cogs_usd, 'tokens_burned', d.tokens_burned,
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
          select ue.created_at as ts, ue.cost_usd as earned_revenue_usd,
                 ue.raw_cost_usd as metered_cogs_usd, ue.aiorg_tokens as tokens_burned,
                 0::numeric as prepaid_cash_usd
          from usage_events ue
          where ue.created_at >= v_since
          union all
          select ble.created_at, 0, 0, 0, ble.paid_amount_usd
          from billing_ledger_entries ble
          where ble.created_at >= v_since
            and ble.entry_type in ('checkout_purchase', 'auto_reload')
        ) x
        group by date_trunc('day', x.ts)::date
      ) d
    ), '[]'::jsonb),
    'tenants', coalesce((
      select jsonb_agg(jsonb_build_object(
        'tenant_id', t.id, 'slug', t.slug, 'name', t.name, 'status', t.status,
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
        where ue.tenant_id = t.id and ue.created_at >= v_since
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
  set raw_unit_cost_usd = p_raw_unit_cost_usd,
      source = coalesce(p_source, 'manual'),
      updated_at = now()
  where pbc.meter_key = p_meter_key
  returning * into v_row;

  if not found then return null; end if;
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
  set provider = excluded.provider,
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
  set default_margin_pct = p_default_margin_pct,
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
begin
  update tenants t
  set margin_pct = p_margin_pct
  where t.id = p_tenant_id
  returning * into v_row;

  if not found then return null; end if;

  return jsonb_build_object(
    'tenant_id', v_row.id,
    'slug', v_row.slug,
    'margin_pct', v_row.margin_pct,
    'effective_margin_pct', coalesce(v_row.margin_pct, platform_default_margin_pct())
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
    select * into v_existing from billing_ledger_entries ble where ble.id = p_ledger_id;
    if found then
      return jsonb_build_object(
        'previous_balance_tokens', v_existing.balance_after_tokens - v_existing.amount_tokens,
        'balance_after_tokens', v_existing.balance_after_tokens,
        'ledger_id', v_existing.id
      );
    end if;
  end if;

  select t.token_balance into v_prev from tenants t where t.id = p_tenant_id for update;
  if not found then raise exception 'tenant not found'; end if;

  v_after := round(v_prev + p_delta_tokens, 2);
  v_ledger_id := coalesce(p_ledger_id, gen_random_uuid());

  update tenants t set token_balance = v_after where t.id = p_tenant_id;

  insert into billing_ledger_entries (
    id, tenant_id, entry_type, amount_tokens, balance_after_tokens,
    description, actor_id, metadata
  ) values (
    v_ledger_id, p_tenant_id, 'manual_adjustment', p_delta_tokens, v_after,
    coalesce(p_description, ''), p_actor_id, coalesce(p_metadata, '{}'::jsonb)
  );

  return jsonb_build_object(
    'previous_balance_tokens', v_prev,
    'balance_after_tokens', v_after,
    'ledger_id', v_ledger_id
  );
end;
$$;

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
  set status = 'cancelled', finished_at = now(), error_message = 'Tenant flagged for deletion'
  where r.tenant_id = p_tenant_id and r.status in ('pending', 'running');
  get diagnostics v_cancelled = row_count;

  update tenants t
  set status = 'flagged_for_deletion',
      flagged_for_deletion_at = v_flagged_at,
      purge_scheduled_at = v_purge_at
  where t.id = p_tenant_id and t.status <> 'purged';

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
  set status = 'active', flagged_for_deletion_at = null, purge_scheduled_at = null
  where t.id = p_tenant_id and t.status = 'flagged_for_deletion'
  returning * into v_row;

  if not found then return null; end if;

  return jsonb_build_object(
    'tenant_id', v_row.id, 'slug', v_row.slug, 'status', v_row.status,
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
        select cc.secret_ref as ref_val from connector_connections cc where cc.tenant_id = p_tenant_id
        union
        select sve.secret_ref from secret_vault_entries sve where sve.tenant_id = p_tenant_id
      ) refs
      where ref_val is not null
    ), '[]'::jsonb),
    'storage_uris', coalesce((
      select jsonb_agg(distinct b.storage_uri order by b.storage_uri)
      from blobs b where b.tenant_id = p_tenant_id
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
      billing_email = null
  where t.id = p_tenant_id
  returning t.status, t.purged_at into v_status, v_purged_at;

  return jsonb_build_object('tenant_id', p_tenant_id, 'status', v_status, 'purged_at', v_purged_at);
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
  v_id uuid := coalesce(p_id, gen_random_uuid());
  v_row backoffice_audit_log%rowtype;
begin
  insert into backoffice_audit_log (
    id, actor_id, action, target_tenant_id, resource_id,
    reason, before_state, after_state, ip_address, request_id
  ) values (
    v_id, p_actor_id, p_action, p_target_tenant_id, p_resource_id,
    p_reason, p_before_state, p_after_state, p_ip_address, p_request_id
  )
  on conflict (id) do nothing
  returning * into v_row;

  if not found then
    select * into v_row from backoffice_audit_log bal where bal.id = v_id;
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
      select * from backoffice_audit_log
      where p_target_tenant_id is null or target_tenant_id = p_target_tenant_id
      order by created_at desc
      limit greatest(coalesce(p_limit, 100), 1)
    ) bal
  ), '[]'::jsonb);
end;
$$;

grant execute on function backoffice_verify_staff(text) to app_user;
grant execute on function backoffice_list_tenant_margin_overrides() to app_user;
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
