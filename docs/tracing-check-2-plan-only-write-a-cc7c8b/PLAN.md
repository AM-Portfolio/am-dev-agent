# PLAN — tracing-check-2-plan-only-write-a-cc7c8b

| Field | Value |
|-------|--------|
| Kind / lead repo | `feature` / am-dev-agent (docs only) |
| Branch | `feature/tracing-check-2-plan-only-write-a-cc7c8b` |
| Scores | Delivery 8, Design 7, Overall 7.5 |
| Agent satisfied | `no` (one open question) |

## Goal
Add one README sentence saying dev agent runs are traced. This session: plan only, `docs/` only.

## Design
Later, add one line to `README.md` under the intro bullets:

> - Every dev agent run is traced: its session events are recorded in the event log (NDJSON files by default, Postgres when `DEV_AGENT_EVENT_LOG=pg`).

## Current system (verified)
- `adapters/event_log/factory.py` picks `FileEventLog` or `PgEventLog`; default is `fs` (`shared/config.py`).
- `helm/values.preprod.yaml` sets `pg`, so naming only `events.ndjson` would be wrong there.
- No Langfuse or OpenTelemetry client found in this repo. `research_cache/seeder.py` only puts
  "Langfuse traces: Jarvis LangfusePort" text in the context seed. Jarvis code was not available to check.

## Open question
Does "traced" mean the session event log (assumed above) or Langfuse in Jarvis?
If Langfuse, verify it in `am-asrax-ai` before the README claims it.

## Check (when implemented)
`git diff --stat` shows only `README.md`, one line added. No code, tests or deploy.

## Out of scope
Adding tracing, changing logging or config, architecture diagram, Postman rows.
