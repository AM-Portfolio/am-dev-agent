"""Antigravity / Gemini CLI adapter."""

from __future__ import annotations

import os
from typing import Any

from am_dev_agent.adapters.coding.base import (
    CodingSession,
    start_local_session,
    which_any,
)
from am_dev_agent.adapters.session_store.memory import MemorySessionStore


class AntigravityAdapter:
    backend_id = "antigravity"
    title = "Antigravity"
    kind = "cli"

    def probe(self) -> dict[str, Any]:
        override = os.environ.get("DEV_AGENT_ANTIGRAVITY_BIN", "").strip()
        path = override or which_any("agy", "gemini", "antigravity")
        return {
            "backend": self.backend_id,
            "title": self.title,
            "kind": self.kind,
            "available": bool(path),
            "binary": path,
        }

    def start(
        self,
        *,
        task: str,
        requester: str,
        repo: str | None = None,
        store: MemorySessionStore,
        session_id: str | None = None,
        **facts: Any,
    ) -> CodingSession:
        info = self.probe()
        return start_local_session(
            backend_id=self.backend_id,
            task=task,
            requester=requester,
            repo=repo,
            store=store,
            available=bool(info["available"]),
            probe_note=f"probe antigravity binary={info.get('binary') or 'missing'}",
            session_id=session_id,
            **facts,
        )
