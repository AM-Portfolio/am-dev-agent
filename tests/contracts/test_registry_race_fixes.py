"""Registry writes keep concurrent changes made between its read and its patch (deterministic)."""

from __future__ import annotations

import time

import pytest

import am_dev_agent.adapters.coding.registry as regmod
from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_policy.policy import PendingPrompt
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.shared.errors import ConflictError
from session_fixtures import STORES, build_store, make_session


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture(params=STORES)
def reg(request, tmp_path):
    return regmod.CodingBackendRegistry(
        store=build_store(request, tmp_path),
        lease=MemoryRepoLease(),
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        tracker=ChangeTracker(),
        temporal=InProcessCoordinator(),
        spawn_queue=GlobalSpawnQueue(max_parallel=8, max_depth=100),
    )


def _inject_after_draft(monkeypatch, reg, sid):
    """Right after the registry snapshots the session, a worker writes and the pump appends."""
    real = regmod.draft
    fired = []
    shared = not type(reg.store).__name__.startswith("Pg")

    def racing(stored):
        out = real(stored)
        if not fired:
            fired.append(1)
            reg.store.patch(sid, {"vendor_session_id": "v-9"}, append_logs=["patched line"])
            if shared:  # memory / fs hand out the live object; the runtime pump appends in place
                reg.store.get(sid).logs.append("pump line")
        return out

    monkeypatch.setattr(regmod, "draft", racing)
    return shared


def _check(reg, sid, shared):
    got = reg.store.get(sid)
    assert got.vendor_session_id == "v-9"
    assert "patched line" in got.logs
    if shared:
        assert "pump line" in got.logs


def _waiting(reg, sid):
    s = make_session(sid, status="waiting_for_user")
    s.pending_prompt = PendingPrompt(question="q?", options=["a", "b"], recommended="b",
                                     phase="plan", asked_at=time.time(), timeout_sec=600)
    reg.store.put(s)


def test_answer_keeps_concurrent_worker_write_and_pump_lines(reg, monkeypatch):
    _waiting(reg, "code-q1")
    shared = _inject_after_draft(monkeypatch, reg, "code-q1")
    out = reg.answer("code-q1", choice="a")
    assert (out.status, out.last_answer) == ("running", "a")
    _check(reg, "code-q1", shared)
    assert reg.store.get("code-q1").logs[-1] == "user_answered phase=plan choice='a'"


def test_submit_ask_keeps_concurrent_worker_write_and_pump_lines(reg, monkeypatch):
    s = make_session("code-q2", status="running")
    s.session_policy.autonomy = "ask_always"
    reg.store.put(s)
    shared = _inject_after_draft(monkeypatch, reg, "code-q2")
    out = reg.submit_ask("code-q2", question="q?", options=["x", "y"], phase="review")
    assert out.status == "waiting_for_user"
    _check(reg, "code-q2", shared)


def test_cancel_keeps_concurrent_worker_write_and_pump_lines(reg, monkeypatch):
    reg.store.put(make_session("code-q3", status="running"))
    shared = _inject_after_draft(monkeypatch, reg, "code-q3")
    assert reg.cancel_session("code-q3").status == "cancelled"
    _check(reg, "code-q3", shared)
    assert "cancelled by operator" in reg.store.get("code-q3").logs


def test_expiry_keeps_concurrent_worker_write(reg, monkeypatch):
    s = make_session("code-q4", status="waiting_for_user")
    s.pending_prompt = PendingPrompt(question="q?", options=["a", "b"], recommended="b",
                                     phase="plan", asked_at=time.time() - 10_000, timeout_sec=60)
    reg.store.put(s)
    shared = _inject_after_draft(monkeypatch, reg, "code-q4")
    assert reg.get_session("code-q4").last_answer == "b"
    _check(reg, "code-q4", shared)


def test_submit_ask_retries_once_on_conflict(reg, monkeypatch):
    s = make_session("code-q5", status="running")
    s.session_policy.autonomy = "ask_always"
    reg.store.put(s)
    real_patch = reg.store.patch
    calls = []

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise ConflictError("injected")
        return real_patch(*a, **kw)

    monkeypatch.setattr(reg.store, "patch", flaky)
    out = reg.submit_ask("code-q5", question="q?", options=["x", "y"], phase="review")
    assert out.status == "waiting_for_user" and len(calls) == 2
    assert reg.store.get("code-q5").pending_prompt.question == "q?"
