from __future__ import annotations

from fastapi.testclient import TestClient

from am_dev_agent.app import create_app


def test_health() -> None:
    r = TestClient(create_app()).get("/api/v1/dev-agent/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
