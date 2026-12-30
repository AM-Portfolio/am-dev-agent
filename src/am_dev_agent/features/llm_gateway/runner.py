"""Run one CLI call as a child process with a hard time limit (the only place a process is started)."""

from __future__ import annotations

import os
import signal
import subprocess
from dataclasses import dataclass
from typing import Mapping, Protocol

from am_dev_agent.features.llm_gateway.commands import CliCall


@dataclass(frozen=True, slots=True)
class RunResult:
    returncode: int
    stdout: str
    stderr: str = ""
    timed_out: bool = False


class Runner(Protocol):
    def __call__(
        self, call: CliCall, *, timeout: int, env: Mapping[str, str], cwd: str
    ) -> RunResult: ...


def subprocess_runner(
    call: CliCall, *, timeout: int, env: Mapping[str, str], cwd: str
) -> RunResult:
    posix = os.name == "posix"
    proc = subprocess.Popen(
        call.argv,
        stdin=subprocess.PIPE if call.stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=dict(env),
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=posix,  # own process group so a timeout kills the CLI's children too
    )
    try:
        out, err = proc.communicate(call.stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        if posix:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        out, err = proc.communicate()
        return RunResult(-9, out or "", err or "", timed_out=True)
    return RunResult(proc.returncode, out or "", err or "")
