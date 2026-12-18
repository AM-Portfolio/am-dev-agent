"""Remote execution: cancel, changes and rebase without a local worktree (Task 10)."""

from __future__ import annotations

import subprocess
import threading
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
    assert lease.occupants("am-x") == []
    assert queue.stats()["running"] == 0
    assert store.get(SID).worktree_path == "/workspace/wt-am-x-feat-x"  # pod path untouched
    assert any("cancelled" in line for line in store.get(SID).logs)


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


def test_remote_rebase_concurrent_requests_launch_once() -> None:
    for r in range(20):
        sid = f"code-race{r}"
        store, disp = MemorySessionStore(), FakeDispatcher()
        store.put(_session(sid))
        merge = _merge(store, dispatcher=disp)
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def go() -> None:
            try:
                barrier.wait(5)
                merge.rebase_session(sid)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=go) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert errors == []
        assert disp.ops == [("rebase", sid, 1)], f"round {r}: {disp.ops}"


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


def test_run_session_points_ops_at_run_op(capsys) -> None:
    from am_dev_agent.worker.run_session import main

    assert main([SID, "--op", "rebase"]) == 2
    assert "am_dev_agent.worker.run_op" in capsys.readouterr().err
