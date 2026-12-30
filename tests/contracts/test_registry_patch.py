"""Registry answer / submit_ask / cancel / expiry write through store.patch on every store."""

from __future__ import annotations

import time

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_policy.policy import PendingPrompt
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.shared.errors import BadRequestError
from session_fixtures import STORES, build_store, make_session, run_together


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture(params=STORES)
def reg(request, tmp_path):
    store = build_store(request, tmp_path)
    return CodingBackendRegistry(
        store=store,
        lease=MemoryRepoLease(),
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        tracker=ChangeTracker(),
        temporal=InProcessCoordinator(),
        spawn_queue=GlobalSpawnQueue(max_parallel=8, max_depth=100),
    )


def _waiting(reg, sid="code-w1", *, asked_at=None):
    s = make_session(sid, status="waiting_for_user")
    s.pending_prompt = PendingPrompt(
        question="which?", options=["a", "b"], recommended="b", phase="plan",
        asked_at=asked_at or time.time(), timeout_sec=600,
    )
    s.logs = ["start"]
    reg.store.put(s)
    return sid


def test_answer_sets_fields_and_persists(reg):
    sid = _waiting(reg)
    out = reg.answer(sid, choice="a")
    got = reg.store.get(sid)
    for s in (out, got):
        assert (s.status, s.last_answer, s.pending_prompt) == ("running", "a", None)
        assert s.logs == ["start", "user_answered phase=plan choice='a'"]
    with pytest.raises(BadRequestError):
        reg.answer(sid, choice="a")


def test_answer_rejects_bad_choice_without_writing(reg):
    sid = _waiting(reg)
    v = reg.store.get(sid).version
    with pytest.raises(BadRequestError):
        reg.answer(sid, choice="zzz")
    got = reg.store.get(sid)
    assert got.status == "waiting_for_user" and got.version == v


def test_submit_ask_waits_then_auto_resolves(reg):
    sid = "code-a1"
    s = make_session(sid, status="running")
    s.session_policy.autonomy = "ask_always"
    reg.store.put(s)
    out = reg.submit_ask(sid, question="q?", options=["x", "y"], recommended="y", phase="review")
    got = reg.store.get(sid)
    for s in (out, got):
        # the ask is a review ask; the run stays what it was started as
        assert s.status == "waiting_for_user" and s.session_policy.phase == "implement"
        assert s.pending_prompt.phase == "review"
        assert (s.pending_prompt.options, s.pending_prompt.recommended) == (["x", "y"], "y")
        assert s.logs[-1].startswith("waiting_for_user phase=review")
    reg.store.patch(sid, {"session_policy": {**_policy(got), "autonomy": "autonomous"}})
    out = reg.submit_ask(sid, question="q2?", options=["m", "n"], recommended="m", phase="implement")
    assert (out.status, out.last_answer, out.pending_prompt) == ("running", "m", None)
    assert reg.store.get(sid).logs[-1].startswith("ask_auto_resolved phase=implement")


def _policy(s):
    from am_dev_agent.adapters.session_store.codec import session_to_dict

    return session_to_dict(s)["session_policy"]


def test_expired_ask_keeps_waiting(reg):
    sid = _waiting(reg, asked_at=time.time() - 10_000)
    got = reg.get_session(sid)
    assert (got.status, got.last_answer) == ("waiting_for_user", None)
    assert got.pending_prompt is not None


def test_cancel_sets_cancelled_and_persists(reg):
    reg.store.put(make_session("code-x1", status="running"))
    out = reg.cancel_session("code-x1")
    got = reg.store.get("code-x1")
    for s in (out, got):
        assert s.status == "cancelled" and "cancelled by operator" in s.logs
    again = reg.cancel_session("code-x1")
    assert again.status == "cancelled" and again.logs.count("cancelled by operator") == 1
    assert reg.cancel_session("code-none") is None


def test_concurrent_answer_and_worker_patch_lose_nothing(reg):
    for r in range(10):
        sid = _waiting(reg, f"code-r{r}")
        answer = lambda: reg.answer(sid, choice="a")  # noqa: E731
        worker = lambda: reg.store.patch(sid, {"vendor_session_id": "v-9", "changed_files": ["f.py"]})  # noqa: E731
        run_together(answer, worker)
        got = reg.store.get(sid)
        assert (got.status, got.last_answer, got.pending_prompt) == ("running", "a", None), r
        assert (got.vendor_session_id, got.changed_files) == ("v-9", ["f.py"]), r
