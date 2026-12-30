"""Remote execution: the API only queues; the dispatch loop launches one Job per session."""

from __future__ import annotations

import os
import re
import threading
import time

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.dispatch.inprocess import InProcessDispatcher
from am_dev_agent.adapters.dispatch.k8s_job import (
    JobLaunchError,
    K8sJobDispatcher,
    job_name,
    mirror_job_manifest,
    op_job_manifest,
    session_job_manifest,
)
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.features.coordination import dispatch_loop
from am_dev_agent.features.coordination.dispatch_thread import DispatchThread
from am_dev_agent.shared.errors import BadRequestError

_SECRETS = {
    "DEV_AGENT_PG_URL": "postgresql://dev_agent:pg-pass-123@pg:5432/am",
    "DEV_AGENT_REDIS_PASSWORD": "redis-pass-456",
    "DEV_AGENT_REDIS_URL": "redis://:redis-pass-456@redis:6379/5",
    "GIT_TOKEN": "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "DEV_AGENT_WEBHOOK_SECRET": "hook-secret-789",
}
_DNS1123 = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_CHAT_MEMORY_SEED", "0")
    monkeypatch.setenv("DEV_AGENT_REPO_PARALLEL_MAX", "3")


class FakeRuntime:
    def __init__(self) -> None:
        self.spawned: list[str] = []
        self.on_ask = None
        self.on_exit = None

    def can_spawn(self, backend: str) -> bool:
        return True

    def spawn(self, session, **kw):
        self.spawned.append(session.id)
        return object()

    def is_alive(self, session_id: str) -> bool:
        return False

    def cancel(self, session_id: str) -> None:
        pass


class FakeDispatcher:
    def __init__(self, fail: bool = False) -> None:
        self.launched: list[str] = []
        self.mirrors: list[str] = []
        self.ops: list[tuple[str, str]] = []
        self.fail = fail

    def launch(self, session: CodingSession) -> None:
        if self.fail:
            raise RuntimeError("k8s api down")
        self.launched.append(session.id)

    def launch_mirror(self, repo: str) -> None:
        self.mirrors.append(repo)

    def launch_op(self, op: str, session_id: str) -> None:
        self.ops.append((op, session_id))


class FakeRepoSource:
    def __init__(self, missing: set[str] | None = None) -> None:
        self.missing = missing or set()

    def has(self, repo: str) -> bool:
        return repo not in self.missing


def _session(sid: str, repo: str | None = "am-x", status: str = "queued", **kw) -> CodingSession:
    now = time.time()
    return CodingSession(
        id=sid, backend="codex", task="add the thing", status=status,
        requester="t", created_at=now, updated_at=now, repo=repo, **kw,
    )


def _queued(store, queue, *sessions: CodingSession) -> None:
    for s in sessions:
        store.put(s)
        queue.admit(s.id, repo=s.repo)


def _registry(tmp_path, runtime, store, queue, lease) -> CodingBackendRegistry:
    return CodingBackendRegistry(
        store=store,
        lease=lease,
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        temporal=InProcessCoordinator(),
        runtime=runtime,
        spawn_queue=queue,
        work_store=MemoryWorkItemStore(),
    )


# --- API side: queue only -------------------------------------------------------------


