"""Contract tests every EventLogPort implementation must satisfy."""

from __future__ import annotations

import json
import threading

import pytest

from am_dev_agent.adapters.event_log.file import FileEventLog

MAX_BYTES = 64 * 1024


@pytest.fixture(params=["file", "pg"])
def log(request, tmp_path):
    if request.param == "file":
        return FileEventLog(root=tmp_path)
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.event_log.pg import PgEventLog
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgEventLog(pool)


def test_append_returns_sequential_idx(log):
    assert [log.append("s1", {"type": "x", "n": i}) for i in range(3)] == [0, 1, 2]


def test_read_after_skips_first_n(log):
    for i in range(5):
        log.append("s1", {"type": "x", "n": i})
    rows = log.read("s1", after=2)
    assert [r["n"] for r in rows] == [2, 3, 4]
    assert all(isinstance(r["ts"], float) for r in rows)


def test_count_matches_appends(log):
    assert log.count("s1") == 0
    for i in range(4):
        log.append("s1", {"n": i})
    assert log.count("s1") == 4
    assert log.count("other") == 0


def test_sessions_are_isolated(log):
    log.append("a", {"n": 1})
    log.append("b", {"n": 2})
    assert [r["n"] for r in log.read("a")] == [1]


def test_concurrent_appenders_keep_unique_gapless_idx(log):
    got: list[int] = []

    def work():
        for i in range(50):
            got.append(log.append("s1", {"n": i}))

    threads = [threading.Thread(target=work) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(got) == list(range(100))
    assert log.count("s1") == 100


def test_oversized_payload_is_clipped(log):
    idx = log.append("s1", {"type": "x", "line": "a" * 200_000})
    row = log.read("s1")[idx]
    assert row["truncated"] is True
    assert row["type"] == "x"
    assert len(json.dumps(row).encode()) <= MAX_BYTES


def test_small_payload_not_marked_truncated(log):
    log.append("s1", {"type": "x"})
    assert "truncated" not in log.read("s1")[0]


def test_file_raw_line_and_blank_positions(tmp_path):
    log = FileEventLog(root=tmp_path)
    log.append("s1", {"n": 0})
    path = tmp_path / "sessions" / "s1" / "events.ndjson"
    with path.open("a", encoding="utf-8") as fh:
        fh.write("not json\n\n")
    log.append("s1", {"n": 3})
    rows = log.read("s1")
    assert rows[1] == {"type": "raw", "line": "not json", "index": 1}
    assert [r.get("n") for r in rows if "n" in r] == [0, 3]
    assert log.count("s1") == 3


def test_nul_is_stripped_and_does_not_raise(log):
    idx = log.append("s1", {"line": "a\x00b", "n": {"x": ["c\x00d"]}})
    row = log.read("s1")[idx]
    assert row["line"] == "ab"
    assert row["n"] == {"x": ["cd"]}


def test_file_append_does_not_rescan_file(tmp_path, monkeypatch):
    log = FileEventLog(root=tmp_path)
    calls = []
    orig = FileEventLog._count
    monkeypatch.setattr(FileEventLog, "_count", staticmethod(lambda p: calls.append(p) or orig(p)))
    for i in range(2000):
        assert log.append("s1", {"n": i}) == i
    assert len(calls) <= 2


def test_file_two_instances_same_root_stay_gapless(tmp_path):
    a, b = FileEventLog(root=tmp_path), FileEventLog(root=tmp_path)
    got = [(a if i % 2 == 0 else b).append("s1", {"n": i}) for i in range(20)]
    assert got == list(range(20))


def test_file_seeds_from_existing_lines(tmp_path):
    FileEventLog(root=tmp_path).append("s1", {"n": 0})
    assert FileEventLog(root=tmp_path).append("s1", {"n": 1}) == 1
