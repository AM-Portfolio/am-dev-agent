"""Opt-in local file logging for dig tracing (DEV_AGENT_FILE_LOG)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Literal

from am_dev_agent.shared.config import file_log_enabled, log_dir, log_level

_CONFIGURED: set[str] = set()
_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
ProcessName = Literal["app", "worker"]


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"am_dev_agent.{name}" if not name.startswith("am_dev_agent") else name)


def configure_logging(process: ProcessName) -> Path | None:
    """Idempotent: set am_dev_agent level; attach rotating file handler when FILE_LOG on.

    Returns the log file path when a file handler was attached, else None.
    """
    if process in _CONFIGURED:
        log_path = log_dir() / f"{process}.log"
        return log_path if file_log_enabled() and log_path.is_file() else None

    level = log_level()
    pkg = logging.getLogger("am_dev_agent")
    pkg.setLevel(level)
    pkg.propagate = True

    root = logging.getLogger()
    if not root.handlers:
        # Ensure something reaches stderr when uvicorn hasn't configured yet.
        stderr = logging.StreamHandler(sys.stderr)
        stderr.setFormatter(logging.Formatter(_FORMAT))
        stderr.setLevel(level)
        root.addHandler(stderr)
        root.setLevel(level)

    log_path: Path | None = None
    if file_log_enabled():
        directory = log_dir()
        directory.mkdir(parents=True, exist_ok=True)
        log_path = directory / f"{process}.log"
        # Avoid duplicate file handlers on reload / double configure.
        marker = str(log_path.resolve()).lower()
        already = any(
            isinstance(h, RotatingFileHandler)
            and str(getattr(h, "baseFilename", "")).lower() == marker
            for h in pkg.handlers
        )
        if not already:
            fh = RotatingFileHandler(
                log_path,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            fh.setFormatter(logging.Formatter(_FORMAT))
            fh.setLevel(level)
            pkg.addHandler(fh)
            pkg.info("file logging enabled process=%s path=%s", process, log_path)

    _CONFIGURED.add(process)
    return log_path


def reset_logging_for_tests() -> None:
    """Clear idempotency + remove am_dev_agent file handlers (tests only)."""
    pkg = logging.getLogger("am_dev_agent")
    for h in list(pkg.handlers):
        if isinstance(h, RotatingFileHandler):
            pkg.removeHandler(h)
            h.close()
    _CONFIGURED.clear()
