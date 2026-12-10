-- Specialist context typing (contexts.schema_ref) and first-class CRM projections.

alter table contexts add column if not exists schema_ref text;

create index if not exists contexts_tenant_schema_ref_idx
  on contexts (tenant_id, schema_ref)
  where schema_ref is not null;

-- ============================================================================
-- CRM account projection (1:1 with specialist context document)
-- ============================================================================

create table if not exists crm_accounts (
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

create index if not exists crm_accounts_tenant_lifecycle_idx
  on crm_accounts (tenant_id, lifecycle_stage);

create index if not exists crm_accounts_tenant_domain_idx
  on crm_accounts (tenant_id, lower(domain))
  where domain is not null;

alter table crm_accounts enable row level security;
alter table crm_accounts force row level security;

drop policy if exists tenant_isolation_policy on crm_accounts;
create policy tenant_isolation_policy on crm_accounts
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on crm_accounts to app_user;

-- ============================================================================
-- CRM opportunity projection
-- ============================================================================

create table if not exists crm_opportunities (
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

create index if not exists crm_opportunities_tenant_account_idx
  on crm_opportunities (tenant_id, account_context_id);

create index if not exists crm_opportunities_tenant_open_idx
  on crm_opportunities (tenant_id, is_closed);

alter table crm_opportunities enable row level security;
alter table crm_opportunities force row level security;

drop policy if exists tenant_isolation_policy on crm_opportunities;
create policy tenant_isolation_policy on crm_opportunities
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on crm_opportunities to app_user;

-- ============================================================================
-- CRM contact projection
-- ============================================================================

create table if not exists crm_contacts (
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

create unique index if not exists crm_contacts_tenant_email_idx
  on crm_contacts (tenant_id, lower(email))
  where email is not null;

create index if not exists crm_contacts_tenant_account_idx
  on crm_contacts (tenant_id, account_context_id);

alter table crm_contacts enable row level security;
alter table crm_contacts force row level security;

drop policy if exists tenant_isolation_policy on crm_contacts;
create policy tenant_isolation_policy on crm_contacts
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on crm_contacts to app_user;

-- ============================================================================
-- Links from operational contexts (e.g. product gaps) to CRM entities
-- ============================================================================

create table if not exists context_entity_links (
  id uuid primary key,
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

create index if not exists context_entity_links_source_idx
  on context_entity_links (tenant_id, source_context_id);

create index if not exists context_entity_links_entity_idx
  on context_entity_links (tenant_id, entity_context_id);

alter table context_entity_links enable row level security;
alter table context_entity_links force row level security;

drop policy if exists tenant_isolation_policy on context_entity_links;
create policy tenant_isolation_policy on context_entity_links
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on context_entity_links to app_user;

-- Composite tenant FK targets (idempotent for re-apply on existing DBs)
do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'crm_accounts_tenant_id_context_id_key'
  ) then
    alter table crm_accounts
      add constraint crm_accounts_tenant_id_context_id_key unique (tenant_id, context_id);
  end if;
end $$;

do $$
begin
  if exists (
    select 1 from pg_constraint
    where conname = 'crm_opportunities_account_context_id_fkey'
  ) then
    alter table crm_opportunities
      drop constraint crm_opportunities_account_context_id_fkey;
  end if;
  if not exists (
    select 1 from pg_constraint
    where conname = 'crm_opportunities_tenant_account_fkey'
  ) then
    alter table crm_opportunities
      add constraint crm_opportunities_tenant_account_fkey
      foreign key (tenant_id, account_context_id)
      references crm_accounts (tenant_id, context_id)
      on delete cascade;
  end if;
end $$;

do $$
begin
  if exists (
    select 1 from pg_constraint
    where conname = 'crm_contacts_account_context_id_fkey'
  ) then
    alter table crm_contacts
      drop constraint crm_contacts_account_context_id_fkey;
  end if;
  if not exists (
    select 1 from pg_constraint
    where conname = 'crm_contacts_tenant_account_fkey'
  ) then
    alter table crm_contacts
      add constraint crm_contacts_tenant_account_fkey
      foreign key (tenant_id, account_context_id)
      references crm_accounts (tenant_id, context_id)
      on delete cascade;
  end if;
end $$;