# TODO — `autopilot-check-a-throwaway-plan-6cf41b`

Pack: `docs/autopilot-check-a-throwaway-plan-6cf41b/`. Update this file in place. Resume from the first unchecked item. Exact line text and placement are in `PLAN.md` under **Design**.

- [ ] Run `git grep -niI langfuse -- . ':!docs'`; expect only `seeder.py`. If there is more, correct the line in `PLAN.md` to match the code before adding it.
- [ ] Add the `**Tracing:**` paragraph from `PLAN.md` to `README.md` under `## Local`, after the `**No databases.**` line, separated by one blank line.
- [ ] Verify: `grep -c '^\*\*Tracing:\*\*' README.md` prints `1`, and `git diff --numstat -- README.md` shows 2 lines added, 0 removed.
