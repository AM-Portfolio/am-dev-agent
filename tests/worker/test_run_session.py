"""Detached single-session worker (run_session), driven with fakes and a fake clock.

The fake CLI stands in for CodingRuntime: it mutates the session object it was given
(like the real pump thread does) and never writes to the store, so these tests also
prove the worker persists the final state itself.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeSet
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.runtime import CodingRuntime, append_event
from am_dev_agent.adapters.git_worktree.manager import WorktreeInfo
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.repo_source.port import PreparedRepo
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.worker.event_spool import EventSpool
from am_dev_agent.worker.run_session import (
    EXIT_DONE,
    EXIT_LOST_LEASE,
    EXIT_NOT_CLAIMABLE,
    EXIT_STORE_UNAVAILABLE,
    WorkerDeps,
    run_session,
)

SID = "code-w1"
REPO = "am-x"
BRANCH = "feature/the-thing"
GIB = 1024**3


# ---------------------------------------------------------------- fakes


class _Timer:
    def __init__(self, clock: "FakeClock", hb) -> None:
        self.hb = hb
        self.next = clock.now + hb.interval
        self.active = True

    def stop(self) -> None:
        self.active = False


class FakeClock:
    """Fake time; the heartbeat 'thread' runs its steps whenever sleep() passes them."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.timers: list[_Timer] = []

    def __call__(self) -> float:
        return self.now

    def schedule(self, hb) -> _Timer:  # WorkerDeps.start_heartbeat
        timer = _Timer(self, hb)
        self.timers.append(timer)
        return timer

    def sleep(self, dt: float) -> None:
        target = self.now + max(dt, 0.001)
        while True:
            due = [t for t in self.timers if t.active and t.next <= target]
            if not due:
                break
            timer = min(due, key=lambda t: t.next)
            self.now = max(self.now, timer.next)
            timer.next = self.now + timer.hb.step()
        self.now = target


class MemEvents:
    """EventLogPort; fail_first raises on the first N appends, fail_always on all."""

    def __init__(self, *, fail_first: int = 0, fail_always: bool = False) -> None:
        self.rows: dict[str, list[dict]] = {}
        self.calls = 0
        self.fail_left = fail_first
        self.fail_always = fail_always

    def append(self, session_id: str, event: dict) -> int:
        self.calls += 1
        if self.fail_always or self.fail_left > 0:
            self.fail_left -= 1
            raise ConnectionError("event log down")
        rows = self.rows.setdefault(session_id, [])
        rows.append(dict(event))
        return len(rows) - 1

    def read(self, session_id: str, *, after: int = 0) -> list[dict]:
        return self.rows.get(session_id, [])[after:]

    def count(self, session_id: str) -> int:
        if self.fail_always:
            raise ConnectionError("event log down")
        return len(self.rows.get(session_id, []))


class MemCheckpoints:
    def __init__(self) -> None:
        self.data: dict[str, dict] = {}

    def write(self, session_id: str, data: dict) -> None:
        self.data[session_id] = dict(data)

    def read(self, session_id: str) -> dict | None:
        return self.data.get(session_id)


class FakeQueue:
    def __init__(self) -> None:
        self.done: list[str] = []
        self.admitted: list[tuple[str, str | None]] = []
        self.renewed: list[str] = []
        self.calls: list[str] = []

    def admit(self, session_id, *, repo=None, priority=0):
        self.calls.append("admit")
        self.admitted.append((session_id, repo))

    def mark_running(self, session_id):
        self.calls.append("mark_running")

    def mark_done(self, session_id):
        self.calls.append("mark_done")
        self.done.append(session_id)

    def renew_running(self, session_id):
        self.renewed.append(session_id)
        return True

    def dequeue_ready(self, *, repo_occupant_ok):
        return None

    def stats(self):
        return {}


class RecordingLease(MemoryRepoLease):
    def __init__(self, *, renew_result: bool | None = None) -> None:
        super().__init__(max_parallel=3)
        self.renew_result = renew_result
        self.log: list[tuple[str, str, str]] = []

    def acquire(self, repo, session_id):
        self.log.append(("acquire", repo, session_id))
        return super().acquire(repo, session_id)

    def renew(self, repo, session_id):
        self.log.append(("renew", repo, session_id))
        if self.renew_result is not None:
            return self.renew_result
        return super().renew(repo, session_id)

    def release(self, repo, session_id):
        self.log.append(("release", repo, session_id))
        super().release(repo, session_id)

    def ops(self, name: str) -> int:
        return sum(1 for op in self.log if op[0] == name)


class FakeGit:
    def __init__(self, *, head: str = BRANCH, git_dir: str = "") -> None:
        self.calls: list[list[str]] = []
        self.head = head
        self.git_dir = git_dir
        self.timeouts: list[float | None] = []

    def run(self, args, *, cwd=None, network=False, input_text=None, log_output=True,
            check=True, timeout=None):
        self.calls.append(list(args))
        if args[:1] == ["push"]:
            self.timeouts.append(timeout)
        if args[:1] == ["symbolic-ref"]:
            return self.head
        if args[:2] == ["rev-parse", "--absolute-git-dir"]:
            return self.git_dir
        return ""

    @property
    def pushes(self) -> list[list[str]]:
        return [c for c in self.calls if c and c[0] == "push"]


class FakeTree:
    """Stands in for checkpoint.wip_commit: a sha while the tree is dirty, else None."""

    def __init__(self, dirty: bool) -> None:
        self.dirty = dirty
        self.messages: list[str] = []

    def commit(self, worktree, message):
        if not self.dirty:
            return None
        self.messages.append(message)
        return f"sha{len(self.messages)}"


class FakeRepoSource:
    """Like the clone source when probe=False (fails on a missing branch, after cloning)."""

    def __init__(self, *, missing_branch: bool = False, delay: float = 0.0,
                 clock: "FakeClock | None" = None) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.missing_branch = missing_branch
        self.delay = delay
        self.clock = clock

    def has(self, repo):
        return True

    def refresh(self, repo):
        return "base0"

    def age_sec(self, repo):
        return 0.0

    def prepare(self, repo, *, dest, branch=None):
        self.calls.append((repo, branch))
        if self.delay and self.clock is not None:
            self.clock.sleep(self.delay)  # a slow clone: longer than the lease TTL
        if branch and self.missing_branch:
            raise BadRequestError(f"branch {branch} is not on the remote")
        Path(dest).mkdir(parents=True, exist_ok=True)
        return PreparedRepo(repo_root=Path(dest), base_branch="main", base_sha="base0")


class ProbingRepoSource(FakeRepoSource):
    """Has branch_exists (ls-remote): a new branch is decided before cloning."""

    def branch_exists(self, repo, branch):
        self.calls.append(("ls-remote", branch))
        return not self.missing_branch


class FakeWorktrees:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[dict] = []

    def create(self, *, repo, session_id, task, slug=None, repo_root=None, base_branch=None):
        self.calls.append({"repo": repo, "slug": slug, "repo_root": repo_root,
                           "base_branch": base_branch})
        path = self.root / repo / "wt-the-thing"
        path.mkdir(parents=True, exist_ok=True)
        return WorktreeInfo(repo=repo, repo_root=str(repo_root), worktree_path=str(path),
                            branch=BRANCH, base_sha="base0", slug="the-thing")


class FakeTracker:
    def __init__(self, files=()) -> None:
        self.files = list(files)

    def scan(self, *, worktree_path, base_sha=None, **_kw):
        return ChangeSet(files=list(self.files))


class _Thread:
    def __init__(self, cli: "FakeCli") -> None:
        self.cli = cli

    def is_alive(self) -> bool:
        return self.cli.alive()

    def join(self, timeout=None) -> None:
        return None


class _Proc:
    """Popen stand-in: poll() follows the fake CLI; terminate/kill reach the group."""

    def __init__(self, cli: "FakeCli") -> None:
        self.cli = cli
        self.pid = 4242

    def poll(self):
        return None if self.cli.alive() else (self.cli.code if self.cli.code is not None else 0)

    def terminate(self) -> None:
        self.cli.terminated_at = self.cli.clock()
        if not self.cli.ignore_term:
            self.cli.cancel(SID)

    def kill(self) -> None:
        if self.cli.alive():
            self.cli.force_killed_at = self.cli.clock()
            self.cli.cancel(SID)


class _Handle:
    def __init__(self, cli: "FakeCli") -> None:
        self.thread = _Thread(cli)
        self.process = _Proc(cli)


