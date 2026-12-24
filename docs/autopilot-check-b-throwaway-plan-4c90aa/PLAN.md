# PLAN — `autopilot-check-b-throwaway-plan-4c90aa`

> Throwaway pack for Autopilot check B. Plan only: no code or README change until a person approves this design.

| Field | Value |
|-------|--------|
| Kind | `feature` (docs only) |
| Slug | `autopilot-check-b-throwaway-plan-4c90aa` |
| Lead repo | `am-dev-agent` |
| Other repos | none |
| Target env | n/a — nothing is deployed |
| Branch | `feature/autopilot-check-b-throwaway-plan-4c90aa` |
| Delivery rating | `9/10` |
| Design rating | `8/10` |
| Scorecard overall | `9.1/10` |
| Agent satisfied | `no` |

## Goal

Add one line to `README.md` that gives the health URL.

## Source plan (pointer)

| Field | Value |
|-------|--------|
| Origin | `none` |
| Pointer | task text of this session |
| Summary | One README line about the health URL; plan only |
| Catalog | `am-dev-agent` repo (`repos.md`, `domains.md`): coding agent orchestrator on `:8095` |
| Context files | `README.md`, `.am.yaml`, `docs/AI.md`; no `AGENTS.md` |
| Analysis source | `am-dev-agent`: `local` |
| Coverage | n/a — no source plan |
| AM gaps | none for this size |

## Decision: which README section

The question asked was "Setup or Testing?". This plan takes the recommended answer, **Setup**, pending the user's reply.

`README.md` has no heading called "Setup" or "Testing". The setup section is `## Local`, and `### Tier A — smoke` inside it already shows the base URL `http://127.0.0.1:8095`. "Setup" therefore means that spot. No new heading is added.

| Approach | Trade-off |
|----------|-----------|
| **A. Line under the Tier A code block (chosen)** | Sits next to the base URL and the start command |
| B. Comment inside the PowerShell block | Smaller, but easy to miss and not copyable as a URL |
| C. New "Testing" section | A heading for a single line |

## Design

Insert this paragraph after the closing fence of the Tier A code block and before the line that starts "No Anthropic/OpenAI keys", with a blank line on each side:

```markdown
Health check: `GET http://127.0.0.1:8095/api/v1/dev-agent/health` returns `{"status":"ok","service":"am-dev-agent"}`.
```

## Current system (verified)

- Route and response body: `src/am_dev_agent/features/health/api.py` (`health()`).
- Port 8095: `Dockerfile` (`DEV_AGENT_PORT`, `HEALTHCHECK`), `README.md` Tier A.
- Kubernetes probes use the same path: `helm/values.yaml` (`probes`).
- `tests/features/test_health.py` asserts status 200 and `status == "ok"`. It was not run: `pytest` is not installed in this environment.

## World-class feature map

- **P0:** the one README line.
- **P1:** none.
- **P2:** none.

## Target journeys

1. A developer starts the service with the Tier A steps.
2. They open the health URL from the line below those steps.
3. They see `"status":"ok"`.

## First-run, latency, identity, state and money, isolation

N/A: documentation only.

## Failure modes

The route or port changes later and the README goes stale. Accepted for one line.

## Corner-case matrix

| Case | Trigger | Expected | Covered by |
|------|---------|----------|------------|
| Line does not match the route | Typo in path | Path is identical to the one in `api.py` | TODO text check |
| Response shape differs | `health()` body changes | README shows the current body | `test_health` covers `status` only |

## Out of scope

Code, tests, Helm, deploy URLs for preprod or prod, new README headings.

## Open questions

- decided: Setup (`## Local`, Tier A), the recommended option. The user can change it at approval.

## Review roles

| Role | When | Looks for |
|------|------|-----------|
| Agent architect | This plan | Path, port and body match the code |
| Product / tech owner | Approval | Section choice and wording |

## UI previews (modern-ui)

- Consent: `not-requested`
- Previews: `n/a — not requested`

## Services

| Service | Existing or new | Impl notes | Unit tests in this slice |
|---------|-----------------|------------|--------------------------|
| am-dev-agent | existing | README only | none new |

## Test Plan

| Row | Request | Expected | Result |
|-----|---------|----------|--------|
| 1 | `GET /api/v1/dev-agent/health` | 200, body as quoted | not verified |

## Agent scorecard

| Dimension | Score /10 | Evidence or gap |
|-----------|-----------|-----------------|
| Product / features | 9 | Single P0 |
| Architecture / design | 7 | No `architecture.drawio` (capped) |
| Data / identity / contracts | 10 | Body quoted from code |
| State / money / consistency | 10 | N/A |
| Reliability / failure | 9 | Staleness noted |
| Security / authz | 9 | Local URL only, no secrets |
| Observability | 9 | No change |
| Testability | 9 | Existing test not run |
| Operability / rollout | 9 | No deploy |
| TODO / implementability | 10 | Exact text and position given |
| **Overall (mean)** | 9.1 | |

## Adversarial review

| Severity | Finding |
|----------|---------|
| Minor | No diagram: this stage asked for `PLAN.md` and `TODO.md` only, and one README line has no flow to draw |
| Minor | `test_health` not run |

Blocker/Major count: 0. Agent satisfied stays `no` because Design is below 10.
