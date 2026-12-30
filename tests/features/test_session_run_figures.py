"""The sessions API returns what each run cost, took and was judged."""

from __future__ import annotations

from am_dev_agent.adapters.coding.base import CodingSession


def test_run_figures_are_returned_and_unrecorded_stays_null():
    blank = CodingSession(id="s1", backend="claude-code", task="t", status="queued", requester="u",
                          created_at=1.0, updated_at=1.0)
    data = blank.to_dict()
    assert data["verdict"] == "not_judged"
    assert data["costUsd"] is None and data["turns"] is None and data["durationMs"] is None

    blank.verdict, blank.failure_codes = "failed", ["agent_exit"]
    blank.cost_usd, blank.turns, blank.duration_ms = 0.25, 4, 61000
    data = blank.to_dict()
    assert (data["costUsd"], data["turns"], data["durationMs"]) == (0.25, 4, 61000)
    assert (data["verdict"], data["failureCodes"]) == ("failed", ["agent_exit"])
