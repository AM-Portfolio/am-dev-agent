"""File logging helper — opt-in rotating handler under DEV_AGENT_LOG_DIR."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from am_dev_agent.shared.logging_setup import (
    configure_logging,
    get_logger,
    reset_logging_for_tests,
)


@pytest.fixture(autouse=True)
def _clean_logging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    reset_logging_for_tests()
    monkeypatch.setenv("DEV_AGENT_FILE_LOG", "1")
    monkeypatch.setenv("DEV_AGENT_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_LOG_LEVEL", "INFO")
    yield
    reset_logging_for_tests()
    # Drop ambient env so other tests stay quiet
    for key in ("DEV_AGENT_FILE_LOG", "DEV_AGENT_LOG_DIR", "DEV_AGENT_LOG_LEVEL"):
        os.environ.pop(key, None)


def test_configure_logging_writes_app_log(tmp_path: Path) -> None:
    path = configure_logging("app")
    assert path is not None
    assert path.name == "app.log"
    assert path.parent == tmp_path.resolve()

    log = get_logger("test_logging_setup")
    log.info("trace line for file log")
    for h in logging.getLogger("am_dev_agent").handlers:
        h.flush()

    text = path.read_text(encoding="utf-8")
    assert "file logging enabled process=app" in text
    assert "trace line for file log" in text
    assert "[am_dev_agent.test_logging_setup]" in text


def test_configure_logging_idempotent(tmp_path: Path) -> None:
    first = configure_logging("worker")
    second = configure_logging("worker")
    assert first == second
    pkg = logging.getLogger("am_dev_agent")
    file_handlers = [
        h for h in pkg.handlers if getattr(h, "baseFilename", None)
    ]
    assert len(file_handlers) == 1


def test_file_log_off_skips_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    reset_logging_for_tests()
    monkeypatch.setenv("DEV_AGENT_FILE_LOG", "0")
    monkeypatch.setenv("DEV_AGENT_LOG_DIR", str(tmp_path))
    path = configure_logging("app")
    assert path is None
    assert not (tmp_path / "app.log").exists()
