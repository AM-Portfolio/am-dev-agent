"""Temporal coordination — real client when enabled; in-process bypass by default."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, Coroutine, Protocol, TypeVar

from am_dev_agent.shared.config import (
    temporal_enabled,
    temporal_namespace,
    temporal_target,
    temporal_task_queue,
)
from am_dev_agent.shared.logging_setup import get_logger

_T = TypeVar("_T")

log = get_logger("temporal")


class TemporalCoordinator(Protocol):
    def start_coding_session(self, session_id: str, payload: dict[str, Any]) -> str: ...

    def record_stage(
        self, session_id: str, *, stage: str, status: str, detail: str = ""
    ) -> None: ...

    def signal_base_advanced(self, session_id: str, *, from_session: str) -> None: ...

    def start_merge_prep(self, session_id: str) -> str: ...

    def list_runs(self) -> list[dict[str, Any]]: ...


@dataclass
class InProcessCoordinator:
    """Laptop smoke path when DEV_AGENT_TEMPORAL_ENABLED=0."""

    runs: list[dict[str, Any]] = field(default_factory=list)
    signals: list[dict[str, Any]] = field(default_factory=list)

    def start_coding_session(self, session_id: str, payload: dict[str, Any]) -> str:
        run_id = f"local-coding-{session_id}"
        log.info(
            "in-process start_coding_session session_id=%s backend=%s",
            session_id,
            payload.get("backend"),
        )
        self.runs.append(
            {
                "workflow": "CodingSessionWorkflow",
                "runId": run_id,
                "sessionId": session_id,
                "payload": payload,
                "startedAt": time.time(),
                "timeline": [
                    {
                        "stage": str(payload.get("phase") or "plan"),
                        "status": "started",
                        "detail": str(payload.get("repo") or ""),
                        "at": time.time(),
                    }
                ],
                "mode": "in-process",
            }
        )
        return run_id

    def record_stage(
        self, session_id: str, *, stage: str, status: str, detail: str = ""
    ) -> None:
        log.info(
            "in-process record_stage session_id=%s stage=%s status=%s",
            session_id,
            stage,
            status,
        )
        for r in reversed(self.runs):
            if r.get("sessionId") == session_id:
                r.setdefault("timeline", []).append(
                    {"stage": stage, "status": status, "detail": detail, "at": time.time()}
                )
                return
        self.signals.append(
            {
                "signal": "stage_update",
                "sessionId": session_id,
                "stage": stage,
                "status": status,
                "detail": detail,
                "at": time.time(),
            }
        )

    def signal_base_advanced(self, session_id: str, *, from_session: str) -> None:
        log.info(
            "signal base_advanced session_id=%s from_session=%s",
            session_id,
            from_session,
        )
        self.signals.append(
            {
                "signal": "base_advanced",
                "sessionId": session_id,
                "fromSession": from_session,
                "at": time.time(),
            }
        )

    def start_merge_prep(self, session_id: str) -> str:
        run_id = f"local-merge-{session_id}"
        log.info("in-process start_merge_prep session_id=%s", session_id)
        self.runs.append(
            {
                "workflow": "MergePrepWorkflow",
                "runId": run_id,
                "sessionId": session_id,
                "startedAt": time.time(),
                "mode": "in-process",
            }
        )
        return run_id

    def list_runs(self) -> list[dict[str, Any]]:
        return list(self.runs)


@dataclass
class TemporalSdkCoordinator:
    """Real Temporal SDK client coordinator (falls back to in-process if unreachable)."""

    target: str = field(default_factory=temporal_target)
    namespace: str = field(default_factory=temporal_namespace)
    task_queue: str = field(default_factory=temporal_task_queue)
    inner: InProcessCoordinator = field(default_factory=InProcessCoordinator)
    note: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _loop: asyncio.AbstractEventLoop | None = field(default=None, init=False, repr=False)
    _thread: threading.Thread | None = field(default=None, init=False, repr=False)
    _client: Any = field(default=None, init=False, repr=False)
    _backoff_until: float = field(default=0.0, init=False, repr=False)
    _backoff_sec: float = 30.0

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                t = threading.Thread(
                    target=loop.run_forever,
                    name="am-dev-agent-temporal-client",
                    daemon=True,
                )
                t.start()
                self._loop = loop
                self._thread = t
            return self._loop

    def _run_sync(self, coro: Coroutine[Any, Any, _T], *, timeout: float = 8.0) -> _T:
        loop = self._ensure_loop()
        fut: Future[_T] = asyncio.run_coroutine_threadsafe(coro, loop)
        return fut.result(timeout=timeout)

    async def _get_client(self) -> Any:
        if self._client is None:
            from temporalio.client import Client

            self._client = await Client.connect(self.target, namespace=self.namespace)
        return self._client

    def _available(self) -> bool:
        if self.note and "missing" in self.note:
            return False
        return time.monotonic() >= self._backoff_until

    def _trip_backoff(self) -> None:
        self._client = None
        self._backoff_until = time.monotonic() + self._backoff_sec

    def start_coding_session(self, session_id: str, payload: dict[str, Any]) -> str:
        if not self._available():
            return self.inner.start_coding_session(session_id, payload)
        wf_id = f"coding-{session_id}"
        wf_payload = {"sessionId": session_id, **(payload or {})}
        try:
            async def _start() -> str:
                client = await self._get_client()
                handle = await client.start_workflow(
                    "CodingSessionWorkflow",
                    wf_payload,
                    id=wf_id,
                    task_queue=self.task_queue,
                )
                return handle.result_run_id or handle.id

            run_id = self._run_sync(_start())
            log.info(
                "temporal started CodingSessionWorkflow id=%s run_id=%s ns=%s tq=%s",
                wf_id,
                run_id,
                self.namespace,
                self.task_queue,
            )
            self.inner.start_coding_session(session_id, payload)
            return run_id
        except Exception as exc:
            log.warning(
                "temporal start_coding_session fallback to in-process (%s: %s)",
                type(exc).__name__,
                exc,
            )
            self._trip_backoff()
            return self.inner.start_coding_session(session_id, payload)

    def record_stage(
        self, session_id: str, *, stage: str, status: str, detail: str = ""
    ) -> None:
        self.inner.record_stage(session_id, stage=stage, status=status, detail=detail)
        if not self._available():
            return
        wf_id = f"coding-{session_id}"
        try:
            async def _sig() -> None:
                client = await self._get_client()
                handle = client.get_workflow_handle(wf_id)
                await handle.signal("stage_update", args=[stage, status, detail])

            self._run_sync(_sig())
        except Exception as exc:
            log.warning("temporal record_stage fallback id=%s: %s", wf_id, exc)
            self._trip_backoff()

    def signal_base_advanced(self, session_id: str, *, from_session: str) -> None:
        self.inner.signal_base_advanced(session_id, from_session=from_session)
        if not self._available():
            return
        wf_id = f"coding-{session_id}"
        try:
            async def _sig() -> None:
                client = await self._get_client()
                handle = client.get_workflow_handle(wf_id)
                await handle.signal("base_advanced", from_session)

            self._run_sync(_sig())
        except Exception as exc:
            log.warning("temporal signal base_advanced failed id=%s: %s", wf_id, exc)
            self._trip_backoff()

    def start_merge_prep(self, session_id: str) -> str:
        if not self._available():
            return self.inner.start_merge_prep(session_id)
        wf_id = f"merge-{session_id}"
        try:
            async def _start() -> str:
                client = await self._get_client()
                handle = await client.start_workflow(
                    "MergePrepWorkflow",
                    session_id,
                    id=wf_id,
                    task_queue=self.task_queue,
                )
                return handle.result_run_id or handle.id

            run_id = self._run_sync(_start())
            log.info("temporal started MergePrepWorkflow id=%s run_id=%s", wf_id, run_id)
            self.inner.start_merge_prep(session_id)
            return run_id
        except Exception as exc:
            log.warning("temporal start_merge_prep fallback: %s", exc)
            self._trip_backoff()
            return self.inner.start_merge_prep(session_id)

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self.inner.list_runs()
        if self._available():
            try:
                async def _list() -> list[dict[str, Any]]:
                    client = await self._get_client()
                    out: list[dict[str, Any]] = []
                    async for wf in client.list_workflows():
                        out.append(
                            {
                                "workflow": wf.workflow_type,
                                "workflowId": wf.id,
                                "runId": wf.run_id,
                                "status": str(wf.status.name if wf.status else ""),
                                "namespace": self.namespace,
                                "taskQueue": wf.task_queue,
                                "mode": "temporal",
                            }
                        )
                        if len(out) >= 50:
                            break
                    return out

                remote = self._run_sync(_list())
                if remote:
                    return remote
            except Exception as exc:
                log.warning("temporal list_runs fallback: %s", exc)
                self._trip_backoff()
        for r in rows:
            r["temporalEnabled"] = True
            if self.note:
                r["note"] = self.note
        return rows


def build_coordinator() -> TemporalCoordinator:
    if not temporal_enabled():
        log.info("temporal coordinator=in-process (TEMPORAL_ENABLED off)")
        return InProcessCoordinator()
    try:
        import temporalio  # noqa: F401
    except ImportError:
        log.warning("temporal enabled but temporalio missing — using stub")
        return TemporalSdkCoordinator(
            note="TEMPORAL_ENABLED but temporalio missing — in-process stub only"
        )
    target = temporal_target()
    ns = temporal_namespace()
    tq = temporal_task_queue()
    log.info("temporal coordinator=sdk target=%s namespace=%s task_queue=%s", target, ns, tq)
    return TemporalSdkCoordinator(target=target, namespace=ns, task_queue=tq)
