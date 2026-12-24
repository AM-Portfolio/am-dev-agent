"""Minimal workflow runner: plan → implement → test → review with check steps."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_WORKFLOW: dict[str, Any] = {
    "name": "default",
    "phases": [
        {"id": "plan", "skills": ["am-requirement", "superpowers:writing-plans"]},
        {"id": "implement", "skills": ["am-service-api", "am-repo-structure"]},
        {
            "id": "test",
            "skills": ["superpowers:test-driven-development"],
            "command": "python -m pytest -q",
        },
        {
            "id": "review",
            "skills": ["am-code-review"],
            "requiredChecks": True,
        },
    ],
}


@dataclass
class PhaseResult:
    phase: str
    ok: bool
    output: str = ""
    findings: list[str] = field(default_factory=list)


def load_workflow(path: Path | None = None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return dict(DEFAULT_WORKFLOW)
    text = path.read_text(encoding="utf-8")
    data: Any = None
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore

            data = yaml.safe_load(text)
        except ImportError:
            data = None
    if data is None:
        import json

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return dict(DEFAULT_WORKFLOW)
    if not isinstance(data, dict) or "phases" not in data:
        return dict(DEFAULT_WORKFLOW)
    return data


def run_check_command(command: str, *, cwd: str | None = None) -> PhaseResult:
    proc = subprocess.run(
        command,
        shell=True,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return PhaseResult(
        phase="check",
        ok=proc.returncode == 0,
        output=out[-4000:],
        findings=[] if proc.returncode == 0 else [out[-500:] or f"exit {proc.returncode}"],
    )


def advance_phase(current: str, workflow: dict[str, Any] | None = None) -> str | None:
    wf = workflow or DEFAULT_WORKFLOW
    phases = [str(p.get("id")) for p in wf.get("phases") or [] if p.get("id")]
    if current not in phases:
        return phases[0] if phases else None
    idx = phases.index(current)
    if idx + 1 >= len(phases):
        return None
    return phases[idx + 1]


def phase_requires_checks(phase: str, workflow: dict[str, Any] | None = None) -> bool:
    wf = workflow or DEFAULT_WORKFLOW
    for p in wf.get("phases") or []:
        if str(p.get("id")) == phase:
            return bool(p.get("requiredChecks") or p.get("command"))
    return False
