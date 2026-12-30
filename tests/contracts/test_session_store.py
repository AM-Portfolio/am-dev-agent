"""Contract: memory, fs and pg session stores (pg variant needs the container)."""

from __future__ import annotations

import pytest

from am_dev_agent.adapters.session_store.codec import session_to_dict
from am_dev_agent.shared.errors import ConflictError, NotFoundError
from session_fixtures import STORES, build_store, make_session, rich_session, run_together

ROUNDS = 20  # race tests repeat so a broken implementation fails reliably


@pytest.fixture(params=STORES)
def store(request, tmp_path):
    return build_store(request, tmp_path)


def test_put_get_roundtrip_keeps_all_fields(store):
    s = rich_session("code-rt1")
    before = session_to_dict(s)
    store.put(s)
    got = store.get("code-rt1")
    after = session_to_dict(got)
    assert after["version"] == s.version
    assert {**after, "version": 0} == {**before, "version": 0}
    assert got.pending_prompt.asked_at == 1_700_000_000.5


def test_get_unknown_returns_none(store):
    assert store.get("code-missing") is None


def test_list_newest_first_and_capped_at_200(store):
    for i in range(205):
        store.put(make_session(f"code-l{i:03d}", created_at=1_000.0 + i))
    rows = store.list(limit=500)
    assert len(rows) == 200
    assert rows[0].id == "code-l204" and rows[-1].id == "code-l005"
    assert [r.id for r in store.list(limit=0)] == ["code-l204"]
    assert len(store.list(limit=3)) == 3


def test_new_id_shape(store):
    a, b = store.new_id(), store.new_id()
    assert a != b and a.startswith("code-") and len(a) == len("code-") + 12


def test_claim_succeeds_once(store):
    for r in range(ROUNDS):
        sid = f"code-c{r}"
        store.put(make_session(sid, status="queued"))
        claim = lambda: store.claim(sid, from_status="queued", to_status="running")  # noqa: E731
        results = run_together(claim, claim)
        assert sorted(results) == [False, True], f"round {r}: {results}"
        assert store.get(sid).status == "running"


def test_claim_wrong_status_or_unknown_is_false(store):
    store.put(make_session("code-c1", status="running"))
    assert store.claim("code-c1", from_status="queued", to_status="running") is False
    assert store.claim("code-nope", from_status="queued", to_status="running") is False


def test_concurrent_patches_to_different_fields_both_survive(store):
    for r in range(ROUNDS):
        sid = f"code-p{r}"
        s = rich_session(sid)
        store.put(s)
        v0 = store.get(sid).version
        a = lambda: store.patch(sid, {"last_answer": "a", "pending_prompt": None})  # noqa: E731
        b = lambda: store.patch(sid, {"status": "running"})  # noqa: E731
        run_together(a, b)
        got = store.get(sid)
        assert (got.last_answer, got.pending_prompt, got.status) == ("a", None, "running"), r
        assert got.version == v0 + 2


def test_patch_returns_updated_session_and_keeps_other_fields(store):
    store.put(rich_session("code-p1"))
    out = store.patch("code-p1", {"status": "running", "repo": "am-y"}, append_logs=["z"])
    assert (out.status, out.repo, out.logs) == ("running", "am-y", ["a", "b", "z"])
    got = store.get("code-p1")
    assert (got.status, got.repo, got.vendor_session_id) == ("running", "am-y", "v-1")
    assert got.pending_prompt is not None and got.session_policy.phase == "review"
    assert [s.id for s in store.list(limit=5)] == ["code-p1"]


def test_patch_nested_objects_in_serialized_form(store):
    store.put(make_session("code-n1"))
    src = rich_session("x")
    d = session_to_dict(src)
    out = store.patch("code-n1", {"pending_prompt": d["pending_prompt"],
                                  "session_policy": d["session_policy"]})
    assert out.pending_prompt == src.pending_prompt
    assert store.get("code-n1").session_policy.phase == "review"


def test_patch_with_wrong_expected_status_raises_conflict(store):
    store.put(make_session("code-e1", status="running"))
    with pytest.raises(ConflictError):
        store.patch("code-e1", {"last_answer": "x"}, expect_status=frozenset({"waiting_for_user"}))
    got = store.get("code-e1")
    assert got.last_answer is None
    out = store.patch("code-e1", {"last_answer": "y"}, expect_status=frozenset({"running", "queued"}))
    assert out.last_answer == "y"