class FakeCli:
    """Stands in for CodingRuntime; mutates the spawned session like the pump does."""

    def __init__(self, clock: FakeClock, *, duration: float = 5.0, events: int = 0,
                 result: dict | None = None, ignore_term: bool = False) -> None:
        self.clock = clock
        self.ignore_term = ignore_term
        self.terminated_at: float | None = None
        self.force_killed_at: float | None = None
        self.code: int | None = None
        self.env_filter = None
        self.new_process_group = False
        self.duration = duration
        self.events = events
        self.result = result
        self.spawned: list[dict] = []
        self.killed = False
        self.killed_at: float | None = None
        self.done = False
        self.session: CodingSession | None = None
        self.started = 0.0
        self.on_ask = None
        self.on_exit = "registry-callback"  # the worker must clear this

    def can_spawn(self, backend):
        return True

    def spawn(self, session, *, prompt=None, resume_id=None):
        self.spawned.append({"prompt": prompt, "resume_id": resume_id})
        self.session = session
        self.started = self.clock()
        session.status = "running"
        session.logs.append("spawned fake")
        for i in range(self.events):
            append_event(session.id, {"type": "stdout", "line": f"l{i}"})
        return _Handle(self)

    def tick(self) -> None:  # hook for subclasses
        return None

    def alive(self) -> bool:
        if self.session is None or self.done:
            return False
        self.tick()
        if self.killed:
            self._end(-15)
            return False
        if self.clock() >= self.started + self.duration:
            self._end(0)
            return False
        return True

    def _end(self, code: int) -> None:
        self.done = True
        self.code = code
        s = self.session
        s.logs.append(f"spawn exited code={code}")
        if s.status == "running":
            s.status = "coding_done" if code == 0 else "failed"
            if code:
                s.error = f"exit_{code}"
        if code == 0 and self.result is not None:
            s.result = dict(self.result)

    def is_alive(self, session_id):
        return self.alive()

    def cancel(self, session_id):
        if not self.killed:
            self.killed = True
            self.killed_at = self.clock()


# ---------------------------------------------------------------- helpers


class _Ran:
    def is_alive(self) -> bool:
        return False


def run_now(fn):
    """Synchronous stand-in for the heartbeat's background status reader."""
    fn()
    return _Ran()


def queued_session(**kw) -> CodingSession:
    now = time.time()
    base = dict(id=SID, backend="codex", task="add the thing", status="queued",
                requester="t", created_at=now, updated_at=now, repo=REPO,
                slug="the-thing", branch=BRANCH)
    base.update(kw)
    return CodingSession(**base)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    yield
    from am_dev_agent.adapters.coding.checkpoint import configure_checkpoint_store
    from am_dev_agent.adapters.coding.runtime import configure_event_log

    configure_event_log(None)
    configure_checkpoint_store(None)


@pytest.fixture
def clock():
    return FakeClock()


def make_deps(tmp_path: Path, clock: FakeClock, *, session: CodingSession | None = None,
              store=None, **over) -> WorkerDeps:
    store = store if store is not None else MemorySessionStore()
    store.put(session or queued_session())
    values = dict(
        store=store,
        events=MemEvents(),
        lease=RecordingLease(),
        queue=FakeQueue(),
        checkpoints=MemCheckpoints(),
        runtime=FakeCli(clock),
        worktrees=FakeWorktrees(tmp_path / "ws"),
        repo_source=FakeRepoSource(),
        tracker=FakeTracker(),
        git=FakeGit(),
        workspace_root=tmp_path / "ws",
        lease_ttl_sec=60.0,
        autosave_sec=120.0,
        min_free_gb=1.0,
        tick_sec=1.0,
        clock=clock,
        sleep=clock.sleep,
        disk_free_bytes=lambda _p: 100 * GIB,
        wip_commit=FakeTree(dirty=False).commit,
        start_heartbeat=clock.schedule,
        terminate_tree=lambda p: p.terminate(),
        kill_tree=lambda p: p.kill(),
        kill_grace_sec=10.0,
        pump_grace_sec=1.0,
        status_reader=run_now,
    )
    values.update(over)
    return WorkerDeps(**values)


# ---------------------------------------------------------------- brief tests


def test_second_worker_cannot_claim_running_session(tmp_path, clock):
    deps = make_deps(tmp_path, clock, session=queued_session(status="running"))
    assert run_session(SID, deps=deps) == EXIT_NOT_CLAIMABLE
    assert deps.runtime.spawned == []
    # the running session's queue slot belongs to the other worker: left alone
    assert deps.queue.done == [] and deps.queue.admitted == []
    assert deps.store.get(SID).status == "running"


def test_lost_lease_kills_cli_and_pauses(tmp_path, clock):
    # Ruling: after a lost lease the worker writes nothing shared (the reaper pauses
    # worker_lost); it only kills the CLI and pushes its own branch.
    deps = make_deps(tmp_path, clock, lease=RecordingLease(renew_result=False),
                     runtime=FakeCli(clock, duration=500),
                     wip_commit=FakeTree(dirty=True).commit)
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    assert deps.runtime.killed
    assert deps.git.pushes, "best-effort push of the session branch"
    stored = deps.store.get(SID)
    assert stored.status == "running" and stored.pause_reason is None
    assert "spawn exited code=-15" not in stored.logs
    assert deps.checkpoints.data == {}
    assert deps.queue.done == []
    assert deps.lease.ops("release") == 0  # not ours any more


def test_event_spool_retries_then_pauses_when_full(tmp_path, clock):
    events = MemEvents(fail_always=True)
    deps = make_deps(tmp_path, clock, events=events,
                     runtime=FakeCli(clock, duration=500, events=1001))
    assert run_session(SID, deps=deps) == EXIT_STORE_UNAVAILABLE
    assert deps.runtime.killed
    assert events.calls > 1000  # every buffered event was retried at least once
    stored = deps.store.get(SID)
    assert stored.status == "paused"
    assert stored.pause_reason == "store_unavailable"
    assert deps.queue.done == [SID]


@pytest.mark.parametrize("path", ["finish", "lost_lease"])
def test_checkpoint_pushes_wip_branch_without_force(tmp_path, clock, path):
    over = {"wip_commit": FakeTree(dirty=True).commit}
    if path == "lost_lease":
        over |= {"lease": RecordingLease(renew_result=False),
                 "runtime": FakeCli(clock, duration=500)}
    deps = make_deps(tmp_path, clock, **over)
    run_session(SID, deps=deps)
    pushes = deps.git.pushes
    assert pushes, "the session branch must be pushed at a checkpoint"
    for args in pushes:
        assert f"HEAD:refs/heads/{BRANCH}" in args
        assert not any(a.startswith("+") for a in args)
        assert not any(a in {"-f", "--force", "--force-with-lease", "--mirror"} or
                       a.startswith("--force") for a in args)


@pytest.mark.parametrize("dirty,autosaves,pushes", [(True, 2, 3), (False, 0, 0)])
def test_autosave_pushes_dirty_tree_on_timer(tmp_path, clock, dirty, autosaves, pushes):
    tree = FakeTree(dirty=dirty)
    deps = make_deps(tmp_path, clock, wip_commit=tree.commit,
                     runtime=FakeCli(clock, duration=250))  # autosave at 120 and 240
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert sum("autosave" in m for m in tree.messages) == autosaves
    assert len(deps.git.pushes) == pushes  # autosaves + the final save when dirty


class CancelledMidRun(FakeCli):
    def __init__(self, clock, store, at: float) -> None:
        super().__init__(clock, duration=500)
        self.store = store
        self.at = at
        self.cancelled_at: float | None = None

    def tick(self) -> None:
        if self.cancelled_at is None and self.clock() >= self.started + self.at:
            self.cancelled_at = self.clock()
            self.store.patch(SID, {"status": "cancelled"}, append_logs=["cancelled by operator"])


def test_cancelled_status_stops_cli_within_one_beat(tmp_path, clock):
    store = MemorySessionStore()
    cli = CancelledMidRun(clock, store, at=30)
    deps = make_deps(tmp_path, clock, store=store, runtime=cli)
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert cli.killed
    interval = deps.lease_ttl_sec / 3
    assert cli.killed_at - cli.cancelled_at <= interval + deps.tick_sec
    assert store.get(SID).status == "cancelled"  # the worker's own exit never overwrites it
    assert deps.queue.done == [SID]


def test_low_disk_refuses_start(tmp_path, clock):
    deps = make_deps(tmp_path, clock, min_free_gb=5.0, disk_free_bytes=lambda _p: 1 * GIB)
    assert run_session(SID, deps=deps) == EXIT_NOT_CLAIMABLE
    assert deps.store.get(SID).status == "queued"
    assert deps.runtime.spawned == []
    # slot freed, then re-admitted so the session is retried (not stranded queued)
    assert deps.queue.calls[-2:] == ["mark_done", "admit"]
    assert deps.queue.admitted == [(SID, REPO)]
    assert deps.lease.occupants(REPO) == []


# ---------------------------------------------------------------- carry-forward tests


