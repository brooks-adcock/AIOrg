-- Guidance contexts are documents authored by humans. They can hold versions.
alter table contexts drop constraint if exists contexts_node_kind_check;
alter table contexts add constraint contexts_node_kind_check
  check (node_kind in ('document', 'collection', 'guidance'));

alter table contexts drop constraint if exists contexts_check;
alter table contexts add constraint contexts_check
  check (node_kind in ('document', 'guidance') or current_version_id is null);