def test_patch_with_expected_fields(store):
    store.put(make_session("code-f1", status="coding_done"))
    with pytest.raises(ConflictError):
        store.patch("code-f1", {"op_running": "rebase"}, expect_fields={"op_seq": 4})
    with pytest.raises(ConflictError):  # both guards must hold
        store.patch(
            "code-f1", {"op_running": "rebase"}, expect_status=frozenset({"running"}),
            expect_fields={"op_running": None},
        )
    assert store.get("code-f1").op_running is None
    out = store.patch(
        "code-f1", {"op_running": "rebase", "op_seq": 1, "op_started_at": 5.5},
        expect_status=frozenset({"coding_done"}), expect_fields={"op_running": None, "op_seq": 0},
        append_logs=["op queued"],
    )
    assert (out.op_running, out.op_seq, out.op_started_at) == ("rebase", 1, 5.5)
    out = store.patch(
        "code-f1", {"op_running": None, "op_result": {"status": "rebased", "files": ["a"]}},
        expect_fields={"op_running": "rebase", "op_seq": 1},
    )
    got = store.get("code-f1")
    assert got.op_running is None and got.op_result == {"status": "rebased", "files": ["a"]}
    assert got.logs[-1] == "op queued"
    with pytest.raises(ValueError):
        store.patch("code-f1", {}, expect_fields={"nope": 1})
    with pytest.raises(NotFoundError):
        store.patch("code-nope", {}, expect_fields={"op_running": None})


def test_expected_fields_let_exactly_one_writer_take_a_marker(store):
    for r in range(ROUNDS):
        sid = f"code-m{r}"
        store.put(make_session(sid, status="coding_done"))

        def take(sid=sid):
            try:
                store.patch(sid, {"op_running": "rebase", "op_seq": 1},
                            expect_fields={"op_running": None, "op_seq": 0})
                return True
            except ConflictError:
                return False

        assert sorted(run_together(take, take)) == [False, True], r
        assert store.get(sid).op_seq == 1


_OP_KEYS = ("op_running", "op_seq", "op_started_at", "op_result")


@pytest.fixture(params=["fs", "pg"])
def legacy_store(request, tmp_path):
    """(store, strip) where strip(sid) removes the op_* keys from the stored row,
    as on a row written before those fields existed. Memory has no serialized rows."""
    if request.param == "fs":
        import json

        from am_dev_agent.adapters.session_store.filesystem import FilesystemSessionStore

        root = tmp_path / "sessions"
        holder = {"store": FilesystemSessionStore(root=root)}

        def strip(sid, null=False):
            path = next(p for p in root.glob("*.json") if json.loads(p.read_text("utf-8"))["id"] == sid)
            doc = json.loads(path.read_text("utf-8"))
            for k in _OP_KEYS:
                if null:
                    doc[k] = None
                else:
                    doc.pop(k, None)
            path.write_text(json.dumps(doc), encoding="utf-8")
            holder["store"] = FilesystemSessionStore(root=root)  # reload from disk
            return holder["store"]

        return holder["store"], strip
    store = build_store(request, tmp_path)

    def strip_pg(sid, null=False):
        with store._pool.connection() as conn:
            if null:  # explicit JSON null, not a missing key
                conn.execute(
                    "update sessions set data = data || jsonb_build_object("
                    "'op_running', null, 'op_seq', null, 'op_started_at', null, 'op_result', null) "
                    "where id = %s", (sid,),
                )
            else:
                conn.execute(
                    "update sessions set data = data - %s::text[] where id = %s", (list(_OP_KEYS), sid)
                )
        return store

    return store, strip_pg


def test_expect_fields_treat_explicit_json_null_like_a_missing_key(legacy_store):
    store, strip = legacy_store
    store.put(make_session("code-null1", status="coding_done"))
    store = strip("code-null1", null=True)
    assert store.get("code-null1").op_seq == 0  # what a load reads
    out = store.patch(
        "code-null1", {"op_running": "rebase", "op_seq": 1},
        expect_fields={"op_running": None, "op_seq": 0},
    )
    assert out.op_seq == 1


