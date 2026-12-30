"""Ways around the design gate found in review; each must stay closed."""

from __future__ import annotations

import subprocess

import pytest

from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.workflow.evidence import list_changed_files
from am_dev_agent.shared.errors import BadRequestError
from tests.features.test_design_first import _item, _start
from tests.features.test_plan_approval_api import _auth, _phases, world  # noqa: F401
from tests.features.test_workflow_wiring import _registry


@pytest.fixture
def coding(monkeypatch):
    return _registry(monkeypatch)


# -- which requests need a design --------------------------------------------

@pytest.mark.parametrize("task", [
    "fix the login crash",
    "add retry logic and get it code review ready",
    "add an mcp tool from the repo catalog",
])
def test_request_with_no_phase_starts_as_plan(coding, task):
    reg, _ = coding
    assert _start(reg, task=task).session_policy.phase == "plan"


@pytest.mark.parametrize("phase", ["coding", "impl", "pr", "deploy", "merge"])
def test_other_phase_names_do_not_get_around_the_gate(coding, phase):
    reg, _ = coding
    assert _start(reg, phase=phase).session_policy.phase == "plan"


def test_finished_work_cannot_be_reused_to_write_more_code(coding):
    reg, work_store = coding
    item = _item(work_store, "done", approved="human:owner")
    for stage in item.stages.values():
        stage.status = "passed"
    work_store.put(item)
    with pytest.raises(BadRequestError, match="already finished"):
        _start(reg, phase="implement", slug="done")


# -- resume ------------------------------------------------------------------

def _paused(reg, work_id: str, phase: str):
    s = new_remote_session(
        session_id="code-old", backend="claude_code", task="t", requester="u", repo="am-x", slug="old"
    )
    s.status, s.work_id = "paused", work_id
    s.session_policy = default_session_policy(phase=phase)
    reg.store.put(s)
    return s


def test_old_paused_implement_session_cannot_resume(coding):
    reg, work_store = coding
    item = _item(work_store, "old")
    _paused(reg, item.id, "implement")
    with pytest.raises(BadRequestError, match="design"):
        reg.resume_session("code-old")


def test_paused_implement_session_resumes_once_approved(coding):
    reg, work_store = coding
    item = _item(work_store, "old", approved="human:owner")
    _paused(reg, item.id, "implement")
    assert reg.resume_session("code-old").status == "queued"


# -- approval ----------------------------------------------------------------

def test_agent_token_cannot_approve_over_http(world):  # noqa: F811
    client, reg, plan, _ = world
    r = client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("agent:claude"))
    assert r.status_code == 403, r.text
    assert _phases(reg) == ["plan"]
    assert reg.work_store.get(plan.work_id).plan_approved_by is None


def test_failed_launch_leaves_the_design_approvable(world, monkeypatch):  # noqa: F811
    client, reg, plan, _ = world
    url = f"/api/v1/dev-agent/sessions/{plan.id}/approve"
    with monkeypatch.context() as m:
        def _boom(*_a, **_kw):
            raise BadRequestError("same work already in progress")

        m.setattr(reg, "launch_work_stage", _boom)
        assert client.post(url, headers=_auth("alice")).status_code == 400
    assert reg.work_store.get(plan.work_id).plan_approved_by is None
    assert client.post(url, headers=_auth("alice")).status_code == 200
    assert _phases(reg) == ["implement", "plan"]


def test_cliq_click_after_approval_launches_nothing(world):  # noqa: F811
    from am_dev_agent.adapters.notifications import sign_action_token

    client, reg, plan, _ = world
    url = (f"/api/v1/dev-agent/sessions/{plan.id}/action?decision=approve"
           f"&token={sign_action_token(plan.id, 'approve')}")
    client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    for s in reg.store.list(limit=20):
        reg.store.patch(s.id, {"status": "completed"})
    again = client.post(url)
    assert again.status_code == 200 and "Already Approved" in again.text
    assert _phases(reg) == ["implement", "plan"]


def test_another_session_of_the_work_does_not_approve_the_design(world):  # noqa: F811
    _, reg, plan, _ = world
    other = new_remote_session(
        session_id="code-ci", backend="claude_code", task="t", requester="ci", repo="am-x", slug="gate"
    )
    other.work_id = plan.work_id
    reg.store.put(other)
    assert reg.awaiting_design(other) is None


def test_failed_change_request_keeps_the_design_waiting(world, monkeypatch):  # noqa: F811
    client, reg, plan, _ = world

    def _boom(*_a, **_kw):
        raise BadRequestError("same work already in progress")

    monkeypatch.setattr(reg, "launch_work_stage", _boom)
    r = client.post(f"/api/v1/dev-agent/work/{plan.work_id}/design/changes",
                    json={"feedback": "x"}, headers=_auth("alice"))
    assert r.status_code == 400
    assert reg.work_store.get(plan.work_id).stages["plan"].status == "passed"


# -- CI failure --------------------------------------------------------------

def test_ci_failure_session_is_told_to_plan_only(world, monkeypatch):  # noqa: F811
    monkeypatch.delenv("DEV_AGENT_WEBHOOK_SECRET")  # send the webhook unsigned
    client, reg, _, _ = world
    r = client.post("/api/v1/dev-agent/webhooks/github-failure",
                    json={"repo": "am-x", "branch": "develop", "sha": "abc"})
    assert r.status_code == 202, r.text
    s = reg.store.get(r.json()["sessionId"])
    assert s.slug and f"docs/{s.slug}/PLAN.md" in s.task
    assert "Do not change code" in s.task
    assert reg.work_store.get(s.work_id).slug == s.slug


# -- renames -----------------------------------------------------------------

def test_a_file_moved_into_docs_still_shows_where_it_came_from(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t",
                        *args], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "app.py").write_text("print('x')\n" * 20, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    base = subprocess.run(["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    (tmp_path / "docs").mkdir()
    git("mv", "app.py", "docs/app.py")
    git("commit", "-qm", "move")
    assert "app.py" in list_changed_files(tmp_path, base)


# -- second review ------------------------------------------------------------

@pytest.mark.parametrize("task", [
    "implement the billing plan",
    "add the endpoint from the spec",
    "code the new architecture",
])
def test_a_guessed_plan_still_gets_the_plan_instruction(coding, task):
    reg, _ = coding
    s = _start(reg, task=task, slug="guess")
    assert s.session_policy.phase == "plan"
    assert "docs/guess/PLAN.md" in s.task


@pytest.mark.parametrize("implement", ["passed", "skipped"])
def test_work_already_past_implement_is_not_stuck(coding, implement):
    reg, work_store = coding
    item = _item(work_store, "old")
    item.stages["implement"].status = implement
    work_store.put(item)
    _paused(reg, item.id, "test")
    assert reg.resume_session("code-old").status == "queued"
    reg.cancel_session("code-old")
    s = _start(reg, phase="test", slug="old", work_id=item.id, approver=True)
    assert s.session_policy.phase == "test"


def test_an_old_approval_link_cannot_approve_a_newer_design(world):  # noqa: F811
    _, reg, plan, _ = world
    item = reg.work_store.get(plan.work_id)
    item.stages["plan"].session_ids.append("code-newer-plan")
    reg.work_store.put(item)
    assert reg.awaiting_design(plan) is None


def test_service_account_cannot_approve(world):  # noqa: F811
    client, reg, plan, _ = world
    r = client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve",
                    headers=_auth("service-account-hub"))
    assert r.status_code == 403, r.text
    assert _phases(reg) == ["plan"]
