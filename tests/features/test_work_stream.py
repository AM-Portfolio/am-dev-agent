"""One live stream follows a work item from stage to stage."""

from __future__ import annotations

import asyncio
import json

from am_dev_agent.adapters.event_log.live import PollingLiveEvents
from am_dev_agent.features.work.stream import work_frames
from tests.features.test_plan_approval_api import _auth, world  # noqa: F401


def _progress(state, *sessions, stage="implement"):
    names = ("plan", "implement")
    return {
        "state": state,
        "currentStage": None if state == "done" else stage,
        "stages": [{"name": n, "sessionIds": list(ids)} for n, ids in zip(names, sessions)],
    }


def _run(snapshots, events, *, cursor="", ticks=20):
    """Each loop sees the next snapshot; the last one repeats. Returns (frames, ids)."""
    left = list(snapshots)
    loops = 0

    async def disconnected():
        nonlocal loops
        loops += 1
        return loops > ticks

    async def collect():
        out = []
        async for frame in work_frames(
            read_progress=lambda: left.pop(0) if len(left) > 1 else left[0],
            read_events=lambda sid, after: events.get(sid, [])[after:],
            live=PollingLiveEvents(),
            cursor=cursor,
            disconnected=disconnected,
            poll_sec=0.001,
        ):
            out.append(frame)
        return out

    frames, ids = [], []
    for text in asyncio.run(collect()):
        if text.startswith(":"):
            continue
        lines = dict(line.split(": ", 1) for line in text.strip().splitlines())
        frames.append(json.loads(lines["data"]))
        if "id" in lines:
            ids.append(lines["id"])
    return frames, ids


def _events(frames):
    return [(f["sessionId"], f["stage"], f["event"]["n"]) for f in frames if f["type"] == "event"]


EVENTS = {"a": [{"n": 1}, {"n": 2}, {"n": 3}], "b": [{"n": 4}]}


def test_follows_the_next_stage_session_and_closes_when_done():
    frames, ids = _run(
        [_progress("running", ["a"], [], stage="plan"), _progress("running", ["a"], ["b"]),
         _progress("done", ["a"], ["b"])],
        EVENTS,
    )
    assert _events(frames) == [
        ("a", "plan", 1), ("a", "plan", 2), ("a", "plan", 3), ("b", "implement", 4)]
    assert ids[-1] == "b:1"
    assert frames[-1]["type"] == "progress" and frames[-1]["progress"]["state"] == "done"


def test_progress_is_sent_on_connect_and_only_when_it_changes():
    waiting = _progress("waiting_approval", ["a"], [])
    frames, _ = _run([waiting], EVENTS)
    assert [f["type"] for f in frames].count("progress") == 1
    assert frames[0]["type"] == "progress"
    assert [e[2] for e in _events(frames)] == [1, 2, 3]  # the design session, once


def test_reconnect_does_not_repeat_events():
    frames, _ = _run([_progress("running", ["a"], ["b"])], EVENTS, cursor="a:2")
    assert [e[2] for e in _events(frames)] == [3, 4]


def test_a_first_connect_starts_at_the_current_stage():
    frames, _ = _run([_progress("running", ["a"], ["b"])], EVENTS)
    assert [e[2] for e in _events(frames)] == [4]


def test_a_bad_cursor_is_ignored():
    frames, _ = _run([_progress("running", ["a"], ["b"])], EVENTS, cursor="zz:x")
    assert [e[2] for e in _events(frames)] == [4]


def test_the_route_streams(world):  # noqa: F811
    client, reg, plan, _ = world
    item = reg.work_store.get(plan.work_id)
    for stage in item.stages.values():
        stage.status = "passed"
    reg.work_store.put(item)
    r = client.get(
        f"/api/v1/dev-agent/work/{plan.work_id}/progress?stream=true", headers=_auth("alice"))
    assert r.headers["content-type"].startswith("text/event-stream")
    assert '"state": "done"' in r.text
