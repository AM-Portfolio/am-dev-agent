"""Stage, source and follow-up are recorded on each run when it is created."""

from __future__ import annotations

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.claude_code import ClaudeCodeAdapter
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.coding.run_facts import add_facts, result_facts
from am_dev_agent.adapters.intake.idempotency import IdempotencyStore
from am_dev_agent.adapters.intake.models import WorkRequest, derive_source
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.model import Evidence, Failure
from am_dev_agent.adapters.workflow.service import advance_work_item
from am_dev_agent.shared.errors import ConflictError
from test_work_api import _client, _FakeAdapter, _token


@pytest.fixture
def registry(monkeypatch):
    client, _ = _client(monkeypatch)
    return client.app.state.deps.coding


def test_evals_are_marked():
    assert derive_source("mcp", "service:evals", False) == "eval"
    assert derive_source("api", "u1", True) == "eval"
    assert derive_source("webhook", "n8n", False) == "webhook"


def test_next_stage_inherits_source(registry):
    first = registry.start_session(backend="claude_code", task="x", requester="service:evals",
                                   repo="am-dev-agent", phase="plan", source="eval")
    assert (first.source, first.follow_up, first.rerun_asked, first.stage) == ("eval", False, False, "plan")
    # A run is listed on the work item only once it finished and was recorded.
    first.status = "coding_done"
    registry.store.put(first)
    advance_work_item(first.work_id, first.id, stage="plan", work_store=registry.work_store,
                      evidence=Evidence(0, (), (), None, None, None, False, None), auto_launch=False)
    item = registry.work_store.get(first.work_id)
    assert item.stages["plan"].session_ids == [first.id]

    nxt = registry.launch_work_stage(item, "plan", requester="u1", rerun_asked=True)

    saved = registry.store.get(nxt.id)
    assert (saved.source, saved.follow_up, saved.rerun_asked, saved.stage) == ("eval", True, True, "plan")


