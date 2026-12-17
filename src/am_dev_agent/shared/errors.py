"""Shared error helpers."""

from __future__ import annotations


class NotFoundError(Exception):
    pass


class BadRequestError(Exception):
    pass


class ConflictError(Exception):
    """A write lost a race: stale version or unexpected current status."""
