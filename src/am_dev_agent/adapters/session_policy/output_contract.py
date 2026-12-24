"""Shared result envelope for plan and review sessions (amctl am-requirement / am-code-review).

The CLI ends with one line:  DEV_AGENT_RESULT: {json}
If it is missing or malformed we rebuild what we can from the worktree (plan: docs/<slug>/
PLAN.md + TODO.md) or the session log (review: verdict + severity lines), and say so.

Envelope (camelCase):
  { phase, kind: plan|review, slug, branch, worktreePath, status, source,
    plan:   { packPath, files[], todo:[{text,done}], scores{delivery,design,overall},
              agentSatisfied },
    review: { verdict, findings:[{severity,file,summary}], checked[], notVerified[],
              testGaps[] } }
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from am_dev_agent.shared.logging_setup import get_logger

if TYPE_CHECKING:  # avoid import cycle: coding.base -> ... -> seeder -> this module
    from am_dev_agent.adapters.coding.base import CodingSession

log = get_logger("output_contract")

RESULT_PHASES = {"plan": "plan", "review": "review"}
VERDICTS = ("approve", "approve-with-nits", "request-changes")
SEVERITIES = ("Blocker", "Major", "Minor", "Nit")

_RESULT_RE = re.compile(r"DEV_AGENT_RESULT\s*[:=]\s*(\{.*\})\s*$")
_TODO_RE = re.compile(r"^\s*[-*]\s*\[( |x|X)\]\s*(.+?)\s*$")
_SEV_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\**(Blocker|Major|Minor|Nit)\**\s*[:\-—]\s*(.+?)\s*$", re.I
)
_VERDICT_RE = re.compile(r"verdict\W*\**\s*(approve-with-nits|request-changes|approve)", re.I)
_FILE_RE = re.compile(r"([\w./\\-]+\.[A-Za-z0-9]+(?::\d+)?)")


def kind_for_phase(phase: str | None) -> str | None:
    return RESULT_PHASES.get((phase or "").strip().lower())


def parse_result_payload(line: str) -> dict[str, Any] | None:
    """Extract the JSON object from a `DEV_AGENT_RESULT: {...}` stdout line."""
    m = _RESULT_RE.search((line or "").strip())
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        log.warning("DEV_AGENT_RESULT line is not valid JSON")
        return None
    return data if isinstance(data, dict) else None


def _str_list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def _norm_review(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    verdict = str(raw.get("verdict") or "").strip().lower()
    findings: list[dict[str, str]] = []
    for f in raw.get("findings") or []:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity") or "").strip().capitalize()
        if sev not in SEVERITIES:
            sev = "Minor"
        findings.append(
            {
                "severity": sev,
                "file": str(f.get("file") or ""),
                "summary": str(f.get("summary") or ""),
            }
        )
    return {
        "verdict": verdict if verdict in VERDICTS else None,
        "findings": findings,
        "checked": _str_list(raw.get("checked")),
        "notVerified": _str_list(raw.get("notVerified")),
        "testGaps": _str_list(raw.get("testGaps")),
    }


def _norm_plan(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    todo = []
    for t in raw.get("todo") or []:
        if isinstance(t, dict) and t.get("text"):
            todo.append({"text": str(t["text"]), "done": bool(t.get("done"))})
    scores = raw.get("scores") if isinstance(raw.get("scores"), dict) else {}
    return {
        "packPath": str(raw.get("packPath") or ""),
        "files": _str_list(raw.get("files")),
        "todo": todo,
        "scores": {k: scores.get(k) for k in ("delivery", "design", "overall")},
        "agentSatisfied": raw.get("agentSatisfied")
        if isinstance(raw.get("agentSatisfied"), bool)
        else None,
    }


def normalize(
    session: CodingSession, payload: dict[str, Any], *, source: str
) -> dict[str, Any] | None:
    """Wrap a CLI/fallback payload in the envelope; session fields always win."""
    kind = kind_for_phase(session.session_policy.phase)
    if kind is None:
        return None
    env: dict[str, Any] = {
        "phase": session.session_policy.phase,
        "kind": kind,
        "slug": session.slug,
        "branch": session.branch,
        "worktreePath": session.worktree_path,
        "status": session.status,
        "source": source,
        "plan": None,
        "review": None,
    }
    env[kind] = _norm_plan(payload.get("plan")) if kind == "plan" else _norm_review(
        payload.get("review")
    )
    return env


def _plan_from_files(session: CodingSession) -> dict[str, Any]:
    plan: dict[str, Any] = {}
    if not (session.worktree_path and session.slug):
        return plan
    pack = Path(session.worktree_path) / "docs" / session.slug
    plan["packPath"] = f"docs/{session.slug}"
    if pack.is_dir():
        plan["files"] = sorted(p.name for p in pack.iterdir() if p.is_file())
    todo_file = pack / "TODO.md"
    if todo_file.is_file():
        plan["todo"] = [
            {"text": m.group(2), "done": m.group(1).lower() == "x"}
            for line in todo_file.read_text(encoding="utf-8", errors="replace").splitlines()
            if (m := _TODO_RE.match(line))
        ]
    plan_file = pack / "PLAN.md"
    if plan_file.is_file():
        text = plan_file.read_text(encoding="utf-8", errors="replace")

        def _field(name: str) -> str | None:
            m = re.search(rf"\|\s*{name}[^|]*\|\s*`?([^|`\n]+?)`?\s*\|", text, re.I)
            return m.group(1).strip() if m else None

        def _num(raw: str | None) -> float | None:
            m = re.match(r"\s*([\d.]+)", raw or "")
            try:
                return float(m.group(1)) if m else None
            except ValueError:  # a table row or "..": the score is optional
                return None

        plan["scores"] = {
            "delivery": _num(_field("Delivery rating")),
            "design": _num(_field("Design rating")),
            "overall": _num(_field("Scorecard overall")),
        }
        sat = (_field("Agent satisfied") or "").lower()
        plan["agentSatisfied"] = True if sat == "yes" else False if sat == "no" else None
    return plan


def _review_from_log(session: CodingSession) -> dict[str, Any]:
    verdict = None
    findings: list[dict[str, str]] = []
    for line in session.logs:
        if (m := _VERDICT_RE.search(line)):
            verdict = m.group(1).lower()
        if (m := _SEV_RE.match(line)):
            fm = _FILE_RE.search(m.group(2))
            findings.append(
                {
                    "severity": m.group(1).capitalize(),
                    "file": fm.group(1) if fm else "",
                    "summary": m.group(2),
                }
            )
    return {"verdict": verdict, "findings": findings}


def finalize(session: CodingSession) -> dict[str, Any] | None:
    """Fill session.result at spawn exit if the CLI did not send one."""
    kind = kind_for_phase(session.session_policy.phase)
    if kind is None:
        return None
    if session.result is not None:
        # Re-stamp live fields (final status), keep the CLI's content.
        session.result["status"] = session.status
        if kind == "plan" and not (session.result.get("plan") or {}).get("todo"):
            # The CLI used its own result shape: TODO.md is what it actually planned.
            todo = _plan_from_files(session).get("todo")
            if todo:
                session.result["plan"] = {**(session.result.get("plan") or {}), "todo": todo}
        return session.result
    log.warning(
        "no DEV_AGENT_RESULT from session_id=%s phase=%s; rebuilding from %s",
        session.id,
        session.session_policy.phase,
        "worktree docs" if kind == "plan" else "session log",
    )
    payload = (
        {"plan": _plan_from_files(session)}
        if kind == "plan"
        else {"review": _review_from_log(session)}
    )
    session.result = normalize(session, payload, source="fallback")
    return session.result


_PLAN_CONTRACT = """## Output contract (plan)
Follow the am-requirement skill. Work in this worktree on the branch above.
- Pack: docs/{slug}/ with PLAN.md and TODO.md (templates from am-requirement).
{pack_line}
- Keep TODO.md checkboxes current as you go; resume from the first unchecked item.
- Do not implement code until the plan gate in the skill is met.
- Finish with exactly one line:
DEV_AGENT_RESULT: {{"plan":{{"packPath":"docs/{slug}","files":["PLAN.md","TODO.md"],"todo":[{{"text":"...","done":false}}],"scores":{{"delivery":0,"design":0,"overall":0}},"agentSatisfied":false}}}}
"""

_REVIEW_CONTRACT = """## Output contract (review)
Follow the am-code-review skill on the diff of this branch against its base.
Report: Verdict (approve | approve-with-nits | request-changes), findings by severity
(Blocker, Major, Minor, Nit), Checked vs Not verified, test gaps.
Finish with exactly one line:
DEV_AGENT_RESULT: {"review":{"verdict":"approve-with-nits","findings":[{"severity":"Minor","file":"path:line","summary":"..."}],"checked":[],"notVerified":[],"testGaps":[]}}
"""


def contract_text(
    phase: str | None, *, slug: str | None, worktree_path: str | None
) -> str | None:
    """Per-phase output contract for the context seed (plan/review only)."""
    kind = kind_for_phase(phase)
    if kind is None:
        return None
    if kind == "review":
        return _REVIEW_CONTRACT
    work_slug = slug or "<slug>"
    pack = (
        Path(worktree_path) / "docs" / work_slug / "PLAN.md" if worktree_path and slug else None
    )
    if pack is not None and pack.is_file():
        pack_line = (
            f"- Pack already exists at docs/{work_slug}/PLAN.md: UPDATE it in place; "
            "do not create a new pack or a second TODO."
        )
    else:
        pack_line = "- No pack yet for this slug: create it from the templates, once."
    return _PLAN_CONTRACT.format(slug=work_slug, pack_line=pack_line)
