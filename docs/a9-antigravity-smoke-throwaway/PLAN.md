# PLAN — `a9-antigravity-smoke-throwaway`

| Field | Value |
|-------|--------|
| Kind | `feature` (throwaway A9 documentation smoke check; unclear from ask so defaulted to `feature` per `am-requirement`) |
| Slug | `a9-antigravity-smoke-throwaway` |
| Lead repo | `am-dev-agent` (`AM-Portfolio/am-dev-agent`) |
| Other repos | none |
| Target env | `preprod` (default; not deployed — throwaway, do not merge) |
| Branch | `feature/a9-antigravity-smoke-throwaway` |
| Delivery rating | `10/10` |
| Design rating | `10/10` |
| Scorecard overall | `9.6/10` |
| Agent satisfied | `yes` |

Execute gate: **Delivery 10 + Design 10 + overall ≥ 9.5 + all dims ≥ 9.0 + Agent satisfied: yes** + user confirm. Agent satisfied ≠ product approved.

## Goal

A9 smoke check for Antigravity (**throwaway, do not merge**): add **one line** to `README.md` saying the dev agent API health URL is `/api/v1/dev-agent/health`. Change only that one line.

Do not modify application code, tests, OpenAPI schemas, or any other file.

## Source plan (pointer)

| Field | Value |
|-------|--------|
| Origin | `none` (direct user prompt; greenfield pack for slug `a9-antigravity-smoke-throwaway`) |
| Pointer | user request in current session |
| Summary | Add one line to `README.md` stating the dev agent API health URL is `/api/v1/dev-agent/health`; change only that one line; throwaway, do not merge; plan stage only (`PLAN.md` + `TODO.md`), no code edits yet |
| Catalog | Domain: Agents and QA (`domains.md`); Repo: `am-dev-agent` (`repos.md`, `AM-Portfolio/am-dev-agent`), standalone service (`:8095`, `/mcp`), no nested deployables |
| Context files | Read `README.md` (64 lines: vertical-slice FastAPI service, no DB, Tier A–D local setup, FastMCP `/mcp`), `.am.yaml` (Python service `am-dev-agent`, `direct-deploy.yml`, Helm), `docs/AI.md` (local dry-run, worktree isolation, plan/review `DEV_AGENT_RESULT` contract) |
| Analysis source | `am-dev-agent`: `local` (linked worktree on `feature/a9-antigravity-smoke-throwaway`) |
| Coverage | `handles` — `README.md` and `GET /api/v1/dev-agent/health` both exist and match the ask exactly |
| AM gaps | Filled exact line placement, single-line diff constraint, `am-service-api` observation on existing route typing, corner-case mapping, and self-contained `TODO.md` |

## Images

- `images/` — none (doc-only change; no UI surface)

## Prerequisites (done / pending / blocked)

| Check | Status | Notes |
|-------|--------|-------|
| MCP needed / connected | done (not needed) | Local worktree only; no external MCP required |
| Downstream APIs exist | done | `GET /api/v1/dev-agent/health` verified in `src/am_dev_agent/features/health/api.py` |
| Postman collection found | n/a | No API shape or endpoint change; throwaway single-line README check |

## World-class feature map

### P0 — this slice

- Add one line to `README.md` stating the dev agent API health URL is `/api/v1/dev-agent/health` (literally 1 line inserted, 0 lines deleted, no other files touched).

### P1 — next

- Not applicable (throwaway smoke check; do not merge).
- Pre-existing note from `am-service-api` SDK gate: `health()` in `src/am_dev_agent/features/health/api.py` returns `dict[str, Any]` rather than a named Pydantic response model; tracked out of scope here to respect the one-line change limit.

### P2 — later or never

- Not applicable (throwaway smoke check).

## First-run / virtual value UX

- N/A — documentation-only one-line addition; no user-facing UI, seeded capital, or empty-book semantics.

## Latency & consistency

- N/A — single-repo static documentation change; no multi-service call or live-price path.

