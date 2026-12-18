# Shared State and Detached Workers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move am-dev-agent's sessions, events, checkpoints, leases, queue and idempotency onto shared Postgres and Redis, and run each coding session in its own detached worker so workers scale on demand and survive API restarts.

**Architecture:** Every piece of state sits behind a `typing.Protocol` port with memory, filesystem and shared implementations chosen by env, so the default local run is unchanged. The API only queues and serves; a Job-launched worker runs one session and exits. One contract test suite runs against every implementation of a port.

**Tech Stack:** Python 3.11, FastAPI, psycopg 3 (+ psycopg_pool), redis-py, kubernetes client, pytest. Existing patterns: ports in `adapters/<name>/port.py`, factories read `shared/config.py`.

**Spec:** [docs/ADR-002-shared-state-and-workers.md](../../ADR-002-shared-state-and-workers.md)

## Progress (updated 2026-12-18)

| Task | Status |
|---|---|
| 1 Plumbing and test harness | ✅ done |
| 2 Event log port | ✅ done |
| 3 Redis live events and shared SSE | ✅ done |
| 4 Redis repo lease | ✅ done |
| 5 Spawn queue port | ✅ done |
| 6 Postgres session store, checkpoints, idempotency | ✅ done |
| 7 Repo source and VPS mirror | ✅ done |
| 8 Execution mode and dispatcher | ✅ done |
| 9 Detached worker | ✅ done |
| 10 Remote-safe cancel, changes, rebase | ✅ done |
| 11 Reaper and auto-resume | ✅ done |
| 12 Work item and code-enforced validators | 🔄 in progress |
| 13 Workflow wiring and merge gate | ⏳ waiting |
| 14 Deploy, docs and cleanup | ⏳ waiting |

## Global Constraints

