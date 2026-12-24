# PLAN — `e2e-check-1-throwaway-do-not-merg-296728`

| Field | Value |
|-------|--------|
| Kind | `feature` (docs only; throwaway, do not merge) |
| Slug | `e2e-check-1-throwaway-do-not-merg-296728` |
| Lead repo | `am-dev-agent` |
| Other repos | none |
| Target env | n/a (nothing deploys) |
| Branch | `feature/e2e-check-1-throwaway-do-not-merg-296728` |
| Delivery rating | 8/10 |
| Design rating | 8/10 |
| Scorecard overall | 8.5/10 |
| Agent satisfied | `no` (the tests named in the ask are not in this repo) |

## Goal

Add one line to `README.md` giving the command that runs the skill gate tests.

## Source plan (pointer)

- Origin: `none`; the dev-agent task text is the whole ask.
- Context read: `README.md`, `.am.yaml`, `docs/AI.md`, `pyproject.toml`.
- Analysis source: `local`. Coverage: n/a (no source plan).

## Current system (verified)

- **No skill gate tests exist in this repo.** No "skill gate" code or test was found in this checkout or on the fetched remote branches. `HEAD` has no commits missing from `origin/master`.
- A skill gate hook does exist in the installed service (`/app/src/am_dev_agent/adapters/coding/skill_gate.py`), so the running code is ahead of this repo. `/app` ships no tests.
- The nearest tests are `tests/adapters/test_skill_router.py`. They cover phase inference and skill suggestion, not the gate that blocks tools.
- `README.md`, "Tier A" block, already ends with `pytest -q` (whole suite). `pyproject.toml` sets `testpaths = ["tests"]` and `pythonpath = ["src"]`.
- `pytest` is not installed in this session, so no test was run.

## Approaches

| Option | Trade-off |
|--------|-----------|
| A. Document the skill routing tests, labelled as routing tests (**recommended**) | Command works today; it is not the gate the ask names |
| B. Document a guessed `test_skill_gate.py` path | Matches the wording; the command would fail here |
| C. Wait until the gate code and tests are in this repo | Accurate; this run delivers nothing |

## Design

Approving this plan accepts option A.

- If a `test_skill_gate*.py` file exists under `tests/` when implementing, document that file, commented `# skill gate tests`.
- Otherwise add, inside the Tier A code block directly after `pytest -q`:
  `pytest -q tests/adapters/test_skill_router.py  # skill routing tests (no skill gate tests in this repo yet)`
- The diff to `README.md` is exactly one added line, nothing else.

## Corner-case matrix

| Case | Trigger | Expected | Covered by |
|------|---------|----------|------------|
| Gate tests have landed | file present | gate file documented | TODO item 1 |
| Command does not run | wrong path, missing deps | line not reported as verified | TODO item 3 |
| Extra churn | line endings, reformatting | 1 insertion, 0 deletions | TODO item 4 |

## Not applicable

First-run UX, latency, identity, state and money, isolation, Postman, deploy, UI previews (`not-requested`), `architecture.drawio` (no architecture change; the stage asks for PLAN and TODO only).

## Out of scope

Porting the gate code or writing gate tests; any other README or code change.

## Open questions

- Did "skill gate tests" mean tests that are not pushed to this repo yet? Default if approved as is: option A.
