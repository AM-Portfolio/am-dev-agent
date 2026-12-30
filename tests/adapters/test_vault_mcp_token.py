"""Unit tests for Vault-backed MCP token fetch in `am-dev-agent`."""

from __future__ import annotations

import io
import json
import logging
import urllib.error

from am_dev_agent.adapters.coding import vault_mcp_token as vmt


def test_fetch_vault_mcp_token_happy_and_cached(monkeypatch):
    vmt.clear_cache()
    monkeypatch.setenv("VAULT_TOKEN", "vt-agent")
    monkeypatch.setenv("VAULT_ADDR", "https://vault.test")
    monkeypatch.setenv("DEV_AGENT_ENV", "dev")

    calls = 0

    class FakeResp:
        def read(self) -> bytes:
            return json.dumps({"data": {"data": {"token": "amt_agent_tok_123"}}}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=5):
        nonlocal calls
        calls += 1
        assert req.full_url == "https://vault.test/v1/apps/data/dev/agents/mcp-token"
        assert req.headers.get("X-vault-token") == "vt-agent"
        return FakeResp()

    monkeypatch.setattr(vmt.urllib.request, "urlopen", fake_urlopen)
    assert vmt.fetch_vault_mcp_token() == "amt_agent_tok_123"
    assert vmt.fetch_vault_mcp_token() == "amt_agent_tok_123"
    assert calls == 1


def test_fetch_vault_mcp_token_403_fails_closed_and_redacts(monkeypatch, caplog):
    vmt.clear_cache()
    monkeypatch.setenv("VAULT_TOKEN", "vt-secret-never-log")
    monkeypatch.setenv("DEV_AGENT_ENV", "preprod")

    def raise_403(req, timeout=5):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b""))

    monkeypatch.setattr(vmt.urllib.request, "urlopen", raise_403)
    with caplog.at_level(logging.WARNING):
        assert vmt.fetch_vault_mcp_token() is None
    assert "vt-secret-never-log" not in caplog.text
    assert "status=403" in caplog.text

