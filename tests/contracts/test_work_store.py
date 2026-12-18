"""Contract: memory and pg work item stores (pg variant needs the container)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from am_dev_agent.adapters.work_store.codec import (
    work_item_from_dict,
    work_item_to_dict,
)
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Failure
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.shared.errors import ConflictError

STORES = ["memory", "pg"]


@pytest.fixture(params=STORES)
def store(request):
    if request.param == "memory":
        from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore

        return MemoryWorkItemStore()
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.work_store.pg import PgWorkItemStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgWorkItemStore(pool)


def make(slug="feat-a", *, repo="am-x", created_at=None):
    engine = WorkflowEngine(default_specs(), now=lambda: created_at or 1_700_000_000.5)
    return engine.new_item(repo=repo, slug=slug, branch=f"feature/{slug}")


def rich():
    item = make("rich", created_at=1_700_000_000.25)
    plan = item.stages["plan"]
    plan.status, plan.attempts = "failed", 1
    plan.failures = [Failure("no_todo", "plan lists no task items")]
    plan.session_ids = ["code-1"]
    review = item.stages["review"]
    review.status, review.skip_reason, review.skipped_by = "skipped", "docs only", "human:alice"
    review.required = False
    return replace(item, pr_url="https://example.invalid/pr/1")


def test_codec_roundtrip_keeps_failures_and_skip_fields():
    item = replace(rich(), version=4)
    doc = work_item_to_dict(item)
    assert work_item_from_dict(doc) == item
    import json

    assert work_item_from_dict(json.loads(json.dumps(doc))) == item


def test_put_get_roundtrip(store):
    item = rich()
    stored = store.put(item)
    assert stored.version == 1 and item.version == 0  # input not mutated
    got = store.get(item.id)
    assert got == stored
    assert got.stages["plan"].failures == [Failure("no_todo", "plan lists no task items")]
    assert store.get("work-missing") is None


def test_get_by_key(store):
    a = store.put(make("a"))
    store.put(make("b"))
    assert store.get_by_key("am-x", "a") == a
    assert store.get_by_key("am-x", "zzz") is None
    assert store.get_by_key("am-y", "a") is None


def test_stale_put_raises_conflict(store):
    v1 = store.put(make("a"))
    v2 = store.put(v1)
    assert v2.version == 2
    with pytest.raises(ConflictError):
        store.put(v1)  # stale
    with pytest.raises(ConflictError):
        store.put(replace(v2, version=0))  # "new" item with a used id
    assert store.get(v1.id).version == 2


def test_unique_repo_slug(store):
    store.put(make("a"))
    with pytest.raises(ConflictError):
        store.put(make("a"))  # different id, same (repo, slug)
    store.put(make("a", repo="am-y"))  # other repo is fine
    assert len(store.list()) == 2


def test_list_newest_first_and_capped(store):
    for i in range(5):
        store.put(make(f"s{i}", created_at=1_000.0 + i))
    rows = store.list(limit=3)
    assert [r.slug for r in rows] == ["s4", "s3", "s2"]
    assert len(store.list(limit=0)) == 1


def test_stored_item_is_a_copy(store):
    stored = store.put(make("a"))
    stored.stages["plan"].status = "running"
    assert store.get(stored.id).stages["plan"].status == "pending"


def test_migrate_creates_work_items_table(pg_pool_fixture):
    from am_dev_agent.shared.migrate import migrate, migrations_dir

    total = len(list(migrations_dir().glob("*.sql")))
    assert total >= 2
    assert migrate(pg_pool_fixture) == total
    assert migrate(pg_pool_fixture) == 0
    with pg_pool_fixture.connection() as conn:
        cols = {
            r[0]
            for r in conn.execute(
                "select column_name from information_schema.columns "
                "where table_schema = 'dev_agent' and table_name = 'work_items'"
            )
        }
    assert cols == {"id", "repo", "slug", "branch", "version", "data", "created_at", "updated_at"}


def test_factory_defaults_to_memory(monkeypatch):
    from am_dev_agent.adapters.work_store.factory import build_work_store
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore

    monkeypatch.delenv("DEV_AGENT_WORK_STORE", raising=False)
    monkeypatch.delenv("DEV_AGENT_SESSION_STORE", raising=False)
    assert isinstance(build_work_store(), MemoryWorkItemStore)
    monkeypatch.setenv("DEV_AGENT_WORK_STORE", "memory")
    monkeypatch.setenv("DEV_AGENT_SESSION_STORE", "pg")
    assert isinstance(build_work_store(), MemoryWorkItemStore)


def test_work_store_mode_follows_session_store(monkeypatch):
    from am_dev_agent.shared.config import work_store_mode

    monkeypatch.delenv("DEV_AGENT_WORK_STORE", raising=False)
    monkeypatch.setenv("DEV_AGENT_SESSION_STORE", "pg")
    assert work_store_mode() == "pg"
    monkeypatch.setenv("DEV_AGENT_SESSION_STORE", "fs")
    assert work_store_mode() == "memory"
    monkeypatch.setenv("DEV_AGENT_WORK_STORE", "pg")
    assert work_store_mode() == "pg"
