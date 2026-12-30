create table if not exists dev_agent.guardrail_config (
    id text primary key default 'default',
    config jsonb not null,
    updated_at timestamptz not null default now()
);

create table if not exists dev_agent.guardrail_daily_features (
    day date not null,
    feature_key text not null,
    session_count integer not null default 1,
    first_session_id text,
    created_at timestamptz not null default now(),
    primary key (day, feature_key)
);

create index if not exists idx_guardrail_daily_features_day
    on dev_agent.guardrail_daily_features (day);
