from am_dev_agent.shared.migrate import migrate

TABLES = {"sessions", "events", "checkpoints", "idempotency", "schema_migrations"}


def _tables(pool, schema):
    with pool.connection() as conn:
        rows = conn.execute(
            "select table_name from information_schema.tables where table_schema = %s",
            (schema,),
        ).fetchall()
    return {r[0] for r in rows}


def test_migrate_is_idempotent(pg_pool_fixture):
    assert migrate(pg_pool_fixture) == 1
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
