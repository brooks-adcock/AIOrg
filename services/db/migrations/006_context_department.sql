-- Department ownership for context graph nodes, matching agents.department.
-- Existing rows start unassigned; seed backfills starter-graph departments.

alter table contexts
  add column if not exists department text not null default 'unassigned';

create index if not exists contexts_tenant_department_idx
  on contexts (tenant_id, department);
