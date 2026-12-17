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
