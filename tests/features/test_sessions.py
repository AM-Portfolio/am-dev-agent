from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.app import create_app


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_HERMES_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "research-cache"))
    monkeypatch.setenv("DEV_AGENT_CHAT_MEMORY_SEED", "0")
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", "codex-stub")


def _hdr(sub: str, *roles: str) -> dict[str, str]:
    tok = jwt.encode(
        {"sub": sub, "realm_access": {"roles": list(roles)}},
        "dev",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {tok}"}


def test_viewer_cannot_start() -> None:
    r = TestClient(create_app()).post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-viewer"),
        json={"backend": "claude-code", "task": "x"},
    )
    assert r.status_code == 403


def test_operator_session_lifecycle() -> None:
    client = TestClient(create_app())
    r = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u2", "jarvis-operator"),
        json={"backend": "openhands", "task": "smoke", "repo": "am-dev-agent"},
    )
    assert r.status_code == 200
    sid = r.json()["item"]["id"]
    assert r.json()["item"]["policy"]["mcp"] == "hub-only"

    assert (
        client.get(
            f"/api/v1/dev-agent/sessions/{sid}",
            headers=_hdr("u2", "jarvis-operator"),
        ).status_code
        == 200
    )
    logs = client.get(
        f"/api/v1/dev-agent/sessions/{sid}/logs",
        headers=_hdr("u2", "jarvis-operator"),
    )
    assert logs.status_code == 200
    assert any("Hub-only" in line for line in logs.json()["items"])

    c = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/cancel",
        headers=_hdr("u2", "jarvis-operator"),
    )
    assert c.json()["item"]["status"] == "cancelled"


def test_host_launchers_rejected() -> None:
    r = TestClient(create_app()).post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u2", "jarvis-operator"),
        json={"backend": "codex", "task": "nope", "host_launchers": True},
    )
    assert r.status_code == 400


def test_findings_seed_second_session() -> None:
    client = TestClient(create_app())
    hdr = _hdr("u2", "jarvis-operator")
    first = client.post(
        "/api/v1/dev-agent/sessions",
        headers=hdr,
        json={
            "backend": "openhands",
            "task": "implement research cache",
            "repo": "am-dev-agent",
        },
    )
    assert first.status_code == 200
    sid = first.json()["item"]["id"]
    assert first.json()["item"]["contextSeed"]
    assert first.json()["item"]["cacheHits"] == []

    put = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/findings",
        headers=hdr,
        json={
            "kind": "analysis",
            "body": "Use FilesystemResearchCache under adapters/research_cache.",
        },
    )
    assert put.status_code == 200
    logs = client.get(
        f"/api/v1/dev-agent/sessions/{sid}/logs", headers=hdr
    ).json()["items"]
    assert any("cache_put:analysis:" in line for line in logs)

    # Same work cannot run twice at once: the branch is owned by the first session.
    dup = client.post(
        "/api/v1/dev-agent/sessions",
        headers=hdr,
        json={
            "backend": "openhands",
            "task": "implement research cache",
            "repo": "am-dev-agent",
        },
    )
    assert dup.status_code == 400
    assert sid in dup.json()["detail"]
    client.post(f"/api/v1/dev-agent/sessions/{sid}/cancel", headers=hdr)

    second = client.post(
        "/api/v1/dev-agent/sessions",
        headers=hdr,
        json={
            "backend": "openhands",
            "task": "implement research cache",
            "repo": "am-dev-agent",
        },
    )
    assert second.status_code == 200
    item = second.json()["item"]
    assert item["cacheHits"]
    assert "FilesystemResearchCache" in (item.get("contextSeed") or "")

    inv = client.post(
        "/api/v1/dev-agent/cache/invalidate",
        headers=hdr,
        params={"repo": "am-dev-agent"},
    )
    assert inv.status_code == 200
    assert inv.json()["removed"] >= 1


def test_ask_implement_auto_recommended() -> None:
    client = TestClient(create_app())
    hdr = _hdr("u2", "jarvis-operator")
    started = client.post(
        "/api/v1/dev-agent/sessions",
        headers=hdr,
        json={
            "backend": "openhands",
            "task": "write code",
            "phase": "implement",
            "autonomy": "autonomous",
        },
    )
    assert started.status_code == 200
    sid = started.json()["item"]["id"]
    assert started.json()["item"]["policy"]["interaction"]["autonomy"] == "autonomous"

    ask = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/ask",
        headers=hdr,
        json={
            "question": "Which approach?",
            "options": ["refactor", "patch"],
            "recommended": "patch",
            "phase": "implement",
            "skill": "am-service-api",
        },
    )
    assert ask.status_code == 200
    body = ask.json()["item"]
    assert body["status"] == "running"
    assert body["pendingPrompt"] is None
    assert body["lastAnswer"] == "patch"
    assert any(
        "ask_auto_resolved" in line
        for line in client.get(
            f"/api/v1/dev-agent/sessions/{sid}/logs", headers=hdr
        ).json()["items"]
    )


def test_start_maps_skills_from_query() -> None:
    client = TestClient(create_app())
    hdr = _hdr("u2", "jarvis-operator")
    r = client.post(
        "/api/v1/dev-agent/sessions",
        headers=hdr,
        json={
            "backend": "openhands",
            "task": "plan OpenAPI contract for billing API",
        },
    )
    assert r.status_code == 200
    item = r.json()["item"]
    assert item["phase"] == "plan"
    skills = item["suggestedSkills"]
    assert "am-requirement" in skills
    seed = item["contextSeed"] or ""
    assert "Inspect available Skills" in seed
    assert "suggestedSkills" in seed


def test_ask_plan_waits_then_answer() -> None:
    client = TestClient(create_app())
    hdr = _hdr("u2", "jarvis-operator")
    started = client.post(
        "/api/v1/dev-agent/sessions",
        headers=hdr,
        json={
            "backend": "openhands",
            "task": "plan feature",
            "phase": "plan",
            "autonomy": "recommend",
        },
    )
    sid = started.json()["item"]["id"]

    ask = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/ask",
        headers=hdr,
        json={
            "question": "Approve plan?",
            "options": ["approve", "revise"],
            "recommended": "approve",
            "phase": "plan",
        },
    )
    assert ask.status_code == 200
    assert ask.json()["item"]["status"] == "waiting_for_user"
    assert ask.json()["item"]["pendingPrompt"]["recommended"] == "approve"

    ans = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/answer",
        headers=hdr,
        json={"choice": "revise"},
    )
    assert ans.status_code == 200
    assert ans.json()["item"]["status"] == "running"
    assert ans.json()["item"]["lastAnswer"] == "revise"
    assert ans.json()["item"]["pendingPrompt"] is None
