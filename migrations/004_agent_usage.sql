-- Daily token totals of coding agents on people's laptops. Counts only, no prompts or paths.
create table if not exists dev_agent.agent_usage (
    owner text not null,
    machine text not null,
    agent text not null,
    model text not null,
    day date not null,
    calls bigint not null check (calls >= 0),
    input_tokens bigint not null check (input_tokens >= 0),
    cache_read_tokens bigint not null check (cache_read_tokens >= 0),
    cache_write_tokens bigint not null check (cache_write_tokens >= 0),
    output_tokens bigint not null check (output_tokens >= 0),
    updated_at timestamptz not null default now(),
    primary key (owner, machine, agent, model, day)
);

create index if not exists idx_agent_usage_day on dev_agent.agent_usage (day);
