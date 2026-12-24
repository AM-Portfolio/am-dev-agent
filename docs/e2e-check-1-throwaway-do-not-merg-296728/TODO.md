# TODO — `e2e-check-1-throwaway-do-not-merg-296728`

Pack: `docs/e2e-check-1-throwaway-do-not-merg-296728/`. Resume from the first unchecked item.

- [ ] Look for `tests/**/test_skill_gate*.py` and pick the target and comment per PLAN "Design"
- [ ] Add the single command line to the Tier A code block in `README.md`, directly after `pytest -q`
- [ ] Install dev dependencies (`pip install -e ".[dev]"`, in a virtualenv outside the repo) and run the documented command; it must pass
- [ ] Confirm `git diff --numstat -- README.md` shows 1 insertion and 0 deletions
