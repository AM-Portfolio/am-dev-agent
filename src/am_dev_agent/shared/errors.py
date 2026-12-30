"""Shared error helpers."""

from __future__ import annotations


class NotFoundError(Exception):
    pass


class BadRequestError(Exception):
    pass


class ConflictError(Exception):
    """A write lost a race: stale version or unexpected current status."""


class GuardrailBlockedError(Exception):
    """Raised when token-saving / safety guardrails block starting a session."""

    def __init__(self, message: str, *, reason: str = "guardrail_blocked") -> None:
        super().__init__(message)
        self.reason = reason
