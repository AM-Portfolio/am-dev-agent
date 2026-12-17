import pytest
from _pytest.outcomes import Failed

from store_guards import check_pg_test_url, check_redis_test_url


def test_pg_guard():
    check_pg_test_url("postgresql://u:p@127.0.0.1:5432/devagent_test")
    with pytest.raises(Failed):
        check_pg_test_url("postgresql://u:p@db:5432/production")


def test_redis_guard():
    check_redis_test_url("redis://127.0.0.1:56379/0")
    check_redis_test_url("redis://localhost/3")
    with pytest.raises(Failed):
        check_redis_test_url("redis://redis.prod.svc:6379/9")