def test_remote_start_queues_and_does_not_spawn(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    runtime, store, queue, lease = FakeRuntime(), MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = _registry(tmp_path, runtime, store, queue, lease)
    s = reg.start_session(backend="codex", task="add the thing", requester="t", repo="am-x")
    assert s.status == "queued"
    assert runtime.spawned == []
    assert store.get(s.id).status == "queued"
    assert queue.stats()["queued"] == 1 and queue.stats()["running"] == 0
    assert lease.occupants("am-x") == []  # the dispatch loop takes the lease, not the API
    assert s.branch and s.slug  # the worker needs the branch name
    assert s.worktree_path is None


def test_remote_resume_requeues_without_spawning(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    runtime, store, queue, lease = FakeRuntime(), MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = _registry(tmp_path, runtime, store, queue, lease)
    store.put(_session("code-p1", status="paused", pause_reason="limit_hit"))
    s = reg.resume_session("code-p1")
    assert s.status == "queued" and s.resume_count == 1 and s.pause_reason is None
    assert runtime.spawned == []
    assert queue.stats()["queued"] == 1


def test_inprocess_start_is_unchanged(tmp_path, monkeypatch) -> None:
    stub = tmp_path / ("codex-stub.cmd" if os.name == "nt" else "codex-stub")
    stub.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
    if os.name != "nt":
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    runtime, store, queue, lease = FakeRuntime(), MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = _registry(tmp_path, runtime, store, queue, lease)
    s = reg.start_session(backend="codex", task="add the thing", requester="t", repo="am-x")
    assert runtime.spawned == [s.id]  # in-process: the API spawns the CLI itself
    assert [r.session_id for r in lease.occupants("am-x")] == [s.id]
    assert queue.stats()["running"] == 1


def test_remote_mode_does_not_pause_running_sessions_at_startup(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    runtime, store, queue, lease = FakeRuntime(), MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    reg = _registry(tmp_path, runtime, store, queue, lease)
    store.put(_session("code-r1", status="running"))
    assert reg.recover_orphans() == []  # the CLI runs in a worker pod, not here
    assert store.get("code-r1").status == "running"


def test_app_starts_dispatch_thread_only_in_remote_mode(tmp_path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from am_dev_agent.app import create_app

    import am_dev_agent.app as app_module
    from am_dev_agent.adapters.dispatch import remote_config

    # Shared-state config is checked in test_remote_dispatch_hardening; here the
    # injected in-memory registry runs, so the fail-fast check is bypassed.
    monkeypatch.setattr(app_module, "check_remote_config", lambda: None)
    monkeypatch.setattr(remote_config, "check_remote_config", lambda: None)

    def app_for(mode: str):
        monkeypatch.setenv("DEV_AGENT_EXECUTION", mode)
        reg = _registry(tmp_path, FakeRuntime(), MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease())
        return create_app(coding=reg)

    assert app_for("inprocess").state.dispatch_thread is None
    app = app_for("remote")
    thread = app.state.dispatch_thread
    with TestClient(app):
        assert thread.is_alive()
    assert not thread.is_alive()


# --- dispatch loop ----------------------------------------------------------------


def test_dispatch_loop_launches_up_to_global_cap() -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(max_parallel=2), MemoryRepoLease()
    _queued(store, queue, _session("s1"), _session("s2"), _session("s3", repo="am-y"))
    disp = FakeDispatcher()
    n = dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource())
    assert n == 2
    assert disp.launched == ["s1", "s2"]
    assert queue.stats()["queued"] == 1 and queue.stats()["running"] == 2
    assert {r.session_id for r in lease.occupants("am-x")} == {"s1", "s2"}
    assert store.get("s3").status == "queued"
    assert dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource()) == 0


def test_dispatch_loop_skips_repo_at_lease_cap(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_REPO_PARALLEL_MAX", "1")
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(max_parallel=5), MemoryRepoLease()
    lease.acquire("am-x", "already-running")
    _queued(store, queue, _session("s1", repo="am-x"), _session("s2", repo="am-y"))
    disp = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource()) == 1
    assert disp.launched == ["s2"]
    assert queue.stats()["queued"] == 1
    assert store.get("s1").status == "queued"
    assert [r.session_id for r in lease.occupants("am-x")] == ["already-running"]


def test_unmirrored_repo_launches_mirror_job_and_stays_queued() -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1", repo="am-new"), _session("s2", repo="am-new"))
    disp = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource({"am-new"})) == 0
    assert disp.mirrors == ["am-new"]  # once per pass, not once per waiting session
    assert disp.launched == []
    assert store.get("s1").status == "queued"
    assert queue.stats()["queued"] == 2 and queue.stats()["running"] == 0
    assert lease.occupants("am-new") == []


def test_launch_failure_requeues_and_is_not_lost_or_doubled() -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1"))
    assert dispatch_loop.run_once(queue, lease, store, FakeDispatcher(fail=True), FakeRepoSource()) == 0
    assert queue.stats()["queued"] == 1 and queue.stats()["running"] == 0
    assert lease.occupants("am-x") == []
    assert store.get("s1").status == "queued"
    ok = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, ok, FakeRepoSource()) == 1
    assert dispatch_loop.run_once(queue, lease, store, ok, FakeRepoSource()) == 0
    assert ok.launched == ["s1"]


