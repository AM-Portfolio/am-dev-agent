"""Contract: file and pg checkpoint stores (pg variant needs the container)."""

from __future__ import annotations

import json

import pytest


@pytest.fixture(params=["file", "pg"])
def cp_store(request, tmp_path, monkeypatch):
    if request.param == "file":
        monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
        from am_dev_agent.adapters.checkpoint_store.file import FileCheckpointStore

        return FileCheckpointStore()
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.checkpoint_store.pg import PgCheckpointStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgCheckpointStore(pool)


DATA = {"sessionId": "code-1", "reason": "limit_hit", "todoOpen": ["a", "b"], "at": 1.5,
        "wipCommit": None}


def test_checkpoint_roundtrip(cp_store):
    assert cp_store.read("code-1") is None
    cp_store.write("code-1", DATA)
    assert cp_store.read("code-1") == DATA
    cp_store.write("code-1", {**DATA, "reason": "worker_lost"})
    assert cp_store.read("code-1")["reason"] == "worker_lost"
    assert cp_store.read("code-2") is None


def test_file_store_keeps_resume_json_beside_events(tmp_path, monkeypatch):
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    from am_dev_agent.adapters.checkpoint_store.file import FileCheckpointStore
    from am_dev_agent.adapters.coding.runtime import session_events_path

    FileCheckpointStore().write("code-9", DATA)
    path = session_events_path("code-9").parent / "resume.json"
    assert json.loads(path.read_text(encoding="utf-8")) == DATA
    path.write_text("not json", encoding="utf-8")
    assert FileCheckpointStore().read("code-9") is None


def test_checkpoint_module_routes_through_configured_store():
    from am_dev_agent.adapters.coding import checkpoint

    seen: dict = {}

    class Fake:
        def write(self, session_id, data):
            seen[session_id] = data

        def read(self, session_id):
            return seen.get(session_id)

    checkpoint.configure_checkpoint_store(Fake())
    try:
        from session_fixtures import make_session

        s = make_session("code-f1")
        data = checkpoint.write_checkpoint(s, reason="limit_hit", detail=None, wip_sha=None)
        assert seen["code-f1"] == data
        assert checkpoint.read_checkpoint("code-f1") == data
    finally:
        checkpoint.configure_checkpoint_store(None)
