"""Overlap classification between two change sets."""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from am_dev_agent.adapters.change_tracker.tracker import ChangeSet


class OverlapClass(str, Enum):
    independent = "independent"
    soft_overlap = "soft_overlap"
    hard_conflict = "hard_conflict"


def classify_overlap(a: ChangeSet, b: ChangeSet) -> OverlapClass:
    files_a, files_b = set(a.files), set(b.files)
    shared_files = files_a & files_b
    shared_symbols = set(a.symbols) & set(b.symbols)
    shared_contracts = set(a.contracts) & set(b.contracts)

    if shared_contracts or shared_symbols:
        return OverlapClass.hard_conflict
    if shared_files:
        # Same file, no shared symbol hints → soft (parallel with risk)
        return OverlapClass.soft_overlap
    return OverlapClass.independent
