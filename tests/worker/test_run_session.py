"""Detached single-session worker (run_session), driven with fakes and a fake clock.

The fake CLI stands in for CodingRuntime: it mutates the session object it was given
(like the real pump thread does) and never writes to the store, so these tests also
prove the worker persists the final state itself.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeSet
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.runtime import append_event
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


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, dt: float) -> None:
        self.now += max(dt, 0.001)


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
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, args, *, cwd=None, network=False, input_text=None, log_output=True,
            check=True, timeout=None):
        self.calls.append(list(args))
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
    def __init__(self, *, missing_branch: bool = False) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.missing_branch = missing_branch

    def has(self, repo):
        return True

    def refresh(self, repo):
        return "base0"

    def age_sec(self, repo):
        return 0.0

    def prepare(self, repo, *, dest, branch=None):
        self.calls.append((repo, branch))
        if branch and self.missing_branch:
            raise BadRequestError(f"branch {branch} is not on the remote")
        Path(dest).mkdir(parents=True, exist_ok=True)
        return PreparedRepo(repo_root=Path(dest), base_branch="main", base_sha="base0")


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


class _Handle:
    def __init__(self, cli: "FakeCli") -> None:
        self.thread = _Thread(cli)
        self.process = None


class FakeCli:
    """Stands in for CodingRuntime; mutates the spawned session like the pump does."""

    def __init__(self, clock: FakeClock, *, duration: float = 5.0, events: int = 0,
                 result: dict | None = None) -> None:
        self.clock = clock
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
    deps = make_deps(tmp_path, clock, lease=RecordingLease(renew_result=False),
                     runtime=FakeCli(clock, duration=500))
    assert run_session(SID, deps=deps) == EXIT_LOST_LEASE
    assert deps.runtime.killed
    stored = deps.store.get(SID)
    assert stored.status == "paused"
    assert stored.pause_reason == "worker_lost"
    assert deps.queue.done == [SID]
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
    assert cli.killed_at - cli.cancelled_at <= interval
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
    deps = make_deps(tmp_path, clock, session=queued_session(resume_count=1),
                     repo_source=FakeRepoSource(missing_branch=True))
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert deps.repo_source.calls == [(REPO, BRANCH), (REPO, None)]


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
    assert deps.queue.done == [SID]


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


def test_op_argument_is_not_supported_yet(capsys):
    from am_dev_agent.worker.run_session import main

    assert main([SID, "--op", "merge"]) == 2
    assert "not supported yet" in capsys.readouterr().err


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
    deps.clock, deps.sleep = time.monotonic, time.sleep
    assert run_session(SID, deps=deps) == EXIT_DONE
    stored = deps.store.get(SID)
    assert stored.status == "coding_done", stored.logs[-5:]
    assert stored.changed_files == ["made.txt"]
    pushed = _git(bare, "ls-tree", "--name-only", f"refs/heads/{BRANCH}")
    assert "made.txt" in pushed.split()
    assert _git(bare, "rev-parse", "main") == _git(bare, "rev-parse", f"{BRANCH}~1")