def test_lease_denied_after_dequeue_requeues() -> None:
    class RacyLease(MemoryRepoLease):
        def acquire(self, repo, session_id, owner=None):  # another replica took the last slot
            raise BadRequestError("repo lease full")

    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), RacyLease()
    _queued(store, queue, _session("s1"))
    disp = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource()) == 0
    assert disp.launched == []
    assert queue.stats()["queued"] == 1 and queue.stats()["running"] == 0


def test_session_no_longer_queued_is_dropped_from_queue() -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1", status="cancelled"))
    queue.admit("ghost", repo="am-x")  # queue entry without a session row
    disp = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource()) == 0
    assert disp.launched == []
    assert queue.stats()["queued"] == 0 and queue.stats()["running"] == 0
    assert lease.occupants("am-x") == []


def test_dispatch_thread_runs_ticks_and_stops() -> None:
    ticks = threading.Event()
    thread = DispatchThread(lambda: ticks.set() or 0, interval_sec=0.01)
    thread.start()
    assert ticks.wait(2)
    thread.stop()
    assert not thread.is_alive()


# --- dispatchers ------------------------------------------------------------------


def _worker_env(monkeypatch) -> None:
    for k, v in _SECRETS.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DEV_AGENT_QUEUE", "redis")
    monkeypatch.setenv("DEV_AGENT_REDIS_HOST", "redis")
    monkeypatch.setenv("DEV_AGENT_WORKER_IMAGE", "ghcr.io/example/am-dev-agent:1.2.3")
    monkeypatch.setenv("DEV_AGENT_WORKER_NAMESPACE", "am-dev")
    monkeypatch.setenv("DEV_AGENT_WORKER_SERVICE_ACCOUNT", "am-dev-agent-worker")
    monkeypatch.setenv("DEV_AGENT_WORKER_SECRET", "am-dev-agent-worker-env")


def _literal_env(manifest: dict) -> dict[str, str]:
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e["value"] for e in container["env"] if "value" in e}


def _secret_refs(manifest: dict) -> dict[str, dict]:
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e["valueFrom"]["secretKeyRef"] for e in container["env"] if "valueFrom" in e}


