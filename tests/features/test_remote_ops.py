"""Remote execution: cancel, changes and rebase without a local worktree (Task 10)."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.dispatch.job_manifest import op_job_manifest
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.repo_source.clone import CloneRepoSource
from am_dev_agent.adapters.repo_source.gitcmd import GitRunner
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.worker import run_op as run_op_mod
from am_dev_agent.worker.run_op import (
    EXIT_DONE,
    EXIT_NOT_CLAIMABLE,
    OpDeps,
    OpRefused,
    force_push_session_branch,
    run_op,
)

SID = "code-op1"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path / "api-ws"))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_CHAT_MEMORY_SEED", "0")
    monkeypatch.delenv("DEV_AGENT_PROD_BRANCHES", raising=False)


# --------------------------------------------------------------------------- fakes


class RecordingRuntime:
    """Every method call is recorded; remote cancel must make none."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.on_ask = None
        self.on_exit = None

    def can_spawn(self, backend: str) -> bool:
        self.calls.append("can_spawn")
        return True

    def spawn(self, session, **kw):
        self.calls.append("spawn")
        return object()

    def is_alive(self, session_id: str) -> bool:
        self.calls.append("is_alive")
        return False

    def cancel(self, session_id: str) -> None:
        self.calls.append("cancel")


class RecordingWorktrees:
    """Any attribute use on the worktree manager is a local disk call."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        self.calls.append(name)
        return lambda *a, **kw: None


class RaisingTracker(ChangeTracker):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def scan(self, **kw):  # type: ignore[override]
        self.calls += 1
        raise AssertionError("remote mode must not scan a local worktree")


class FakeDispatcher:
    def __init__(self, fail: bool = False) -> None:
        self.ops: list[tuple[str, str, int]] = []
        self.fail = fail

    def launch(self, session) -> None:
        raise AssertionError("not used")

    def launch_mirror(self, repo: str) -> None:
        raise AssertionError("not used")

    def launch_op(self, op: str, session_id: str, attempt: int = 0) -> None:
        if self.fail:
            raise RuntimeError("k8s api down")
        self.ops.append((op, session_id, attempt))


def _session(sid: str = SID, status: str = "coding_done", **kw) -> CodingSession:
    now = time.time()
    base = dict(
        id=sid, backend="codex", task="add the thing", status=status, requester="t",
        created_at=now, updated_at=now, repo="am-x", branch="feat/x",
        worktree_path="/workspace/wt-am-x-feat-x", repo_root="/workspace/_src/am-x",
    )
    base.update(kw)
    return CodingSession(**base)


def _merge(store, *, dispatcher=None, tracker=None, worktrees=None, lease=None) -> MergeManager:
    return MergeManager(
        store=store,
        tracker=tracker or RaisingTracker(),
        worktrees=worktrees or RecordingWorktrees(),
        pr_opener=StubPrOpener(),
        lease=lease,
        dispatcher=dispatcher,
    )


# --------------------------------------------------------------------------- cancel


def test_remote_cancel_patches_status_and_does_not_touch_local_disk(tmp_path) -> None:
    runtime, worktrees = RecordingRuntime(), RecordingWorktrees()
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = CodingBackendRegistry(
        store=store, lease=lease, worktrees=worktrees, temporal=InProcessCoordinator(),
        runtime=runtime, spawn_queue=queue,
    )
    store.put(_session(status="running"))
    lease.acquire("am-x", SID)
    queue.admit(SID, repo="am-x")
    queue.mark_running(SID)

    out = reg.cancel_session(SID)

    assert out.status == "cancelled"
    assert store.get(SID).status == "cancelled"
    assert runtime.calls == []  # never runtime.cancel: the worker stops itself
    assert worktrees.calls == []  # never worktrees.remove: the pod's disk goes with it
    # The worker is alive (stopping its CLI, final push): it keeps the lease and slot and
    # frees both when it exits. Freeing them here would let a rebase race its push.
    assert [o.session_id for o in lease.occupants("am-x")] == [SID]
    assert queue.stats()["running"] == 1
    assert store.get(SID).worktree_path == "/workspace/wt-am-x-feat-x"  # pod path untouched
    assert any("cancelled" in line for line in store.get(SID).logs)


def _cancel_setup(status: str):
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = CodingBackendRegistry(
        store=store, lease=lease, worktrees=RecordingWorktrees(), temporal=InProcessCoordinator(),
        runtime=RecordingRuntime(), spawn_queue=queue,
    )
    store.put(_session(status=status))
    lease.acquire("am-x", SID)  # taken by the dispatch loop / held by the worker
    queue.admit(SID, repo="am-x")
    queue.mark_running(SID)
    return reg, store, queue, lease


@pytest.mark.parametrize("status", ["running", "waiting_for_user"])
def test_rebase_after_cancel_waits_for_the_worker_to_exit(status) -> None:
    reg, store, queue, lease = _cancel_setup(status)
    disp = FakeDispatcher()
    merge = _merge(store, dispatcher=disp, lease=lease)
    reg.cancel_session(SID)
    assert store.get(SID).status == "cancelled"
    with pytest.raises(BadRequestError, match="worker"):
        merge.rebase_session(SID)  # its final push may still be in flight
    assert disp.ops == []
    lease.release("am-x", SID)  # the worker exits: frees lease and slot itself
    queue.mark_done(SID)
    merge.rebase_session(SID)
    assert disp.ops == [("rebase", SID, 1)]


@pytest.mark.parametrize("status", ["queued", "paused"])
def test_cancel_without_a_live_worker_frees_lease_and_slot_now(status) -> None:
    reg, store, queue, lease = _cancel_setup(status)
    reg.cancel_session(SID)
    assert store.get(SID).status == "cancelled"
    assert lease.occupants("am-x") == []
    assert queue.stats()["running"] == 0


def test_dispatch_skip_does_not_block_lower_priority_sessions() -> None:
    from am_dev_agent.features.coordination import dispatch_loop

    class Src:
        def has(self, repo):
            return True

    class Disp(FakeDispatcher):
        def __init__(self):
            super().__init__()
            self.launched: list[str] = []

        def launch(self, session):
            self.launched.append(session.id)

    store, queue, lease, disp = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease(), Disp()
    store.put(_session("code-busy", status="queued", op_running="rebase", op_seq=1,
                       op_started_at=time.time()))
    store.put(_session("code-free", status="queued", repo="am-y", branch="feat/y"))
    queue.admit("code-busy", repo="am-x", priority=5)
    queue.admit("code-free", repo="am-y", priority=0)
    attempts: dict[str, int] = {}
    assert dispatch_loop.run_once(queue, lease, store, disp, Src(), attempts=attempts) == 1
    assert disp.launched == ["code-free"]
    for _ in range(2):  # later passes: still waiting, never lost
        dispatch_loop.run_once(queue, lease, store, disp, Src(), attempts=attempts)
    assert disp.launched == ["code-free"]
    assert store.get("code-busy").status == "queued"
    assert queue.stats()["queued"] == 1
    assert lease.occupants("am-x") == [] and attempts == {}
    store.patch("code-busy", {"op_running": None})  # op done: it launches, priority kept
    assert dispatch_loop.run_once(queue, lease, store, disp, Src(), attempts=attempts) == 1
    assert disp.launched == ["code-free", "code-busy"]


def test_remote_cancel_of_a_finished_session_changes_nothing(tmp_path) -> None:
    runtime, worktrees = RecordingRuntime(), RecordingWorktrees()
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = CodingBackendRegistry(
        store=store, lease=lease, worktrees=worktrees, temporal=InProcessCoordinator(),
        runtime=runtime, spawn_queue=queue,
    )
    store.put(_session(status="completed"))
    v = store.get(SID).version
    assert reg.cancel_session(SID).status == "completed"
    assert store.get(SID).version == v
    assert runtime.calls == [] and worktrees.calls == []
    assert reg.cancel_session("code-none") is None


def test_remote_resume_does_not_check_the_pod_worktree_path_locally(tmp_path) -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = CodingBackendRegistry(
        store=store, lease=lease, worktrees=RecordingWorktrees(),
        temporal=InProcessCoordinator(), runtime=RecordingRuntime(), spawn_queue=queue,
    )
    store.put(_session(status="paused", pause_reason="limit_hit"))  # worker's pod path
    out = reg.resume_session(SID)
    assert out.status == "queued"


# --------------------------------------------------------------------------- changes


def test_remote_refresh_changes_uses_patched_files() -> None:
    store = MemorySessionStore()
    tracker = RaisingTracker()
    store.put(_session(changed_files=["src/a.py", "src/b.py"], touched_symbols=["f"]))
    merge = _merge(store, tracker=tracker)
    out = merge.refresh_changes(store.get(SID))
    assert out.changed_files == ["src/a.py", "src/b.py"]
    assert out.touched_symbols == ["f"]
    assert tracker.calls == 0


# --------------------------------------------------------------------------- rebase (API side)


def test_remote_rebase_launches_op_job_once() -> None:
    store, disp = MemorySessionStore(), FakeDispatcher()
    worktrees = RecordingWorktrees()
    store.put(_session())
    merge = _merge(store, dispatcher=disp, worktrees=worktrees)

    first = merge.rebase_session(SID)
    second = merge.rebase_session(SID)  # still running: launches nothing

    assert disp.ops == [("rebase", SID, 1)]
    assert first.op_running == "rebase" and second.op_running == "rebase"
    assert store.get(SID).op_seq == 1
    assert worktrees.calls == []


def test_remote_rebase_after_completion_launches_again() -> None:
    store, disp = MemorySessionStore(), FakeDispatcher()
    store.put(_session())
    merge = _merge(store, dispatcher=disp)
    merge.rebase_session(SID)
    # run_op ends: it clears the marker for its own attempt
    store.patch(
        SID, {"op_running": None, "op_result": {"op": "rebase", "status": "rebased"}},
        expect_fields={"op_running": "rebase", "op_seq": 1},
    )
    merge.rebase_session(SID)
    assert disp.ops == [("rebase", SID, 1), ("rebase", SID, 2)]
    names = {op_job_manifest("rebase", SID, n)["metadata"]["name"] for n in (1, 2)}
    assert len(names) == 2  # a later rebase within the Job TTL gets its own Job


def test_remote_rebase_launch_failure_clears_the_marker() -> None:
    store = MemorySessionStore()
    store.put(_session())
    with pytest.raises(RuntimeError):
        _merge(store, dispatcher=FakeDispatcher(fail=True)).rebase_session(SID)
    assert store.get(SID).op_running is None
    disp = FakeDispatcher()
    _merge(store, dispatcher=disp).rebase_session(SID)
    assert disp.ops == [("rebase", SID, 2)]


@pytest.mark.parametrize("status", ["queued", "running", "waiting_for_user"])
def test_remote_rebase_refuses_while_a_worker_runs_the_session(status) -> None:
    store, disp = MemorySessionStore(), FakeDispatcher()
    store.put(_session(status=status))
    with pytest.raises(BadRequestError):
        _merge(store, dispatcher=disp).rebase_session(SID)
    assert disp.ops == [] and store.get(SID).op_running is None


@pytest.mark.parametrize("branch", ["main", "master", None])
def test_remote_rebase_refuses_production_or_missing_branch(branch) -> None:
    store, disp = MemorySessionStore(), FakeDispatcher()
    store.put(_session(branch=branch))
    with pytest.raises(BadRequestError):
        _merge(store, dispatcher=disp).rebase_session(SID)
    assert disp.ops == []


def test_remote_human_merged_does_not_touch_local_disk() -> None:
    store, worktrees, lease = MemorySessionStore(), RecordingWorktrees(), MemoryRepoLease()
    store.put(_session(base_sha="abc123"))
    merge = _merge(store, worktrees=worktrees, lease=lease)
    with pytest.raises(BadRequestError):  # cannot verify without a checkout
        merge.mark_human_merged(SID)
    out = merge.mark_human_merged(SID, confirmed=True)
    assert out.merge_state == "merged" and out.worktree_path is None
    assert worktrees.calls == []


# --------------------------------------------------------------------------- run_op guards


class FakeGit:
    def __init__(self, head_branch: str = "feat/x") -> None:
        self.calls: list[list[str]] = []
        self.head_branch = head_branch

    def run(self, args, **kw) -> str:
        self.calls.append(list(args))
        if args[:1] == ["symbolic-ref"]:
            return self.head_branch
        return ""


@pytest.mark.parametrize("branch", ["main", "master"])
def test_rebase_op_never_force_pushes_a_production_branch(branch, tmp_path) -> None:
    git = FakeGit(head_branch=branch)
    with pytest.raises(OpRefused):
        force_push_session_branch(
            git, tmp_path, branch=branch, session_branch=branch, expected_sha="a" * 40,
            prod_branches=["main", "master"],
        )
    assert not any("push" in c for c in git.calls)

    # end to end: a session whose own branch is production is refused, nothing pushed
    store = MemorySessionStore()
    store.put(_session(branch=branch, op_running="rebase", op_seq=1))
    source = FakeSource()
    deps = OpDeps(
        store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
        prod_branches=["main", "master"],
    )
    run_op("rebase", SID, seq=1, deps=deps)
    after = store.get(SID)
    assert after.op_running is None
    assert after.op_result["status"] == "refused"
    assert not any("push" in c for c in git.calls)
    assert source.prepared == []  # refused before any checkout


def test_rebase_op_refuses_a_branch_that_is_not_the_sessions_own(tmp_path) -> None:
    git = FakeGit()
    with pytest.raises(OpRefused):
        force_push_session_branch(
            git, tmp_path, branch="feat/other", session_branch="feat/x", expected_sha="a" * 40,
            prod_branches=["main", "master"],
        )
    git = FakeGit(head_branch="feat/other")  # checkout ended on another branch
    with pytest.raises(OpRefused):
        force_push_session_branch(
            git, tmp_path, branch="feat/x", session_branch="feat/x", expected_sha="a" * 40,
            prod_branches=["main", "master"],
        )
    assert not any("push" in c for c in git.calls)


def test_rebase_op_refuses_the_repos_actual_production_branch(tmp_path) -> None:
    git = FakeGit(head_branch="trunk")
    with pytest.raises(OpRefused):
        force_push_session_branch(
            git, tmp_path, branch="trunk", session_branch="trunk", expected_sha="a" * 40,
            prod_branches=["main", "master", "trunk"],
        )


class FakeSource:
    def __init__(self) -> None:
        self.prepared: list[tuple[str, str | None]] = []

    def prepare(self, repo, *, dest, branch=None):
        self.prepared.append((repo, branch))
        raise AssertionError("must not prepare")


def test_run_op_for_a_stale_attempt_does_nothing(tmp_path) -> None:
    store, git, source = MemorySessionStore(), FakeGit(), FakeSource()
    store.put(_session(op_running="rebase", op_seq=3))
    v = store.get(SID).version
    deps = OpDeps(
        store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
        prod_branches=["main", "master"],
    )
    assert run_op("rebase", SID, seq=2, deps=deps) == EXIT_NOT_CLAIMABLE
    assert store.get(SID).version == v and git.calls == [] and source.prepared == []


def test_run_op_module_has_no_api_or_registry_paths() -> None:
    text = Path(run_op_mod.__file__).read_text(encoding="utf-8")
    for banned in ("create_app", "check_remote_config", "CodingBackendRegistry", "execution_mode"):
        assert banned not in text, banned


# --------------------------------------------------------------------------- run_op real git


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "core.hooksPath=", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


class Upstream:
    """Bare remote <base>/am-x.git and a work clone that pushes to it."""

    def __init__(self, base: Path) -> None:
        self.bare = base / "am-x.git"
        self.work = base.parent / "work-am-x"
        _git(base, "init", "--bare", "-q", "-b", "main", str(self.bare))
        self.work.mkdir(parents=True)
        _git(self.work, "init", "-q", "-b", "main")
        _git(self.work, "remote", "add", "origin", str(self.bare))
        self.commit("main", {"shared.txt": "base\n"})

    def commit(self, branch: str, files: dict[str, str], *, start: str | None = None) -> str:
        if start:
            _git(self.work, "checkout", "-q", "-B", branch, start)
        elif _git(self.work, "symbolic-ref", "--short", "HEAD") != branch:
            _git(self.work, "checkout", "-q", branch)  # keep its own history
        for name, data in files.items():
            (self.work / name).write_text(data, encoding="utf-8", newline="\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", f"{branch}: {', '.join(files)}")
        _git(self.work, "push", "-q", "-f", "origin", f"{branch}:{branch}")
        return _git(self.work, "rev-parse", "HEAD")

    def remote_sha(self, ref: str) -> str:
        return _git(self.bare, "rev-parse", ref)


def _real_deps(store, tmp_path: Path, base: Path) -> OpDeps:
    git = GitRunner(token="")
    source = CloneRepoSource(base_url=base.as_uri(), prod_branches=["main", "master"], git=git)
    return OpDeps(
        store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
        prod_branches=["main", "master"],
    )


def test_run_op_rebase_real_git_force_with_lease(tmp_path) -> None:
    base = tmp_path / "remotes"
    base.mkdir()
    up = Upstream(base)
    fork = up.remote_sha("main")
    local = up.commit("feat/x", {"local.txt": "mine\n"}, start=fork)
    up.commit("main", {"up1.txt": "1\n"})
    main_sha = up.commit("main", {"up2.txt": "2\n"})

    store = MemorySessionStore()
    store.put(_session(
        base_sha=fork, flags=["rebase_required", "keep"], op_running="rebase", op_seq=1,
    ))
    assert run_op("rebase", SID, seq=1, deps=_real_deps(store, tmp_path, base)) == EXIT_DONE

    assert up.remote_sha("main") == main_sha  # production branch untouched
    new_head = up.remote_sha("feat/x")
    assert new_head != local
    assert up.remote_sha("feat/x^") == main_sha  # rebased onto the new production tip
    assert _git(up.bare, "show", "feat/x:local.txt") == "mine"
    after = store.get(SID)
    assert after.op_running is None
    assert after.op_result["status"] == "rebased"
    assert after.op_result["head"] == new_head
    assert after.base_sha == main_sha
    assert after.flags == ["keep"]
    assert after.changed_files == ["local.txt"]
    assert any("rebase" in line for line in after.logs)
    assert not (tmp_path / "ws" / "_op").exists() or not any((tmp_path / "ws" / "_op").iterdir())


def test_run_op_rebase_conflict_aborts_and_records_files(tmp_path) -> None:
    base = tmp_path / "remotes"
    base.mkdir()
    up = Upstream(base)
    fork = up.remote_sha("main")
    local = up.commit("feat/x", {"shared.txt": "mine\n"}, start=fork)
    main_sha = up.commit("main", {"shared.txt": "theirs\n"})

    store = MemorySessionStore()
    store.put(_session(base_sha=fork, flags=["rebase_required"], op_running="rebase", op_seq=1))
    assert run_op("rebase", SID, seq=1, deps=_real_deps(store, tmp_path, base)) == EXIT_DONE

    assert up.remote_sha("feat/x") == local  # nothing pushed
    assert up.remote_sha("main") == main_sha
    after = store.get(SID)
    assert after.op_running is None
    assert after.op_result["status"] == "rebase_conflict"
    assert after.op_result["files"] == ["shared.txt"]
    assert after.flags == ["rebase_required"]  # still needs a rebase
    assert after.base_sha == fork


def test_run_op_rebase_never_overwrites_a_branch_that_moved(tmp_path) -> None:
    base = tmp_path / "remotes"
    base.mkdir()
    up = Upstream(base)
    fork = up.remote_sha("main")
    up.commit("feat/x", {"local.txt": "mine\n"}, start=fork)
    up.commit("main", {"up1.txt": "1\n"})
    moved: list[str] = []

    class RacingGit(GitRunner):
        def run(self, args, **kw):
            if args[:1] == ["push"] and not moved:  # someone pushes right before us
                moved.append(up.commit("feat/x", {"late.txt": "late\n"}))
            return super().run(args, **kw)

    store = MemorySessionStore()
    store.put(_session(base_sha=fork, op_running="rebase", op_seq=1))
    git = RacingGit(token="")
    source = CloneRepoSource(base_url=base.as_uri(), prod_branches=["main", "master"], git=git)
    deps = OpDeps(store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
                  prod_branches=["main", "master"])
    assert run_op("rebase", SID, seq=1, deps=deps) == 1
    assert up.remote_sha("feat/x") == moved[0]  # the late commit survives
    after = store.get(SID)
    assert after.op_result["status"] == "failed" and after.op_running is None


# --------------------------------------------------------------------------- review fixes


class StaleReadStore:
    """get() always returns the snapshot taken at construction (two requests that read
    before either wrote); patch goes to the real store. Only the CAS can stop a 2nd launch."""

    def __init__(self, inner: MemorySessionStore, sid: str) -> None:
        import copy

        self.inner = inner
        self.snap = copy.deepcopy(inner.get(sid))

    def get(self, sid):
        import copy

        return copy.deepcopy(self.snap)

    def list(self, **kw):
        return self.inner.list(**kw)

    def patch(self, *a, **kw):
        return self.inner.patch(*a, **kw)


def test_rebase_marker_is_compare_and_set_on_a_stale_read() -> None:
    inner, disp = MemorySessionStore(), FakeDispatcher()
    inner.put(_session())
    merge = _merge(StaleReadStore(inner, SID), dispatcher=disp)
    merge.rebase_session(SID)
    merge.rebase_session(SID)  # same stale snapshot: op_running None, op_seq 0
    assert disp.ops == [("rebase", SID, 1)]
    assert inner.get(SID).op_seq == 1


class CopyingStore(MemorySessionStore):
    """get() returns a copy, as the pg store does (memory hands out the live object)."""

    def get(self, session_id):
        import copy

        found = super().get(session_id)
        return copy.deepcopy(found) if found is not None else None


def test_enqueue_stores_the_pr_it_opened() -> None:
    store = CopyingStore()
    store.put(_session(flags=["review_complete"]))
    merge = _merge(store)
    out = merge.enqueue(SID)
    saved = store.get(SID)
    assert (saved.pr_url, saved.pr_opened_at) == (out.pr_url, out.pr_opened_at)
    assert saved.pr_url and saved.pr_opened_at
    # The queue state is stored; mark_human_merged stores "merged", so it clears.
    assert saved.merge_state == "awaiting_human_merge"
    merge.enqueue(SID)
    assert store.get(SID).pr_opened_at == saved.pr_opened_at


def test_a_pr_on_an_old_finished_row_does_not_move_it_to_today() -> None:
    store = CopyingStore()
    store.put(_session(flags=["review_complete"], created_at=1_000.0, updated_at=2_000.0))
    _merge(store).enqueue(SID)
    saved = store.get(SID)
    assert saved.pr_url and saved.pr_opened_at
    assert saved.updated_at == 2_000.0  # an old row is dated by updated_at


def test_a_pr_on_a_recorded_run_moves_updated_at() -> None:
    store = CopyingStore()
    store.put(_session(flags=["review_complete"], source="api", updated_at=2_000.0))
    _merge(store).enqueue(SID)
    assert store.get(SID).updated_at > 2_000.0


def test_enqueue_does_not_date_a_pr_the_session_already_had() -> None:
    store = CopyingStore()
    store.put(_session(flags=["review_complete"], pr_url="https://example.test/pull/1"))
    _merge(store).enqueue(SID)
    saved = store.get(SID)
    assert saved.pr_url and saved.pr_opened_at is None


class Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_stale_rebase_marker_is_taken_over_after_1800s() -> None:
    store, disp, clock = MemorySessionStore(), FakeDispatcher(), Clock(10_000.0)
    store.put(_session())
    merge = _merge(store, dispatcher=disp)
    merge.clock = clock
    merge.rebase_session(SID)  # the Job then dies without clearing the marker
    clock.t += 1799
    merge.rebase_session(SID)
    assert disp.ops == [("rebase", SID, 1)]
    clock.t += 2
    out = merge.rebase_session(SID)
    assert disp.ops == [("rebase", SID, 1), ("rebase", SID, 2)]
    assert out.op_seq == 2 and out.op_started_at == clock.t


def test_rebase_request_while_running_leaves_a_visible_note() -> None:
    store, disp, clock = MemorySessionStore(), FakeDispatcher(), Clock(1_700_000_000.0)
    store.put(_session())
    merge = _merge(store, dispatcher=disp)
    merge.clock = clock
    merge.rebase_session(SID)
    clock.t += 60
    out = merge.rebase_session(SID)
    assert disp.ops == [("rebase", SID, 1)]
    assert "rebase already running since" in store.get(SID).logs[-1]
    assert out.to_dict()["opStartedAt"] == 1_700_000_000.0


def test_resume_is_refused_while_a_rebase_op_runs(tmp_path) -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = CodingBackendRegistry(
        store=store, lease=lease, worktrees=RecordingWorktrees(),
        temporal=InProcessCoordinator(), runtime=RecordingRuntime(), spawn_queue=queue,
    )
    store.put(_session(status="paused", op_running="rebase", op_seq=1, op_started_at=time.time()))
    with pytest.raises(BadRequestError, match="rebase"):
        reg.resume_session(SID)
    assert store.get(SID).status == "paused" and queue.stats()["queued"] == 0


def test_dispatch_skips_a_queued_session_while_its_op_runs() -> None:
    from am_dev_agent.features.coordination import dispatch_loop

    class Src:
        def has(self, repo):
            return True

    class Disp(FakeDispatcher):
        def __init__(self):
            super().__init__()
            self.launched: list[str] = []

        def launch(self, session):
            self.launched.append(session.id)

    store, queue, lease, disp = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease(), Disp()
    store.put(_session("code-busy", status="queued", op_running="rebase", op_seq=1,
                       op_started_at=time.time()))
    store.put(_session("code-free", status="queued", branch="feat/y"))
    queue.admit("code-busy", repo="am-x")
    queue.admit("code-free", repo="am-x")
    assert dispatch_loop.run_once(queue, lease, store, disp, Src()) == 1
    assert disp.launched == ["code-free"]
    assert store.get("code-busy").status == "queued"
    assert queue.stats()["queued"] == 1  # still waiting for its turn
    assert [o.session_id for o in lease.occupants("am-x")] == ["code-free"]


def test_rebase_refused_while_a_cancelled_sessions_worker_still_holds_the_lease() -> None:
    store, disp, lease = MemorySessionStore(), FakeDispatcher(), MemoryRepoLease()
    store.put(_session(status="cancelled"))
    lease.acquire("am-x", SID)  # worker still exiting (pushing its branch)
    merge = _merge(store, dispatcher=disp, lease=lease)
    with pytest.raises(BadRequestError, match="worker"):
        merge.rebase_session(SID)
    assert disp.ops == []
    lease.release("am-x", SID)  # worker done
    merge.rebase_session(SID)
    assert disp.ops == [("rebase", SID, 1)]


@pytest.mark.parametrize("branch", ["main", "master"])
def test_main_and_master_are_always_refused(branch, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_PROD_BRANCHES", "release")
    store, disp = MemorySessionStore(), FakeDispatcher()
    store.put(_session(branch=branch))
    with pytest.raises(BadRequestError):
        _merge(store, dispatcher=disp).rebase_session(SID)
    assert disp.ops == []
    git = FakeGit(head_branch=branch)
    with pytest.raises(OpRefused):
        force_push_session_branch(
            git, tmp_path, branch=branch, session_branch=branch, expected_sha="a" * 40,
            prod_branches=["release"],
        )
    assert not any("push" in c for c in git.calls)


def test_op_job_has_a_deadline_below_the_marker_takeover() -> None:
    from am_dev_agent.adapters.coding.op_marker import OP_STALE_SEC

    spec = op_job_manifest("rebase", SID, 1)["spec"]
    assert spec["activeDeadlineSeconds"] == 1500 < OP_STALE_SEC


def test_run_op_keeps_a_peer_flag_added_during_the_op(tmp_path) -> None:
    base = tmp_path / "remotes"
    base.mkdir()
    up = Upstream(base)
    fork = up.remote_sha("main")
    up.commit("feat/x", {"local.txt": "mine\n"}, start=fork)
    up.commit("main", {"up1.txt": "1\n"})
    store = CopyingStore()  # like pg: run_op's copy does not see the peer's write
    store.put(_session(base_sha=fork, flags=["rebase_required", "keep"], op_running="rebase",
                       op_seq=1))

    class PeerGit(GitRunner):
        def run(self, args, **kw):
            if args[:1] == ["push"]:  # a peer merge flags this session meanwhile
                cur = store.get(SID)
                store.patch(SID, {"flags": [*cur.flags, "peer_flag"]})
            return super().run(args, **kw)

    git = PeerGit(token="")
    source = CloneRepoSource(base_url=base.as_uri(), prod_branches=["main", "master"], git=git)
    deps = OpDeps(store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
                  prod_branches=["main", "master"])
    assert run_op("rebase", SID, seq=1, deps=deps) == EXIT_DONE
    assert store.get(SID).flags == ["keep", "peer_flag"]


def test_run_op_deepens_a_shallow_checkout_when_the_fork_point_is_outside_it(tmp_path) -> None:
    base = tmp_path / "remotes"
    base.mkdir()
    up = Upstream(base)
    fork = up.commit("main", {"gone.txt": "old\n"})  # the fork point adds gone.txt
    up.commit("feat/x", {"local.txt": "mine\n"}, start=fork)
    _git(up.work, "checkout", "-q", "main")
    _git(up.work, "rm", "-q", "gone.txt")  # production deletes it later
    _git(up.work, "commit", "-q", "-m", "drop gone.txt")
    _git(up.work, "push", "-q", "origin", "main:main")
    for i in range(5):  # production moves well past the depth-2 window
        main_sha = up.commit("main", {f"up{i}.txt": f"{i}\n"})
    store = MemorySessionStore()
    store.put(_session(base_sha=fork, op_running="rebase", op_seq=1))
    git = GitRunner(token="")
    source = CloneRepoSource(base_url=base.as_uri(), prod_branches=["main", "master"], git=git,
                             depth=2)
    deps = OpDeps(store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
                  prod_branches=["main", "master"], deepen_steps=(1,))
    assert run_op("rebase", SID, seq=1, deps=deps) == EXIT_DONE
    assert up.remote_sha("feat/x^") == main_sha
    assert _git(up.bare, "rev-list", "--count", "main..feat/x") == "1"  # nothing replayed
    assert "gone.txt" not in _git(up.bare, "ls-tree", "--name-only", "feat/x").split()
    assert store.get(SID).changed_files == ["local.txt"]


def test_run_op_refuses_when_there_is_no_common_history(tmp_path) -> None:
    base = tmp_path / "remotes"
    base.mkdir()
    up = Upstream(base)
    main_sha = up.commit("main", {"up.txt": "1\n"})
    _git(up.work, "checkout", "-q", "--orphan", "feat/x")
    _git(up.work, "rm", "-rq", "--cached", ".")
    (up.work / "alone.txt").write_text("x\n", encoding="utf-8")
    _git(up.work, "add", "alone.txt")
    _git(up.work, "commit", "-q", "-m", "orphan")
    _git(up.work, "push", "-q", "origin", "feat/x:feat/x")
    orphan = up.remote_sha("feat/x")
    store = MemorySessionStore()
    store.put(_session(op_running="rebase", op_seq=1))
    git = GitRunner(token="")
    source = CloneRepoSource(base_url=base.as_uri(), prod_branches=["main", "master"], git=git,
                             depth=2)
    deps = OpDeps(store=store, repo_source=source, git=git, workspace_root=tmp_path / "ws",
                  prod_branches=["main", "master"], deepen_steps=(1,))
    assert run_op("rebase", SID, seq=1, deps=deps) == 1
    assert up.remote_sha("feat/x") == orphan and up.remote_sha("main") == main_sha
    result = store.get(SID).op_result
    assert result["status"] == "failed" and "common ancestor" in result["error"]


def test_run_session_points_ops_at_run_op(capsys) -> None:
    from am_dev_agent.worker.run_session import main

    assert main([SID, "--op", "rebase"]) == 2
    assert "am_dev_agent.worker.run_op" in capsys.readouterr().err