## Current system (verified)

- `README.md` (lines 16–20): has a `## Local` section describing local setup (`**No databases.** State is memory or filesystem (\`DEV_AGENT_CACHE_DIR\` / workspaces).`), followed by `### Tier A — smoke (pytest + REST + \`/mcp\`)`, and does **not** currently mention `/api/v1/dev-agent/health`.
- `src/am_dev_agent/features/health/api.py` (lines 14–20): defines `@router.get("/api/v1/dev-agent/health")` returning `{"status": "ok", "service": "am-dev-agent", "prMode": ...}` with return annotation `dict[str, Any]`.
- `src/am_dev_agent/app.py` (lines 21, 111): registers the `health` router on the FastAPI app.
- `tests/features/test_health.py` (lines 8–11): verifies `TestClient(create_app()).get("/api/v1/dev-agent/health")` returns HTTP `200` with `json()["status"] == "ok"`.
- `.am.yaml` (lines 1–17): confirms `am-dev-agent` is a Python service in `AM-Portfolio/am-dev-agent`, deployed via Helm (`direct-deploy.yml`).
- Git state: linked worktree at branch `feature/a9-antigravity-smoke-throwaway`, base commit `8dcbba3`.

## Target journeys

1. Developer opens `README.md` and sees the exact line stating the dev agent API health URL is `/api/v1/dev-agent/health` under `## Local`.
2. Implementing session verifies via `git diff README.md` that exactly one line was added and no other files changed.
3. Implementing session runs `pytest tests/features/test_health.py -q` and confirms the documented URL returns `200` with `status: "ok"`.

## Identity & ownership

- Owner: `am-dev-agent` (`AM-Portfolio/am-dev-agent`).
- Auth: no auth change; `GET /api/v1/dev-agent/health` is the existing health endpoint.

## State & money

- N/A — stateless documentation change. No database, ledger, or money logic.

## Isolation

- Executed in the existing linked worktree on `feature/a9-antigravity-smoke-throwaway`.
- Throwaway branch; do not merge.

## Failure modes

- Accidentally modifying more than one line (e.g., adding an extra blank line or reformatting adjacent lines) → prevented by checking `git diff README.md` (`1 insertion(+), 0 deletions(-)`).
- Documenting the wrong path → prevented by verified match against `src/am_dev_agent/features/health/api.py` and `tests/features/test_health.py`.
- Touching Python code or OpenAPI schemas → prevented by explicit out-of-scope rule and `git status -s` check.

## Corner-case matrix

| Case | Trigger | Expected | Covered by |
|------|---------|----------|------------|
| Extra whitespace / blank line | Editor inserts trailing blank line alongside the new line | Exactly 1 line added, 0 deleted in `README.md` | `git diff README.md` check (TODO item 2) |
| Wrong health path | Typo in `/api/v1/dev-agent/health` | Matches `@router.get("/api/v1/dev-agent/health")` verbatim | `tests/features/test_health.py` + diff inspection (TODO items 2–3) |
| Accidental code/config edit | Scope creep into `src/`, `tests/`, or OpenAPI | Only `README.md` modified in implementation diff | `git status -s` / `git diff README.md` (TODO item 2) |

## Out of scope

- Changing `src/am_dev_agent/features/health/api.py` (including replacing `dict[str, Any]` with a named Pydantic DTO under `am-service-api`).
- Changing OpenAPI specs, Postman collections, or tests.
- Creating `architecture.drawio` (no architecture, service, or data-flow change for a 1-line README smoke check).
- Generating UI preview images.
- Merging, deploying, or writing `REPORT.md` (throwaway A9 check, do not merge).

## Open questions

- (none) — exact line placement decided: insert `Dev agent API health URL: /api/v1/dev-agent/health.` directly after line 18 (`**No databases.** ...`) under `## Local` in `README.md` so the diff is strictly 1 added line with 0 deletions and 0 extra blank lines.

## Review roles

