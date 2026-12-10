-- Canvas edge control points. Layout only; does not change DAG wiring.
create table if not exists graph_edge_routes (
  tenant_id uuid not null references tenants(id) on delete cascade,
  layout_name text not null default 'default',
  source_node_id uuid not null,
  target_node_id uuid not null,
  points jsonb not null default '[]'::jsonb,
  updated_at timestamptz not null default now(),
  primary key (tenant_id, layout_name, source_node_id, target_node_id),
  check (jsonb_typeof(points) = 'array')
);

alter table graph_edge_routes enable row level security;
alter table graph_edge_routes force row level security;

drop policy if exists tenant_isolation_policy on graph_edge_routes;
create policy tenant_isolation_policy on graph_edge_routes
  for all
  using (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid))
  with check (tenant_id = (select current_setting('app.current_tenant_id', true)::uuid));

grant select, insert, update, delete on graph_edge_routes to app_user;