def test_local_run_is_saved_with_its_facts(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.delenv("DEV_AGENT_EXECUTION", raising=False)
    reg = CodingBackendRegistry(adapters=[_FakeAdapter()], store=MemorySessionStore(),
                                work_store=MemoryWorkItemStore())

    run = reg.start_session(backend="claude_code", task="x", requester="u1", phase="review")

    saved = reg.store.get(run.id)
    assert (saved.source, saved.follow_up, saved.stage) == ("api", False, "review")


class _PutLog(MemorySessionStore):
    """Keeps what each put wrote: the memory store itself holds the live object."""

    def put(self, session):
        stored = super().put(session)
        self.__dict__.setdefault("puts", []).append(
            (stored.status, stored.source, stored.stage, stored.follow_up, stored.rerun_asked)
        )
        return stored


def test_the_first_save_of_an_unavailable_run_has_its_facts(monkeypatch):
    monkeypatch.delenv("DEV_AGENT_EXECUTION", raising=False)
    monkeypatch.setattr(ClaudeCodeAdapter, "probe", lambda self: {"available": False})
    store = _PutLog()
    reg = CodingBackendRegistry(adapters=[ClaudeCodeAdapter()], store=store,
                                work_store=MemoryWorkItemStore())

    reg.start_session(backend="claude-code", task="x", requester="u1", phase="review",
                      source="mcp", follow_up=True, rerun_asked=True)

    assert store.puts[0] == ("unavailable", "mcp", "review", True, True)


def test_an_automatic_retry_is_not_a_rerun_asked(registry):
    first = registry.start_session(backend="claude_code", task="x", requester="u1",
                                   repo="am-dev-agent", phase="plan")
    first.status = "coding_done"
    registry.store.put(first)

    # No design was written, so the stage fails and is launched again on its own.
    registry.advance_session_work(first, Evidence(0, (), (), None, None, None, False, None))

    (retry,) = [s for s in registry.store.list(limit=10) if s.id != first.id]
    assert (retry.follow_up, retry.rerun_asked) == (True, False)


def test_a_service_retriggering_is_not_a_person_asking(monkeypatch):
    client, work_store = _client(monkeypatch)
    coding = client.app.state.deps.coding
    item = coding.workflow_engine.new_item(repo="am-x", slug="feat-s", branch="feat/s")
    item.stages["plan"].status = "blocked"
    item = work_store.put(item)

    resp = client.post(f"/api/v1/dev-agent/work/{item.id}/retrigger", json={"stage": "plan"},
                       headers={"Authorization": f"Bearer {_token('service:ci', ['dev-agent-operator'])}"})

    assert resp.status_code == 200, resp.text
    (run,) = coding.store.list(limit=10)
    assert (run.follow_up, run.rerun_asked) == (True, False)


@pytest.mark.parametrize(
    ("requester", "no_push", "expected"),
    [("service:evals", False, "eval"), ("u1", True, "eval"), ("u1", False, "mcp")],
)
def test_intake_records_the_source(registry, tmp_path, requester, no_push, expected):
    intake = WorkIntake(coding=registry, idempotency=IdempotencyStore(path=tmp_path / "idem.json"))

    result = intake.accept(WorkRequest(source="mcp", backend="claude_code", task="x",
                                       requester=requester, no_push=no_push))

    assert registry.store.get(result.session_id).source == expected


def test_ci_failure_run_is_a_webhook_plan(monkeypatch):
    monkeypatch.delenv("DEV_AGENT_WEBHOOK_SECRET", raising=False)
    client, _ = _client(monkeypatch)

    resp = client.post("/api/v1/dev-agent/webhooks/github-failure",
                       json={"repo": "am-x", "branch": "develop", "sha": "abc"})

    assert resp.status_code == 202, resp.text
    saved = client.app.state.deps.coding.store.get(resp.json()["sessionId"])
    assert (saved.source, saved.follow_up, saved.stage) == ("webhook", False, "plan")


@pytest.mark.parametrize(
    ("status", "path", "body"),
    [
        ("blocked", "retrigger", {"stage": "plan"}),
        ("passed", "design/changes", {"feedback": "smaller steps please"}),
    ],
)
def test_a_person_asking_again_is_a_rerun(monkeypatch, status, path, body):
    client, work_store = _client(monkeypatch)
    coding = client.app.state.deps.coding
    item = coding.workflow_engine.new_item(repo="am-x", slug="feat-r", branch="feat/r")
    item.stages["plan"].status = status
    item.stages["plan"].failures = [Failure("no_todo", "missing todo")]
    item = work_store.put(item)

    resp = client.post(f"/api/v1/dev-agent/work/{item.id}/{path}", json=body,
                       headers={"Authorization": f"Bearer {_token('alice', ['jarvis-approver', 'dev-agent-operator'])}"})

    assert resp.status_code == 200, resp.text
    (run,) = coding.store.list(limit=10)
    assert (run.source, run.follow_up, run.rerun_asked, run.stage) == ("api", True, True, "plan")


RESULT_LINE = '{"type":"result","total_cost_usd":0.5,"num_turns":3,"duration_ms":1000}'


def _bare_session():
    return CodingSession(id="code-facts", backend="claude-code", task="x", status="running",
                         requester="u1", created_at=1.0, updated_at=1.0)


def test_two_segments_add_up():
    session = _bare_session()
    add_facts(session, result_facts(RESULT_LINE))
    add_facts(session, result_facts(RESULT_LINE))
    assert (session.cost_usd, session.turns, session.duration_ms) == (1.0, 6, 2000)


def test_a_missing_value_leaves_the_field():
    session = _bare_session()
    add_facts(session, result_facts(RESULT_LINE))
    add_facts(session, result_facts('{"type":"result","num_turns":1}'))
    assert (session.cost_usd, session.turns, session.duration_ms) == (0.5, 4, 1000)


@pytest.mark.parametrize("line", ['{"type":"assistant"}', "not json", "[1]"])
def test_other_lines_give_nothing(line):
    assert result_facts(line) is None


def test_local_facts_survive_a_cancel_that_made_the_exit_save_stale(monkeypatch):
    monkeypatch.delenv("DEV_AGENT_EXECUTION", raising=False)

    class _Stale(MemorySessionStore):
        def put(self, session):
            if session.cost_usd is not None:  # pg: the cancel bumped the version
                raise ConflictError("stale session write")
            return super().put(session)

    reg = CodingBackendRegistry(adapters=[_FakeAdapter()], store=_Stale(),
                                work_store=MemoryWorkItemStore())
    session = _bare_session()
    session.status = "cancelled"
    reg.store.put(session)
    exited = session_from_dict(session_to_dict(session))
    add_facts(exited, result_facts(RESULT_LINE))
    exited.cost_partial = True

    with pytest.raises(ConflictError):
        reg._on_cli_exit(exited)

    saved = reg.store.get(session.id)
    assert (saved.cost_usd, saved.turns, saved.duration_ms, saved.cost_partial) == (0.5, 3, 1000, True)
