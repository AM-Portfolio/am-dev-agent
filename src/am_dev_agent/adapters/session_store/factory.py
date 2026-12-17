"""Build session store from DEV_AGENT_SESSION_STORE."""

from __future__ import annotations

from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.session_store.port import SessionStorePort
from am_dev_agent.shared.config import session_store_mode


def build_session_store() -> SessionStorePort:
    if session_store_mode() == "fs":
        from am_dev_agent.adapters.session_store.filesystem import (
            FilesystemSessionStore,
        )

        return FilesystemSessionStore()
    return MemorySessionStore()
