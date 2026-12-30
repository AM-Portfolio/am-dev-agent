## Output contract (plan)
Follow the am-requirement skill. Work in this worktree on the branch above.
- Pack: docs/{slug}/ with PLAN.md and TODO.md (templates from am-requirement).
{pack_line}
- Keep TODO.md checkboxes current as you go; resume from the first unchecked item.
- Do not implement code until the plan gate in the skill is met.
- Finish with exactly one line:
DEV_AGENT_RESULT: {"plan":{"packPath":"docs/{slug}","files":["PLAN.md","TODO.md"],"todo":[{"text":"...","done":false}],"scores":{"delivery":0,"design":0,"overall":0},"agentSatisfied":false}}
