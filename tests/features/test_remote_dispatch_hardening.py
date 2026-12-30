"""Remote dispatch hardening: env allowlist, fail-fast config, races and retry caps."""

from __future__ import annotations

import logging

import pytest

from am_dev_agent.adapters.dispatch.job_manifest import (
    mirror_job_manifest,
    op_job_manifest,
    session_job_manifest,
)
from am_dev_agent.adapters.dispatch.k8s_job import JobLaunchError, K8sJobDispatcher
from am_dev_agent.adapters.dispatch.remote_config import RemoteConfigError, check_remote_config
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.features.coordination import dispatch_loop
from am_dev_agent.features.coordination.dispatch_thread import build_dispatch_thread
from test_remote_dispatch import (  # same directory (pytest prepend import mode)
    FakeDispatcher,
    FakeRepoSource,
    FakeRuntime,
    _literal_env,
    _queued,
    _registry,
    _secret_refs,
    _session,
    _worker_env,
)

_TOKEN = "glpat-SuperSecret0123456789"


# --- I1: env allowlist --------------------------------------------------------------


def test_unknown_or_credential_like_env_never_reaches_the_manifest(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_FOO_PASS", "hunter2-pass")
    monkeypatch.setenv("DEV_AGENT_X_DSN", "postgres://h/db?sslmode=require")
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", f"https://{_TOKEN}@git.example.com/org")
    monkeypatch.setenv("DEV_AGENT_HERMES_URL", "https://hermes.example.com/api?api_key=abc123xyz")
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_URL", "https://oh.example.com/?token=t0ken")
    m = session_job_manifest(_session("code-abc123"))
    env = _literal_env(m)
    assert "DEV_AGENT_FOO_PASS" not in env and "DEV_AGENT_X_DSN" not in env
    assert "DEV_AGENT_GIT_BASE_URL" not in env
    assert "DEV_AGENT_HERMES_URL" not in env and "DEV_AGENT_OPENHANDS_URL" not in env
    dumped = repr(m)
    for leaked in ("hunter2", _TOKEN, "abc123xyz", "t0ken", "sslmode"):
        assert leaked not in dumped


def test_allowlisted_clean_values_are_copied(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", "https://github.com/example-org")
    env = _literal_env(session_job_manifest(_session("code-abc123")))
    assert env["DEV_AGENT_GIT_BASE_URL"] == "https://github.com/example-org"
    assert env["DEV_AGENT_QUEUE"] == "redis"


def test_new_dev_agent_name_not_on_allowlist_is_not_copied(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_BRAND_NEW_SETTING", "plain-value")
    env = _literal_env(session_job_manifest(_session("code-abc123")))
    assert "DEV_AGENT_BRAND_NEW_SETTING" not in env


def test_redis_url_is_an_optional_secret_ref(monkeypatch) -> None:
    _worker_env(monkeypatch)
    refs = _secret_refs(session_job_manifest(_session("code-abc123")))
    assert refs["DEV_AGENT_REDIS_URL"]["optional"] is True
    assert refs["DEV_AGENT_REDIS_URL"]["key"] == "DEV_AGENT_REDIS_URL"


def test_cli_jobs_run_as_non_root_and_the_mirror_job_keeps_the_image_user(monkeypatch) -> None:
    _worker_env(monkeypatch)
    for m in (session_job_manifest(_session("code-abc123")), op_job_manifest("push", "code-abc123")):
        ctx = m["spec"]["template"]["spec"]["securityContext"]
        assert ctx["runAsUser"] == 1000 and ctx["runAsNonRoot"] is True
    # the mirror job writes the shared volume, which is root-owned
    assert "securityContext" not in mirror_job_manifest("am-repo")["spec"]["template"]["spec"]


def test_cli_login_volume_is_mounted_only_into_session_jobs(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_CLI_HOME_PVC", "cli-home")

    def claims(m):
        volumes = m["spec"]["template"]["spec"]["volumes"]
        return [v["persistentVolumeClaim"]["claimName"] for v in volumes if "persistentVolumeClaim" in v]

    session = session_job_manifest(_session("code-abc123"))
    assert "cli-home" in claims(session)  # one shared volume by default
    mounts = session["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]
    assert {"name": "cli-home", "mountPath": "/home/node"} in mounts
    assert _literal_env(session)["HOME"] == "/home/node"
    # a subscription login would otherwise bring the owner's claude.ai connectors with it
    assert _literal_env(session)["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert "cli-home" not in claims(op_job_manifest("push", "code-abc123"))
    assert "cli-home" not in claims(mirror_job_manifest("am-repo"))


def _claim(backend):
    session = _session("code-abc123")
    session.backend = backend
    volumes = session_job_manifest(session)["spec"]["template"]["spec"]["volumes"]
    return next(v["persistentVolumeClaim"]["claimName"] for v in volumes if v["name"] == "cli-home")


def test_every_cli_shares_the_login_volume_by_default(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_CLI_HOME_PVC", "cli-home")
    monkeypatch.delenv("DEV_AGENT_CLI_HOME_PER_CLI", raising=False)
    # live dev has the one volume; asking for <name>-<cli> would leave the Job Pending
    assert {_claim(b) for b in ("claude-code", "codex", "cursor", "antigravity")} == {"cli-home"}


def test_each_cli_gets_its_own_login_volume_when_asked(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_CLI_HOME_PVC", "cli-home")
    monkeypatch.setenv("DEV_AGENT_CLI_HOME_PER_CLI", "1")

    assert _claim("claude-code") == "cli-home"
    assert _claim("codex") == "cli-home-codex"
    assert _claim("cursor") == "cli-home-cursor"


def test_no_cli_login_volume_unless_configured(monkeypatch) -> None:
    _worker_env(monkeypatch)
    monkeypatch.delenv("DEV_AGENT_CLI_HOME_PVC", raising=False)
    session = session_job_manifest(_session("code-abc123"))
    assert "cli-home" not in repr(session)

# --- I3: remote mode fails fast on local-only state -----------------------------------


def _valid_remote(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    monkeypatch.setenv("DEV_AGENT_QUEUE", "redis")
    monkeypatch.setenv("DEV_AGENT_LEASE", "redis")
    monkeypatch.setenv("DEV_AGENT_SESSION_STORE", "pg")
    monkeypatch.setenv("DEV_AGENT_EVENT_LOG", "pg")
    monkeypatch.setenv("DEV_AGENT_WORKER_IMAGE", "ghcr.io/example/am-dev-agent:1.2.3")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DEV_AGENT_QUEUE", "memory"),
        ("DEV_AGENT_LEASE", "memory"),
        ("DEV_AGENT_SESSION_STORE", "memory"),
        ("DEV_AGENT_SESSION_STORE", "fs"),
        ("DEV_AGENT_EVENT_LOG", "fs"),
        ("DEV_AGENT_WORKER_IMAGE", ""),
    ],
)
def test_remote_config_rejects_local_only_settings(monkeypatch, name, value) -> None:
    _valid_remote(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(RemoteConfigError, match=name):
        check_remote_config()


def test_remote_config_accepts_shared_state(monkeypatch) -> None:
    _valid_remote(monkeypatch)
    check_remote_config()


def test_inprocess_mode_needs_no_shared_state(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "inprocess")
    monkeypatch.setenv("DEV_AGENT_QUEUE", "memory")
    check_remote_config()  # no-op outside remote mode


def test_create_app_and_dispatch_thread_fail_fast(tmp_path, monkeypatch) -> None:
    from am_dev_agent.app import create_app

    _valid_remote(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_QUEUE", "memory")
    reg = _registry(tmp_path, FakeRuntime(), MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease())
    with pytest.raises(RemoteConfigError, match="DEV_AGENT_QUEUE"):
        create_app(coding=reg)
    with pytest.raises(RemoteConfigError, match="DEV_AGENT_QUEUE"):
        build_dispatch_thread(reg)


# --- I4: races after dequeue --------------------------------------------------------


class CancelRacingStore(MemorySessionStore):
    """get() still says queued; the operator cancels just before the guarded patch."""

    def patch(self, session_id, fields, *, expect_status=None, append_logs=()):
        stored = self._sessions.get(session_id)
        if stored is not None and stored.status == "queued":
            stored.status = "cancelled"
        return super().patch(session_id, fields, expect_status=expect_status, append_logs=append_logs)


def test_cancel_between_dequeue_and_launch_launches_nothing() -> None:
    store, queue, lease = CancelRacingStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1"))
    disp = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, FakeRepoSource()) == 0
    assert disp.launched == []
    assert lease.occupants("am-x") == []
    assert queue.stats()["queued"] == 0 and queue.stats()["running"] == 0


class AdmitOnceQueue(GlobalSpawnQueue):
    def __init__(self) -> None:
        super().__init__()
        self.admits = 0

    def admit(self, session_id, *, repo=None, priority=0):
        self.admits += 1
        if self.admits > 1:
            raise RuntimeError("redis down")
        return super().admit(session_id, repo=repo, priority=priority)


def test_failed_requeue_pauses_session() -> None:
    store, queue, lease = MemorySessionStore(), AdmitOnceQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1"))
    assert dispatch_loop.run_once(queue, lease, store, FakeDispatcher(fail=True), FakeRepoSource()) == 0
    s = store.get("s1")
    assert s.status == "paused" and s.pause_reason == "dispatch_failed"
    assert queue.stats()["queued"] == 0 and queue.stats()["running"] == 0
    assert lease.occupants("am-x") == []


# --- minors -------------------------------------------------------------------------


def test_permanent_launch_errors_pause_after_max_attempts(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_DISPATCH_MAX_ATTEMPTS", "2")
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1"))
    attempts: dict[str, int] = {}
    bad = FakeDispatcher(fail=True)
    assert dispatch_loop.run_once(queue, lease, store, bad, FakeRepoSource(), attempts=attempts) == 0
    assert store.get("s1").status == "queued" and queue.stats()["queued"] == 1
    assert dispatch_loop.run_once(queue, lease, store, bad, FakeRepoSource(), attempts=attempts) == 0
    s = store.get("s1")
    assert s.status == "paused" and s.pause_reason == "dispatch_failed"
    assert queue.stats()["queued"] == 0 and queue.stats()["running"] == 0
    assert lease.occupants("am-x") == [] and "s1" not in attempts


def test_successful_launch_clears_attempts() -> None:
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1"))
    attempts: dict[str, int] = {}
    dispatch_loop.run_once(queue, lease, store, FakeDispatcher(fail=True), FakeRepoSource(), attempts=attempts)
    assert attempts == {"s1": 1}
    assert dispatch_loop.run_once(queue, lease, store, FakeDispatcher(), FakeRepoSource(), attempts=attempts) == 1
    assert attempts == {}


class FailingMirrorDispatcher(FakeDispatcher):
    """The mirror Job cannot produce a mirror (the repo is not on the git remote)."""

    def launch_mirror(self, repo: str) -> None:
        super().launch_mirror(repo)
        raise RuntimeError("finished job deleted")


def test_missing_repo_stops_mirror_launches_and_pauses_sessions(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_DISPATCH_MAX_ATTEMPTS", "2")
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1", repo="gone"), _session("s2", repo="gone"))
    disp, source = FailingMirrorDispatcher(), FakeRepoSource({"gone"})
    attempts: dict[str, int] = {}
    for _ in range(5):
        assert dispatch_loop.run_once(queue, lease, store, disp, source, attempts=attempts) == 0
    assert disp.mirrors == ["gone", "gone"]
    for sid in ("s1", "s2"):
        s = store.get(sid)
        assert s.status == "paused" and s.pause_reason == "dispatch_failed"
        assert any("no mirror for repo gone" in line for line in s.logs)
    assert queue.stats()["queued"] == 0 and queue.stats()["running"] == 0
    assert lease.occupants("gone") == [] and attempts == {}


def test_mirror_job_still_running_does_not_count_as_a_failed_attempt(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_DISPATCH_MAX_ATTEMPTS", "2")
    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1", repo="am-slow"))
    attempts: dict[str, int] = {}
    for _ in range(5):
        dispatch_loop.run_once(
            queue, lease, store, FakeDispatcher(), FakeRepoSource({"am-slow"}), attempts=attempts
        )
    assert store.get("s1").status == "queued" and attempts == {}


def test_repo_source_error_does_not_launch_a_mirror() -> None:
    class Broken:
        def has(self, repo: str) -> bool:
            raise OSError("mirror volume not mounted")

    store, queue, lease = MemorySessionStore(), GlobalSpawnQueue(), MemoryRepoLease()
    _queued(store, queue, _session("s1"))
    disp = FakeDispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, Broken()) == 0
    assert disp.mirrors == [] and disp.launched == []
    assert store.get("s1").status == "queued" and queue.stats()["queued"] == 1


class _ApiException(Exception):
    def __init__(self) -> None:
        self.status, self.reason = 422, "Unprocessable Entity"
        self.body = f'{{"message": "bad env GIT_TOKEN={_TOKEN}"}}'
        super().__init__(f"({self.status}) Reason: {self.reason} HTTP response body: {self.body}")


def test_k8s_error_logs_only_status_and_reason(monkeypatch, caplog) -> None:
    _worker_env(monkeypatch)

    def create(namespace: str, body: dict) -> None:
        raise _ApiException()

    caplog.set_level(logging.DEBUG)
    with pytest.raises(JobLaunchError) as info:
        K8sJobDispatcher(create_job=create).launch(_session("code-abc123"))
    assert info.value.status == 422
    assert _TOKEN not in str(info.value) and info.value.__cause__ is None
    assert info.value.__suppress_context__
    assert _TOKEN not in caplog.text and "422" in caplog.text
