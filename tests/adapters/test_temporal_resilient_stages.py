"""Tests for resilient Temporal fallback + stage-by-stage timeline tracking."""

from __future__ import annotations

from am_dev_agent.adapters.temporal.coordinator import TemporalSdkCoordinator


def test_temporal_sdk_falls_back_when_unreachable_and_trips_backoff() -> None:
    coord = TemporalSdkCoordinator(
        target="127.0.0.1:59999",
        namespace="dev-agent-dev",
        task_queue="am-dev-agent-dev",
    )
    run_id = coord.start_coding_session(
        "s-down-1", {"backend": "claude-code", "repo": "am-x", "phase": "plan"}
    )
    assert run_id == "local-coding-s-down-1"
    # Backoff should be tripped so subsequent calls skip network wait
    assert coord._available() is False

    coord.record_stage("s-down-1", stage="plan", status="completed", detail="ok")
    coord.record_stage("s-down-1", stage="implement", status="started", detail="repo=am-x")
    coord.record_stage("s-down-1", stage="pr", status="completed", detail="pr#12")

    runs = coord.list_runs()
    assert len(runs) == 1
    assert runs[0]["temporalEnabled"] is True
    stages = [(e["stage"], e["status"]) for e in runs[0]["timeline"]]
    assert stages == [
        ("plan", "started"),
        ("plan", "completed"),
        ("implement", "started"),
        ("pr", "completed"),
    ]
