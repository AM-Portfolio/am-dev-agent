from __future__ import annotations

from am_dev_agent.shared.config import catalog_policy, hub_sse_url


def test_hub_default_and_override(monkeypatch) -> None:
    monkeypatch.delenv("DEV_AGENT_MCP_HUB_ENABLED", raising=False)
    monkeypatch.delenv("DEV_AGENT_MCP_HUB_SSE", raising=False)
    monkeypatch.delenv("ASRAX_MCP_URL", raising=False)
    assert hub_sse_url().startswith("https://am-dev.asrax.in")
    monkeypatch.setenv("DEV_AGENT_MCP_HUB_SSE", "https://am-preprod.asrax.in/hub/sse")
    assert hub_sse_url() == "https://am-preprod.asrax.in/hub/sse"


def test_hub_disabled_never_falls_back_to_dev(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_MCP_HUB_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_MCP_HUB_SSE", "https://am-dev.asrax.in/hub/sse")
    assert hub_sse_url() == ""
    assert catalog_policy()["mcp"] == "none"
