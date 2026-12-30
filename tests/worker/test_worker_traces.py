"""Every way a worker run ends leaves a trace, and tracing never changes the outcome."""

from __future__ import annotations

import signal

import pytest

from am_dev_agent.adapters.coding import tracing
from am_dev_agent.worker.run_session import EXIT_DONE, EXIT_ERROR, StopSignal, run_session

from test_run_session import (
    SID,
    FakeCli,
    MemEvents,
    RecordingLease,
    SignalledMidRun,
    clock,  # noqa: F401 - fixture
    make_deps,
    queued_session,
)


@pytest.fixture
def traces(monkeypatch):
    seen = []
    monkeypatch.setattr(tracing, "send", lambda s, *, stage_passed: seen.append((s.id, stage_passed)))
    return seen


def test_a_terminated_worker_sends_its_trace(tmp_path, clock, traces):  # noqa: F811
    stop = StopSignal()
    cli = SignalledMidRun(clock, stop, signal.SIGTERM)
    run_session(SID, deps=make_deps(tmp_path, clock, runtime=cli, stop_signal=stop))
    assert traces == [(SID, None)]


def test_a_lost_lease_sends_its_trace(tmp_path, clock, traces):  # noqa: F811
    deps = make_deps(tmp_path, clock, lease=RecordingLease(renew_result=False),
                     runtime=FakeCli(clock, duration=500))
    run_session(SID, deps=deps)
    assert traces == [(SID, None)]


def test_a_stopped_worker_sends_its_trace(tmp_path, clock, traces):  # noqa: F811
    deps = make_deps(tmp_path, clock, events=MemEvents(fail_always=True),
                     runtime=FakeCli(clock, duration=500, events=1001))
    run_session(SID, deps=deps)
    assert traces == [(SID, None)]


def test_a_crashed_worker_sends_its_trace(tmp_path, clock, traces):  # noqa: F811
    cli = FakeCli(clock)

    def boom(*a, **kw):
        raise RuntimeError("spawn exploded")

    cli.spawn = boom
    assert run_session(SID, deps=make_deps(tmp_path, clock, runtime=cli)) == EXIT_ERROR
    assert traces == [(SID, None)]


def test_a_work_store_outage_does_not_fail_a_finished_run(tmp_path, clock, traces):  # noqa: F811
    class Down:
        def get(self, work_id):
            raise ConnectionError("down")

    session = queued_session()
    session.work_id = "work-1"
    deps = make_deps(tmp_path, clock, session=session, work_store=Down())
    assert run_session(SID, deps=deps) == EXIT_DONE
    assert traces == [(SID, None)]
    assert deps.queue.done == [SID]
