from am_dev_agent.shared.migrate import migrate, migrations_dir

TABLES = {"sessions", "events", "checkpoints", "idempotency", "schema_migrations", "work_items"}


def _tables(pool, schema):
    with pool.connection() as conn:
        rows = conn.execute(
            "select table_name from information_schema.tables where table_schema = %s",
            (schema,),
        ).fetchall()
    return {r[0] for r in rows}


def test_migrate_is_idempotent(pg_pool_fixture):
    assert migrate(pg_pool_fixture) == len(list(migrations_dir().glob("*.sql")))
    assert migrate(pg_pool_fixture) == 0
    assert _tables(pg_pool_fixture, "dev_agent") == TABLES
    assert not (_tables(pg_pool_fixture, "public") & TABLES)


def test_concurrent_migrate_does_not_race(pg_pool_fixture, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from am_dev_agent.shared import migrate as migrate_mod

    # Hold each run between reading `applied` and applying, so without the lock
    # both threads read the same set and the second insert hits the primary key.
    monkeypatch.setattr(migrate_mod, "_after_read_hook", lambda: time.sleep(0.5))
    total = len(list(migrate_mod.migrations_dir().glob("*.sql")))
    barrier = threading.Barrier(2)

    def run():
        barrier.wait(timeout=10)
        return migrate_mod.migrate(pg_pool_fixture)

    with ThreadPoolExecutor(max_workers=2) as ex:
        futures = [ex.submit(run) for _ in range(2)]
        results = [f.result() for f in futures]  # re-raises any thread exception
    assert sorted(results) == [0, total]


def test_migrate_is_not_capped_by_the_pool_statement_timeout(monkeypatch, request, tmp_path):
    """Pool statement_timeout=100ms: a 0.5s migration and a second migrate() waiting
    on the advisory lock both succeed, and pooled connections keep the pool value."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("DEV_AGENT_PG_STATEMENT_TIMEOUT_MS", "100")
    pool = request.getfixturevalue("pg_pool_fixture")
    (tmp_path / "001_slow.sql").write_text(
        "select pg_sleep(0.5); create table dev_agent.slow_t (id int);", encoding="utf-8"
    )
    barrier = threading.Barrier(2)

    def run():
        barrier.wait(timeout=10)
        return migrate(pool, tmp_path)

    with ThreadPoolExecutor(max_workers=2) as ex:
        results = sorted(f.result(timeout=30) for f in [ex.submit(run) for _ in range(2)])
    assert results == [0, 1]
    with pool.connection() as a, pool.connection() as b:
        assert a.execute("show statement_timeout").fetchone()[0] == "100ms"
        assert b.execute("show statement_timeout").fetchone()[0] == "100ms"
