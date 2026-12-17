"""Contract: file and pg idempotency stores (pg variant needs the container)."""

from __future__ import annotations

import pytest

from session_fixtures import run_together


@pytest.fixture(params=["file", "pg"])
def idem(request, tmp_path):
    if request.param == "file":
        from am_dev_agent.adapters.intake.idempotency import IdempotencyStore

        return IdempotencyStore(path=tmp_path / "idem.json")
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.intake.idempotency_pg import PgIdempotencyStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgIdempotencyStore(pool)


def test_get_unknown_is_none(idem):
    assert idem.get("k") is None
    assert idem.get("") is None


def test_put_if_absent_keeps_first(idem):
    assert idem.put_if_absent("k", "code-a") == "code-a"
    assert idem.put_if_absent("k", "code-b") == "code-a"
    assert idem.get("k") == "code-a"
    assert idem.put_if_absent(" k ", "code-c") == "code-a"


def test_put_if_absent_blank_key_is_not_stored(idem):
    assert idem.put_if_absent("  ", "code-a") == "code-a"
    assert idem.get("  ") is None


def test_put_if_absent_returns_first_writer(idem):
    for r in range(20):
        key = f"key-{r}"
        a = lambda: idem.put_if_absent(key, "code-a")  # noqa: E731
        b = lambda: idem.put_if_absent(key, "code-b")  # noqa: E731
        results = run_together(a, b)
        assert results[0] == results[1] and results[0] in {"code-a", "code-b"}, (r, results)
        assert idem.get(key) == results[0]


def test_file_store_persists_across_instances(tmp_path):
    from am_dev_agent.adapters.intake.idempotency import IdempotencyStore

    IdempotencyStore(path=tmp_path / "i.json").put_if_absent("k", "code-a")
    assert IdempotencyStore(path=tmp_path / "i.json").get("k") == "code-a"


def test_replace_if_swaps_only_matching_owner(idem):
    idem.put_if_absent("k", "code-dead")
    assert idem.replace_if("k", "code-other", "code-new") == "code-dead"
    assert idem.replace_if("k", "code-dead", "code-new") == "code-new"
    assert idem.get("k") == "code-new"
    assert idem.replace_if("fresh", "code-dead", "code-x") == "code-x"  # absent key: take it


def test_concurrent_replace_if_has_one_winner(idem):
    for r in range(20):
        key = f"stale-{r}"
        idem.put_if_absent(key, "code-dead")
        a = lambda: idem.replace_if(key, "code-dead", "code-a")  # noqa: E731
        b = lambda: idem.replace_if(key, "code-dead", "code-b")  # noqa: E731
        results = run_together(a, b)
        assert results[0] == results[1] and results[0] in {"code-a", "code-b"}, (r, results)
        assert idem.get(key) == results[0]
