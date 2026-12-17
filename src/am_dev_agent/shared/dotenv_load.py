"""Load repo-root .env once. Does not override already-set process env."""

from __future__ import annotations

from pathlib import Path


def load_dotenv_once() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    # src/am_dev_agent/shared/dotenv_load.py → repo root is parents[3]
    root = Path(__file__).resolve().parents[3]
    env_path = root / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)
