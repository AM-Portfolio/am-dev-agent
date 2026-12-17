"""Backends slice service."""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.coding.registry import CodingBackendRegistry


def list_backends(coding: CodingBackendRegistry) -> list[dict[str, Any]]:
    return coding.list_backends()
