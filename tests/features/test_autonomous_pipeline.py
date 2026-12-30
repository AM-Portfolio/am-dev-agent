"""Tests for external worktrees, autonomous pipeline, deploy stage, notifications, and P0/P1 queue."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Evidence, Wait
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.adapters.workflow.validators import validate_deploy
from am_dev_agent.app import create_app


class _StubAdapter(CodingBackendAdapter):
    backend_id = "claude-code"
    title = "Claude"
    kind = "cli"

    def probe(self) -> dict:
        return {"id": self.backend_id, "available": True}

    def start(self, *, task: str, requester: str, repo: str | None = None, store, session_id: str | None = None, **facts) -> CodingSession:
        now = time.time()
        return CodingSession(
            id=session_id or store.new_id(),
            backend=self.backend_id,
            task=task,
            status="queued",
            requester=requester,
            created_at=now,
            updated_at=now,
            repo=repo,
            **facts,
        )


def test_autonomous_mode_still_waits_for_design_approval(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    work_store = MemoryWorkItemStore()
    reg = CodingBackendRegistry(
        adapters=[_StubAdapter()],
        store=MemorySessionStore(),
        work_store=work_store,
    )
    s1 = reg.start_session(
        backend="claude-code",
        task="build feature z",
        requester="bot",
        repo="am-x",
        phase="plan",
        autonomy="autonomous",
        priority=50,
        slug="feat-z",
        gates={"plan": "require_approval"},
    )
    reg.store.patch(s1.id, {"status": "completed"})
    ev = Evidence(
        commits_ahead=0,
        changed_files=(),
        todo_open=(),
        plan_result={"plan": {"todo": [{"text": "step 1", "done": False}]}},
        review_result=None,
        check_exit=None,
        check_configured=False,
        pr_url=None,
    )
    action = reg.advance_session_work(s1, ev)
    assert action == Wait("implement", "awaiting_approval")


def test_deploy_stage_validator_and_auto_skip() -> None:
    ev_skip = Evidence(
        commits_ahead=1, changed_files=("a.py",), todo_open=(),
        plan_result=None, review_result=None,
        check_exit=None, check_configured=False, pr_url="https://pr/1",
        deploy_configured=False, deploy_exit=None,
    )
    assert validate_deploy(ev_skip) == []

    eng = WorkflowEngine(default_specs())
    item = eng.new_item(repo="am-x", slug="d", branch="feature/d")
    for st in ("plan", "implement", "test", "review", "pr"):
        item.stages[st].status = "passed"
    recorded = eng.record(item, "deploy", ev_skip, session_id="s-dep")
    assert recorded.stages["deploy"].status == "skipped"

    ev_fail = Evidence(
        commits_ahead=1, changed_files=("a.py",), todo_open=(),
        plan_result=None, review_result=None,
        check_exit=None, check_configured=False, pr_url="https://pr/1",
        deploy_configured=True, deploy_exit=1,
    )
    assert validate_deploy(ev_fail)[0].code == "deploy_failed"


def test_pr_raised_emits_notification(monkeypatch, tmp_path) -> None:
    sent: list[dict] = []
    monkeypatch.setenv("DEV_AGENT_NOTIFY_WEBHOOK_URL", "https://notify.example/hook")
    import requests
    monkeypatch.setattr(requests, "post", lambda url, json=None, timeout=5: sent.append(json))

    store = MemorySessionStore()
    now = time.time()
    sess = CodingSession(
        id="s-pr", backend="claude-code", task="feat pr",
        status="coding_done", requester="alice", created_at=now, updated_at=now,
        repo="am-x", branch="feature/pr", flags=["review_complete"],
    )
    store.put(sess)
    mgr = MergeManager(
        store=store, tracker=ChangeTracker(),
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        pr_opener=StubPrOpener(),
    )
    mgr.enqueue("s-pr")
    assert len(sent) == 1
    assert sent[0]["kind"] == "pr_raised"
    assert "stub-feature-pr" in sent[0]["prUrl"]


def test_github_failure_webhook_assigns_p0_for_main_and_p1_for_develop(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    queue = GlobalSpawnQueue()
    reg = CodingBackendRegistry(
        adapters=[_StubAdapter()],
        store=MemorySessionStore(),
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        spawn_queue=queue,
        work_store=MemoryWorkItemStore(),
    )
    client = TestClient(create_app(coding=reg))

    r_feat = client.post("/api/v1/dev-agent/webhooks/github-failure", json={
        "repo": "am-x", "branch": "feature/abc", "sha": "111", "url": "https://gh/1",
    })
    assert r_feat.status_code == 202 and r_feat.json()["priorityLabel"] == "P2"
    assert r_feat.json()["status"] == "paused"
    assert r_feat.json()["pauseReason"] == "awaiting_approval"
    assert r_feat.json()["approvalRequired"] is True
    assert r_feat.json()["mcpTool"] == "dev_agent_approve_session"
    assert "/approve" in r_feat.json()["approveEndpoint"]
    assert isinstance(r_feat.json()["notifiedChannels"], list)

    r_dev = client.post("/api/v1/dev-agent/webhooks/github-failure", json={
        "repo": "am-x", "branch": "develop", "sha": "222", "url": "https://gh/2",
    })
    assert r_dev.status_code == 202 and r_dev.json()["priorityLabel"] == "P1"

    r_main = client.post("/api/v1/dev-agent/webhooks/github-failure", json={
        "repo": "am-x", "branch": "main", "sha": "333", "url": "https://gh/3",
    })
    assert r_main.status_code == 202 and r_main.json()["priorityLabel"] == "P0"

    assert r_main.json()["priority"] > r_dev.json()["priority"] > r_feat.json()["priority"]

    # Approving the paused awaiting_approval session queues/resumes it
    import base64, json as _json
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    pay = base64.urlsafe_b64encode(_json.dumps({"sub": "alice", "roles": ["dev-agent-operator"]}).encode()).rstrip(b"=").decode()
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    r_app = client.post(
        f"/api/v1/dev-agent/sessions/{r_main.json()['sessionId']}/approve",
        headers={"Authorization": f"Bearer {hdr}.{pay}."},
    )
    assert r_app.status_code == 200
    assert r_app.json()["item"]["status"] == "queued"
    assert r_app.json()["approvedBy"] == "alice"
