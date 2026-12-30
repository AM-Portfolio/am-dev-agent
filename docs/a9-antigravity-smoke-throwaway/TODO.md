# TODO — `a9-antigravity-smoke-throwaway`

Pack: `docs/a9-antigravity-smoke-throwaway/`. Update this file in place. Resume from the first unchecked item.

- [ ] Add one line (`Dev agent API health URL: /api/v1/dev-agent/health.`) to `README.md` directly after line 18 under `## Local`, changing only that one line (no extra blank lines, no edits to other files).
- [ ] Run `git diff README.md` and `git status -s` to confirm exactly one line was added to `README.md` (`1 insertion(+), 0 deletions(-)`) and no source, test, or config files were changed.
- [ ] Run `pytest tests/features/test_health.py -q` to confirm the documented `/api/v1/dev-agent/health` endpoint passes.
