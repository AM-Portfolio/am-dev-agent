# ADR-002: shared state (Postgres + Redis) and detached workers

Status: proposed, 2026-12-18. Supersedes the single-volume idea in `deploy/preprod-workspace.yaml`.

## Problem
The API, the queue and the coding CLI run in one process on one disk. A pod restart kills the
CLI (`worker_lost`), logs live in per-session files, and capacity is capped by one
ReadWriteOnce volume. Workers cannot be scaled on demand.

## Decision
1. **Control plane (API/orchestrator)** is stateless. It accepts work, queues it, answers asks,
   gates merges and serves logs. It never spawns a CLI and never touches a worktree.
2. **Postgres is the durable store**: sessions, events, checkpoints, idempotency keys.
3. **Redis is the fast coordination layer**: repo leases with TTL, the spawn queue, live event
   fan-out (pub/sub) and idempotency set-if-absent. Losing Redis loses no session data.
4. **Worker = one process per session** (`python -m am_dev_agent.worker.run_session <id>`),
   launched as a Kubernetes Job. It claims the session, holds the lease, runs the CLI, writes
   events through the event-log port, pushes the WIP branch on every checkpoint, then exits.
5. **Git remote is the durable copy of the code; a VPS mirror makes starting fast.** A mirror
   keeps the latest production branch (`main`, else `master`) of every repo. Workers borrow its
   objects (`git clone --reference`) into an ephemeral workspace, so a start fetches only the
   delta. A refresher keeps the mirror current, and a missing repo is mirrored on first request.
   The mirror sits behind `RepoSourcePort`; replacing it with a third-party store or git cloud
   is one new adapter and one env value.
6. **Local-first stays.** `memory` and `fs` adapters remain the default; `pg`/`redis` are chosen
   by env. `inprocess` execution stays the default; `remote` enables Job dispatch.

## Consequences
- Any API replica can serve any session's logs; SSE reads Redis pub/sub, history reads Postgres.
- A dead worker is detected by lease expiry and the session auto-resumes on a new worker.
- New operational dependencies: Postgres, Redis, a Job RBAC role.

## Out of scope
Temporal-driven orchestration (the existing workflow stays a stub), multi-tenant isolation,
changing the CLI backends.
