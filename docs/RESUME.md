# Stop, resume and switch agent

Status: **implemented** (limit detection, checkpoint, `POST /sessions/{id}/resume`, startup sweep). Diagrams: am-architecture pack `am-dev-agent` (`09-lifecycle`, `10-resume-flow`).

## Before this change
- A coding CLI is a child process of the API ([runtime.py](../src/am_dev_agent/adapters/coding/runtime.py)). Its output goes to `events.ndjson` (one JSON line per event) and is served by `GET /sessions/{id}/events` as JSON or SSE with an `after=<index>` cursor.
- Exit code 0 sets `coding_done`; any other code sets `failed`. Nothing reads limit or quota messages, nothing stores the CLI's own session id, and a restarted API loses the child process.
- A new session on the same `feature|fix/<slug>` reuses the worktree, but its seed has no memory of what the previous agent did, so the new agent starts cold.

## Goal
When a worker dies, a token or usage limit ends a run, or the operator wants a different agent, the next run continues at the first unfinished step. Done work is not redone, and a client following the event stream sees no gap.

## How it works
Resume continues the **same session id**, so the event stream, worktree, lease and branch stay one thing; only the CLI process is replaced. The backend may change.

1. **Detect.** On a non-zero CLI exit, the last 25 output lines are checked for limit text (usage/rate limit, quota, credits, 429, resets at, overloaded). A match pauses the session; any other non-zero exit is still `failed`. The check runs only at exit, so an agent that merely talks about rate limits is never paused. Also on API startup, `running` sessions with no live process become `paused` (`worker_lost`); dry-run sessions are skipped.
2. **Checkpoint** ([checkpoint.py](../src/am_dev_agent/adapters/coding/checkpoint.py)). Events `limit_hit`/`worker_lost`, `checkpoint`, `paused`. A local WIP commit (never pushed) saves the diff. `resume.json` next to `events.ndjson` holds the vendor session id, last event index, reason, and done/open items from `docs/<slug>/TODO.md`. Status is `paused`; lease and worktree are kept; the global spawn slot is freed on every CLI exit.
3. **Resume.** `POST /api/v1/dev-agent/sessions/{id}/resume` with an optional `{"backend": "..."}`.
   - Same backend `claude-code` with a stored vendor id: `claude --resume <id>`, short "continue" prompt.
   - Anything else (other backend, or no id): the prompt is a handoff brief: done items (do not redo), git diff stat, open items (start with the first), last output, original task.
   - Events `resumed` (and `handoff` when the backend changed); `resumeCount` increments.
4. **Cancel** a paused session as usual; the branch and WIP commit are kept when the worktree is removed.

New session fields: `pauseReason`, `resumeCount`, `vendorSessionId`. `paused` counts as live, so a second start on the same branch is refused with a pointer to resume.

## Limits and open points
- Only Claude has native resume (session id from `stream-json`). Codex and `agy` always resume from the brief; check whether they offer a headless resume id.
- Limit detection is text based; a CLI that exits 0 after printing a limit message is not detected.
- The WIP commit stays on the branch; squash it in the human merge flow.
- A running CLI whose worker is killed leaves no exit event; recovery happens at the next API start (heartbeat is not implemented).
