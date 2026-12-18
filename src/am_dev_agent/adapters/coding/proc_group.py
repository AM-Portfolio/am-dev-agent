"""Run a CLI in its own process group and stop the whole group.

POSIX: the child starts a new session (start_new_session), so killpg reaches every
process it spawned. Windows: CREATE_NEW_PROCESS_GROUP, and `taskkill /T` walks the tree
from the CLI's pid (it cannot reach children whose parent has already exited).
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Callable
from typing import Any

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("coding.proc_group")


def popen_group_kwargs() -> dict[str, Any]:
    """Extra subprocess.Popen kwargs that put the child in its own process group."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _taskkill(pid: int, *, force: bool) -> None:
    cmd = ["taskkill", "/T", "/PID", str(pid)]
    if force:
        cmd.insert(1, "/F")
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("taskkill failed pid=%s: %s", pid, exc)


def _killpg(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)  # the child is its own group leader (start_new_session)
    except ProcessLookupError:
        pass
    except OSError as exc:
        log.warning("killpg failed pid=%s sig=%s: %s", pid, sig, exc)


def terminate_tree(proc: Any) -> None:
    """Polite stop of the CLI and everything in its group."""
    if os.name == "nt":
        _taskkill(proc.pid, force=False)
    else:
        _killpg(proc.pid, signal.SIGTERM)


def kill_tree(proc: Any) -> None:
    """Hard stop of the CLI and everything in its group (also after the CLI exited)."""
    if os.name == "nt":
        _taskkill(proc.pid, force=True)
        if proc.poll() is None:
            proc.kill()
    else:
        _killpg(proc.pid, signal.SIGKILL)


def stop_tree(
    proc: Any,
    *,
    grace: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    terminate: Callable[[Any], None] = terminate_tree,
    kill: Callable[[Any], None] = kill_tree,
    step: float = 0.1,
) -> bool:
    """terminate, wait up to `grace`, then kill the group; True when the CLI is gone."""
    if proc.poll() is None:
        terminate(proc)
        deadline = clock() + max(0.0, grace)
        while proc.poll() is None and clock() < deadline:
            sleep(step)
    if proc.poll() is None:
        log.warning("CLI still running after %.0fs grace; killing its process group", grace)
    kill(proc)  # also reaps a backgrounded grandchild left in the group
    deadline = clock() + 5.0
    while proc.poll() is None and clock() < deadline:
        sleep(step)
    return proc.poll() is not None
