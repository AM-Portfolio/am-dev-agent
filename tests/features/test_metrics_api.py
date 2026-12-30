"""GET /api/v1/dev-agent/metrics/daily and the dev_agent_daily_metrics MCP tool."""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.app import create_app
from am_dev_agent.features.metrics.rollup import IST

URL = "/api/v1/dev-agent/metrics/daily"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_MCP_ENABLED", "1")


def _hdr(*roles: str) -> dict[str, str]:
    tok = jwt.encode({"sub": "u1", "realm_access": {"roles": list(roles)}}, "dev", algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}


VIEWER = _hdr("jarvis-viewer")


def _app() -> tuple[TestClient, CodingBackendRegistry]:
    coding = CodingBackendRegistry(store=MemorySessionStore(), work_store=MemoryWorkItemStore())
    return TestClient(create_app(coding=coding)), coding


def _at(days_ago: int = 0) -> float:
    """Noon IST, `days_ago` days back (never later than now, so a run before noon is not in the future)."""
    now = datetime.now(IST)
    day = now.date() - timedelta(days=days_ago)
    return min(datetime(day.year, day.month, day.day, 12, tzinfo=IST), now).timestamp()


def _day(days_ago: int = 0) -> str:
    return (datetime.now(IST).date() - timedelta(days=days_ago)).isoformat()


def _run(coding, sid: str, *, at: float, status: str = "completed", **kw) -> None:
    finished = at if status in {"completed", "failed", "review"} else None
    coding.store.put(CodingSession(
        id=sid, backend="codex", task="SECRET-TASK", status=status, requester="human:a",
        created_at=at, updated_at=at, finished_at=finished, repo="am-x", source="api",
        logs=["SECRET-LOG"], **kw,
    ))


def _item(coding, slug: str, *, at: float, **kw):
    engine = WorkflowEngine(default_specs(), now=lambda: at)
    item = engine.new_item(repo="am-x", slug=slug, branch=f"feature/{slug}")
    for key, value in kw.items():
        setattr(item, key, value)
    return coding.work_store.put(item)


def test_viewer_gets_today_by_default() -> None:
    client, coding = _app()
    _run(coding, "code-1", at=_at(), verdict="failed", error="exit_1 SECRET-ERROR")
    r = client.get(URL, headers=VIEWER)
    assert r.status_code == 200
    body = r.json()
    assert [d["date"] for d in body["days"]] == [_day()]
    assert body["days"][0]["runIds"] == ["code-1"]
    assert "SECRET" not in r.text


def test_needs_a_token_and_a_read_role() -> None:
    client, _ = _app()
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=_hdr("nobody")).status_code == 403


@pytest.mark.parametrize("query", [
    {"from": _day(90), "to": _day()},  # 91 days
    {"from": _day(), "to": _day(1)},
    {"from": "yesterday"},
    {"to": "2026-13-01"},
])
def test_bad_range_is_400(query) -> None:
    client, _ = _app()
    assert client.get(URL, params=query, headers=VIEWER).status_code == 400


def test_ninety_days_with_no_runs_has_empty_rows() -> None:
    client, _ = _app()
    r = client.get(URL, params={"from": _day(89), "to": _day()}, headers=VIEWER)
    assert r.status_code == 200
    days = r.json()["days"]
    assert len(days) == 90
    assert all(d["runs"]["total"] == 0 and d["runIds"] == [] for d in days)


def test_rollup_gets_history_live_review_and_items() -> None:
    client, coding = _app()
    done = _item(coding, "done", at=_at(), finished_at=_at())
    old = _item(coding, "old", at=_at(40))
    # The first try is long before the range; only history makes today's run a retry.
    _run(coding, "code-old", at=_at(40), status="failed", work_id=old.id, stage="implement")
    _run(coding, "code-new", at=_at(), status="review", work_id=old.id, stage="implement")
    _run(coding, "code-run", at=_at(), status="running", work_id=done.id, stage="plan")
    body = client.get(URL, headers=VIEWER).json()
    (day,) = body["days"]
    assert day["runIds"] == ["code-new"]
    assert day["runs"]["retries"] == 1
    assert day["work"]["finished"] == 1
    assert body["now"]["running"] == 1


def test_repo_and_eval_filters() -> None:
    client, coding = _app()
    _run(coding, "code-1", at=_at())
    _run(coding, "code-eval", at=_at(), no_push=True)

    def ids(**params):
        return client.get(URL, params=params, headers=VIEWER).json()["days"][0]["runIds"]

    assert ids() == ["code-1"]
    assert sorted(ids(include="eval")) == ["code-1", "code-eval"]
    assert ids(repo="am-other") == []


def test_mcp_tool_returns_the_same_days() -> None:
    pytest.importorskip("mcp")
    from am_dev_agent.mcp.tools import dev_agent_daily_metrics

    client, coding = _app()
    _run(coding, "code-1", at=_at(1), cost_usd=0.5)
    assert inspect.iscoroutinefunction(dev_agent_daily_metrics)  # it must not block the loop
    out = asyncio.run(dev_agent_daily_metrics(date_from=_day(1), date_to=_day(), repo="am-x"))
    route = client.get(URL, params={"from": _day(1), "to": _day(), "repo": "am-x"}, headers=VIEWER)
    assert out["ok"] is True
    assert out["days"] == route.json()["days"]
    assert asyncio.run(dev_agent_daily_metrics(date_from="nope"))["ok"] is False
