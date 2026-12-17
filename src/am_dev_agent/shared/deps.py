"""Composition root deps."""

from __future__ import annotations

from dataclasses import dataclass

from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.merge.manager import MergeManager


@dataclass(slots=True)
class AppDeps:
    coding: CodingBackendRegistry
    merge: MergeManager
    intake: WorkIntake
