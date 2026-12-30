"""Laptop usage: repeat uploads are safe, and a person reads only their own rows."""

from __future__ import annotations

import time

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.app import create_app

URL = "/api/v1/dev-agent/usage"
RANGE = f"{URL}?from=2026-12-01&to=2026-12-31"
SECRET = "s" * 48


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DEV_AGENT_DEV_BYPASS_AUTH", "DEV_AGENT_JWKS_URL", "DEV_AGENT_JWT_ISSUER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEV_AGENT_JWT_SECRET", SECRET)
    monkeypatch.setenv("DEV_AGENT_WORK_STORE", "memory")


def _hdr(user: str, role: str) -> dict[str, str]:
    claims = {"sub": user, "exp": int(time.time()) + 60, "realm_access": {"roles": [role]}}
    return {"Authorization": f"Bearer {jwt.encode(claims, SECRET, algorithm='HS256')}"}


def _body(tokens: int, **extra) -> dict:
    row = {"agent": "claude-code", "model": "opus", "day": "2026-12-11", "calls": 1, "input_tokens": tokens}
    return {"machine": "pc", "rows": [{**row, **extra}]}


def test_repeat_upload_keeps_the_larger_count() -> None:
    client = TestClient(create_app())
    for tokens in (10, 10, 30, 5):
        assert client.put(URL, json=_body(tokens), headers=_hdr("a", "jarvis-operator")).status_code == 200
    items = client.get(RANGE, headers=_hdr("a", "jarvis-operator")).json()["items"]
    assert [(r["owner"], r["input_tokens"]) for r in items] == [("human:a", 30)]


def test_only_admins_see_others() -> None:
    client = TestClient(create_app())
    client.put(URL, json=_body(1), headers=_hdr("a", "jarvis-operator"))
    assert client.get(RANGE, headers=_hdr("b", "jarvis-viewer")).json()["items"] == []
    assert len(client.get(RANGE, headers=_hdr("b", "jarvis-admin")).json()["items"]) == 1


def test_bad_input_and_roles_are_refused() -> None:
    client = TestClient(create_app())
    operator = _hdr("a", "jarvis-operator")
    assert client.put(URL, json=_body(1), headers=_hdr("a", "jarvis-viewer")).status_code == 403
    assert client.put(URL, json=_body(-1), headers=operator).status_code == 422
    assert client.put(URL, json=_body(1, agent="other"), headers=operator).status_code == 422
    assert client.get(f"{URL}?from=2026-01-01&to=2026-12-31", headers=operator).status_code == 400