- `requires-python = ">=3.11"`; new deps only as optional extras: `pg = ["psycopg[binary,pool]>=3.2,<4"]`, `redis = ["redis>=5,<6"]`, `k8s = ["kubernetes>=29,<32"]`.
- Defaults stay local: `DEV_AGENT_SESSION_STORE=memory`, `DEV_AGENT_EVENT_LOG=fs`, `DEV_AGENT_EXECUTION=inprocess`. Existing tests must pass unchanged.
- No secrets in the repo. Postgres and Redis URLs arrive only as env (`DEV_AGENT_PG_URL`, `DEV_AGENT_REDIS_URL`), mapped from Vault in `helm/vault-mappings.yaml`.
- One session has one writer at a time: the worker holding its lease.
- The agent never merges; pushing the session's own branch is allowed, force-push is not.
- Clean code: one responsibility per file, files under about 200 lines, no new global singletons (build adapters in factories and inject them).
- Repo source: workers never clone from scratch. They borrow objects from a VPS mirror of each repo's production branch through `RepoSourcePort`; the provider behind the port is replaceable by env (`DEV_AGENT_REPO_SOURCE=mirror|clone`). Production branches are `DEV_AGENT_PROD_BRANCHES` (default `main,master`), first one that exists wins.
- Shared infra is reused, not deployed: Postgres from Vault `apps/data/<env>/infra/postgres` (key `url`) and Redis from `apps/data/<env>/infra/redis` (keys `host`, `port`, `password`; password-only auth). am-dev-agent owns Postgres schema `dev_agent` and Redis DB number `DEV_AGENT_REDIS_DB` (default 5; the gateway uses 3) and key prefix `dev-agent:`; it must not touch other schemas or DBs.
- Service secrets live at `apps/data/<env>/services/am-dev-agent` (already holds the Temporal keys): `GIT_TOKEN` (GitHub), plus the coding-CLI credentials. Nothing is read from a developer's `~/.asrax` at runtime in a cluster.
- Phase completion is decided by code, never by what the model says: each stage has a deterministic validator over evidence (git state, files, a check command's exit code, normalized result envelopes). A model's "done" is a claim, not evidence.
- Session writes from the API and from a worker are field patches guarded by a version number, never whole-record overwrites.
- Env keys: `DEV_AGENT_PG_URL`, `DEV_AGENT_REDIS_URL`, `DEV_AGENT_EVENT_LOG` (`fs|pg`), `DEV_AGENT_QUEUE` (`memory|redis`), `DEV_AGENT_LEASE` (`memory|redis`), `DEV_AGENT_EXECUTION` (`inprocess|remote`), `DEV_AGENT_LEASE_TTL_SEC` (default 60), `DEV_AGENT_MAX_AUTO_RESUMES` (default 2; Task 11), `DEV_AGENT_REPO_SOURCE`, `DEV_AGENT_MIRROR_ROOT` (default `/mirror`), `DEV_AGENT_MIRROR_MAX_AGE_SEC` (default 900), `DEV_AGENT_AUTOSAVE_SEC` (default 120).

## Review Focus

- **Two workers claim one session:** exactly one wins; the loser exits without spawning (Task 9).
- **Redis unavailable mid-session:** the CLI keeps running, events are retried from a bounded buffer, and the session pauses with `store_unavailable` when the buffer is full (Task 9).
- **Lease expires while the CLI is alive (stalled worker):** the worker sees `renew` return false, kills its CLI and pauses; no second writer (Task 4, Task 9).
- **Concurrent appenders on one session (resume on another worker):** indexes stay unique and gapless (Task 2).
- **Oversized event payload (huge stdout burst):** clipped to 64 KB with a `truncated` flag, never an insert failure (Task 2).
- **API answers an ask while the worker updates status:** both changes survive; neither overwrites the other (Task 6).
- **Mirror refresh removes or rewrites commits a running worker borrows:** the worker's checkout still passes `git fsck` (Task 7).
- **Repo uses `master`, or has neither `main` nor `master`:** the first existing production branch is used; a clear error otherwise (Task 7).
- **Operator cancels while the worker runs:** the CLI stops within one heartbeat and no further events are appended (Task 10).
- **Worker pod dies between checkpoints:** at most `DEV_AGENT_AUTOSAVE_SEC` of work is lost, and the resumed worker rebuilds from the pushed branch, not from a local worktree (Task 9, Task 11).
- **Model says "done" but nothing was committed, or the check command fails:** the stage fails validation and is re-triggered with the specific failures, capped by `max_attempts`, then `blocked` for a human (Task 12).
- **A required stage is skipped:** only a human can waive it, with a reason, and the waiver is recorded; an optional stage can be bypassed by anyone with a reason (Task 12).
- **The same completion arrives twice (webhook retry or double exit):** the stage result is recorded once and no second follow-up session is launched (Task 13).
- **SSE client reconnects with `after=N`:** no duplicates and no gaps across the history to live handoff (Task 3).

---

### Task 1: Contract test harness and shared-store plumbing

**Status: ✅ DONE and reviewed** — commits cdea0c1, 5f63a9b, 26f9947 (2 fix rounds).

**Files:**
- Create: `src/am_dev_agent/shared/pg.py`, `src/am_dev_agent/shared/redis_client.py`
- Create: `migrations/001_init.sql`, `src/am_dev_agent/shared/migrate.py`
- Create: `tests/contracts/conftest.py`
- Modify: `pyproject.toml` (extras above), `src/am_dev_agent/shared/config.py` (env accessors)

**Interfaces:**
- Produces: `pg_pool() -> psycopg_pool.ConnectionPool`; `redis_client() -> redis.Redis`; `migrate(pool) -> int` (applies unapplied `migrations/*.sql`, returns count); config functions `pg_url() -> str`, `redis_url() -> str` (built from `DEV_AGENT_REDIS_HOST/PORT/PASSWORD` + `DEV_AGENT_REDIS_DB` when `DEV_AGENT_REDIS_URL` is unset), `event_log_mode() -> str`, `queue_mode() -> str`, `lease_mode() -> str`, `execution_mode() -> str`, `lease_ttl_sec() -> int` (`max_auto_resumes() -> int` came with Task 11).
- Produces test fixtures `pg_pool_fixture` and `redis_fixture`, which **skip** the test when `DEV_AGENT_TEST_PG_URL` / `DEV_AGENT_TEST_REDIS_URL` are unset, and truncate their tables or flush their DB between tests.

`001_init.sql` first runs `create schema if not exists dev_agent;` and every table below lives in it; `pg_pool()` sets `search_path=dev_agent` on each connection. Tables: `sessions(id text pk, status text, repo text, created_at double precision, updated_at double precision, data jsonb)` with indexes on `status` and `created_at desc`; `events(session_id text, idx integer, ts double precision, payload jsonb, primary key(session_id, idx))`; `checkpoints(session_id text pk, data jsonb)`; `idempotency(key text pk, session_id text, created_at double precision)`; `schema_migrations(name text pk)`.

- [x] **Step 1: Write failing test** `tests/shared/test_migrate.py::test_migrate_is_idempotent`: first `migrate(pool)` returns 1, second returns 0, and the five tables exist in schema `dev_agent` and not in `public` (uses `pg_pool_fixture`).
- [x] **Step 2: Run** `pytest tests/shared/test_migrate.py -v`. Expected: FAIL (module missing) or SKIP if no test Postgres.
- [x] **Step 3: Implement** the files above. `migrate` records each applied file in `schema_migrations` inside one transaction per file.
- [x] **Step 4: Run** with `DEV_AGENT_TEST_PG_URL` set. Expected: PASS. Also run `pytest -q` with it unset. Expected: all existing tests pass, new ones skip.
- [x] **Step 5: Commit** `feat(state): shared pg/redis plumbing and migrations`.

### Task 2: Event log port with fs and Postgres implementations

**Status: ✅ DONE and reviewed** — commits d93ed65, 19b056b (1 fix round).

**Files:**
- Create: `src/am_dev_agent/adapters/event_log/{__init__,port,file,pg,factory}.py`
- Modify: `src/am_dev_agent/adapters/coding/runtime.py:24-64` (`append_event`, `read_events`, `event_count` delegate to the injected log)
- Test: `tests/contracts/test_event_log.py`

**Interfaces:**
- Produces:
  ```python
  class EventLogPort(Protocol):
      def append(self, session_id: str, event: dict[str, Any]) -> int: ...   # returns idx
      def read(self, session_id: str, *, after: int = 0) -> list[dict[str, Any]]: ...
      def count(self, session_id: str) -> int: ...
  def build_event_log() -> EventLogPort   # by event_log_mode()
  ```
  `append_event/read_events/event_count` keep their current signatures and call `build_event_log()` once per `CodingRuntime`/registry (inject; no module global).
- Row shape returned by `read`: the stored event plus `ts` (float) and, for rows that were non-JSON, `{"type": "raw", "line": ..., "index": idx}` exactly as today.

- [x] **Step 1: Write failing contract tests**, parametrized over `file` (tmp_path) and `pg` (skips without DB): `test_append_returns_sequential_idx` (0,1,2), `test_read_after_skips_first_n` (`read(sid, after=2)` returns events 2+), `test_count_matches_appends`, `test_concurrent_appenders_keep_unique_gapless_idx` (two threads x 50 appends -> idx set equals `range(100)`), `test_oversized_payload_is_clipped` (200 KB `line` -> stored payload <= 64 KB with `"truncated": True`).
- [x] **Step 2: Run** `pytest tests/contracts/test_event_log.py -v`. Expected: FAIL (import error).
- [x] **Step 3: Implement** `FileEventLog` by moving the current functions' bodies from `runtime.py` unchanged. `PgEventLog.append` allocates `idx` in one statement: `insert ... select coalesce(max(idx)+1, 0) ... returning idx`, retrying on unique violation up to 5 times.
- [x] **Step 4: Run** the contract tests plus `pytest tests/adapters/test_runtime_spawn.py tests/features/test_review_and_events.py -v`. Expected: PASS (existing event tests unchanged).
- [x] **Step 5: Commit** `feat(events): event log port with file and pg adapters`.

### Task 3: Live event fan-out over Redis and shared SSE

**Status: ✅ DONE and reviewed** — commits 09bf93b, 6f7c70e, 7174a7b, 4f8e2b1 (3 fix rounds).

**Files:**
- Create: `src/am_dev_agent/adapters/event_log/live.py`
- Modify: `src/am_dev_agent/adapters/event_log/pg.py` (publish after commit), `src/am_dev_agent/features/sessions/api.py:174-216` (events + `?stream=1`)
- Test: `tests/contracts/test_event_live.py`

**Interfaces:**
- Produces: `class LiveEvents(Protocol): def publish(self, session_id: str, idx: int) -> None; def wait(self, session_id: str, timeout: float) -> bool` and `RedisLiveEvents`, `PollingLiveEvents` (sleep-based fallback for fs).
- Publish carries only `idx`, never the payload. Readers always fetch rows from the log, so Redis loss cannot lose or reorder events.

- [x] **Step 1: Write failing tests:** `test_reconnect_with_after_has_no_gap_or_duplicate` (append 5, read after=3, append 3 more while waiting, assert idx sequence 3..7 once each) and `test_wait_wakes_on_publish` (a thread publishes after 50 ms; `wait(sid, 1.0)` returns True in under 0.5 s).
- [x] **Step 2: Run** `pytest tests/contracts/test_event_live.py -v`. Expected: FAIL.
- [x] **Step 3: Implement** Redis pub/sub on channel `dev-agent:events:<session_id>`. The SSE handler loops: read rows after cursor, emit, `wait(timeout=15)`, repeat; it sends a keepalive comment on timeout.
- [x] **Step 4: Run** the test, then `pytest tests/features/test_review_and_events.py -v`. Expected: PASS.
- [x] **Step 5: Commit** `feat(events): redis wakeups for shared SSE`.

### Task 4: Redis repo lease with TTL and renew

**Status: ✅ DONE and reviewed** — commits ed61034 (clean first pass).

**Files:**
- Create: `src/am_dev_agent/adapters/repo_lease/redis.py`, `src/am_dev_agent/adapters/repo_lease/factory.py`
- Modify: `src/am_dev_agent/adapters/repo_lease/memory.py` (add `renew`; extend `RepoLeasePort`)
- Test: `tests/contracts/test_repo_lease.py`

**Interfaces:**
- Extends: `RepoLeasePort.renew(self, repo: str, session_id: str) -> bool`, False when the lease was lost or expired.
- Produces: `RedisRepoLease(client, *, ttl_sec: int, max_parallel: int | None)`. Key `dev-agent:lease:<repo>` is a ZSET of `session_id -> expiry`. `acquire` is one Lua script: drop expired members, return the existing record if present, raise `BadRequestError("repo lease full ...")` at the cap, else add. `occupants/all_occupants` ignore expired members.

- [x] **Step 1: Write failing contract tests** over memory and redis: `test_cap_is_enforced`, `test_acquire_is_idempotent_for_same_session`, `test_release_frees_slot`, `test_expired_lease_is_not_an_occupant` (redis only, `ttl_sec=1`, sleep 1.2), `test_renew_returns_false_after_expiry`, `test_two_clients_cannot_exceed_cap` (parallel acquires from 10 threads at cap 3 -> exactly 3 succeed).
- [x] **Step 2: Run.** Expected: FAIL.
- [x] **Step 3: Implement.** Memory `renew` returns whether the session still holds a slot.
- [x] **Step 4: Run** the contract tests and `pytest tests/features/test_coordination.py -v`. Expected: PASS.
- [x] **Step 5: Commit** `feat(lease): redis lease with ttl and renew`.

### Task 5: Spawn queue port with Redis implementation

**Status: ✅ DONE and reviewed** — commits c3cd8ef, c70cbdc (1 fix round).

**Files:**
- Create: `src/am_dev_agent/adapters/queue/{port,redis_queue,factory}.py`
- Modify: `src/am_dev_agent/adapters/queue/global_queue.py` (remove `get_spawn_queue` singleton; keep class as the memory impl), `src/am_dev_agent/adapters/coding/registry.py:104` (inject via factory)
- Test: `tests/contracts/test_spawn_queue.py`

**Interfaces:**
- Produces `SpawnQueuePort(Protocol)` with the current public methods: `admit(session_id: str, *, repo: str | None = None, priority: int = 0) -> QueueItem`, `mark_running(session_id) -> None`, `mark_done(session_id) -> None`, `dequeue_ready(*, repo_occupant_ok: Callable[[str], bool]) -> QueueItem | None`, `stats() -> dict[str, Any]`.
- `RedisSpawnQueue`: waiting items in a ZSET scored `-priority * 1e12 + enqueued_at` (higher priority first, FIFO inside a priority); running in a ZSET with expiry; `dequeue_ready` pops atomically via Lua so two orchestrators never hand out the same session. Disk watermark moves out of the queue into the worker (Task 9); the memory queue keeps it for `inprocess`.

- [x] **Step 1: Write failing contract tests** over memory and redis: `test_fifo_within_priority`, `test_priority_jumps_queue`, `test_global_cap_blocks_dequeue`, `test_repo_not_ok_is_skipped_not_lost`, `test_queue_full_rejects`, `test_two_consumers_never_get_same_item` (10 threads draining 20 items -> 20 unique session ids).
- [x] **Step 2: Run.** Expected: FAIL.
- [x] **Step 3: Implement** the port, move the current class unchanged behind it, add the Redis class.
- [x] **Step 4: Run** the contract tests and `pytest tests/features/test_coordination.py -v`. Expected: PASS.
- [x] **Step 5: Commit** `feat(queue): spawn queue port with redis adapter`.

### Task 6: Postgres session store, checkpoints and idempotency

**Status: ✅ DONE and reviewed** — commits f50666e, 3b8bdbf (1 fix round).

**Files:**
- Create: `src/am_dev_agent/adapters/session_store/pg.py`, `src/am_dev_agent/adapters/checkpoint_store/{port,file,pg,factory}.py`, `src/am_dev_agent/adapters/intake/idempotency_pg.py`
- Modify: `src/am_dev_agent/adapters/session_store/factory.py` (add `pg`), `src/am_dev_agent/shared/config.py` (`session_store_mode` accepts `pg`), `src/am_dev_agent/adapters/coding/checkpoint.py` (read/write through `CheckpointStorePort`; remove `checkpoint_path`)
- Test: `tests/contracts/test_session_store.py`, `tests/contracts/test_checkpoint_store.py`, `tests/contracts/test_idempotency.py`

**Interfaces:**
- `PgSessionStore` implements `SessionStorePort` and serializes with the existing `session_to_dict` / `session_from_dict`. `sessions` gains `version integer not null default 0` (add to `001_init.sql`). `put` on pg is compare-and-swap on `version` and raises `ConflictError` when stale. New port methods used by Tasks 8, 9, 10 and 11:
  `patch(session_id: str, fields: dict[str, Any], *, expect_status: frozenset[str] | None = None) -> CodingSession`, which updates only the named top-level keys of `data` in one statement (`data = data || %s::jsonb`, `version = version + 1`) and raises `ConflictError` if `expect_status` is given and does not match. `registry.answer`, `submit_ask`, `_expire_if_needed` and `cancel_session` switch from read-modify-`put` to `patch`. Memory and fs stores implement `patch` under their lock.
  Also: `claim(session_id: str, *, from_status: str, to_status: str) -> bool`, one `update ... where id=%s and status=%s` returning whether a row changed. Memory and fs stores implement it under their lock.
- `CheckpointStorePort`: `write(session_id: str, data: dict) -> None`, `read(session_id: str) -> dict | None`.
- `IdempotencyPort`: `get(key: str) -> str | None`, `put_if_absent(key: str, session_id: str) -> str` returning the winning session id. Redis `SET NX` is not needed here; Postgres `insert ... on conflict do nothing` is enough.

- [ ] **Step 1: Write failing contract tests** over memory, fs and pg: `test_put_get_roundtrip_keeps_all_fields` (compare `session_to_dict` before and after), `test_list_newest_first_and_capped_at_200`, `test_claim_succeeds_once` (two threads claim `queued -> running`: exactly one True), `test_concurrent_patches_to_different_fields_both_survive` (one thread patches `{"last_answer": "a", "pending_prompt": None}`, another `{"status": "running"}`; final session has all three), `test_stale_put_raises_conflict`, `test_patch_with_wrong_expected_status_raises_conflict`, `test_checkpoint_roundtrip`, `test_put_if_absent_returns_first_writer`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the adapters and update `checkpoint.py` call sites.
- [ ] **Step 4: Run** the contract tests plus `pytest tests/adapters/test_resume.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(store): pg session, checkpoint and idempotency stores`.

### Task 7: Repo source port, VPS mirror and refresher

**Status: ✅ DONE and reviewed** — commits 566ab01, 9a5046f (1 fix round).

**Files:**
- Create: `src/am_dev_agent/adapters/repo_source/{__init__,port,mirror,clone,factory}.py`
- Create: `src/am_dev_agent/mirror/{__init__,__main__}.py` (refresher CLI: `python -m am_dev_agent.mirror [--repo NAME] [--all]`)
- Modify: `src/am_dev_agent/adapters/git_worktree/manager.py` (take a prepared repo root from the repo source instead of requiring a local clone), `src/am_dev_agent/shared/config.py`
- Test: `tests/contracts/test_repo_source.py`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class PreparedRepo:
      repo_root: Path
      base_branch: str      # production branch actually used, e.g. "main" or "master"
      base_sha: str

  class RepoSourcePort(Protocol):
      def has(self, repo: str) -> bool: ...                       # repo is available from this source
      def refresh(self, repo: str) -> str: ...                    # update the source; returns prod-branch sha
      def prepare(self, repo: str, *, dest: Path, branch: str | None = None) -> PreparedRepo: ...
      def age_sec(self, repo: str) -> float | None: ...           # since last refresh, None if never
  def build_repo_source() -> RepoSourcePort   # by repo_source_mode()
  ```
- `MirrorRepoSource` (the VPS store): `<mirror_root>/<repo>.git` is a bare repo holding only the production branch (`git fetch origin +refs/heads/<prod>:refs/heads/<prod>`), with `gc.auto=0` and `gc.pruneExpire=never` so objects a worker borrows are never deleted. `prepare` runs `git clone --reference-if-able <mirror>.git <remote_url> <dest>`, so objects come from the mirror (seconds, no network for the bulk), `origin` is the real remote (pushes go there), then fetches only the delta; when `branch` is given (resume) it checks out that pushed branch, else the production branch. If `age_sec(repo) > mirror_max_age_sec()` it runs one `refresh` first.
- Remote URL for a repo is `git_base_url()/<repo>.git` (`DEV_AGENT_GIT_BASE_URL`, e.g. the GitHub org). Credentials come only from a `GIT_ASKPASS` helper script that prints `GIT_TOKEN` from the environment; the token never appears in a URL, a log line or `.git/config`.
- Which repos get mirrored: `DEV_AGENT_MIRROR_REPOS` (comma list or `@file`); `--all` mirrors that list, creating missing mirrors, then keeps them fresh. Names are the catalog's `github` repo names (`am-architecture/data/repo-catalog/repos.json`), not local folder names: folders such as `am-gitops-wt-mui` are worktrees of one repo and must not be mirrored twice.
- Never trust a clone's `origin/HEAD` to find the production branch: the local `am-mkt-agents` clone's `origin/HEAD` points at a feature branch. Use `prod_branches()` against the remote refs only (`am-core-services` really uses `master`).
- `CloneRepoSource`: plain `git clone --filter=blob:none --depth` from the remote. This is the fallback and the proof that the provider is swappable: a future third-party store or git cloud is one more class behind this port plus one env value, with no change to the worker.
- Production branch choice: first of `prod_branches()` that exists on the remote; `BadRequestError("no production branch ...")` if none.
- On-demand creation: `has(repo)` is False for a repo never mirrored. The dispatcher (Task 8) then launches `python -m am_dev_agent.mirror --repo <name>` as a Job first and keeps the session `queued` until it succeeds.

- [ ] **Step 1: Write failing contract tests** against local temp git repos (no network), parametrized over `mirror` and `clone`: `test_prepare_checks_out_production_branch_and_sha` (repo with `main`; `base_sha` equals its head), `test_master_is_used_when_main_is_absent`, `test_no_production_branch_raises`, `test_prepare_resume_branch_checks_out_pushed_branch`, `test_refresh_picks_up_new_commit` (commit upstream, `refresh`, `prepare` -> new sha), `test_mirror_prepare_does_not_copy_objects` (mirror only: `<dest>/.git/objects/info/alternates` points at the mirror and `<dest>/.git/objects` is under 5 MB for a 50 MB mirror), `test_token_never_written_to_git_config_or_logs` (caplog and `.git/config` contain no token value), `test_prepared_checkout_survives_upstream_force_push_and_refresh` (prepare, rewrite upstream history, `refresh`, then `git -C dest fsck` exits 0).
- [ ] **Step 2: Run** `pytest tests/contracts/test_repo_source.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the port, both sources, the factory and the refresher CLI (`--all` refreshes every mirror directory; a failing repo is logged and does not stop the others; exit code 0 only if all succeeded).
- [ ] **Step 4: Run** the contract tests and `pytest tests/adapters/test_worktree_naming_reuse.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(repo-source): replaceable repo source with VPS mirror`.

### Task 8: Execution mode, dispatcher port and API-side queue-only start

**Status: ✅ DONE and reviewed** — commits 2bd5cd9, f3187cb (1 fix round).

**Files:**
- Create: `src/am_dev_agent/adapters/dispatch/{port,inprocess,k8s_job,factory}.py`
- Modify: `src/am_dev_agent/adapters/coding/registry.py` (`start_session`, `resume_session`: when `execution_mode() == "remote"` persist `queued`, admit, return without spawning)
- Create: `src/am_dev_agent/features/coordination/dispatch_loop.py`
- Test: `tests/features/test_remote_dispatch.py`

**Interfaces:**
- Produces: `class DispatcherPort(Protocol): def launch(self, session: CodingSession) -> None; def launch_mirror(self, repo: str) -> None`. `K8sJobDispatcher.launch` creates Job `dev-agent-<session_id>` (labels `app=am-dev-agent-worker`, `session=<id>`) running `python -m am_dev_agent.worker.run_session <id>`, `backoffLimit: 0`, `ttlSecondsAfterFinished: 3600`, an `emptyDir` workspace, env copied from the API's config, no secrets inline (Secret refs only).
- `dispatch_loop.run_once(queue, leases, store, dispatcher, repo_source) -> int`: dequeues while capacity allows and `repo_occupant_ok`; if `repo_source.has(repo)` is False it launches the mirror Job (`dispatcher.launch_mirror(repo)`) and leaves the session queued; otherwise acquires the lease, calls `dispatcher.launch`, returns the number launched. Runs on a background thread in the API (interval `DEV_AGENT_DISPATCH_INTERVAL_SEC`, default 2) and is safe to run in several API replicas because dequeue is atomic.

- [ ] **Step 1: Write failing tests** with a `FakeDispatcher`: `test_remote_start_queues_and_does_not_spawn` (status `queued`, runtime never called), `test_dispatch_loop_launches_up_to_global_cap`, `test_dispatch_loop_skips_repo_at_lease_cap`, `test_unmirrored_repo_launches_mirror_job_and_stays_queued`, `test_k8s_job_manifest_has_expected_shape` (name, labels, command, `backoffLimit == 0`, no env value that looks like a token).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** `InProcessDispatcher.launch` runs today's spawn path so `inprocess` behaves as before.
- [ ] **Step 4: Run** `pytest tests/features -v`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat(dispatch): remote execution mode with job dispatcher`.

### Task 9: The detached worker (`run_session`)

**Status: ✅ DONE and reviewed** — commits bc41b4f, 150afb6, f761974, 496ec96 (3 fix rounds).

**Files:**
- Create: `src/am_dev_agent/worker/run_session.py` (entry + orchestration only), `src/am_dev_agent/worker/heartbeat.py`, `src/am_dev_agent/worker/event_spool.py`, `src/am_dev_agent/worker/workspace.py`
- Test: `tests/worker/test_run_session.py`

**Interfaces:**
- Produces: `run_session(session_id: str, *, deps: WorkerDeps) -> int` (exit code 0 done, 10 lost lease, 11 store unavailable, 12 not claimable). `WorkerDeps` bundles store, event log, lease, queue, checkpoints, runtime, worktrees; built by `build_worker_deps()`.
- Flow: claim `queued -> running` (else exit 12); check disk watermark on the workspace; `repo_source.prepare(repo, dest=workspace, branch=session.branch if resuming else None)` then create or reuse the session branch; start `Heartbeat(lease, interval=ttl/3)`, which on each beat also re-reads the session status and stops the CLI if it is `cancelled`; start an autosave timer every `autosave_sec()` that WIP-commits and pushes when the tree is dirty; spawn CLI; refresh `changed_files` through `ChangeTracker` at each checkpoint and patch it onto the session; `EventSpool.append` forwards each event with retry and a 1000-event bound; on checkpoint write checkpoint + WIP commit + push the session branch (no force); on `renew == False` kill the CLI, pause `worker_lost`, exit 10; on spool overflow pause `store_unavailable`, exit 11; on finish store the result and `mark_done`.

- [ ] **Step 1: Write failing tests** with fakes: `test_second_worker_cannot_claim_running_session` (exit 12, runtime.spawn not called), `test_lost_lease_kills_cli_and_pauses` (fake lease `renew` -> False; assert `cli.killed`, status `paused`, `pause_reason == "worker_lost"`, exit 10), `test_event_spool_retries_then_pauses_when_full` (event log raises; 1001st event -> exit 11 and CLI killed), `test_checkpoint_pushes_wip_branch_without_force` (fake git records `push` args, none contain `--force`), `test_autosave_pushes_dirty_tree_on_timer` (fake clock; 2 ticks with dirty tree -> 2 pushes, clean tree -> 0), `test_cancelled_status_stops_cli_within_one_beat`, `test_low_disk_refuses_start` (watermark above free space -> status stays `queued`, exit 12).
- [ ] **Step 2: Run** `pytest tests/worker -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep `run_session.py` to the flow above and put each concern in its own module. Reuse `CodingRuntime`, `pause_session`, `wip_commit` unchanged.
- [ ] **Step 4: Run** `pytest tests/worker tests/adapters -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(worker): detached single-session worker`.

### Task 10: Remote-safe cancel, changes and rebase

**Status: ✅ DONE and reviewed** — commits a7d3ef8, 385d24c, c736fa0 (2 fix rounds).

**Files:**
- Modify: `src/am_dev_agent/adapters/coding/registry.py:689-720` (`cancel_session`), `src/am_dev_agent/adapters/merge/manager.py` (`refresh_changes`, `rebase`, cleanup paths that use `session.worktree_path`)
- Create: `src/am_dev_agent/worker/run_op.py` (one-shot Job: `python -m am_dev_agent.worker.run_op rebase <session_id>`)
- Test: `tests/features/test_remote_ops.py`

**Interfaces:**
- Consumes: `SessionStorePort.patch` (Task 6), `RepoSourcePort.prepare` (Task 7), `DispatcherPort.launch_op(op: str, session_id: str) -> None` (add to the Task 8 port; `InProcessDispatcher.launch_op` runs the op inline).
- In `remote` mode `cancel_session` only patches `status="cancelled"`, releases the lease and queue slot; the worker stops itself (Task 9) and its ephemeral workspace disappears with the pod. It no longer calls `runtime.cancel` or `worktrees.remove`.
- `refresh_changes` in `remote` mode returns the `changed_files` the worker last patched. It does not read a local worktree.
- `rebase` in `remote` mode launches `run_op` as a Job, which `prepare`s the pushed branch, rebases onto the production branch, pushes with `--force-with-lease` to the session's own branch only, and patches the result. Merge itself stays human-only.

- [ ] **Step 1: Write failing tests** with `FakeDispatcher`: `test_remote_cancel_patches_status_and_does_not_touch_local_disk` (runtime and worktree manager fakes record zero calls), `test_remote_refresh_changes_uses_patched_files`, `test_remote_rebase_launches_op_job_once`, `test_rebase_op_never_force_pushes_a_production_branch` (branch `main` or `master` -> raises).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** `inprocess` mode keeps the current code path byte for byte.
- [ ] **Step 4: Run** `pytest tests/features -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(remote): cancel, changes and rebase without local worktree`.

### Task 11: Reaper and automatic resume

**Status: ✅ DONE and reviewed** — commits f494eeb, 8e6e06a, 9aeb173 (2 fix rounds).

**Files:**
- Create: `src/am_dev_agent/features/coordination/reaper.py`
- Modify: `src/am_dev_agent/adapters/coding/registry.py:671-687` (`recover_orphans` delegates to the reaper) and `:600-669` (`resume_session`: in `remote` mode skip the `worktree is gone` check, because the new worker rebuilds the workspace from the pushed branch)
- Test: `tests/features/test_reaper.py`

**Interfaces:**
- Produces: `reap_once(store, leases, registry, *, max_resumes: int) -> list[str]`. For each `running` session whose lease is absent or expired: pause `worker_lost`, then if `resume_count < max_resumes` call `registry.resume_session` (re-queues in `remote` mode); otherwise leave it `paused` and append a `resume_exhausted` event. Runs on the same background thread as the dispatch loop.

- [ ] **Step 1: Write failing tests:** `test_expired_lease_session_is_paused_and_requeued`, `test_resume_cap_leaves_session_paused`, `test_live_lease_session_is_untouched`, `test_remote_resume_does_not_require_local_worktree`, `test_inprocess_dry_run_sessions_are_ignored` (same rule as today's `recover_orphans`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `pytest tests/features/test_reaper.py tests/adapters/test_resume.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(reaper): lease-driven recovery with bounded auto-resume`.

### Task 12: Work item, stage definitions and code-enforced validators

**Status: 🔄 IN PROGRESS**

**Files:**
- Create: `src/am_dev_agent/adapters/workflow/{__init__,model,stages,validators,engine}.py`, `src/am_dev_agent/adapters/work_store/{__init__,port,memory,pg,factory}.py`, `migrations/002_work_items.sql`
- Test: `tests/workflow/test_validators.py`, `tests/workflow/test_engine.py`, `tests/contracts/test_work_store.py`

**Interfaces:**
- Consumes: compare-and-swap on `version` and `ConflictError` (Task 6), the normalized plan and review result envelopes from `adapters/session_policy/output_contract.py`.
- Produces (pure data and functions, no I/O in `validators.py` or `engine.py`):
  ```python
  Stage = Literal["plan", "implement", "test", "review", "pr"]
  @dataclass(frozen=True) class Failure: code: str; message: str
  @dataclass(frozen=True) class Evidence:
      commits_ahead: int; changed_files: tuple[str, ...]; todo_open: tuple[str, ...]
      plan_result: dict | None; review_result: dict | None
      check_exit: int | None; check_configured: bool; pr_url: str | None
  @dataclass(frozen=True) class StageSpec:
      name: Stage; required: bool; max_attempts: int; validate: Callable[[Evidence], list[Failure]]
  @dataclass class StageState:
      status: Literal["pending","running","passed","failed","skipped","blocked"]
      attempts: int; failures: list[Failure]; session_ids: list[str]
      skip_reason: str | None; skipped_by: str | None
  @dataclass class WorkItem:
      id: str; repo: str; slug: str; branch: str; stages: dict[Stage, StageState]
      pr_url: str | None; version: int; created_at: float; updated_at: float
  Action = Launch(stage, failures) | Wait(stage) | Done | Blocked(stage, reason)
  class WorkflowEngine:
      def __init__(self, specs: Sequence[StageSpec]): ...
      def new_item(self, *, repo: str, slug: str, branch: str, optional: frozenset[Stage] = frozenset()) -> WorkItem
      def record(self, item: WorkItem, stage: Stage, evidence: Evidence, *, session_id: str) -> WorkItem
      def next_action(self, item: WorkItem) -> Action
      def skip(self, item: WorkItem, stage: Stage, *, reason: str, by: str) -> WorkItem
        # by == "human" may waive a required stage; anyone may skip an optional one;
        # raises BadRequestError otherwise or when reason is blank
  class WorkItemStorePort(Protocol):
      def get(self, work_id: str) -> WorkItem | None
      def get_by_key(self, repo: str, slug: str) -> WorkItem | None
      def put(self, item: WorkItem) -> WorkItem      # compare-and-swap on version, raises ConflictError when stale
      def list(self, *, limit: int = 50) -> list[WorkItem]
  ```
- Default stages and validators (each returns a list of failures; empty means passed). `plan`: `no_plan_file` when `plan_result` is None, `no_todo` when it lists no task items. `implement`: `no_commits` when `commits_ahead == 0`, `no_changes` when `changed_files` is empty, `todo_open` when `todo_open` is non-empty. `test`: when `check_configured` is False the stage is auto-skipped as optional with reason `no check command configured`; otherwise `check_failed` when `check_exit != 0` (None counts as failed). `review`: `no_review` when `review_result` is None, `blocking_findings` when it lists any blocker. `pr`: `no_pr` when `pr_url` is empty. Required by default: plan, implement, test, review, pr. `max_attempts` default 2.
- `next_action` takes the first stage in pipeline order whose status is not `passed` or `skipped`: `pending` gives Launch; `running` gives Wait; `failed` with attempts below `max_attempts` gives Launch carrying that stage's failures; `failed` with attempts at the cap, or `blocked`, gives Blocked; nothing left gives Done.
- `migrations/002_work_items.sql`: `dev_agent.work_items(id text primary key, repo text, slug text, branch text, version integer not null default 0, data jsonb, created_at double precision, updated_at double precision, unique(repo, slug))`.

- [ ] **Step 1: Write failing tests** with fixed `Evidence` values, one per rule. Validators: `test_plan_fails_without_todo`, `test_implement_fails_with_no_commits_even_if_files_listed`, `test_implement_fails_with_open_todo`, `test_test_stage_auto_skips_without_check_command`, `test_test_stage_fails_on_nonzero_or_missing_exit`, `test_review_fails_with_blocking_findings`, `test_pr_fails_without_url`. Engine: `test_next_action_launches_first_unfinished_stage`, `test_failed_stage_relaunches_with_its_failures`, `test_attempts_exhausted_blocks`, `test_all_passed_is_done`, `test_agent_cannot_skip_required_stage`, `test_human_waiver_of_required_stage_is_recorded_with_reason_and_user`, `test_skip_without_reason_raises`, `test_optional_stage_skip_by_anyone`, `test_record_is_idempotent_for_same_session_id` (recording the same `session_id` twice does not double-count attempts). Store contract over memory and pg: `test_put_get_roundtrip`, `test_get_by_key`, `test_stale_put_raises_conflict`, `test_unique_repo_slug`.
- [ ] **Step 2: Run** `pytest tests/workflow tests/contracts/test_work_store.py -v`. Expected: FAIL (modules missing).
- [ ] **Step 3: Implement** the model, validators and engine as pure code and the stores behind the port.
- [ ] **Step 4: Run** the same command with both test env vars set. Expected: PASS; with them unset the pg cases skip.
- [ ] **Step 5: Commit** `feat(workflow): work item, stages and code-enforced validators`.

### Task 13: Wire the workflow into sessions, the worker and the merge gate

**Status: ⏳ waiting**

**Files:**
- Create: `src/am_dev_agent/adapters/workflow/evidence.py` (collect `Evidence` from a worktree), `src/am_dev_agent/features/work/{__init__,api}.py`
- Modify: `src/am_dev_agent/adapters/coding/registry.py` (`start_session`: get or create the work item for `(repo, slug)` and store `work_id` on the session; on session finish call the engine), `src/am_dev_agent/adapters/coding/base.py` (`work_id: str | None = None` plus serialization), `src/am_dev_agent/worker/run_session.py` (collect evidence at the end of a session, since the worktree lives there), `src/am_dev_agent/adapters/merge/manager.py:175-198` (replace the soft `skip_review_gate` flag by the work item's stage status), `src/am_dev_agent/app.py` (mount the router)
- Test: `tests/workflow/test_evidence.py`, `tests/features/test_work_api.py`, `tests/features/test_workflow_wiring.py`

**Interfaces:**
- Consumes: `WorkflowEngine`, `WorkItemStorePort` (Task 12), `DispatcherPort`, `SessionStorePort.patch` (Tasks 6, 8).
- Produces: `collect_evidence(worktree: Path, *, base_sha: str, slug: str, check_command: str | None) -> Evidence` (runs `git rev-list --count base..HEAD`, `git diff --name-only`, parses open items from `docs/<slug>/TODO.md`, runs the check command with a timeout and records its exit code, reads the normalized plan and review envelopes), and `advance(work_id: str, finished_session_id: str) -> Action`, which records the evidence, asks the engine for `next_action`, and for `Launch` starts a new session for that stage on the same work item (the stage name becomes the session phase; the failures become an addendum to the prompt) when autonomy allows. The plan to implement step still honours the existing `plan: require_approval` gate: the work item waits as `awaiting_approval`.
- API: `GET /api/v1/dev-agent/work/{id}` (stages, attempts, failures, linked session ids, PR URL); `GET /api/v1/dev-agent/work?repo=&slug=`; `POST /api/v1/dev-agent/work/{id}/retrigger` body `{"stage": "..."}` (resets a failed or blocked stage's attempts and launches it); `POST /api/v1/dev-agent/work/{id}/skip` body `{"stage": "...", "reason": "..."}` (`by` comes from the authenticated user; a non-human caller cannot waive a required stage).
- Merge gate: enqueue is allowed only when `test` and `review` are `passed` or `skipped`; the old `skip_review_gate` flag is replaced by a recorded human waiver on the work item.

- [ ] **Step 1: Write failing tests:** `test_collect_evidence_counts_commits_and_open_todos` (temp git repo with two commits, one open and one done TODO line), `test_collect_evidence_records_check_exit_code`, `test_check_command_timeout_counts_as_failed`, `test_finished_session_with_no_commits_relaunches_implement` (fake dispatcher receives a Launch for `implement` whose prompt lists `no_commits`), `test_plan_to_implement_waits_for_approval`, `test_duplicate_finish_launches_once` (calling `advance` twice for the same session id records once and launches once), `test_merge_enqueue_blocked_until_test_and_review_pass`, `test_api_skip_required_stage_as_agent_is_forbidden`, `test_api_retrigger_resets_attempts_and_launches`, `test_session_start_reuses_work_item_for_same_repo_and_slug`.
- [ ] **Step 2: Run** `pytest tests/workflow tests/features -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** `inprocess` mode keeps working: the same `advance` runs when the CLI exits locally.
- [ ] **Step 4: Run** `pytest -q` with both test env vars set. Expected: all PASS.
- [ ] **Step 5: Commit** `feat(workflow): code-enforced phases wired into sessions and merge gate`.

### Task 14: Deploy, docs and cleanup

**Status: ⏳ waiting**

**Files:**
- Modify: `helm/values.yaml`, `helm/values.preprod.yaml`, `helm/vault-mappings.yaml` (add secret paths `postgres` -> `apps/data/preprod/infra/postgres` mapping `DEV_AGENT_PG_URL: url`; `redis` -> `apps/data/preprod/infra/redis` mapping host/port/password to `DEV_AGENT_REDIS_HOST/PORT/PASSWORD`; the existing service path gains `GIT_TOKEN` and the CLI credential keys; worker Jobs get the same env through the dispatcher, `DEV_AGENT_EXECUTION=remote`, `DEV_AGENT_SESSION_STORE=pg`, `DEV_AGENT_EVENT_LOG=pg`, `DEV_AGENT_QUEUE=redis`, `DEV_AGENT_LEASE=redis`)
- Create: `deploy/mirror.yaml` (the fastest option on the single-node Kind VPS: a local PersistentVolume on the node's disk, bound by one PVC; the refresher CronJob every 10 min runs `python -m am_dev_agent.mirror --all` with it read-write; worker Jobs mount it read-only through `readOnly: true` on the volume mount)
- Create: `Dockerfile.worker` (python + git + node, with `claude-code`, `gemini-cli` baked in at pinned versions; entrypoint `python -m am_dev_agent.worker.run_session`; no logins inside the image)
- Create: `deploy/worker-rbac.yaml` (ServiceAccount + Role allowing create/get/list/delete `jobs` and `pods/log` in the app namespace)
- Delete: `deploy/preprod-workspace.yaml` (the 80Gi workspace PVC; the mirror volume replaces it); revert the `/workspace` additions in `deploy/preprod-cli-worker.yaml` (CLI login volume stays until the worker image carries the CLIs)
- Modify: `docs/AI.md`, `README.md`, and the architecture pack `../am-architecture/packs/am-dev-agent` (db and schedulers diagrams)

- [ ] **Step 1:** Render Helm for preprod (`helm template`) and confirm the new env keys appear and no secret value is inline. Expected: no literal URL or password in the output.
- [ ] **Step 2:** Run the full suite with test Postgres and Redis set: `pytest -q`. Expected: all PASS, none skipped.
- [ ] **Step 3:** Manual check in preprod (human step): start a session, `kubectl delete pod` the worker mid-run, confirm the session resumes on a new Job and `GET /sessions/{id}/events` shows one continuous stream with `worker_lost`, `resumed`.
- [ ] **Step 4: Commit** `chore(deploy): shared state and job workers for preprod`.

---

## Self-review

- **Spec coverage:** control plane vs worker (T8, T9), Postgres durable state (T1, T2, T6), Redis lease/queue/live fan-out (T3, T4, T5), git remote as durable code (T8), local-first defaults (Global Constraints, each factory), auto-resume (T11), fast repo access from a replaceable VPS mirror (T7), remote-safe cancel and rebase (T10), feature-level work item with code-enforced phases (T12, T13), deploy (T14).
- **Type consistency:** `EventLogPort.append -> int`; `SessionStorePort.claim` and `patch` (T6) are used in T9, T10 and T11; `RepoLeasePort.renew` (T4) is used in T9 and T11; `SpawnQueuePort` (T5) is used in T8; `RepoSourcePort` (T7) is used in T8, T9 and T10; `DispatcherPort.launch`, `launch_mirror` and `launch_op` (T8, T10) are used in `dispatch_loop` and the registry.
- **Proportion:** fourteen tasks; each is one port or one behavior with its own test.

## Decisions (confirmed by the owner, 2026-12-18)

1. **Reuse the platform Postgres and Redis.** Own schema `dev_agent`, own Redis DB and key prefix (Global Constraints).
2. **CLIs are baked into the worker image; logins and the GitHub token come from Vault** (`apps/data/<env>/services/am-dev-agent`), seeded by the owner from their existing credential store. Workers never read a laptop's `~/.asrax`.
3. **Mirror storage is whatever is fastest:** a local volume on the single-node VPS, mounted read-only by workers. Mirror **all** repos up front.
4. The provider behind `RepoSourcePort` stays replaceable (third-party space or git cloud later).

## Confirmed against GitHub (via `gh`, 2026-12-18)

- Org and base URL: `DEV_AGENT_GIT_BASE_URL=https://github.com/AM-Portfolio`. `AM-Portfolio/am-core-services` resolves to the same repository as the local remote `ssd2658/am-core-services` (same size and default branch), so one org URL works for all. Private repos (`am-mkt-agents`, `am-corp-docs`) are readable with the current token.
- First 10 repos to mirror (the catalog's monorepos, ranked by nested services; `master` for core-services, `main` for the rest): `am-platform`, `am-market`, `am-doc-intelligence`, `am-core-services`, `am-agents`, `am-qa-agents`, `am-mkt-agents`, `am-gateways`, `am-corp-docs`, `am-modern-ui`.
- `am-engage` has 3 catalog services but does not resolve at `AM-Portfolio/am-engage` with this token (not created, renamed, or not visible), so it is skipped.
- The mirror is small: GitHub reports about 90 MB for nine of the ten repos together (the biggest is `am-core-services` at 38 MB). The 50 GB on your laptop is build output and dependencies, which the mirror never holds.
- The worker's `GIT_TOKEN` should be a dedicated token (a machine user or GitHub App), not the personal token behind `gh` today.

## Still open (small; none block Tasks 1-9)

- Full fleet beyond the first 10: list every catalog repo in `DEV_AGENT_MIRROR_REPOS` later; no code change needed.
- Does the platform Postgres role for am-dev-agent have `CREATE` on its database, so `create schema dev_agent` works? If not, a DBA step creates the schema first.
- Claude CLI auth for unattended workers: an API key in Vault, or a long-lived token from `claude setup-token`. Each CLI needs a non-interactive credential; an interactive browser login cannot run in a Job. Antigravity and Gemini need the same check.
- Whether `am-agents-preprod` already has a Redis user or DB number reserved for this service.
