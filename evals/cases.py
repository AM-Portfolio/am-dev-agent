"""Eval cases. Git is the source of truth; `sync` copies them to a Langfuse dataset."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from am_dev_agent.adapters.coding.stream_detail import mask

CASES_DIR = Path(__file__).parent / "cases"
STAGES = {"plan", "implement", "review"}


@dataclass(frozen=True)
class Case:
    id: str
    repo: str
    base_sha: str
    stage: str
    task: str
    expect: dict[str, Any] = field(default_factory=dict)
    source: str = ""  # where the case came from, never shown to the agent

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse(data: dict[str, Any]) -> Case:
    case = Case(**{k: data[k] for k in Case.__dataclass_fields__ if k in data})
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,29}", case.id):
        raise ValueError(f"bad case id: {case.id!r}")
    if not re.fullmatch(r"[0-9a-f]{40}", case.base_sha):
        raise ValueError(f"{case.id}: base_sha must be a full commit id")
    if case.stage not in STAGES:
        raise ValueError(f"{case.id}: unknown stage {case.stage!r}")
    if not case.task.strip() or not case.repo:
        raise ValueError(f"{case.id}: repo and task are required")
    if mask(case.task) != case.task:
        raise ValueError(f"{case.id}: the task looks like it holds a secret")
    return case


def load(folder: Path = CASES_DIR) -> list[Case]:
    return [parse(yaml.safe_load(p.read_text(encoding="utf-8"))) for p in sorted(folder.glob("*.yaml"))]