def test_worker_acquires_lease_and_heartbeats_lease_and_queue(tmp_path, clock):
    # The dispatcher's 60s lease may have expired: the worker takes its own at start.
    deps = make_deps(tmp_path, clock, runtime=FakeCli(clock, duration=70))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.lease.log[0] == ("acquire", REPO, SID)
    assert deps.lease.ops("renew") >= 3  # beats at 20, 40, 60
    assert len(deps.queue.renewed) >= 3
    assert deps.lease.log[-1] == ("release", REPO, SID)
    assert deps.lease.occupants(REPO) == []
    assert deps.queue.done == [SID]
    assert deps.runtime.on_exit is None  # the registry put() callback is not used


@pytest.fixture(params=["memory", "pg"])
def any_store(request):
    if request.param == "memory":
        return MemorySessionStore()
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.session_store.pg import PgSessionStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgSessionStore(pool)


def test_final_status_result_and_changed_files_land_in_store(tmp_path, clock, any_store):
    result = {"kind": "code", "slug": "the-thing", "summary": "done"}
    deps = make_deps(tmp_path, clock, store=any_store,
                     runtime=FakeCli(clock, duration=5, result=result),
                     tracker=FakeTracker(["src/a.py", "src/b.py"]))
    assert run_session(SID, deps=deps) == EXIT_DONE
    stored = any_store.get(SID)
    assert stored.status == "coding_done"
    assert stored.result == result
    assert stored.changed_files == ["src/a.py", "src/b.py"]
    assert stored.worktree_path and stored.branch == BRANCH and stored.base_sha == "base0"
    assert "spawn exited code=0" in stored.logs


def test_resume_rebuilds_handoff_from_checkpoint(tmp_path, clock):
    session = queued_session(resume_count=1, vendor_session_id="v-1")
    checkpoints = MemCheckpoints()
    checkpoints.write(SID, {"reason": "limit_hit", "backend": "codex",
                            "todoDone": ["schema"], "todoOpen": ["add endpoint"]})
    deps = make_deps(tmp_path, clock, session=session, checkpoints=checkpoints)
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.repo_source.calls == [(REPO, BRANCH)]  # resumes from the pushed branch
    spawn = deps.runtime.spawned[0]
    assert spawn["resume_id"] is None  # no vendor state in a fresh pod
    assert "Continue where you stopped" in spawn["prompt"]
    assert "add endpoint" in spawn["prompt"] and "schema" in spawn["prompt"]


def test_resume_without_pushed_branch_starts_from_prod(tmp_path, clock):
    # a source without branch_exists: falls back after the failed prepare
    deps = make_deps(tmp_path, clock, session=queued_session(resume_count=1),
                     repo_source=FakeRepoSource(missing_branch=True))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.repo_source.calls == [(REPO, BRANCH), (REPO, None)]


def test_new_branch_is_checked_with_ls_remote_and_cloned_once(tmp_path, clock):
    deps = make_deps(tmp_path, clock, repo_source=ProbingRepoSource(missing_branch=True))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.repo_source.calls == [("ls-remote", BRANCH), (REPO, None)]


def test_pushed_branch_is_cloned_once(tmp_path, clock):
    deps = make_deps(tmp_path, clock, repo_source=ProbingRepoSource(missing_branch=False))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.repo_source.calls == [("ls-remote", BRANCH), (REPO, BRANCH)]


def test_fresh_session_prepares_prod_branch_and_attaches_worktree(tmp_path, clock):
    # The session branch is used when pushed (a later session on the same work);
    # a brand-new branch is not on the remote yet, so the checkout starts from prod.
    deps = make_deps(tmp_path, clock, repo_source=FakeRepoSource(missing_branch=True))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.repo_source.calls == [(REPO, BRANCH), (REPO, None)]
    call = deps.worktrees.calls[0]
    assert call["slug"] == "the-thing" and call["base_branch"] == "main"
    assert deps.runtime.spawned[0]["prompt"] is None  # the task itself


class FlakyStore(MemorySessionStore):
    def __init__(self) -> None:
        super().__init__()
        self.down = False

    def patch(self, *a, **kw):
        if self.down:
            raise ConnectionError("pg down")
        return super().patch(*a, **kw)

    def get(self, session_id):
        if self.down:
            raise ConnectionError("pg down")
        return super().get(session_id)


class StoreDiesMidRun(FakeCli):
    def __init__(self, clock, store) -> None:
        super().__init__(clock, duration=5)
        self.store = store

    def tick(self) -> None:
        self.store.down = True


def test_store_unavailable_at_finish_exits_11_and_frees_slot(tmp_path, clock):
    store = FlakyStore()
    deps = make_deps(tmp_path, clock, store=store, runtime=StoreDiesMidRun(clock, store))
    assert run_session(SID, deps=deps) == EXIT_STORE_UNAVAILABLE
    assert deps.queue.done == [SID]


def test_store_unavailable_at_claim_exits_11(tmp_path, clock):
    store = FlakyStore()
    deps = make_deps(tmp_path, clock, store=store)
    store.down = True
    assert run_session(SID, deps=deps) == EXIT_STORE_UNAVAILABLE
    assert deps.runtime.spawned == []
    # the claim may have succeeded for another worker: never free a slot blind
    assert deps.queue.done == []


def test_lease_full_at_start_requeues(tmp_path, clock):
    lease = RecordingLease()
    lease.max_parallel = 1
    lease.acquire(REPO, "code-other")
    deps = make_deps(tmp_path, clock, lease=lease)
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    assert deps.runtime.spawned == []
    assert deps.store.get(SID).status == "queued"
    assert deps.queue.calls[-2:] == ["mark_done", "admit"]


# ---------------------------------------------------------------- event spool unit


def test_event_spool_retries_a_transient_failure():
    events = MemEvents(fail_first=2)
    spool = EventSpool(events, max_pending=1000, sleep=lambda _s: None)
    assert spool.append(SID, {"type": "x"}) == 0
    assert events.calls == 3 and not spool.overflowed
    assert [e["type"] for e in events.rows[SID]] == ["x"]


def test_event_spool_keeps_order_across_an_outage_and_bounds_at_1000():
    events = MemEvents(fail_first=10**6)
    spool = EventSpool(events, max_pending=1000, sleep=lambda _s: None)
    for i in range(1000):
        spool.append(SID, {"type": "e", "i": i})
    assert not spool.overflowed and spool.pending == 1000
    events.fail_left = 0  # back up: the next append flushes everything, in order
    spool.append(SID, {"type": "e", "i": 1000})
    assert [e["i"] for e in events.rows[SID]] == list(range(1001))
    assert spool.pending == 0
    events.fail_always = True
    for i in range(1001):
        spool.append(SID, {"type": "e"})
    assert spool.overflowed


# ---------------------------------------------------------------- entry point


def test_op_argument_points_at_run_op(capsys):
    from am_dev_agent.worker.run_session import main

    assert main([SID, "--op", "merge"]) == 2
    assert "am_dev_agent.worker.run_op" in capsys.readouterr().err


def test_build_worker_deps_ignores_remote_execution_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path / "ws"))
    import am_dev_agent.adapters.dispatch.remote_config as remote_config

    def _boom(*_a, **_k):
        raise AssertionError("worker must not run API startup checks")

    monkeypatch.setattr(remote_config, "check_remote_config", _boom)
    from am_dev_agent.worker.run_session import build_worker_deps

    deps = build_worker_deps()
    assert deps.runtime.on_exit is None
    assert deps.workspace_root == (tmp_path / "ws").resolve()
    assert callable(deps.runtime.on_ask)  # asks still reach the store


# ---------------------------------------------------------------- real git + real runtime


