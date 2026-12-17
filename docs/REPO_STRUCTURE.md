# am-dev-agent structure

Package-by-feature / vertical slice. Dependency rule: features → shared + adapters; features never import sibling features; `app.py` is composition only.

```text
src/am_dev_agent/
  app.py
  shared/           # thin kernel (config, auth, deps, errors)
  features/
    health/         # liveness
    backends/       # list/probe engines + Hub-only policy
    sessions/       # start / list / get / cancel / logs (+ worktree on start)
    coordination/   # leases + overlap check
    merge/          # merge-queue, human-merged, rebase
    ownership/      # live repo ownership view
  adapters/
    coding/         # Claude Code, Codex, Antigravity, OpenHands, Hermes
    session_store/  # memory now; redis later without API change
    git_worktree/   # one worktree per session
    repo_lease/     # soft per-repo occupancy
    change_tracker/ # files / symbols / contracts + overlap
    merge/          # Merge Manager + stub PR opener (never merges)
    temporal/       # CodingSession / MergePrep coordinator (in-process default)
worker/
  workflows.py      # Temporal workflow step descriptions
```

| Slice | Public surface |
|-------|----------------|
| health | `GET /api/v1/dev-agent/health` |
| backends | `GET /api/v1/dev-agent/backends` |
| sessions | `GET/POST /api/v1/dev-agent/sessions…` |
| coordination | `GET …/coordination/leases`, `POST …/coordination/overlap` |
| merge | `POST …/merge-queue`, `…/human-merged`, `…/rebase` |
| ownership | `GET /api/v1/dev-agent/ownership` |

Jarvis BFF keeps `/api/v1/jarvis/dev-agent/*` and forwards here.

See [ADR-001-repo-coordination.md](ADR-001-repo-coordination.md).
