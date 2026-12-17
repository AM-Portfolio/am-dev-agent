from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.session_store.port import SessionStorePort

__all__ = [
    "MemorySessionStore",
    "SessionStorePort",
    "FilesystemSessionStore",
    "build_session_store",
]


def __getattr__(name: str):
    if name == "FilesystemSessionStore":
        from am_dev_agent.adapters.session_store.filesystem import (
            FilesystemSessionStore,
        )

        return FilesystemSessionStore
    if name == "build_session_store":
        from am_dev_agent.adapters.session_store.factory import build_session_store

        return build_session_store
    raise AttributeError(name)