def _git(cwd: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout.strip()


def test_real_runtime_commits_and_pushes_session_branch(tmp_path, monkeypatch):
    import os

    from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
    from am_dev_agent.adapters.coding.checkpoint import wip_commit
    from am_dev_agent.adapters.coding.runtime import CodingRuntime
    from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
    from am_dev_agent.adapters.repo_source.clone import CloneRepoSource
    from am_dev_agent.adapters.repo_source.gitcmd import GitRunner

    remotes = tmp_path / "remotes"
    bare = remotes / f"{REPO}.git"
    bare.mkdir(parents=True)
    _git(bare, "init", "-q", "--bare", "-b", "main")
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text("hi\n", encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    _git(seed, "push", "-q", str(bare), "main")

    stub = tmp_path / ("cli.cmd" if os.name == "nt" else "cli.sh")
    if os.name == "nt":
        stub.write_text("@echo off\necho made> made.txt\necho working\n", encoding="utf-8")
    else:
        stub.write_text("#!/bin/sh\necho made > made.txt\necho working\n", encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))

    ws = tmp_path / "ws"
    git = GitRunner()
    deps = make_deps(
        tmp_path, FakeClock(),
        runtime=CodingRuntime(),
        repo_source=CloneRepoSource(base_url=remotes.as_uri(), prod_branches=["main"], git=git),
        worktrees=GitWorktreeManager(root=ws, enabled=True, base_branch="main"),
        tracker=ChangeTracker(),
        git=git,
        workspace_root=ws,
        tick_sec=0.05,
        wip_commit=wip_commit,
    )
    _real_time(deps)
    assert run_session(SID, deps=deps) == EXIT_DONE
    stored = deps.store.get(SID)
    assert stored.status == "coding_done", stored.logs[-5:]
    assert stored.changed_files == ["made.txt"]
    pushed = _git(bare, "ls-tree", "--name-only", f"refs/heads/{BRANCH}")
    assert "made.txt" in pushed.split()
    assert _git(bare, "rev-parse", "main") == _git(bare, "rev-parse", f"{BRANCH}~1")


def _real_time(deps: WorkerDeps) -> None:
    from am_dev_agent.adapters.coding import proc_group
    from am_dev_agent.worker.heartbeat import start_thread

    deps.clock, deps.sleep = time.monotonic, time.sleep
    deps.start_heartbeat = start_thread
    deps.terminate_tree, deps.kill_tree = proc_group.terminate_tree, proc_group.kill_tree


# ---------------------------------------------------------------- review round 1


class ExpiringLease(RecordingLease):
    """Memory lease with a TTL on the fake clock, like the Redis one."""

    def __init__(self, clock: FakeClock, ttl: float) -> None:
        super().__init__()
        self.clock, self.ttl = clock, ttl
        self.expires: dict[str, float] = {}

    def acquire(self, repo, session_id):
        rec = super().acquire(repo, session_id)
        self.expires[session_id] = self.clock() + self.ttl
        return rec

    def renew(self, repo, session_id):
        self.log.append(("renew", repo, session_id))
        if self.clock() > self.expires.get(session_id, 0):
            return False
        self.expires[session_id] = self.clock() + self.ttl
        return True


def test_slow_prepare_keeps_the_lease(tmp_path, clock):
    lease = ExpiringLease(clock, ttl=60)
    deps = make_deps(tmp_path, clock, lease=lease,
                     repo_source=FakeRepoSource(delay=200, clock=clock),
                     runtime=FakeCli(clock, duration=30))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert lease.ops("renew") >= 9  # beats every 20s during the 200s clone
    assert not deps.runtime.killed
    assert deps.store.get(SID).status == "coding_done"


class TakenOver(FakeCli):
    """At t+10 the lease is gone and a new worker owns the session."""

    def __init__(self, clock, store, lease, checkpoints) -> None:
        super().__init__(clock, duration=500)
        self.store, self.lease, self.cps = store, lease, checkpoints
        self.taken = False

    def tick(self) -> None:
        if not self.taken and self.clock() >= self.started + 10:
            self.taken = True
            self.lease.renew_result = False
            self.store.patch(SID, {"result": {"owner": "new"}}, append_logs=["new owner runs"])
            self.cps.write(SID, {"owner": "new"})


def test_stale_worker_leaves_new_owner_untouched(tmp_path, clock):
    store, lease, cps = MemorySessionStore(), RecordingLease(), MemCheckpoints()
    events = MemEvents()
    cli = TakenOver(clock, store, lease, cps)
    deps = make_deps(tmp_path, clock, store=store, lease=lease, checkpoints=cps,
                     runtime=cli, events=events, wip_commit=FakeTree(dirty=True).commit)
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    stored = store.get(SID)
    assert stored.status == "running" and stored.result == {"owner": "new"}
    assert stored.logs[-1] == "new owner runs"
    assert cps.data[SID] == {"owner": "new"}
    assert deps.queue.done == [] and lease.ops("release") == 0
    assert cli.killed
    assert not any(e.get("type") in {"worker_lost", "paused"} for e in events.rows.get(SID, []))


def test_cli_ignoring_terminate_is_killed_after_grace(tmp_path, clock):
    store = MemorySessionStore()
    cli = CancelledMidRun(clock, store, at=30)
    cli.ignore_term = True
    deps = make_deps(tmp_path, clock, store=store, runtime=cli, kill_grace_sec=10.0)
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert cli.force_killed_at is not None
    assert cli.force_killed_at - cli.terminated_at >= 10.0


def test_autosave_skipped_off_branch_or_mid_merge(tmp_path, clock):
    gd = tmp_path / "gitdir"
    gd.mkdir()
    (gd / "MERGE_HEAD").write_text("x", encoding="utf-8")
    for git in (FakeGit(head="main"), FakeGit(git_dir=str(gd))):
        tree = FakeTree(dirty=True)
        deps = make_deps(tmp_path / str(id(git)), clock, git=git, wip_commit=tree.commit,
                         runtime=FakeCli(clock, duration=250))
        assert run_session(SID, deps=deps) == EXIT_DONE
        assert not any("autosave" in m for m in tree.messages)


def test_push_timeout_below_half_ttl(tmp_path, clock):
    for ttl in (60.0, 5.0):
        deps = make_deps(tmp_path / str(int(ttl)), clock, lease_ttl_sec=ttl,
                         wip_commit=FakeTree(dirty=True).commit)
        run_session(SID, deps=deps)
        assert deps.git.timeouts and all(0 < t < ttl / 2 for t in deps.git.timeouts)


class AlwaysConflict(MemorySessionStore):
    def __init__(self) -> None:
        super().__init__()
        self.conflict = False

    def patch(self, *a, **kw):
        if self.conflict:
            from am_dev_agent.shared.errors import ConflictError

            raise ConflictError("status keeps moving")
        return super().patch(*a, **kw)


class ConflictsMidRun(FakeCli):
    def __init__(self, clock, store) -> None:
        super().__init__(clock, duration=5)
        self.store = store

    def tick(self) -> None:
        self.store.conflict = True


def test_giving_up_on_conflicts_is_not_success(tmp_path, clock):
    store = AlwaysConflict()
    deps = make_deps(tmp_path, clock, store=store, runtime=ConflictsMidRun(clock, store))
    assert run_session(SID, deps=deps) == EXIT_STORE_UNAVAILABLE


def test_worker_sets_cli_env_scrub_and_process_group(tmp_path, clock):
    from am_dev_agent.worker.cli_env import scrub_cli_env

    deps = make_deps(tmp_path, clock)
    run_session(SID, deps=deps)
    assert deps.runtime.env_filter is scrub_cli_env
    assert deps.runtime.new_process_group is True


# ---------------------------------------------------------------- heartbeat unit


def _hb(lease, clock, ttl=60.0, reader=run_now, store=None):
    from am_dev_agent.worker.heartbeat import Heartbeat

    if store is None:
        store = MemorySessionStore()
        store.put(queued_session(status="running"))
    return Heartbeat(lease=lease, queue=FakeQueue(), store=store, repo=REPO,
                     session_id=SID, ttl=ttl, clock=clock, reader=reader)


class BlipLease:
    def __init__(self, answers) -> None:
        self.answers = list(answers)

    def renew(self, repo, sid):
        a = self.answers.pop(0) if self.answers else True
        if isinstance(a, Exception):
            raise a
        return a


def test_heartbeat_survives_a_single_renew_blip(clock):
    hb = _hb(BlipLease([False, True]), clock)
    clock.schedule(hb)
    clock.sleep(100)
    assert not hb.lost.is_set()


def test_heartbeat_declares_loss_only_after_two_thirds_of_ttl(clock):
    hb = _hb(BlipLease([ConnectionError("redis")] + [False] * 1000), clock)
    start = clock()
    clock.schedule(hb)
    while not hb.lost.is_set() and clock() < start + 200:
        clock.sleep(1)
    assert hb.lost.is_set()
    assert clock() - start >= 40  # 2/3 of 60s with no successful renew


def test_heartbeat_thread_keeps_beating_through_exceptions():
    from am_dev_agent.worker.heartbeat import start_thread

    class Counting:
        n = 0

        def renew(self, repo, sid):
            Counting.n += 1
            if Counting.n % 2:
                raise ConnectionError("blip")
            return True

    hb = _hb(Counting(), time.monotonic, ttl=0.3)
    t = start_thread(hb)
    time.sleep(0.6)  # main thread blocked: the beat goes on regardless
    t.stop()
    assert Counting.n >= 4 and not hb.lost.is_set()


# ---------------------------------------------------------------- process group (host OS)


def test_stop_tree_escalates_to_kill_after_grace(clock):
    from am_dev_agent.adapters.coding.proc_group import stop_tree

    cli = FakeCli(clock, duration=1000, ignore_term=True)
    cli.spawn(queued_session(status="running"))
    proc = _Proc(cli)
    assert stop_tree(proc, grace=7, clock=clock, sleep=clock.sleep,
                     terminate=lambda p: p.terminate(), kill=lambda p: p.kill())
    assert cli.force_killed_at - cli.terminated_at >= 7


def _pid_alive(pid: int) -> bool:
    import os
    import subprocess

    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie still answers kill(0)
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        return True


def _wait_for(path: Path, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file() and path.read_text(encoding="utf-8").strip():
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.05)
    raise AssertionError(f"{path} not written")


def test_kill_tree_kills_child_and_grandchild(tmp_path):
    import subprocess
    import sys

    from am_dev_agent.adapters.coding.proc_group import kill_tree, popen_group_kwargs

    pidfile = tmp_path / "gc.pid"
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open(r'{pidfile}', 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", script], **popen_group_kwargs())
    gc = int(_wait_for(pidfile))
    kill_tree(proc)
    proc.wait(timeout=10)
    deadline = time.monotonic() + 10
    while _pid_alive(gc) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _pid_alive(gc)


@pytest.mark.skipif(__import__("os").name == "nt", reason="SIGTERM cannot be ignored on Windows")
def test_real_child_ignoring_sigterm_is_killed_after_grace():
    import signal
    import subprocess
    import sys

    from am_dev_agent.adapters.coding.proc_group import popen_group_kwargs, stop_tree

    code = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)\n"
    proc = subprocess.Popen([sys.executable, "-c", code], **popen_group_kwargs())
    time.sleep(0.5)
    start = time.monotonic()
    assert stop_tree(proc, grace=1.0, clock=time.monotonic, sleep=time.sleep)
    assert time.monotonic() - start >= 1.0
    assert proc.returncode == -signal.SIGKILL


def test_grandchild_holding_the_pipe_does_not_keep_worker_alive(tmp_path, monkeypatch):
    import os
    import sys

    from am_dev_agent.adapters.coding.runtime import CodingRuntime

    pidfile = tmp_path / "gc.pid"
    gc_py = tmp_path / "gc.py"
    gc_py.write_text(
        "import os, time\n"
        f"open(r'{pidfile}', 'w').write(str(os.getpid()))\n"
        "print('grandchild up', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        stub = tmp_path / "cli.cmd"
        stub.write_text(f'@echo off\nstart "" /b "{sys.executable}" "{gc_py}"\necho cli done\n',
                        encoding="utf-8")
    else:
        stub = tmp_path / "cli.sh"
        stub.write_text(f'#!/bin/sh\n"{sys.executable}" "{gc_py}" &\necho cli done\n',
                        encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    deps = make_deps(tmp_path, FakeClock(), session=queued_session(repo=None, branch=None),
                     runtime=CodingRuntime(), tick_sec=0.05, pump_grace_sec=1.0,
                     kill_grace_sec=2.0)
    _real_time(deps)
    start = time.monotonic()
    try:
        assert run_session(SID, deps=deps) == EXIT_DONE
        assert time.monotonic() - start < 15
        assert deps.store.get(SID).status == "coding_done"
    finally:
        if pidfile.is_file():
            gc = int(pidfile.read_text(encoding="utf-8").strip() or 0)
            if gc and _pid_alive(gc):
                if os.name == "nt":
                    __import__("subprocess").run(["taskkill", "/F", "/PID", str(gc)],
                                                 capture_output=True)
                else:
                    os.kill(gc, 9)


# ---------------------------------------------------------------- credentials


def test_cli_env_has_no_worker_credentials(monkeypatch, tmp_path):
    import am_dev_agent.adapters.coding.runtime as rt
    from am_dev_agent.worker.cli_env import scrub_cli_env

    secrets = {
        "DEV_AGENT_PG_URL": "postgresql://u:p@h/db", "DEV_AGENT_REDIS_URL": "redis://:p@h",
        "DEV_AGENT_REDIS_PASSWORD": "p", "GIT_TOKEN": "tok", "VAULT_TOKEN": "v",
        "VAULT_ADDR": "https://vault", "GH_TOKEN": "g",
    }
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "cli-login-stays")
    stub = tmp_path / "codex-stub"
    stub.write_text("", encoding="utf-8")
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    seen: dict = {}

    class _P:
        pid = 1
        stdout = iter(())

        def wait(self):
            return 0

        def poll(self):
            return 0

    def fake_popen(cmd, **kw):
        seen.update(kw)
        return _P()

    monkeypatch.setattr(rt.subprocess, "Popen", fake_popen)
    runtime = rt.CodingRuntime(env_filter=scrub_cli_env, new_process_group=True)
    handle = runtime.spawn(queued_session(worktree_path=str(tmp_path)))
    handle.thread.join(timeout=5)
    env = seen["env"]
    assert not set(secrets) & set(env)
    assert env["ANTHROPIC_API_KEY"] == "cli-login-stays"
    assert env["DEV_AGENT_SESSION_ID"] == SID and "PATH" in {k.upper() for k in env}
    assert ("start_new_session" in seen) or ("creationflags" in seen)


def test_git_runner_holds_the_token_and_gives_it_only_to_network_calls(monkeypatch, tmp_path):
    import am_dev_agent.adapters.repo_source.gitcmd as gc

    monkeypatch.setenv("GIT_TOKEN", "tok-at-start")
    runner = gc.GitRunner()
    monkeypatch.delenv("GIT_TOKEN")  # the worker scrubs it; pushes must still work
    envs: list[dict] = []

    class _R:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(cmd, **kw):
        envs.append(kw["env"])
        return _R()

    monkeypatch.setattr(gc.subprocess, "run", fake_run)
    try:
        runner.run(["push", "origin", "HEAD:refs/heads/x"], cwd=tmp_path, network=True)
        runner.run(["status"], cwd=tmp_path)
    finally:
        runner.close()
    assert envs[0]["GIT_TOKEN"] == "tok-at-start" and "GIT_ASKPASS" in envs[0]
    assert "GIT_TOKEN" not in envs[1]


# ---------------------------------------------------------------- signals


class SignalledMidRun(FakeCli):
    def __init__(self, clock, stop, signum, *, ignore_term=False) -> None:
        super().__init__(clock, duration=500, ignore_term=ignore_term)
        self.stop, self.signum = stop, signum
        self.sent_at: float | None = None

    def tick(self) -> None:
        if self.sent_at is None and self.clock() >= self.started + 15:
            self.sent_at = self.clock()
            self.stop.request(self.signum)


@pytest.mark.parametrize("signame,code", [("SIGTERM", 143), ("SIGINT", 130)])
def test_signal_stops_gracefully_and_pauses_worker_terminated(tmp_path, clock, signame, code):
    import signal

    from am_dev_agent.worker.run_session import StopSignal

    stop = StopSignal()
    cli = SignalledMidRun(clock, stop, getattr(signal, signame))
    deps = make_deps(tmp_path, clock, runtime=cli, stop_signal=stop,
                     wip_commit=FakeTree(dirty=True).commit)
    assert run_session(SID, deps=deps) == code
    stored = deps.store.get(SID)
    assert stored.status == "paused" and stored.pause_reason == "worker_terminated"
    assert cli.killed and deps.git.pushes
    assert deps.queue.done == [SID] and deps.lease.log[-1] == ("release", REPO, SID)


def test_signal_stop_is_bounded_even_when_cli_ignores_terminate(tmp_path, clock):
    import signal

    from am_dev_agent.worker.run_session import StopSignal

    stop = StopSignal()
    cli = SignalledMidRun(clock, stop, signal.SIGTERM, ignore_term=True)
    deps = make_deps(tmp_path, clock, runtime=cli, stop_signal=stop, stop_grace_sec=6.0,
                     kill_grace_sec=10.0)
    assert run_session(SID, deps=deps) == 143
    assert clock() - cli.sent_at < 6.0


def test_signal_handler_requests_stop_and_arms_watchdog():
    import signal

    from am_dev_agent.worker.run_session import StopSignal, make_signal_handler

    armed: list = []

    class _Timer:
        def __init__(self, delay, fn, args=()):
            armed.append((delay, fn, args))
            self.daemon = False

        def start(self):
            armed.append("started")

    stop = StopSignal()
    handler = make_signal_handler(stop, grace=20, hard_exit=lambda c: None, timer=_Timer)
    handler(signal.SIGTERM, None)
    handler(signal.SIGTERM, None)  # a second signal does not arm a second watchdog
    assert stop.requested and stop.exit_code() == 143
    assert armed[0][0] == 20 and armed[0][2] == (143,) and armed.count("started") == 1


@pytest.mark.skipif(__import__("os").name == "nt", reason="no catchable SIGTERM on Windows")
def test_real_sigterm_reaches_the_stop_signal():
    import os
    import signal

    from am_dev_agent.worker.run_session import StopSignal, install_signal_handlers

    previous = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    stop = StopSignal()
    try:
        install_signal_handlers(stop, grace=20, hard_exit=lambda c: None)
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 2
        while not stop.requested and time.monotonic() < deadline:
            time.sleep(0.01)
        assert stop.requested and stop.exit_code() == 143
    finally:
        signal.signal(signal.SIGTERM, previous[0])
        signal.signal(signal.SIGINT, previous[1])


def test_main_frees_slot_when_deps_cannot_be_built(monkeypatch):
    import am_dev_agent.adapters.queue.factory as qf
    import am_dev_agent.shared.dotenv_load as dl
    import am_dev_agent.worker.run_session as rs

    queue = FakeQueue()
    monkeypatch.setattr(dl, "load_dotenv_once", lambda: None)
    monkeypatch.setattr(rs, "build_worker_deps", lambda: (_ for _ in ()).throw(OSError("pg")))
    monkeypatch.setattr(qf, "build_spawn_queue", lambda: queue)
    monkeypatch.setattr(rs, "install_signal_handlers", lambda *a, **k: None, raising=False)
    assert rs.main([SID]) == EXIT_STORE_UNAVAILABLE
    assert queue.done == [SID]


# ---------------------------------------------------------------- review round 2


class LimitThenLost(FakeCli):
    """Prints a rate-limit line, then the lease is lost; on kill it behaves like the
    runtime pump: detect_limit -> pause_session (checkpoint) and an ask callback."""

    def __init__(self, clock, lease) -> None:
        super().__init__(clock, duration=500)
        self.lease = lease
        self.lost_set = False

    def tick(self) -> None:
        if not self.lost_set and self.clock() >= self.started + 5:
            self.lost_set = True
            self.session.logs.append("429 Too Many Requests: try again later")
            self.lease.renew_result = False
            self.version_at_loss = self.store.get(SID).version

    def _end(self, code: int) -> None:
        from am_dev_agent.adapters.coding.limits import detect_limit
        from am_dev_agent.adapters.coding.runtime import pause_session

        s = self.session
        limit = detect_limit(s.logs) if code != 0 and s.status == "running" else None
        super()._end(code)
        if limit:
            s.status = "running"
            pause_session(s, reason="limit_hit", detail=limit)
        if self.on_ask is not None:
            self.on_ask(SID, {"question": "go on?", "options": ["yes", "no"]})


def test_pump_after_lost_lease_writes_no_checkpoint_or_ask(tmp_path, clock):
    lease, cps, store = RecordingLease(), MemCheckpoints(), MemorySessionStore()
    asks: list = []
    cli = LimitThenLost(clock, lease)

    def registry_ask(sid, ask):  # what registry._on_cli_ask does: a store write
        asks.append(ask)
        store.patch(sid, {"status": "waiting_for_user"})

    cli.on_ask = registry_ask
    cli.store = store
    deps = make_deps(tmp_path, clock, store=store, lease=lease, checkpoints=cps, runtime=cli)
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    assert cli.killed
    assert cps.data == {}
    assert asks == []
    stored = store.get(SID)
    assert stored.status == "running" and stored.version == cli.version_at_loss
    assert deps.queue.done == []


class BlockingStore(MemorySessionStore):
    def __init__(self) -> None:
        super().__init__()
        import threading

        self.blocked = threading.Event()
        self.release = threading.Event()
        self.block = False

    def get(self, session_id):
        if self.block:
            self.blocked.set()
            self.release.wait(10)
        return super().get(session_id)


def test_stuck_status_read_never_delays_renew(clock):
    from am_dev_agent.worker.heartbeat import start_daemon

    store = BlockingStore()
    store.put(queued_session(status="running"))
    renews: list[float] = []

    class Lease:
        def renew(self, repo, sid):
            renews.append(clock())
            return True

    hb = _hb(Lease(), clock, reader=start_daemon, store=store)
    store.block = True
    clock.schedule(hb)
    clock.sleep(20)  # first beat starts the (stuck) read
    assert store.blocked.wait(5)
    start = time.monotonic()
    clock.sleep(200)  # ten more beats while the read hangs
    assert time.monotonic() - start < 2
    assert len(renews) >= 10 and not hb.lost.is_set()
    store.patch(SID, {"status": "cancelled"})
    store.block = False
    store.release.set()
    deadline = time.monotonic() + 5
    while not hb.cancelled.is_set() and time.monotonic() < deadline:
        clock.sleep(20)
        time.sleep(0.01)
    assert hb.cancelled.is_set()


def test_pg_pool_has_timeouts_and_keepalives(monkeypatch):
    import sys
    import types

    seen: dict = {}

    class Pool:
        def __init__(self, url, **kw):
            seen.update(kw)

        def open(self, **kw):
            pass

    monkeypatch.setitem(sys.modules, "psycopg_pool", types.SimpleNamespace(ConnectionPool=Pool))
    monkeypatch.setenv("DEV_AGENT_PG_URL", "postgresql://x@127.0.0.1/devagent_test")
    monkeypatch.setenv("DEV_AGENT_PG_STATEMENT_TIMEOUT_MS", "7000")
    from am_dev_agent.shared.pg import pg_pool

    pg_pool()
    kw = seen["kwargs"]
    assert kw["connect_timeout"] == 10
    assert "statement_timeout=7000" in kw["options"] and "search_path=dev_agent" in kw["options"]
    assert kw["keepalives"] == 1 and kw["keepalives_idle"] > 0


class CrashAfterLoss(FakeCli):
    def __init__(self, clock, lease) -> None:
        super().__init__(clock, duration=500)
        self.lease = lease

    def tick(self) -> None:
        if self.clock() >= self.started + 5 and not getattr(self, "raised", False):
            self.raised = True
            self.lease.renew_result = False
            raise RuntimeError("boom")


def test_crash_without_confirmed_lease_writes_nothing(tmp_path, clock):
    lease = RecordingLease()
    deps = make_deps(tmp_path, clock, lease=lease, runtime=CrashAfterLoss(clock, lease))
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    stored = deps.store.get(SID)
    assert stored.status == "running" and stored.error is None
    assert deps.queue.done == [] and lease.ops("release") == 0


class TimeoutGit(FakeGit):
    def run(self, args, **kw):
        import subprocess

        if args[:1] == ["symbolic-ref"]:
            raise subprocess.TimeoutExpired(args, 30)
        return super().run(args, **kw)


def test_autosave_skips_when_git_check_times_out(tmp_path, clock):
    tree = FakeTree(dirty=True)
    deps = make_deps(tmp_path, clock, git=TimeoutGit(), wip_commit=tree.commit,
                     runtime=FakeCli(clock, duration=250))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert not any("autosave" in m for m in tree.messages)


def test_cli_env_scrub_suffix_rules_and_vendor_keep_list():
    from am_dev_agent.worker.cli_env import scrub_cli_env

    env = {
        "PATH": "/bin", "HOME": "/root",
        "SOME_SECRET": "x", "NPM_TOKEN": "x", "DB_PASSWORD": "x", "SMTP_PASS": "x",
        "MYSQL_PWD": "x", "SENTRY_DSN": "x", "AWS_ACCESS_KEY_ID": "x", "VAULTX": "x",
        "ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "k", "OPENAI_API_KEY": "k",
        "GEMINI_API_KEY": "k", "GOOGLE_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "k",
    }
    out = scrub_cli_env(env)
    assert set(out) == {
        "PATH", "HOME", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY",
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_AUTH_TOKEN",
    }


def test_worker_job_does_not_mount_a_service_account_token():
    from types import SimpleNamespace

    from am_dev_agent.adapters.dispatch.job_manifest import session_job_manifest

    job = session_job_manifest(SimpleNamespace(id=SID, resume_count=0, backend="codex"))
    assert job["spec"]["template"]["spec"]["automountServiceAccountToken"] is False


# ---------------------------------------------------------------- review round 3


def test_spool_warns_once_when_dropping_held_events(caplog):
    import logging

    caplog.set_level(logging.WARNING)
    spool = EventSpool(MemEvents(), max_pending=2, sleep=lambda _s: None)
    spool.hold()
    for i in range(6):
        spool.append(SID, {"type": "e", "i": i})
    drops = [r for r in caplog.records if "dropped" in r.getMessage()]
    assert len(drops) == 1 and SID in drops[0].getMessage()


def test_cli_env_keeps_bedrock_region_and_profile_but_not_aws_keys():
    from am_dev_agent.worker.cli_env import scrub_cli_env

    env = {
        "CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "eu-west-1",
        "AWS_DEFAULT_REGION": "eu-west-1", "AWS_PROFILE": "bedrock",
        "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x", "AWS_SESSION_TOKEN": "x",
    }
    assert set(scrub_cli_env(env)) == {
        "CLAUDE_CODE_USE_BEDROCK", "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE",
    }


# ---------------------------------------------------------------- lease owner (Task 11)


class OwnerLease(MemoryRepoLease):
    """Memory lease that records the owner of every call."""

    def __init__(self) -> None:
        super().__init__(max_parallel=3)
        self.calls: list[tuple[str, str | None]] = []

    def acquire(self, repo, session_id, owner=None):
        self.calls.append(("acquire", owner))
        return super().acquire(repo, session_id, owner=owner)

    def renew(self, repo, session_id, owner=None):
        self.calls.append(("renew", owner))
        return super().renew(repo, session_id, owner=owner)

    def release(self, repo, session_id, owner=None):
        self.calls.append(("release", owner))
        super().release(repo, session_id, owner=owner)


def test_worker_uses_its_owner_on_acquire_renew_release(tmp_path, clock):
    lease = OwnerLease()
    deps = make_deps(tmp_path, clock, lease=lease, worker_id="dev-agent-code-w1",
                     runtime=FakeCli(clock, duration=50))
    assert run_session(SID, deps=deps) == EXIT_DONE
    names = {name for name, _ in lease.calls}
    assert names == {"acquire", "renew", "release"}
    assert {owner for _, owner in lease.calls} == {"dev-agent-code-w1"}


def test_worker_owner_falls_back_to_the_session_worker_id(tmp_path, clock):
    lease = OwnerLease()
    deps = make_deps(tmp_path, clock, lease=lease,
                     session=queued_session(worker_id="dev-agent-codex-code-w1-r2"))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert {owner for _, owner in lease.calls} == {"dev-agent-codex-code-w1-r2"}


class NewOwnerTakesOver(FakeCli):
    """At t+10 the old lease is gone and the resumed run (another owner) holds it."""

    def __init__(self, clock, lease) -> None:
        super().__init__(clock, duration=500)
        self.lease = lease
        self.taken = False

    def tick(self) -> None:
        if not self.taken and self.clock() >= self.started + 10:
            self.taken = True
            MemoryRepoLease.release(self.lease, REPO, SID)
            MemoryRepoLease.acquire(self.lease, REPO, SID, owner="dev-agent-code-w1-r1")


def test_stale_worker_with_old_owner_cannot_renew_new_owners_lease(tmp_path, clock):
    lease = OwnerLease()
    cli = NewOwnerTakesOver(clock, lease)
    deps = make_deps(tmp_path, clock, lease=lease, runtime=cli, worker_id="dev-agent-code-w1")
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    assert cli.killed
    (rec,) = lease.occupants(REPO)
    assert rec.owner == "dev-agent-code-w1-r1"  # the new run keeps its lease
    assert ("release", "dev-agent-code-w1") not in lease.calls


class PriorityQueue(FakeQueue):
    def __init__(self) -> None:
        super().__init__()
        self.priorities: list[int] = []

    def admit(self, session_id, *, repo=None, priority=0):
        self.priorities.append(priority)
        super().admit(session_id, repo=repo, priority=priority)


def test_requeue_keeps_the_session_priority(tmp_path, clock):
    queue = PriorityQueue()
    deps = make_deps(tmp_path, clock, queue=queue, session=queued_session(priority=6),
                     disk_free_bytes=lambda _p: 0)
    assert run_session(SID, deps=deps) == EXIT_NOT_CLAIMABLE
    assert deps.store.get(SID).status == "queued"
    assert queue.priorities == [6]


def test_job_manifest_sets_worker_id_once_from_the_session(monkeypatch):
    from am_dev_agent.adapters.dispatch.job_manifest import (
        WORKER_ENV_ALLOWLIST,
        session_job_manifest,
    )

    assert "DEV_AGENT_WORKER_ID" in WORKER_ENV_ALLOWLIST
    monkeypatch.setenv("DEV_AGENT_WORKER_ID", "api-own-value")  # never leaks into a Job
    m = session_job_manifest(queued_session(resume_count=2, worker_id="dev-agent-codex-code-w1-r2"))
    env = m["spec"]["template"]["spec"]["containers"][0]["env"]
    ids = [e["value"] for e in env if e["name"] == "DEV_AGENT_WORKER_ID"]
    assert ids == ["dev-agent-codex-code-w1-r2"] == [m["metadata"]["name"]]


def test_late_job_of_an_earlier_run_does_not_claim(tmp_path, clock):
    deps = make_deps(tmp_path, clock, worker_id="dev-agent-code-w1",
                     session=queued_session(resume_count=1, worker_id="dev-agent-code-w1-r1"))
    assert run_session(SID, deps=deps) == EXIT_NOT_CLAIMABLE
    assert deps.store.get(SID).status == "queued"
    assert deps.runtime.spawned == []
    assert deps.queue.done == []  # the slot belongs to the new run


class OwnerMovesOn(FakeCli):
    """At t+10 the session is handed to another run (its worker_id changes)."""

    def __init__(self, clock, store, *, duration) -> None:
        super().__init__(clock, duration=duration)
        self.store = store
        self.moved = False

    def tick(self) -> None:
        if not self.moved and self.clock() >= self.started + 10:
            self.moved = True
            self.store.patch(SID, {"worker_id": "dev-agent-code-w1-r1"}, append_logs=["new run"])


@pytest.mark.parametrize("duration, dirty", [(50, False), (500, True)])  # finish / autosave
def test_session_owned_by_another_run_takes_the_lost_lease_path(tmp_path, clock, duration, dirty):
    store = MemorySessionStore()
    cli = OwnerMovesOn(clock, store, duration=duration)
    lease = OwnerLease()
    deps = make_deps(tmp_path, clock, store=store, runtime=cli, worker_id="dev-agent-code-w1",
                     lease=lease,
                     session=queued_session(worker_id="dev-agent-code-w1"),
                     wip_commit=FakeTree(dirty=dirty).commit)
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    stored = store.get(SID)
    assert stored.worker_id == "dev-agent-code-w1-r1" and stored.status == "running"
    assert stored.logs[-1] == "new run"  # the old run wrote nothing after the hand-over
    assert deps.queue.done == []  # the slot is the new run's
    assert not any(name == "release" for name, _ in lease.calls)


class AsksOnce(FakeCli):
    """Raises one choice mid-run, as the output pump does."""

    asked = False

    def tick(self) -> None:
        if not self.asked:
            self.asked = True
            self.on_ask(SID, {"question": "which?", "options": ["a", "b"], "recommended": "b", "reason": "r"})


def test_autopilot_pick_is_kept_and_traced_by_the_worker(tmp_path, clock, monkeypatch):
    from am_dev_agent.adapters.coding import tracing
    from am_dev_agent.adapters.coding.registry import CodingBackendRegistry

    store, cli, traced = MemorySessionStore(), AsksOnce(clock), []
    registry = CodingBackendRegistry(store=store, runtime=CodingRuntime())
    cli.on_ask = registry._on_cli_ask
    session = queued_session()
    session.session_policy.autonomy = "autonomous"
    monkeypatch.setattr(tracing, "send", lambda s, **kw: traced.append(list(s.decisions)))
    run_session(SID, deps=make_deps(tmp_path, clock, session=session, store=store, runtime=cli))
    assert [d["pick"] for d in store.get(SID).decisions] == ["b"]
    assert [d["pick"] for d in traced[-1]] == ["b"]


# ---------------------------------------------------------------- asks, and pinned follow-ups


def test_a_run_that_ends_on_a_question_waits_for_the_answer(tmp_path, clock):
    from am_dev_agent.adapters.coding.base import PendingPrompt

    ask = PendingPrompt(question="Delete it?", options=["y", "n"], recommended="y", phase="implement",
                        timeout_sec=600)
    deps = make_deps(tmp_path, clock, session=queued_session(pending_prompt=ask))
    assert run_session(SID, deps=deps) == EXIT_DONE
    got = deps.store.get(SID)
    assert (got.status, got.pause_reason) == ("paused", "awaiting_answer")
    assert got.pending_prompt.question == "Delete it?"


def test_the_finished_run_keeps_its_stage_verdict(tmp_path, clock):
    from am_dev_agent.adapters.session_policy.policy import default_session_policy
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.stages import default_specs
    from am_dev_agent.adapters.workflow.service import get_or_create_work_item

    works = MemoryWorkItemStore()
    item = get_or_create_work_item(works, WorkflowEngine(default_specs()), repo=REPO, slug="the-thing", branch=BRANCH)
    session = queued_session(work_id=item.id, session_policy=default_session_policy(phase="plan"))
    deps = make_deps(tmp_path, clock, session=session, work_store=works)
    assert run_session(SID, deps=deps) == EXIT_DONE  # exit 0, but the stage failed
    plan = works.get(item.id).stages["plan"]
    assert plan.status == "failed"
    got = deps.store.get(SID)
    assert (got.status, got.verdict) == ("coding_done", "failed")
    assert got.failure_codes == [f.code for f in plan.failures]
    (retry,) = [s for s in deps.store.list(limit=10) if s.id != SID]
    assert (retry.verdict, retry.failure_codes) == ("not_judged", [])


def test_a_run_handed_over_during_the_advance_stores_no_verdict(tmp_path, clock, monkeypatch):
    from am_dev_agent.adapters.session_policy.policy import default_session_policy
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.stages import default_specs
    from am_dev_agent.adapters.workflow.service import get_or_create_work_item
    from am_dev_agent.worker import run_session as worker

    works = MemoryWorkItemStore()
    item = get_or_create_work_item(works, WorkflowEngine(default_specs()), repo=REPO, slug="the-thing", branch=BRANCH)
    session = queued_session(work_id=item.id, worker_id="w1",
                             session_policy=default_session_policy(phase="plan"))
    deps = make_deps(tmp_path, clock, session=session, work_store=works, lease=OwnerLease())
    advance = worker.advance_work_item

    def advance_then_hand_over(*args, **kw):
        action = advance(*args, **kw)
        deps.store.patch(SID, {"worker_id": "w2"})
        return action

    monkeypatch.setattr(worker, "advance_work_item", advance_then_hand_over)
    run_session(SID, deps=deps)
    assert works.get(item.id).stages["plan"].status == "failed"
    got = deps.store.get(SID)
    assert (got.worker_id, got.verdict, got.failure_codes) == ("w2", "not_judged", [])


def test_a_follow_up_session_keeps_the_pin_and_never_pushes(tmp_path, clock):
    from am_dev_agent.adapters.session_policy.policy import default_session_policy
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.stages import default_specs
    from am_dev_agent.adapters.workflow.service import get_or_create_work_item

    works = MemoryWorkItemStore()
    item = get_or_create_work_item(works, WorkflowEngine(default_specs()), repo=REPO, slug="the-thing", branch=BRANCH)
    session = queued_session(work_id=item.id, no_push=True, start_commit="a" * 40, source="eval",
                             session_policy=default_session_policy(phase="plan"))

    class Worktrees(FakeWorktrees):
        def create(self, *, base_commit=None, **kw):
            return super().create(**kw)

    deps = make_deps(tmp_path, clock, session=session, work_store=works,
                     repo_source=ProbingRepoSource(missing_branch=True), worktrees=Worktrees(tmp_path / "ws"))
    run_session(SID, deps=deps)
    (follow,) = [s for s in deps.store.list(limit=10) if s.id != SID]
    assert follow.no_push is True and follow.start_commit == "a" * 40
    assert (follow.source, follow.follow_up, follow.rerun_asked) == ("eval", True, False)
    assert follow.stage == follow.session_policy.phase


def test_a_pinned_session_is_pinned_again_while_its_branch_is_not_on_the_remote(tmp_path, clock):
    from am_dev_agent.worker.workspace import prepare_workspace

    pins = []

    class Worktrees(FakeWorktrees):
        def create(self, *, base_commit=None, **kw):
            pins.append(base_commit)
            return super().create(**kw)

    session = queued_session(start_commit="a" * 40, base_sha="a" * 40)
    for missing in (True, False):
        prepare_workspace(session, repo_source=ProbingRepoSource(missing_branch=missing),
                          worktrees=Worktrees(tmp_path / "ws"), root=tmp_path / str(missing))
    assert pins == ["a" * 40, None]


# ---------------------------------------------------------------- cost, turns, duration


def test_the_worker_stores_the_cost_of_a_real_run(tmp_path, monkeypatch):
    monkeypatch.delenv("DEV_AGENT_CLAUDE_STREAM_JSON", raising=False)
    out = tmp_path / "out.txt"
    out.write_text('{"type":"result","total_cost_usd":0.5,"num_turns":3,"duration_ms":1000}\n',
                   encoding="utf-8")
    if os.name == "nt":
        stub = tmp_path / "claude.cmd"
        stub.write_text(f'@echo off\ntype "{out}"\n', encoding="utf-8")
    else:
        stub = tmp_path / "claude.sh"
        stub.write_text(f'#!/bin/sh\ncat "{out}"\n', encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CLAUDE_BIN", str(stub))
    earlier = queued_session(backend="claude-code", repo=None, branch=None,
                             cost_usd=1.0, turns=2, duration_ms=500)
    deps = make_deps(tmp_path, FakeClock(), session=earlier, runtime=CodingRuntime(), tick_sec=0.05)
    _real_time(deps)

    assert run_session(SID, deps=deps) == EXIT_DONE

    saved = deps.store.get(SID)
    assert (saved.cost_usd, saved.turns, saved.duration_ms, saved.cost_partial) == (1.5, 5, 1500, False)


class StuckPump(FakeCli):
    """The CLI exits but its output pump never finishes, so no result line was read."""

    def spawn(self, session, **kw):
        handle = super().spawn(session, **kw)
        handle.awaiting_result = True
        handle.thread.is_alive = lambda: True
        return handle


def test_an_abandoned_pump_leaves_the_cost_partial(tmp_path, clock):
    deps = make_deps(tmp_path, clock, runtime=StuckPump(clock))

    run_session(SID, deps=deps)

    saved = deps.store.get(SID)
    assert saved.cost_usd is None and saved.cost_partial is True


class CrashThenPumpEnds(FakeCli):
    """The supervise loop fails; the pump records the cost only while it is drained."""

    crashed = False

    def tick(self):
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("boom")

    def spawn(self, session, **kw):
        handle = super().spawn(session, **kw)

        def drained():
            session.cost_usd = 0.5
            return False

        handle.thread.is_alive = drained
        return handle


def test_a_crashed_worker_still_stores_what_the_pump_read(tmp_path, clock):
    deps = make_deps(tmp_path, clock, runtime=CrashThenPumpEnds(clock))

    run_session(SID, deps=deps)

    saved = deps.store.get(SID)
    assert (saved.status, saved.cost_usd) == ("failed", 0.5)


class CancelledAtExit(FakeCli):
    """Cancelled as the CLI ends: no beat sees it, only the stored status says so."""

    def __init__(self, clock, store) -> None:
        super().__init__(clock, duration=5)
        self.store = store

    def _end(self, code: int) -> None:
        self.store.patch(SID, {"status": "cancelled"})
        super()._end(1)


@pytest.mark.parametrize("make_cli", [
    lambda clock, store: CancelledMidRun(clock, store, at=30),
    CancelledAtExit,
], ids=["seen_by_heartbeat", "seen_in_store_only"])
def test_a_cancelled_run_is_not_judged(tmp_path, clock, make_cli):
    from am_dev_agent.adapters.session_policy.policy import default_session_policy
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.stages import default_specs
    from am_dev_agent.adapters.workflow.service import get_or_create_work_item

    works = MemoryWorkItemStore()
    item = get_or_create_work_item(works, WorkflowEngine(default_specs()), repo=REPO, slug="the-thing", branch=BRANCH)
    session = queued_session(work_id=item.id, session_policy=default_session_policy(phase="plan"))
    store = MemorySessionStore()
    deps = make_deps(tmp_path, clock, store=store, session=session, work_store=works,
                     runtime=make_cli(clock, store))
    assert run_session(SID, deps=deps) == EXIT_DONE
    plan = works.get(item.id).stages["plan"]
    assert (plan.session_ids, plan.failures) == ([], [])
    got = store.get(SID)
    assert (got.status, got.verdict, got.failure_codes) == ("cancelled", "not_judged", [])
    assert [s.id for s in store.list(limit=10)] == [SID]  # no retry launched


class ReadFailsAfterPersist(MemorySessionStore):
    """The first read after the final status is written fails."""

    armed = failed = False

    def patch(self, session_id, fields, **kw):
        out = super().patch(session_id, fields, **kw)
        if fields.get("status") == "coding_done":
            self.armed = True
        return out

    def get(self, session_id):
        if self.armed and not self.failed:
            self.failed = True
            raise ConnectionError("store blip")
        return super().get(session_id)


def test_a_failed_status_read_still_advances_the_stage(tmp_path, clock):
    from am_dev_agent.adapters.session_policy.policy import default_session_policy
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.stages import default_specs
    from am_dev_agent.adapters.workflow.service import get_or_create_work_item

    works = MemoryWorkItemStore()
    item = get_or_create_work_item(works, WorkflowEngine(default_specs()), repo=REPO, slug="the-thing", branch=BRANCH)
    session = queued_session(work_id=item.id, session_policy=default_session_policy(phase="plan"))
    store = ReadFailsAfterPersist()
    deps = make_deps(tmp_path, clock, store=store, session=session, work_store=works)
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert store.failed
    assert works.get(item.id).stages["plan"].session_ids == [SID]
    assert store.get(SID).verdict == "failed"
