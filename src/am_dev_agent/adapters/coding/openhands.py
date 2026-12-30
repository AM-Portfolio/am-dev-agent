"""OpenHands service adapter."""

from __future__ import annotations

import os
from typing import Any

from am_dev_agent.adapters.coding.base import CodingSession, start_local_session
from am_dev_agent.adapters.session_store.memory import MemorySessionStore


class OpenHandsAdapter:
    backend_id = "openhands"
    title = "OpenHands"
    kind = "service"

    def probe(self) -> dict[str, Any]:
        url = (
            os.environ.get("DEV_AGENT_OPENHANDS_URL")
            or os.environ.get("OPENHANDS_URL")
            or ""
        ).strip()
        local = os.environ.get("DEV_AGENT_OPENHANDS_LOCAL", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        return {
            "backend": self.backend_id,
            "title": self.title,
            "kind": self.kind,
            "available": bool(url) or local,
            "url": url or None,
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
            probe_note=(
                f"probe openhands url={info.get('url') or 'unset'} "
                f"available={info['available']}"
            ),
            session_id=session_id,
            **facts,
        )
