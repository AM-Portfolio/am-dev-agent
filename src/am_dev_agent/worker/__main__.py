"""python -m am_dev_agent.worker — start Temporal worker when SDK + TEMPORAL available."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

from am_dev_agent.shared.dotenv_load import load_dotenv_once
from am_dev_agent.shared.logging_setup import configure_logging, get_logger
from am_dev_agent.worker.workflows import describe

load_dotenv_once()
configure_logging("worker")
log = get_logger("worker")


async def _run() -> int:
    if os.environ.get("DEV_AGENT_TEMPORAL_ENABLED", "0").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        log.error("DEV_AGENT_TEMPORAL_ENABLED is off — refusing to start worker")
        log.info("%s", describe())
        return 2
    try:
        from temporalio import activity
        from temporalio.client import Client
        from temporalio.worker import Worker
    except ImportError:
        log.error("temporalio not installed — worker cannot start")
        log.info("%s", describe())
        return 3

    from am_dev_agent.adapters.coding import default_registry
    from am_dev_agent.adapters.intake.service import WorkIntake
    from am_dev_agent.worker import activities as act
    from am_dev_agent.worker import workflows as wf

    if wf.CodingSessionWorkflow is None:
        log.error("workflow classes unavailable")
        return 4

    registry = default_registry()
    intake = WorkIntake(coding=registry)

    @activity.defn(name="AcceptWorkActivity")
    async def accept_work_bound(payload: dict) -> dict:
        return act.accept_work(intake, payload)

    target = os.environ.get("DEV_AGENT_TEMPORAL_TARGET", "localhost:7233")
    namespace = os.environ.get("DEV_AGENT_TEMPORAL_NAMESPACE", "default")
    task_queue = os.environ.get("DEV_AGENT_TEMPORAL_TASK_QUEUE", "am-dev-agent")
    try:
        connect_timeout = float(
            os.environ.get("DEV_AGENT_TEMPORAL_CONNECT_TIMEOUT_SEC", "20") or "20"
        )
    except ValueError:
        connect_timeout = 20.0
    log.info(
        "connecting Temporal target=%s namespace=%s timeout=%ss",
        target,
        namespace,
        connect_timeout,
    )
    # gRPC connect can hold the GIL / block the event loop so asyncio timeouts
    # and threading.Timer never run. Sibling process force-kills this PID.
    parent_pid = os.getpid()
    watchdog_script = (
        "import os,sys,time,subprocess\n"
        f"time.sleep({connect_timeout!r})\n"
        "sys.stderr.write("
        f"'Temporal connect timed out after {connect_timeout}s — "
        f"check DEV_AGENT_TEMPORAL_TARGET={target} (RPC reachable? TLS?)\\n')\n"
        "sys.stderr.flush()\n"
        f"pid={parent_pid}\n"
        "if sys.platform=='win32':\n"
        " subprocess.call(['taskkill','/F','/PID',str(pid)],"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "else:\n"
        " os.kill(pid, 9)\n"
    )
    watchdog = subprocess.Popen([sys.executable, "-c", watchdog_script])
    try:
        client = await Client.connect(target, namespace=namespace)
    except OSError as exc:
        watchdog.kill()
        log.exception("Temporal connect failed: %s", exc)
        return 5
    else:
        watchdog.kill()
        try:
            watchdog.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    worker = Worker(
        client,
        task_queue=task_queue,
        workflows=[
            wf.CodingSessionWorkflow,
            wf.MergePrepWorkflow,
            wf.SpawnDrainWorkflow,
        ],
        activities=[accept_work_bound],
    )
    log.info("worker listening queue=%s target=%s", task_queue, target)
    log.info("ingress: api + webhook + temporal + mcp → WorkIntake")
    await worker.run()
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_run()))


if __name__ == "__main__":
    main()
