"""A Job name that already exists: finished -> delete and retry; still active -> launched.

Every path that sends a session back to `queued` without a resume relaunches the same
Job name. A finished Job keeps that name for ttlSecondsAfterFinished, so counting its
409 as "launched" would leave the session with nothing running for up to an hour.
"""

from __future__ import annotations

import logging
import time

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.dispatch.k8s_job import JobLaunchError, K8sJobDispatcher
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.features.coordination import dispatch_loop

_BODY_SECRET = "ghp_bodyechoabcdefghijklmnopqrstuvwxyz0"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_WORKER_IMAGE", "ghcr.io/example/am-dev-agent:1.2.3")
    monkeypatch.setenv("DEV_AGENT_WORKER_NAMESPACE", "am-dev")
    monkeypatch.setenv("DEV_AGENT_DISPATCH_MAX_ATTEMPTS", "2")


class _ApiError(Exception):
    def __init__(self, status: int, reason: str = "Conflict") -> None:
        self.status, self.reason = status, reason
        self.body = f'{{"message": "echo {_BODY_SECRET}"}}'
        super().__init__(f"({status}) Reason: {reason} HTTP response body: {self.body}")


class FakeK8s:
    """Jobs by name; each has a status dict like the Kubernetes API returns."""

    def __init__(self, *, delete_fails: bool = False) -> None:
        self.jobs: dict[str, dict] = {}
        self.created: list[str] = []
        self.deleted: list[tuple[str, str]] = []
        self.delete_fails = delete_fails

    def create(self, namespace: str, body: dict) -> None:
        name = body["metadata"]["name"]
        if name in self.jobs:
            raise _ApiError(409)
        self.jobs[name] = {"metadata": {"name": name}, "status": {"active": 1}}
        self.created.append(name)

    def read(self, namespace: str, name: str) -> dict:
        return self.jobs[name]

    def delete(self, namespace: str, name: str) -> None:
        self.deleted.append((namespace, name))
        if self.delete_fails:
            raise _ApiError(500, "Internal Server Error")
        self.jobs.pop(name, None)

    def finish(self, name: str, status: dict) -> None:
        self.jobs[name]["status"] = status

    def dispatcher(self) -> K8sJobDispatcher:
        return K8sJobDispatcher(create_job=self.create, read_job=self.read, delete_job=self.delete)


def _session(sid: str = "code-abc123", status: str = "queued") -> CodingSession:
    now = time.time()
    return CodingSession(id=sid, backend="codex", task="t", status=status, requester="t",
                         created_at=now, updated_at=now, repo="am-x")


_LAUNCHES = {
    "session": (lambda d: d.launch(_session()), "am-dev-agent-codex-abc123"),
    "op": (lambda d: d.launch_op("rebase", "code-abc123", 2), "am-dev-agent-op-rebase-code-abc123-a2"),
    "mirror": (lambda d: d.launch_mirror("am-x"), "am-dev-agent-mirror-am-x"),
}
_FINISHED = [
    {"failed": 1, "conditions": [{"type": "Failed", "status": "True"}]},
    {"succeeded": 1, "completionTime": "2026-12-18T10:00:00Z"},
    {"conditions": [{"type": "Complete", "status": "True"}]},
]


@pytest.mark.parametrize("kind", sorted(_LAUNCHES))
@pytest.mark.parametrize("finished", _FINISHED)
def test_finished_job_is_deleted_then_relaunched(kind, finished) -> None:
    launch, name = _LAUNCHES[kind]
    k8s = FakeK8s()
    disp = k8s.dispatcher()
    launch(disp)
    k8s.finish(name, finished)
    with pytest.raises(JobLaunchError) as info:
        launch(disp)
    assert info.value.retryable is True
    assert k8s.deleted == [("am-dev", name)]
    launch(disp)  # the next pass creates a fresh Job under the same name
    assert k8s.created == [name, name]


@pytest.mark.parametrize("kind", sorted(_LAUNCHES))
def test_active_job_counts_as_launched(kind) -> None:
    launch, name = _LAUNCHES[kind]
    k8s = FakeK8s()
    disp = k8s.dispatcher()
    launch(disp)
    launch(disp)  # another replica got there first and it still runs
    assert k8s.created == [name] and k8s.deleted == []


