# TODO — `a9-cursor-smoke-throwaway`

Pack: `docs/a9-cursor-smoke-throwaway/`. Update this file in place. Resume from the first unchecked item.

## am-dev-agent (existing)

- [ ] Confirm that `src/am_dev_agent/features/health/api.py` still declares `GET /api/v1/dev-agent/health`
- [ ] Insert one bullet line after line 10 of `README.md`, exactly as given in the Goal section of PLAN.md, unless that line is already present
- [ ] Check that `git diff --numstat 8dcbba3af184 -- README.md` shows 1 insertion and 0 deletions, and that `README.md` contains `/api/v1/dev-agent/health` once
- [ ] Check that `git status --short` and `git diff --name-only 8dcbba3af184` list no changed files other than `README.md` and files in `docs/a9-cursor-smoke-throwaway/`
