from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.app import create_app


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_MCP_HUB_SSE", "https://am-dev.asrax.in/hub/sse")


def _hdr(*roles: str) -> dict[str, str]:
    tok = jwt.encode(
        {"sub": "u1", "realm_access": {"roles": list(roles)}},
        "dev",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {tok}"}


def test_backends_hub_only_policy() -> None:
    r = TestClient(create_app()).get(
        "/api/v1/dev-agent/backends",
        headers=_hdr("jarvis-viewer"),
    )
    assert r.status_code == 200
    ids = {i["backend"] for i in r.json()["items"]}
    assert ids == {
        "claude-code",
        "codex",
        "antigravity",
        "openhands",
        "hermes",
        "cursor",
    }
    for item in r.json()["items"]:
        assert item["policy"]["mcp"] == "hub-only"
        assert item["policy"]["hostLaunchers"] is False
