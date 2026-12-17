create schema if not exists dev_agent;

create table if not exists dev_agent.sessions (
  id text primary key,
  status text,
  repo text,
  created_at double precision,
  updated_at double precision,
  version integer not null default 0,
  data jsonb
);
create index if not exists sessions_status_idx on dev_agent.sessions (status);
create index if not exists sessions_created_at_idx on dev_agent.sessions (created_at desc);

create table if not exists dev_agent.events (
  session_id text,
  idx integer,
  ts double precision,
  payload jsonb,
  primary key (session_id, idx)
);

create table if not exists dev_agent.checkpoints (
  session_id text primary key,
  data jsonb
);

create table if not exists dev_agent.idempotency (
  key text primary key,
  session_id text,
  created_at double precision
);

create table if not exists dev_agent.schema_migrations (
  name text primary key
);
