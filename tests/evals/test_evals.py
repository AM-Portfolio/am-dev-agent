"""Eval cases, sync, runner, checks, judge and compare, against in-memory fakes."""

from __future__ import annotations

import json

import pytest

from evals import cases as cases_mod
from evals import checks, compare, judges, run, sync

SHA = "a" * 40


def _case(case_id="c1", **over):
    data = {"id": case_id, "repo": "am-x", "base_sha": SHA, "stage": "plan", "task": "add y"} | over
    return cases_mod.parse(data)


@pytest.mark.parametrize("bad", [
    {"base_sha": ""}, {"base_sha": "main"}, {"id": "Bad Id"}, {"stage": "deploy"}, {"task": " "},
    {"task": "use token ghp_" + "a" * 36},
])
def test_a_bad_case_is_rejected(bad):
    with pytest.raises(ValueError):
        _case(**bad)


def test_every_case_in_git_is_valid():
    found = cases_mod.load()
    assert len({c.id for c in found}) == len(found) == 10


class FakeLangfuse:
    def __init__(self):
        self.items, self.links, self.scores, self.sessions = {}, {}, {}, {}

    def create_dataset(self, name):
        self.dataset = name

    def upsert_item(self, item_id, body):
        self.items[item_id] = body

    def trace_for(self, session):
        return self.sessions.get(session["id"])

    def link(self, run_name, item_id, trace_id):
        self.links[(run_name, item_id)] = trace_id

    def score(self, trace_id, name, value, comment=""):
        self.scores[(trace_id, name)] = value


def test_syncing_twice_creates_no_duplicates():
    lf = FakeLangfuse()
    sync.sync([_case(), _case("c2")], lf)
    sync.sync([_case(), _case("c2")], lf)
    assert len(lf.items) == 2 and lf.dataset == "dev-agent-cases"


class FakeApi:
    def __init__(self, lf, *, cost=0.3, limit=99, pr_mode="stub"):
        self.lf, self.cost, self.limit, self.pr_mode, self.started = lf, cost, limit, pr_mode, []

    def health(self):
        return {"prMode": self.pr_mode}

    def start(self, body):
        if len(self.started) >= self.limit:
            raise run.DailyLimit("daily feature limit reached")
        self.started.append(body)
        sid = f"s{len(self.started)}"
        self.lf.sessions[sid] = {"id": f"t-{sid}", "metadata": {"costUsd": self.cost, "skillsMissed": []},
                                 "scores": {"stage_passed": 1}, "observations": []}
        return sid

    def get(self, sid):
        return {"id": sid, "status": "coding_done", "changedFiles": ["docs/x/PLAN.md"],
                "result": {"design": "the plan", "plan": {"files": ["PLAN.md"]}}}


def _run(tmp_path, api, lf, cases=None, **kw):
    return run.run_cases(cases or [_case(), _case("c2"), _case("c3")], "r1", api, lf,
                         state_dir=tmp_path, poll_sec=0, **kw)


def test_a_run_links_scores_and_never_pushes(tmp_path):
    lf = FakeLangfuse()
    api = FakeApi(lf)
    assert _run(tmp_path, api, lf) == "done"
    body = api.started[0]
    assert body["noPush"] is True and body["baseSha"] == SHA and body["phase"] == "plan"
    assert lf.links[("r1", "dev-agent-c1")] == "t-s1"
    assert lf.scores[("t-s1", "no_code_changed")] == 1
    assert _run(tmp_path, api, lf) == "done" and len(api.started) == 3  # resume starts nothing again


def test_the_runner_stops_at_the_cap_and_at_the_daily_limit(tmp_path):
    lf = FakeLangfuse()
    api = FakeApi(lf, cost=1.5)
    assert _run(tmp_path / "a", api, lf, cap_usd=2) == "cap" and len(api.started) == 2
    api = FakeApi(lf, limit=1)
    assert _run(tmp_path / "b", api, lf) == "daily-limit"
    api.limit = 99
    assert _run(tmp_path / "b", api, lf) == "done" and len(api.started) == 3


