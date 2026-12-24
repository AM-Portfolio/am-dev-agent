from __future__ import annotations

import time

from am_dev_agent.adapters.session_policy.policy import (
    PendingPrompt,
    default_session_policy,
    resolve_ask,
)


def test_autopilot_auto_on_implement() -> None:
    policy = default_session_policy(autonomy="autonomous", phase="implement")
    r = resolve_ask(
        policy,
        phase="implement",
        options=["A", "B"],
        recommended="B",
    )
    assert r.wait is False
    assert r.choice == "B"


def test_recommend_waits_on_plan() -> None:
    policy = default_session_policy(autonomy="recommend")
    r = resolve_ask(
        policy,
        phase="plan",
        options=["ship", "defer"],
        recommended="ship",
    )
    assert r.wait is True


def test_ask_always_waits_on_implement() -> None:
    policy = default_session_policy(autonomy="ask_always")
    r = resolve_ask(
        policy,
        phase="implement",
        options=["A", "B"],
        recommended="A",
    )
    assert r.wait is True


def test_pending_prompt_expiry() -> None:
    p = PendingPrompt(
        question="q",
        options=["a"],
        recommended="a",
        phase="plan",
        asked_at=time.time() - 10,
        timeout_sec=1,
    )
    assert p.expired is True
