"""One table says what every stage did, in the API and in the PR."""

from __future__ import annotations

import json

import pytest

from am_dev_agent.adapters.coding.stream_detail import parse_work_summary
from am_dev_agent.adapters.workflow.summary import build_summary, render_markdown, with_summary
from tests.features.test_plan_approval_api import _auth, world  # noqa: F401


def _stage(name, files=(), used=("am-requirement",), summary=""):
    rows = [{"path": p, "added": a, "removed": r} for p, a, r in files]
    return {"name": name, "status": "passed", "summary": summary,
            "skills": {"used": None if used is None else list(used)},
            "changes": {"files": rows, "added": sum(a for _, a, _ in files),
                        "removed": sum(r for _, _, r in files)}}


def _progress(*stages):
    return {"workId": "w", "repo": "am-x", "slug": "gate", "state": "ready", "stages": list(stages)}


@pytest.mark.parametrize("lines, size", [(100, "S"), (101, "M"), (500, "M"), (501, "L")])
def test_size(lines, size):
    assert build_summary(_progress(_stage("plan", [("a", lines, 0)])))["size"] == size


def test_a_file_changed_in_two_stages_counts_once():
    s = build_summary(_progress(_stage("plan", [("a", 2, 0)]), _stage("implement", [("a", 3, 1)])))
    assert (s["files"], s["added"], s["removed"]) == (1, 5, 1)


def test_the_diff_against_the_target_wins_over_adding_stages():
    against = {"files": [{"path": "a", "added": 3, "removed": 0}], "added": 3, "removed": 0}
    s = build_summary(_progress(_stage("plan", [("a", 9, 9)])), against_target=against)
    assert (s["added"], s["removed"]) == (3, 0)


def test_markdown_lists_stages_and_files_and_says_when_skills_are_unknown():
    text = render_markdown(build_summary(_progress(
        _stage("plan", [("docs/a.md", 3, 0)], summary="Wrote a | b"),
        _stage("implement", used=None), _stage("test", used=()))))
    assert "| plan | passed | am-requirement | Wrote a \\| b | 1 file, +3 -0 |" in text
    assert "| implement | passed | not recorded |" in text
    assert "| test | passed | none |" in text
    assert "`docs/a.md` +3 -0" in text


def test_a_rerun_replaces_the_block_and_keeps_other_text():
    body = with_summary("Written by a person", "first")
    body = with_summary(body + "\nand this too", "second")
    assert body.count("<!-- dev-agent-summary -->") == 2 // 2
    assert "Written by a person" in body and "and this too" in body
    assert "second" in body and "first" not in body


def test_work_summary_is_the_first_line_of_the_final_answer():
    line = json.dumps({"type": "result", "result": "## Done\nAdded add().\nMore.\n"})
    assert parse_work_summary(line) == "Done"
    assert parse_work_summary(json.dumps({"type": "result", "result": "DEV_AGENT_RESULT: {}"})) == ""
    token = "ghp_" + "a" * 36
    masked = parse_work_summary(json.dumps({"type": "result", "result": f"used {token}"}))
    assert token not in masked and "***" in masked


def test_the_summary_route(world):  # noqa: F811
    client, _, plan, _ = world
    r = client.get(f"/api/v1/dev-agent/work/{plan.work_id}/summary", headers=_auth("alice"))
    assert r.status_code == 200, r.text
    assert r.json()["size"] == "S" and r.json()["markdown"].startswith("### Dev agent")


def test_the_pr_body_carries_the_summary(world, monkeypatch):  # noqa: F811
    from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
    from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener

    _, reg, plan, _ = world
    item = reg.work_store.get(plan.work_id)
    for stage in item.stages.values():
        stage.status = "passed"
    reg.work_store.put(item)
    opener = StubPrOpener()
    manager = MergeManager(
        store=reg.store, tracker=ChangeTracker(), worktrees=reg.worktrees,
        pr_opener=opener, lease=reg.lease, work_store=reg.work_store)
    reg.store.patch(plan.id, {"branch": "feature/gate"})
    manager.enqueue(plan.id)
    body = opener.opened[0]["body"]
    assert "<!-- dev-agent-summary -->" in body and "| plan |" in body
    assert "Human merge only" in body
    opened_at = reg.store.get(plan.id).pr_opened_at
    assert opened_at is not None
    manager.enqueue(plan.id)  # the same PR again keeps its first date
    assert reg.store.get(plan.id).pr_opened_at == opened_at


def test_an_existing_pr_gets_the_new_block_and_keeps_what_people_wrote(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from am_dev_agent.adapters.merge.manager import GhPrOpener

    calls: list[list[str]] = []
    old = json.dumps({"url": "https://x/pull/7", "body": with_summary("By a person", "old")})

    def run(cmd, **_kw):
        calls.append(cmd)
        if cmd[2] == "create":
            return SimpleNamespace(returncode=1, stdout="", stderr="a pull request already exists")
        return SimpleNamespace(returncode=0, stdout=old, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    url = GhPrOpener().open_pr(
        repo="am-x", branch="feature/g", title="t", body=with_summary("fresh", "new"))
    assert url == "https://x/pull/7"
    edited = calls[-1][calls[-1].index("--body") + 1]
    assert calls[-1][2] == "edit" and "By a person" in edited
    assert "new" in edited and "\nold\n" not in edited


def test_a_first_time_failure_is_still_an_error(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from am_dev_agent.adapters.merge.manager import GhPrOpener
    from am_dev_agent.shared.errors import BadRequestError

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(
        returncode=1, stdout="", stderr="no permission"))
    with pytest.raises(BadRequestError):
        GhPrOpener().open_pr(repo="am-x", branch="b", title="t", body="b")