def test_a_server_that_opens_prs_is_refused(tmp_path):
    lf = FakeLangfuse()
    api = FakeApi(lf, pr_mode="github")
    with pytest.raises(RuntimeError, match="stub"):
        _run(tmp_path, api, lf)
    assert not api.started


def test_a_run_that_could_not_be_judged_is_an_error_not_a_fail(tmp_path):
    lf = FakeLangfuse()
    api = FakeApi(lf)
    api.get = lambda sid: {"id": sid, "status": "paused"}
    _run(tmp_path, api, lf, cases=[_case()])
    assert not lf.scores and json.loads((tmp_path / "r1.json").read_text())["c1"]["status"] == "pending"


def test_a_plan_that_edits_code_fails():
    session = {"changedFiles": [], "result": {"design": "d", "plan": {"files": ["PLAN.md"]}}}
    trace = {"metadata": {"skillsMissed": ["x"], "turns": 99}, "scores": {},
             "observations": [{"name": "Write", "input": {"file_path": "/work/wt/src/a.py"}},
                              {"name": "Write", "input": {"file_path": "/work/wt/docs/x/PLAN.md"}}]}
    got = checks.check(_case(), session, trace)
    assert got["no_code_changed"] == 0 and got["required_skills_ok"] == 0
    assert got["plan_files"] == 1 and got["within_limits"] == 0 and got["stage_ok"] == 0


def test_a_judge_reply_that_is_not_a_score_is_an_error():
    assert judges.judge("task", "design", lambda _: '{"score": 0.8, "reason": "ok"}') == (0.8, "ok")
    for bad in ("sure!", '{"score": 7}', '{"reason": "x"}'):
        with pytest.raises(judges.JudgeError):
            judges.judge("task", "design", lambda _: bad)
    assert judges.agreement({"a": 0.9, "b": 0.2, "c": 0.7}, {"a": 1, "b": 0, "c": 0}) == (2, 3)


def test_a_lowered_score_is_listed_as_worse():
    before = {"c1": {"j": 0.9, "s": 1}, "c2": {"j": 0.5}}
    after = {"c1": {"j": 0.4, "s": 1}, "c2": {"j": 0.7}, "c3": {"j": 1}}
    got = compare.compare(before, after)
    assert got["worse"] == ["c1 j 0.9 -> 0.4"] and got["better"] == ["c2 j 0.5 -> 0.7"]
    assert got["unchanged"] == ["c1 s 1"] and got["only_one_run"] == ["c3 j"]


def test_the_client_reads_tool_replies():
    from evals import clients

    assert clients.DevAgent._parse(False, '{"ok": true, "sessionId": "s"}')["sessionId"] == "s"
    with pytest.raises(clients.DailyLimit):
        clients.DevAgent._parse(True, "Error: daily feature limit reached (10/10)")
    with pytest.raises(RuntimeError):
        clients.DevAgent._parse(True, "boom")


def test_a_started_session_whose_reply_quotes_the_limit_is_not_a_limit():
    from evals import clients

    assert clients.DevAgent._parse(False, '{"ok": true, "task": "raise the daily feature limit"}')["ok"]


def test_an_unfinished_session_is_attached_to_again_not_replaced(tmp_path):
    lf = FakeLangfuse()
    api = FakeApi(lf)
    done = api.get
    api.get = lambda sid: {"id": sid, "status": "paused"}
    assert _run(tmp_path, api, lf, cases=[_case()]) == "pending"
    api.get = done
    assert _run(tmp_path, api, lf, cases=[_case()]) == "done" and len(api.started) == 1


def test_an_attempt_without_a_trace_still_counts_toward_the_cap(tmp_path):
    lf = FakeLangfuse()
    api = FakeApi(lf)
    lf.trace_for = lambda session: None
    assert _run(tmp_path, api, lf, cap_usd=2) == "cap" and len(api.started) == 2
    assert api.started[0]["autonomy"] == "manual"
    assert api.started[0]["idempotency_key"] != api.started[1]["idempotency_key"]


def test_a_refused_write_is_not_a_code_change():
    trace = {"observations": [{"name": "Write", "level": "ERROR", "input": {"file_path": "/w/src/a.py"}}]}
    assert checks.check(_case(), {}, trace)["no_code_changed"] == 1
