"""File checkpoints: resume.json beside the session's events file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def checkpoint_path(session_id: str) -> Path:
    from am_dev_agent.adapters.coding.runtime import session_events_path  # avoid import cycle

    return session_events_path(session_id).parent / "resume.json"


class FileCheckpointStore:
    """Path is resolved per call, so a changed DEV_AGENT_CACHE_DIR is honoured."""

    def write(self, session_id: str, data: dict[str, Any]) -> None:
        path = checkpoint_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def read(self, session_id: str) -> dict[str, Any] | None:
        path = checkpoint_path(session_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None
