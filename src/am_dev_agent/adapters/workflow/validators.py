"""Default stage validators: Evidence in, failures out (empty list = passed). Pure.

plan_result / review_result may be the whole output_contract envelope
({"plan": {...}} / {"review": {...}}) or just the inner plan / review dict.
"""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.workflow.model import Evidence, Failure


def _inner(result: dict | None, key: str) -> dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    inner = result.get(key)
    return inner if isinstance(inner, dict) else result


def validate_plan(ev: Evidence) -> list[Failure]:
    out: list[Failure] = []
    code = [f for f in ev.changed_files if not f.startswith("docs/")]
    if code:
        out.append(Failure(
            "code_before_approval",
            "a plan may only change docs/; revert these files: " + ", ".join(code),
        ))
    if ev.plan_result is None:
        return [*out, Failure("no_plan_file", "no plan result (PLAN.md / TODO.md) was produced")]
    if ev.plan_result.get("source") == "fallback" and ev.plan_result.get("status") == "failed":
        return [*out, Failure("cli_failed", "the CLI exited with an error before it wrote a plan; check its login")]
    todo = _inner(ev.plan_result, "plan").get("todo")
    if not isinstance(todo, list) or not todo:
        out.append(Failure("no_todo", "the plan lists no task items"))
    return out


def validate_implement(ev: Evidence) -> list[Failure]:
    out: list[Failure] = []
    if ev.commits_ahead <= 0:
        out.append(Failure("no_commits", "the branch has no commits ahead of base"))
    if not ev.changed_files:
        out.append(Failure("no_changes", "no files changed on the branch"))
    if ev.todo_open:
        out.append(
            Failure("todo_open", "open TODO items: " + "; ".join(ev.todo_open))
        )
    return out


def validate_test(ev: Evidence) -> list[Failure]:
    # Unconfigured check: the engine auto-skips the stage; nothing to fail here.
    if not ev.check_configured:
        return []
    if ev.check_exit != 0:
        exit_text = "did not run" if ev.check_exit is None else f"exited {ev.check_exit}"
        return [Failure("check_failed", f"check command {exit_text}")]
    return []


def validate_review(ev: Evidence) -> list[Failure]:
    if ev.review_result is None:
        return [Failure("no_review", "no review result was produced")]
    findings = _inner(ev.review_result, "review").get("findings") or []
    blockers = [
        f for f in findings
        if isinstance(f, dict) and str(f.get("severity") or "").strip().lower() == "blocker"
    ]
    if blockers:
        summaries = "; ".join(str(f.get("summary") or f.get("file") or "") for f in blockers)
        return [Failure("blocking_findings", f"{len(blockers)} blocker finding(s): {summaries}")]
    return []


def validate_pr(ev: Evidence) -> list[Failure]:
    if not (ev.pr_url or "").strip():
        return [Failure("no_pr", "no pull request URL")]
    return []


def validate_deploy(ev: Evidence) -> list[Failure]:
    if not ev.deploy_configured:
        return []
    if ev.deploy_exit != 0:
        return [
            Failure(
                "deploy_failed",
                f"deploy command failed (exit={ev.deploy_exit})",
            )
        ]
    return []
