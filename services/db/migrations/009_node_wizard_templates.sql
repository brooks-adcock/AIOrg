-- Node wizard: extend node_templates for agent/context catalog; migrate starter Pull/Push slugs.

-- ============================================================================
-- 1. node_templates: wizard fields & typed constraints
-- ============================================================================

alter table node_templates
  add column if not exists target_type text not null default 'agent';

alter table node_templates
  alter column executor_kind drop not null;

alter table node_templates
  alter column executor_kind drop default;

alter table node_templates
  add column if not exists context_node_kind text,
  add column if not exists direction text,
  add column if not exists handler_ref text,
  add column if not exists default_collection_mode text,
  add column if not exists default_schema_ref text,
  add column if not exists default_markdown text,
  add column if not exists default_properties jsonb not null default '{}'::jsonb,
  add column if not exists recommended_input_paths text[] not null default '{}',
  add column if not exists recommended_output_paths text[] not null default '{}';

alter table node_templates drop constraint if exists node_templates_executor_kind_check;
alter table node_templates drop constraint if exists node_templates_target_type_check;
alter table node_templates drop constraint if exists node_templates_kind_check;
alter table node_templates drop constraint if exists node_templates_direction_check;
alter table node_templates drop constraint if exists node_templates_collection_mode_check;

alter table node_templates add constraint node_templates_target_type_check
  check (target_type in ('agent', 'context'));

alter table node_templates add constraint node_templates_kind_check
  check (
    (target_type = 'agent'
      and executor_kind in ('llm', 'python_connector', 'specialist')
      and context_node_kind is null)
    or (target_type = 'context'
      and context_node_kind in ('document', 'collection', 'guidance')
      and executor_kind is null)
  );

alter table node_templates add constraint node_templates_direction_check
  check (direction is null or direction in ('pull', 'push'));

alter table node_templates add constraint node_templates_collection_mode_check
  check (
    default_collection_mode is null
    or default_collection_mode in ('append_only', 'keyed')
  );

grant select, insert, update, delete on node_templates to app_user;

-- ============================================================================
-- 2. agents: dogfood starter slug/name → Pull / Push (idempotent)
-- ============================================================================

update agents a
set slug = 'gong-pull', name = 'Gong Pull'
where a.slug = 'gong-sync'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'gong-pull'
  );

update agents a
set slug = 'zoom-pull', name = 'Zoom Pull'
where a.slug = 'zoom'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'zoom-pull'
  );

update agents a
set slug = 'salesforce-pull', name = 'Salesforce Pull'
where a.slug = 'salesforce-sync'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'salesforce-pull'
  );

update agents a
set slug = 'zendesk-pull', name = 'Zendesk Pull'
where a.slug = 'zendesk-sync'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'zendesk-pull'
  );

update agents a
set slug = 'salesforce-account-push', name = 'Salesforce Account Push'
where a.slug = 'salesforce-account-updater'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'salesforce-account-push'
  );

update agents a
set slug = 'salesforce-opportunity-push', name = 'Salesforce Opportunity Push'
where a.slug = 'salesforce-opportunity-updater'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'salesforce-opportunity-push'
  );

update agents a
set slug = 'zendesk-push', name = 'Zendesk Push'
where a.slug = 'zendesk-updater'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'zendesk-push'
  );

update agents a
set slug = 'notion-push', name = 'Notion Push'
where a.slug = 'notion-updater'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'notion-push'
  );

update agents a
set slug = 'jira-push', name = 'Jira Push'
where a.slug = 'jira-updater'
  and not exists (
    select 1
    from agents b
    where b.tenant_id = a.tenant_id
      and b.slug = 'jira-push'
  );