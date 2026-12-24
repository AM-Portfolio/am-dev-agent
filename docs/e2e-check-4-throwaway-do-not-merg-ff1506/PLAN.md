# PLAN — `e2e-check-4-throwaway-do-not-merg-ff1506`

| Field | Value |
|-------|--------|
| Kind | `feature` (docs only; throwaway, do not merge) |
| Slug | `e2e-check-4-throwaway-do-not-merg-ff1506` |
| Lead repo | am-dev-agent |
| Other repos | none |
| Target env | n/a (no deploy) |
| Branch | `feature/e2e-check-4-throwaway-do-not-merg-ff1506` |
| Delivery rating | `8/10` |
| Design rating | `8/10` |
| Scorecard overall | `8/10` |
| Agent satisfied | `no` |

## Goal

Add one line to `README.md` saying where the design approval endpoint is.

## Current system (verified)

- `POST /api/v1/dev-agent/sessions/{session_id}/approve` is defined at `src/am_dev_agent/features/sessions/api.py:174`.
- It resumes an `awaiting_approval` session and records an `approval` stage. It requires mutate permission (`require_mutate`).
- `README.md` does not mention it.

## Design

Insert this bullet in the intro list of `README.md`, directly after the **Jarvis** bullet:

```markdown
- **Design approval:** `POST /api/v1/dev-agent/sessions/{session_id}/approve` (`src/am_dev_agent/features/sessions/api.py`)
```

Alternative not taken: a new README section, which is more than the one line asked for.

## Out of scope

- Code, API, OpenAPI, Postman, tests, deploy and merge.

## Open questions

- (none)

## Scoring note

The full am-requirement pack (architecture.drawio, feature map, scorecard matrix, Test Plan) is left out as disproportionate for one README line; the skill itself excludes one-liners. Its caps therefore keep the scores below the gate, so `Agent satisfied` is `no`.

`am-specs-contract-quality` is listed as unavailable and was not used.
