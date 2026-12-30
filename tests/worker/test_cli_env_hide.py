"""The CLI runs as the worker's uid: it must not read the worker's secrets from /proc."""

from __future__ import annotations

import subprocess
import sys

import pytest

_PROBE = """
import os, subprocess, sys
from am_dev_agent.worker.cli_env import hide_process_from_cli
assert hide_process_from_cli()
child = "import os; open(f'/proc/{os.getppid()}/environ','rb').read()"
sys.exit(0 if subprocess.run([sys.executable, "-c", child]).returncode != 0 else 1)
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl is Linux only")
def test_a_child_cannot_read_the_hidden_parent() -> None:
    assert subprocess.run([sys.executable, "-c", _PROBE]).returncode == 0