def test_expect_fields_match_codec_defaults_on_rows_without_the_keys(legacy_store):
    store, strip = legacy_store
    store.put(make_session("code-old1", status="coding_done"))
    store = strip("code-old1")
    out = store.patch(
        "code-old1", {"op_running": "rebase", "op_seq": 1},
        expect_fields={"op_running": None, "op_seq": 0, "op_result": None, "op_started_at": None},
    )
    assert (out.op_running, out.op_seq) == ("rebase", 1)


def test_conflict_message_names_only_the_keys_that_differ(store):
    store.put(make_session("code-msg1", status="coding_done"))
    with pytest.raises(ConflictError) as info:
        store.patch("code-msg1", {}, expect_fields={"op_running": None, "op_seq": 5})
    assert "op_seq" in str(info.value) and "op_running" not in str(info.value)


def test_patch_unknown_id_raises_not_found(store):
    with pytest.raises(NotFoundError):
        store.patch("code-nope", {"status": "running"})
    with pytest.raises(NotFoundError):
        store.patch("code-nope", {"status": "running"}, expect_status=frozenset({"queued"}))


def test_patch_rejects_unknown_or_identity_keys(store):
    store.put(make_session("code-k1"))
    for bad in ({"nope": 1}, {"id": "other"}, {"version": 9}, {"logs": ["x"]},
                {"created_at": 1.0}):
        with pytest.raises(ValueError):
            store.patch("code-k1", bad)


def test_version_increments_on_put_and_patch(store):
    s = make_session("code-v1")
    store.put(s)
    v = store.get("code-v1").version
    assert s.version == v
    store.put(s)
    assert store.get("code-v1").version == v + 1 == s.version
    store.patch("code-v1", {"error": "e"})
    assert store.get("code-v1").version == v + 2
    assert store.claim("code-v1", from_status="running", to_status="paused")
    assert store.get("code-v1").version == v + 3


def test_stale_put_raises_conflict(store, request):
    s = make_session("code-s1")
    store.put(s)
    stale = store.get("code-s1")
    store.patch("code-s1", {"error": "newer"})
    stale.task = "stale write"
    if "pg" not in request.node.callspec.id:
        store.put(stale)  # memory / fs never raise ConflictError on put
        return
    with pytest.raises(ConflictError):
        store.put(stale)
    got = store.get("code-s1")
    assert (got.task, got.error) == ("do it", "newer")
    fresh = store.get("code-s1")
    fresh.task = "fresh write"
    store.put(fresh)
    assert store.get("code-s1").task == "fresh write"


def test_concurrent_log_appends_keep_both_sets(store):
    for r in range(ROUNDS):
        sid = f"code-g{r}"
        store.put(make_session(sid, logs=["start"]))
        a = lambda: store.patch(sid, {"error": "e"}, append_logs=["a1", "a2"])  # noqa: E731
        b = lambda: store.patch(sid, {"flags": ["f"]}, append_logs=["b1"])  # noqa: E731
        run_together(a, b)
        got = store.get(sid)
        assert got.logs[0] == "start" and sorted(got.logs[1:]) == ["a1", "a2", "b1"], (r, got.logs)
        assert got.logs.index("a1") + 1 == got.logs.index("a2")
        assert (got.error, got.flags) == ("e", ["f"])


def test_append_logs_only(store):
    store.put(make_session("code-g1", logs=["x"]))
    out = store.patch("code-g1", {}, append_logs=["y"])
    assert out.logs == ["x", "y"] and store.get("code-g1").logs == ["x", "y"]


def test_first_put_bumps_version(store):
    s = make_session("code-f1")
    v_before = s.version
    store.put(s)
    assert s.version == v_before + 1 == store.get("code-f1").version


def test_duplicate_first_put_conflicts_on_pg(store, request):
    store.put(make_session("code-d1"))
    dup = make_session("code-d1")  # a second "new" object with the same id (version 0)
    if "pg" not in request.node.callspec.id:
        store.put(dup)  # memory / fs never raise on put
        return
    with pytest.raises(ConflictError):
        store.put(dup)


def test_finishing_stamps_once(store):
    s = store.put(make_session("s1", status="running", source="api"))
    done = store.patch(s.id, {"status": "coding_done"})
    first = done.finished_at
    assert first is not None
    assert store.patch(s.id, {"status": "completed"}).finished_at == first