def test_failing_delete_is_retryable_and_logs_no_body(caplog) -> None:
    k8s = FakeK8s(delete_fails=True)
    disp = k8s.dispatcher()
    disp.launch(_session())
    k8s.finish("am-dev-agent-codex-abc123", {"failed": 1})
    caplog.set_level(logging.DEBUG)
    with pytest.raises(JobLaunchError) as info:
        disp.launch(_session())
    assert info.value.retryable is True
    assert info.value.__cause__ is None and info.value.__suppress_context__
    assert _BODY_SECRET not in str(info.value)
    assert _BODY_SECRET not in caplog.text and "500" in caplog.text


def test_other_api_errors_are_not_retryable() -> None:
    def create(namespace, body):
        raise _ApiError(403, "Forbidden")

    with pytest.raises(JobLaunchError) as info:
        K8sJobDispatcher(create_job=create, read_job=None, delete_job=None).launch(_session())
    assert info.value.retryable is False


class _StaleThenOk:
    """Raises a retryable launch error `stale` times, then launches."""

    def __init__(self, stale: int) -> None:
        self.stale = stale
        self.launched: list[str] = []

    def launch(self, session) -> None:
        if self.stale:
            self.stale -= 1
            raise JobLaunchError("dev-agent-x", 409, "finished job removed", retryable=True)
        self.launched.append(session.id)

    def launch_mirror(self, repo) -> None:
        pass


class _Source:
    def has(self, repo):
        return True


def test_retryable_launch_errors_never_pause_the_session() -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease(max_parallel=3)
    store.put(_session("s1"))
    queue.admit("s1", repo="am-x")
    disp, attempts = _StaleThenOk(stale=5), {}
    for _ in range(5):  # more than DEV_AGENT_DISPATCH_MAX_ATTEMPTS=2
        assert dispatch_loop.run_once(queue, lease, store, disp, _Source(), attempts=attempts) == 0
        assert store.get("s1").status == "queued" and queue.contains("s1")
        assert attempts == {}  # not counted as a failed launch
        assert lease.occupants("am-x") == []
    assert dispatch_loop.run_once(queue, lease, store, disp, _Source(), attempts=attempts) == 1
    assert disp.launched == ["s1"]


# ---------------------------------------------------------------- real client wiring


def _fake_kubernetes(monkeypatch, api) -> None:
    """Install a stand-in `kubernetes` package whose BatchV1Api is `api`."""
    import sys
    import types

    pkg = types.ModuleType("kubernetes")
    client = types.ModuleType("kubernetes.client")
    config = types.ModuleType("kubernetes.config")

    class ConfigException(Exception):
        pass

    client.BatchV1Api = lambda: api
    config.ConfigException = ConfigException
    config.load_incluster_config = lambda: None
    config.load_kube_config = lambda: None
    pkg.client, pkg.config = client, config
    monkeypatch.setitem(sys.modules, "kubernetes", pkg)
    monkeypatch.setitem(sys.modules, "kubernetes.client", client)
    monkeypatch.setitem(sys.modules, "kubernetes.config", config)


class _JobsOnlyApi:
    """Only what a Role granting `jobs` (not `jobs/status`) allows."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.exists = True

    def create_namespaced_job(self, namespace, body):
        self.calls.append("create")
        if self.exists:
            raise _ApiError(409)

    def read_namespaced_job(self, name, namespace):
        self.calls.append("read")
        return {"status": {"failed": 1}}

    def delete_namespaced_job(self, name, namespace, propagation_policy=None):
        self.calls.append(f"delete:{propagation_policy}")
        self.exists = False


def test_real_client_reads_the_job_not_its_status_subresource(monkeypatch) -> None:
    api = _JobsOnlyApi()
    _fake_kubernetes(monkeypatch, api)
    disp = K8sJobDispatcher()
    with pytest.raises(JobLaunchError) as info:
        disp.launch(_session())
    assert info.value.retryable is True
    assert api.calls == ["create", "read", "delete:Background"]
    disp.launch(_session())
    assert api.calls[-1] == "create"


def test_status_subresource_reader_is_not_used(monkeypatch) -> None:
    class StatusOnlyApi(_JobsOnlyApi):
        read_namespaced_job = None  # would need `get` on jobs/status

        def read_namespaced_job_status(self, name, namespace):
            return {"status": {"failed": 1}}

    api = StatusOnlyApi()
    _fake_kubernetes(monkeypatch, api)
    with pytest.raises(JobLaunchError) as info:
        K8sJobDispatcher().launch(_session())
    assert info.value.retryable is False  # the read failed: no delete, no relaunch
    assert not any(c.startswith("delete") for c in api.calls)