def test_k8s_job_manifest_has_expected_shape(monkeypatch) -> None:
    _worker_env(monkeypatch)
    m = session_job_manifest(_session("code-abc123"))
    assert m["kind"] == "Job" and m["metadata"]["name"] == "dev-agent-codex-code-abc123"
    assert m["metadata"]["namespace"] == "am-dev"
    labels = m["metadata"]["labels"]
    assert labels["app"] == "am-dev-agent-worker" and labels["session"] == "code-abc123"
    assert m["spec"]["template"]["metadata"]["labels"]["session"] == "code-abc123"
    assert m["spec"]["backoffLimit"] == 0
    assert m["spec"]["ttlSecondsAfterFinished"] == 3600
    pod = m["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["serviceAccountName"] == "am-dev-agent-worker"
    c = pod["containers"][0]
    assert c["image"] == "ghcr.io/example/am-dev-agent:1.2.3"
    assert c["command"] == ["python", "-m", "am_dev_agent.worker.run_session", "code-abc123"]
    assert any("emptyDir" in v for v in pod["volumes"])
    assert c["volumeMounts"][0]["name"] in {v["name"] for v in pod["volumes"]}
    env = _literal_env(m)
    assert env["DEV_AGENT_QUEUE"] == "redis" and env["DEV_AGENT_REDIS_HOST"] == "redis"
    for value in env.values():
        assert not any(secret in value for secret in _SECRETS.values())
        assert not re.search(r"(ghp_|gho_|github_pat_|://[^/\s]*:[^/\s]*@)", value)
        assert not re.search(r"(?i)(password|secret|token)", value)
    for name in _SECRETS:
        assert name not in env
    refs = _secret_refs(m)
    assert set(refs) == {
        "DEV_AGENT_PG_URL", "DEV_AGENT_REDIS_URL", "DEV_AGENT_REDIS_USERNAME", "DEV_AGENT_REDIS_PASSWORD",
        "GIT_TOKEN", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY",
    }
    assert {r["name"] for r in refs.values()} == {"am-dev-agent-worker-env"}
    assert all(r["key"] == name for name, r in refs.items())


def test_resumed_session_gets_its_own_job_name(monkeypatch) -> None:
    _worker_env(monkeypatch)
    m = session_job_manifest(_session("code-abc123", resume_count=2))
    assert m["metadata"]["name"] == "dev-agent-codex-code-abc123-r2"
    assert m["metadata"]["labels"]["backend"] == "codex"


def test_op_and_mirror_manifests(monkeypatch) -> None:
    _worker_env(monkeypatch)
    op = op_job_manifest("rebase", "code-abc123", 2)
    assert op["spec"]["template"]["spec"]["containers"][0]["command"] == [
        "python", "-m", "am_dev_agent.worker.run_op", "rebase", "code-abc123", "--seq", "2",
    ]
    assert op["metadata"]["labels"]["op"] == "rebase"
    assert op["metadata"]["name"] == "dev-agent-op-rebase-code-abc123-a2"
    assert _DNS1123.match(op["metadata"]["name"])
    assert op["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
    assert "GIT_TOKEN" in _secret_refs(op) and "GIT_TOKEN" not in _literal_env(op)
    mirror = mirror_job_manifest("am-Dev_Agent")
    assert mirror["spec"]["template"]["spec"]["containers"][0]["command"] == [
        "python", "-m", "am_dev_agent.mirror", "--repo", "am-Dev_Agent",
    ]
    assert _DNS1123.match(mirror["metadata"]["name"])
    assert "GIT_TOKEN" in _secret_refs(mirror)


@pytest.mark.parametrize(
    "ident", ["code-abc123", "Code_ABC..123", "x" * 120, "--weird--", "UPPER/slash"]
)
def test_job_name_is_valid_dns1123(ident: str) -> None:
    name = job_name("dev-agent", ident)
    assert len(name) <= 63 and _DNS1123.match(name), name


def test_long_ids_keep_distinct_job_names() -> None:
    assert job_name("dev-agent", "a" * 100 + "1") != job_name("dev-agent", "a" * 100 + "2")


class _ApiError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"status {status}")
        self.status = status


def test_k8s_launch_is_idempotent_on_already_exists(monkeypatch) -> None:
    _worker_env(monkeypatch)
    created: list[str] = []

    def create(namespace: str, body: dict) -> None:
        if body["metadata"]["name"] in created:
            raise _ApiError(409)
        created.append(body["metadata"]["name"])

    def read(namespace: str, name: str) -> dict:
        return {"status": {"active": 1}}  # still running

    disp = K8sJobDispatcher(create_job=create, read_job=read, delete_job=lambda ns, name: None)
    disp.launch(_session("code-abc123"))
    disp.launch(_session("code-abc123"))  # another replica got there first: still success
    assert created == ["dev-agent-codex-code-abc123"]


def test_k8s_launch_raises_other_api_errors(monkeypatch) -> None:
    _worker_env(monkeypatch)

    def create(namespace: str, body: dict) -> None:
        raise _ApiError(403)

    with pytest.raises(JobLaunchError) as info:
        K8sJobDispatcher(create_job=create).launch(_session("code-abc123"))
    assert info.value.status == 403


def test_inprocess_dispatcher_spawns_mirrors_and_runs_ops() -> None:
    runtime = FakeRuntime()
    refreshed: list[str] = []
    ran: list[str] = []

    class Source:
        def refresh(self, repo: str) -> str:
            refreshed.append(repo)
            return "sha"

    disp = InProcessDispatcher(runtime=runtime, repo_source=Source(), ops={"rebase": ran.append})
    disp.launch(_session("s1"))
    disp.launch_mirror("am-x")
    disp.launch_op("rebase", "s1")
    assert runtime.spawned == ["s1"] and refreshed == ["am-x"] and ran == ["s1"]
    with pytest.raises(BadRequestError):
        disp.launch_op("nope", "s1")