def test_an_old_row_is_never_stamped(store):
    s = store.put(make_session("s2", status="coding_done", source=None))
    assert store.patch(s.id, {"status": "completed"}).finished_at is None
    assert store.claim(s.id, from_status="completed", to_status="failed")
    assert store.get(s.id).finished_at is None


def test_claim_to_a_finished_status_stamps(store):
    s = store.put(make_session("s3", status="queued", source="mcp"))
    assert store.claim(s.id, from_status="queued", to_status="failed")
    assert store.get(s.id).finished_at is not None


def test_put_of_a_run_that_never_started_stamps(store):
    s = store.put(make_session("s4", status="failed", source="api"))
    assert s.finished_at is not None and s.started_at is None
    assert store.get(s.id).finished_at == s.finished_at


def test_list_between_and_list_live_have_no_cap(store):
    for i in range(250):
        store.put(make_session(f"code-f{i:03d}", status="completed", created_at=1_000.0 + i))
        store.put(make_session(f"code-v{i:03d}", created_at=1_000.0 + i))
    assert {s.id for s in store.list_between(0, 2_000.0)} == {f"code-f{i:03d}" for i in range(250)}
    assert {s.id for s in store.list_live()} == {f"code-v{i:03d}" for i in range(250)}


def test_list_between_is_half_open_on_finished_at(store):
    for sid, at in (("code-a", 2_000.0), ("code-b", 2_999.5), ("code-c", 3_000.0), ("code-d", 1_999.0)):
        # updated_at (1000) is outside the window: finished_at is what counts.
        store.put(make_session(sid, status="failed", created_at=1_000.0, finished_at=at))
    assert {s.id for s in store.list_between(2_000.0, 3_000.0)} == {"code-a", "code-b"}


def test_list_between_falls_back_to_updated_at(store, request):
    store.put(make_session("code-null", status="completed", created_at=2_500.0))  # JSON null
    store.put(make_session("code-gone", status="completed", created_at=2_500.0))
    if "pg" in request.node.callspec.id:  # a row written before the key existed
        pool = request.getfixturevalue("pg_pool_fixture")
        with pool.connection() as conn:
            conn.execute("update sessions set data = data - 'finished_at' where id = 'code-gone'")
    assert {s.id for s in store.list_between(2_000.0, 3_000.0)} == {"code-null", "code-gone"}
    assert store.list_between(3_000.0, 4_000.0) == []


def test_review_is_live_and_statuses_follow_a_patch(store):
    store.put(make_session("code-r", status="review", created_at=2_500.0, finished_at=2_500.0))
    store.put(make_session("code-p", status="running", created_at=2_500.0, source="api"))
    assert {s.id for s in store.list_live()} == {"code-r", "code-p"}
    assert store.list_between(0, 3_000.0) == []
    done = store.patch("code-p", {"status": "coding_done"})
    assert [s.id for s in store.list_live()] == ["code-r"]
    found = store.list_between(done.finished_at, done.finished_at + 1)
    assert [s.id for s in found] == ["code-p"]


def test_pg_history_reads_are_stripped_and_cannot_be_written_back(request):
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.session_store.pg import PgSessionStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    store = PgSessionStore(pool)
    for sid, status in (("code-done", "failed"), ("code-live", "waiting_for_user")):
        s = rich_session(sid)
        s.status, s.context_seed = status, "seed"
        s.session_policy.skill_instruction = "long"
        store.put(s)

    (done,), (live,) = store.list_between(0, 2_000_000_000), store.list_live()
    for got in (done, live):
        assert (got.logs, got.result, got.context_seed, got.task) == ([], None, None, "")
        assert got.session_policy.skill_instruction == ""
        assert (got.verdict, got.failure_codes, got.cost_usd, got.session_policy.phase) == (
            "failed", ["no_tests"], 0.25, "review")
        assert got.pending_prompt is not None
        with pytest.raises(ConflictError):
            store.put(got)
    kept = store.get("code-done")
    assert (kept.logs, kept.context_seed, kept.task) == (["a", "b"], "seed", "do it")
    assert kept.result == rich_session("x").result
