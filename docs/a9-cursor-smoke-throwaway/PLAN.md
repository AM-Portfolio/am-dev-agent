# PLAN — `a9-cursor-smoke-throwaway`

| Field | Value |
|-------|--------|
| Kind | `feature` |
| Slug | `a9-cursor-smoke-throwaway` |
| Lead repo | `am-dev-agent` |
| Other repos | none |
| Target env | `preprod` (skill default only; this throwaway change is not meant to be merged or deployed) |
| Branch | `feature/a9-cursor-smoke-throwaway` |
| Delivery rating | `10/10` |
| Design rating | `10/10` |
| Scorecard overall | `9.6/10` |
| Agent satisfied | `yes` |

Execute gate: **Delivery 10 + Design 10 + overall ≥ 9.5 + all dims ≥ 9.0 + Agent satisfied: yes** + user confirm. Agent satisfied ≠ product approved.

Kind is `feature` because this is a documentation addition and no bug was reported. The branch already carries the `feature/` prefix.

## Goal

For the A9 Cursor smoke check, add exactly one line to the root `README.md` stating that the dev agent API health URL is `/api/v1/dev-agent/health`. This is a throwaway change and must not be merged.

Insert this line after line 10, as the last item of the opening bullet list:

```markdown
- The dev agent API health URL is `/api/v1/dev-agent/health`.
```

Adding a bullet to the existing list keeps the diff at one added line. A standalone paragraph would need a second, blank line to render separately.

## Scope of this pack

The am-requirement skill normally exempts one-line changes. This pack exists because the plan stage requires it, so it keeps the template structure and scales the content to the change:

- The pack contains only `PLAN.md` and `TODO.md`, the two files the plan stage asks for. No `architecture.drawio` is produced because no component, flow, or contract changes.
- `TODO.md` lists only work the implementing session can finish itself. The approval, review, deploy, and report items from the template are left out, as the plan stage requires.
- Ratings are judged against this one-line documentation scope.

## Source plan (pointer)

| Field | Value |
|-------|--------|
| Origin | `none` |
| Pointer | A9 Cursor smoke check task given to the plan session |
| Summary | Add one README line with the health URL; change only that line; throwaway, do not merge |
| Catalog | Domain "Agents and QA"; repo `am-dev-agent` (`AM-Portfolio/am-dev-agent`); service `am-dev-agent`; core features: coding agent orchestration, worktrees, repo leases, `/mcp` on `:8095` |
| Context files | `README.md`, `.am.yaml`, `docs/AI.md` |
| Analysis source | `am-dev-agent`: `local` |
| Coverage | `handles` (the requested path matches the route in code) |
| AM gaps | Exact wording and placement, scope checks, corner cases |

Context summary:

- `am-dev-agent` is a vertical-slice FastAPI service for in-dev coding agents and repo coordination, served locally on port 8095.
- `.am.yaml` declares a Python service deployed through Helm from `master`.
- `docs/AI.md` keeps merges human-only and gives each piece of work one branch and worktree.
- The README mentions the `dev_agent_health` MCP tool but not the REST health path.

## Images

- None.

## Prerequisites (done / pending / blocked)

| Check | Status | Notes |
|-------|--------|--------|
| MCP needed / connected | done | Not needed; all evidence is local |
| Downstream APIs exist | done | `GET /api/v1/dev-agent/health` exists |
| Postman collection found | done | Not needed; no API contract changes |
| Branch and worktree | done | Reuse the existing worktree on `feature/a9-cursor-smoke-throwaway` |

## World-class feature map

### P0 — this slice

- One README bullet that names the health URL `/api/v1/dev-agent/health`.

### P1 — next

- None. The change is throwaway and limited to one line.

### P2 — later or never

- Never in this work: documenting the response body, probe settings, or other REST routes.

## First-run / virtual value UX

- N/A. Documentation only.

## Latency & consistency

- N/A. No runtime behavior changes.

## Current system (verified)

- `src/am_dev_agent/features/health/api.py:14-20` declares `@router.get("/api/v1/dev-agent/health")` and returns `status`, `service`, and `prMode`.
- `src/am_dev_agent/app.py:110-121` includes the health router without an extra prefix.
- `helm/values.yaml:67-76` uses the same path for the startup, liveness, and readiness probes.
- `tests/features/test_health.py:8-11` expects HTTP 200 and `status == "ok"` from that path.
- `README.md:5-10` is the opening bullet list. The file has 64 lines, LF endings, and a trailing newline.

## API contract (am-service-api)

- No handler, DTO, OpenAPI schema, or Postman collection changes, so no new contract test is needed.
- The README line uses a relative path only. Base URLs stay in deploy configuration.
- The existing handler returns `dict[str, Any]`. Tightening that schema is outside this one-line change.

## Target journeys

1. A reader opens `README.md` and finds the health URL in the opening bullet list.
2. The person checking A9 sees a one-line README diff on the throwaway branch.

