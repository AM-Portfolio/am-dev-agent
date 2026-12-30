create table if not exists dev_agent.work_items (
  id text primary key,
  repo text,
  slug text,
  branch text,
  version integer not null default 0,
  data jsonb,
  created_at double precision,
  updated_at double precision,
  unique (repo, slug)
);
create index if not exists work_items_created_at_idx on dev_agent.work_items (created_at desc);
