"""How to ask each CLI one plain question in headless mode. Text only: no file edits, no tool approval flags."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CliCall:
    argv: list[str]
    stdin: str | None = None  # prompt on stdin keeps it out of the process list


def build_call(backend: str, binary: str, prompt: str) -> CliCall:
    if backend == "claude":
        return CliCall([binary, "-p", "--output-format", "text"], stdin=prompt)
    if backend == "cursor":
        # --trust only trusts the working folder (an empty temp dir); without it headless Cursor stops to ask.
        return CliCall([binary, "-p", prompt, "--output-format", "text", "--trust"])
    if backend == "antigravity":
        return CliCall([binary, "--output-format", "text", "-p", prompt])
    raise ValueError(f"unknown backend {backend!r}")