## Identity & ownership

- `README.md` belongs to `am-dev-agent`. No user identity or authorization is involved.

## State & money

- None.

## Isolation

- Work stays in the existing worktree for `feature/a9-cursor-smoke-throwaway`.

## Failure modes

- The route has moved before implementation: stop without editing, so the README does not document a wrong path.
- An editor rewrites line endings or reflows text: the diff check catches it and the extra edits are undone.
- A resumed session adds the line twice: the implementer checks for the line first.

## Corner-case matrix

| Case | Trigger | Expected | Covered by |
|------|---------|----------|------------|
| Route drift | Health route differs from the planned path | No README edit | Test Plan row 1 |
| Duplicate line | Session resumes after the edit | Line appears once | Test Plan row 3 |
| Reformatting | Editor changes other README lines | Diff shows only 1 insertion, 0 deletions | Test Plan row 2 |
| Scope creep | Another file is touched | Only `README.md` and this pack differ from base | Test Plan row 4 |

## Out of scope

- Any other edit to `README.md`, source code, tests, Helm values, or other docs.
- Merging or deploying this branch.

## Open questions

- (none)

## Review roles

| Role | When | Looks for |
|------|------|-----------|
| Agent architect | Until Agent satisfied | Scorecard, adversarial review, code cites |
| You (product / tech owner) | User review gate | Wording, placement, and the one-line limit |
| Optional `/review` | If asked | am-code-review / reviewer |

## UI previews (modern-ui)

- Consent: `not-requested`
- Gate: n/a — no UI surface
- Widget/page cites: none
- Previews: `n/a — not requested`

## Services

| Service | Existing or new | Impl notes | Unit tests in this slice |
|---------|-----------------|------------|--------------------------|
| am-dev-agent | existing | One added line in `README.md` | None added; `tests/features/test_health.py` already covers the route |

## Test Plan (Postman or MCP)

Collection: none (documentation-only change)
Shared Postman env: n/a

Checks run from the repo root with `git` and `grep`. `pytest` was not installed in the planning environment, so these checks do not depend on it.

| Row | Request or MCP call | Method + path | Expected | Owning service | Result |
|-----|---------------------|---------------|----------|----------------|--------|
| 1 | `grep -nF '@router.get("/api/v1/dev-agent/health")' src/am_dev_agent/features/health/api.py` | n/a | One match | am-dev-agent | not verified |
| 2 | `git diff --numstat 8dcbba3af184 -- README.md` | n/a | `1 0 README.md` | am-dev-agent | not verified |
| 3 | `grep -cF '/api/v1/dev-agent/health' README.md` | n/a | `1` | am-dev-agent | not verified |
| 4 | `git status --short` and `git diff --name-only 8dcbba3af184` | n/a | Only `README.md` and `docs/a9-cursor-smoke-throwaway/` | am-dev-agent | not verified |

## Deploy

None. This is a throwaway change and must not be merged.

## Agent scorecard

| Dimension | Score /10 | Evidence or gap |
|-----------|-----------|-----------------|
| Product / features | 9.5 | Exact line and placement chosen; feature map is intentionally minimal |
| Architecture / design | 9 | No architectural impact; diagram omitted for a one-line change |
| Data / identity / contracts | 10 | Path verified against the handler, Helm probes, and existing test |
| State / money / consistency | 10 | No state involved |
| Reliability / failure | 9.5 | Route drift, reformatting, and duplicates covered |
| Security / authz | 10 | Relative public path only; no secrets or hosts |
| Observability | 9 | Git diff is the only observable output needed |
| Testability | 9.5 | Every corner case maps to a runnable check |
| Operability / rollout | 9.5 | Throwaway, no merge or deploy |
| TODO / implementability | 10 | Four concrete tasks the implementing session can finish |
| **Overall (mean)** | 9.6 | 96 / 10 |

## Adversarial review

| Severity | Finding |
|----------|---------|
| Minor | The diff checks pin base commit `8dcbba3af184`. If the branch is rebased onto a newer base, compare against the new merge base. |
| Nit | The health handler's untyped response is left as is, in keeping with the one-line limit. |

- Blocker/Major count: 0
- If > 0: Agent satisfied = no; overall max 9.0

## Rating log (agent architect loop)

| Pass | Delivery | Design | Overall | Gaps then patched |
|------|----------|--------|---------|-------------------|
| 1 | 8/10 | 8/10 | 8.5/10 | A standalone paragraph needed a blank line; moved the line into the bullet list |
| 2 | 9/10 | 10/10 | 9.2/10 | Replaced a `pytest` dependency with `git` and `grep` checks; added duplicate and scope checks |
| 3 | 10/10 | 10/10 | 9.6/10 | None remaining |

## User review gate

After **Agent satisfied: yes**, review PLAN + TODO. Explicit confirm before Execute.

## REPORT gate

No `REPORT.md` is planned. The plan stage excludes report items from `TODO.md`.
