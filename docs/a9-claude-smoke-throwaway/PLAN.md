# PLAN — `a9-claude-smoke-throwaway`

| Field | Value |
|-------|--------|
| Kind | `fix` (documentation only) |
| Slug | `a9-claude-smoke-throwaway` |
| Lead repo | `am-dev-agent` |
| Other repos | none |
| Target env | n/a — nothing is deployed |
| Branch | `feature/a9-claude-smoke-throwaway` (as assigned; throwaway, do not merge) |
| Delivery rating | 8/10 |
| Design rating | 8/10 |
| Scorecard overall | 8.0/10 |
| Agent satisfied | `no` |

## Goal

Add one line to `README.md` saying the dev agent API health URL is `/api/v1/dev-agent/health`. Change no other README line.

## Source plan (pointer)

- Origin: `none`. The task text is the whole requirement (A9 check, Claude).
- Catalog: `am-dev-agent`, its own repo. Analysis source: `local`.
- Context read: `README.md`, `.am.yaml`, `docs/AI.md`, `docs/REPO_STRUCTURE.md`.
- Coverage: n/a (no source plan).

## Current system (verified)

- `src/am_dev_agent/features/health/api.py` serves `GET /api/v1/dev-agent/health`.
- `tests/features/test_health.py` requests that path and expects status 200 and `status: ok`.
- `docs/REPO_STRUCTURE.md` lists the path. `README.md` does not.

## Design

Append this bullet to the intro list in `README.md`, directly after the **Jarvis** bullet and before `## Layout`:

```markdown
- The dev agent API health URL is `/api/v1/dev-agent/health`
```

A bullet fits the existing list and keeps the diff to one added line.

Alternative not chosen: put it under `## Local`, Tier A. It reads well next to the port, but a separate paragraph there needs an extra blank line.

## Failure modes

The line goes stale if the route changes. `test_health` fails on a route change, but nothing checks the README.

## Tests

No new unit test: no behaviour changes. Check the diff and match the path against the route.

## Not applicable

Feature map, first-run, latency, corner-case matrix, UI previews, Postman and deploy: this is a one-line documentation change with no API contract change.

## Score gaps

- No `architecture.drawio`: this stage asks for PLAN.md and TODO.md only, and there is no architecture change. The am-requirement gate is therefore not met.

## Skills

`am-specs-contract-quality` is unavailable and was not used.

## Open questions

- (none)