| Role | When | Looks for |
|------|------|-----------|
| Agent architect | Plan stage (done) | Verified route citation, strict 1-line scope, `am-service-api` note, self-contained `TODO.md` |
| Human approver | Before implementation | Confirm exact line and throwaway scope |

## UI previews (modern-ui)

- Consent: `not-requested`
- Gate: `n/a` — doc-only backend repo change, no modern-ui surface
- Widget/page cites: n/a
- Previews: `n/a — not requested`

## Services

| Service | Existing or new | Impl notes | Unit tests in this slice |
|---------|-----------------|------------|--------------------------|
| `am-dev-agent` | existing | Add 1 line to `README.md` only (exact placement under `## Local`, after line 18) | Existing `tests/features/test_health.py` run as regression check; no new test file |

## Test Plan (Postman or MCP)

Collection: `n/a — no API change`  
Shared Postman env: `n/a`

| Row | Request or MCP call | Method + path | Expected | Owning service | Result |
|-----|---------------------|---------------|----------|----------------|--------|
| 1 | `pytest tests/features/test_health.py -q` (in-process `TestClient`) | `GET /api/v1/dev-agent/health` | HTTP `200`, `{"status": "ok", ...}` | `am-dev-agent` | not verified (plan stage — no impl run yet) |

## Deploy

None — throwaway A9 check, do not merge or deploy. (Default platform target remains `preprod` if a deploy were ever requested.)

## Agent scorecard

| Dimension | Score /10 | Evidence or gap |
|-----------|-----------|-----------------|
| Product / features | 9.5 | Exact single-line P0 scoped; out-of-scope items explicit |
| Architecture / design | 9.0 | Architecture unchanged; `architecture.drawio` explicitly N/A for 1-line doc check |
| Data / identity / contracts | 9.5 | Verified `GET /api/v1/dev-agent/health` route; noted pre-existing `dict[str, Any]` return type out of scope per `am-service-api` |
| State / money / consistency | 10.0 | Stateless doc-only change; no state or money surface |
| Reliability / failure | 9.5 | Failure modes cover extra blank line, typo, and scope creep |
| Security / authz | 10.0 | No secrets, no auth/code change |
| Observability | 9.5 | Accurately documents existing health probe path |
| Testability | 9.5 | Corner-case matrix mapped to `git diff README.md` and `tests/features/test_health.py` |
| Operability / rollout | 9.5 | Throwaway do-not-merge; zero runtime impact |
| TODO / implementability | 10.0 | 3 unambiguous, self-contained items matching prompt constraints |
| **Overall (mean)** | **9.6** | Mean of 10 dims (`96.0 / 10`) |

## Adversarial review

| Severity | Finding |
|----------|---------|
| Minor | `src/am_dev_agent/features/health/api.py` returns `dict[str, Any]` rather than a named DTO (`am-service-api` SDK gate). Intentionally left untouched because the prompt requires changing only one line in `README.md`. |
| Nit | Consecutive lines under `## Local` without a blank line render in the same paragraph in standard Markdown; accepted to keep the diff strictly `1 insertion(+), 0 deletions(-)` per "Change only that one line." |

- Blocker/Major count: `0`
- Agent satisfied: `yes`

## Rating log (agent architect loop)

| Pass | Delivery | Design | Overall | Gaps then patched |
|------|----------|--------|---------|-------------------|
| 1 | 8/10 | 8/10 | 8.4/10 | Added exact line placement (after line 18 under `## Local`), `am-service-api` DTO note as out-of-scope, corner-case matrix mapping, and removed non-implementable items from `TODO.md` |
| 2 | 10/10 | 10/10 | 9.6/10 | All dims ≥ 9.0, verified source citations, 0 Blocker / 0 Major |

## User review gate

Agent satisfied is `yes`. Stop here before editing `README.md` or any other file. Wait for explicit approval before moving to implementation.

## REPORT gate

Not applicable to `TODO.md` for this stage (implementing session lists only self-contained work; no report item).
