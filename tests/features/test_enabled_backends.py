from __future__ import annotations

import pytest

from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.shared.config import backend_enabled, enabled_backends
from am_dev_agent.shared.errors import BadRequestError


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))


def test_unset_means_all_enabled(monkeypatch) -> None:
    monkeypatch.delenv("DEV_AGENT_ENABLED_BACKENDS", raising=False)
    assert enabled_backends() is None
    assert backend_enabled("claude-code") and backend_enabled("codex")


def test_only_listed_backend_runs(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_ENABLED_BACKENDS", " Claude-Code , ")
    assert enabled_backends() == {"claude-code"}
    reg = CodingBackendRegistry()
    rows = {r["backend"]: r for r in reg.list_backends()}
    assert rows["claude-code"]["enabled"] is True
    assert rows["codex"]["enabled"] is False and rows["codex"]["available"] is False
    with pytest.raises(BadRequestError, match="not enabled"):
        reg.start_session(backend="codex", task="x", requester="t")
    with pytest.raises(BadRequestError, match="not enabled"):
        reg.start_session(backend="openhands", task="x", requester="t")
