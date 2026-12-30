"""Contract: memory and pg usage stores (pg variant needs the container)."""

from __future__ import annotations

from datetime import date

import pytest

DAY = date(2026, 12, 11)


@pytest.fixture(params=["memory", "pg"])
def store(request):
    if request.param == "memory":
        from am_dev_agent.adapters.usage_store.memory import MemoryUsageStore

        return MemoryUsageStore()
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.usage_store.pg import PgUsageStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgUsageStore(pool)


def _row(tokens: int) -> dict:
    return {
        "agent": "claude-code",
        "model": "opus",
        "day": DAY,
        "calls": 1,
        "input_tokens": tokens,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 3_000_000_000,
    }


def test_upsert_keeps_the_larger_count(store) -> None:
    for tokens in (10, 30, 5):
        store.upsert("human:a", "pc", [_row(tokens)])
    store.upsert("human:b", "pc", [_row(1)])

    mine = store.list(DAY, DAY, owner="human:a")

    assert [(r["owner"], r["input_tokens"], r["output_tokens"]) for r in mine] == [
        ("human:a", 30, 3_000_000_000)
    ]
    assert len(store.list(DAY, DAY)) == 2
    assert store.list(date(2026, 12, 12), date(2026, 12, 13)) == []


def test_stores_share_one_pool(pg_pool_fixture) -> None:
    from am_dev_agent.shared.pg import pg_pool

    assert pg_pool() is pg_pool() is pg_pool_fixture
    pg_pool_fixture.close()
    reopened = pg_pool()
    assert reopened is not pg_pool_fixture
    reopened.close()
