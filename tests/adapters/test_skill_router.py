from __future__ import annotations

from am_dev_agent.adapters.session_policy.skill_router import (
    SKILL_ROUTING_INSTRUCTION,
    infer_phase,
    suggest_skills,
)


def test_instruction_has_seven_steps() -> None:
    assert "Inspect available Skills" in SKILL_ROUTING_INSTRUCTION
    assert "report it rather than pretending" in SKILL_ROUTING_INSTRUCTION


def test_infer_plan_and_review() -> None:
    assert infer_phase("write a plan for the feature") == "plan"
    assert infer_phase("please code review this PR") == "review"
    assert infer_phase("add pytest coverage") == "test"


def test_openapi_query_adds_service_api() -> None:
    s = suggest_skills("add OpenAPI endpoint for orders")
    assert s.phase == "implement"
    assert "am-service-api" in s.suggested_skills
    assert "am-specs-contract-quality" in s.suggested_skills


def test_available_filter_reports_unavailable() -> None:
    s = suggest_skills(
        "debug the kafka consumer",
        available={"superpowers:systematic-debugging", "am-code-intelligence"},
    )
    assert "superpowers:systematic-debugging" in s.suggested_skills
    assert "am-kafka" in s.unavailable
    assert "am-kafka" not in s.suggested_skills


def test_explicit_phase_wins() -> None:
    assert infer_phase("add tests", explicit_phase="plan") == "plan"


def test_plugin_skills_use_plugin_names_and_are_not_reported_unavailable() -> None:
    # The catalog lists AM skills only; the CLI's plugins are not visible from the API.
    s = suggest_skills("write a plan", phase="plan", available={"am-requirement"})
    assert "superpowers:writing-plans" in s.suggested_skills
    assert not [n for n in s.suggested_skills + s.unavailable if n.startswith("superpowers-")]
    assert not [n for n in s.unavailable if n.startswith("superpowers")]
