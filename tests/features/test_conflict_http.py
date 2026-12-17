"""ConflictError from the registry maps to HTTP 409 on the session write routes."""

from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.app import create_app
from am_dev_agent.shared.errors import ConflictError


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")


def _hdr() -> dict[str, str]:
    tok = jwt.encode({"sub": "u1", "realm_access": {"roles": ["jarvis-operator"]}}, "dev",
                     algorithm="HS256")
    return {"Authorization": f"Bearer {tok}"}


def _boom(*_a, **_kw):
    raise ConflictError("session changed concurrently")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("answer", "answer", {"choice": "a"}),
        ("submit_ask", "ask", {"question": "q?", "options": ["a", "b"]}),
        ("cancel_session", "cancel", None),
    ],
)
def test_conflict_is_409(monkeypatch, method, path, body):
    monkeypatch.setattr(CodingBackendRegistry, method, _boom)
    client = TestClient(create_app())
    r = client.post(f"/api/v1/dev-agent/sessions/code-x/{path}", json=body, headers=_hdr())
    assert r.status_code == 409, r.text
    assert "concurrently" in r.json()["detail"]
