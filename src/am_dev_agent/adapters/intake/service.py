"""WorkIntake — single admit path for API, webhook, and Temporal."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.intake.idempotency_factory import build_idempotency
from am_dev_agent.adapters.intake.idempotency_port import IdempotencyPort
from am_dev_agent.adapters.intake.models import WorkAcceptResult, WorkRequest, derive_source
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("intake")


@dataclass
class WorkIntake:
    coding: CodingBackendRegistry
    idempotency: IdempotencyPort | None = None
    _source_counts: dict[str, int] = field(
        default_factory=lambda: {
            "api": 0,
            "webhook": 0,
            "temporal": 0,
            "mcp": 0,
        }
    )
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if self.idempotency is None:
            self.idempotency = build_idempotency()

    def source_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._source_counts)

    def accept(self, req: WorkRequest) -> WorkAcceptResult:
        task = (req.task or "").strip()
        if not task:
            raise BadRequestError("task required")
        backend = (req.backend or "").strip()
        if not backend:
            raise BadRequestError("backend required")
        if req.host_launchers:
            raise BadRequestError("host_launchers forbidden — MCP Hub only")

        key = (req.idempotency_key or "").strip() or None
        log.info(
            "accept source=%s backend=%s repo=%s phase=%s priority=%s idempotency=%s",
            req.source,
            backend,
            req.repo or "-",
            req.phase or "-",
            req.priority,
            "yes" if key else "no",
        )
        if key and self.idempotency is not None:
            existing = self.idempotency.get(key)
            reused = self._reuse(existing, req) if existing else None
            if reused is not None:
                return reused

        requester = req.requester or f"{req.source}:anonymous"
        session = self.coding.start_session(
            backend=backend,
            task=task,
            requester=requester,
            repo=req.repo,
            host_launchers=False,
            autonomy=req.autonomy,
            phase=req.phase,
            wait_timeout_sec=req.wait_timeout_sec,
            gates=req.gates,
            skills=req.skills,
            priority=max(0, int(req.priority or 0)),
            slug=req.slug,
            base_commit=req.base_commit,
            no_push=req.no_push,
            source=derive_source(req.source, requester, req.no_push),
            approver=req.approver,
        )

        meta = req.to_meta()
        session.logs.append(
            f"intake:source={req.source} priority={req.priority} "
            f"idempotency={key or '-'} externalRef={req.external_ref or '-'}"
        )
        session.policy = {**session.policy, "intake": meta}
        session.updated_at = time.time()
        self.coding.store.put(session)

        if key and self.idempotency is not None:
            reused = self._claim_key(key, session.id, req)
            if reused is not None:
                return reused

        with self._lock:
            self._source_counts[req.source] = self._source_counts.get(req.source, 0) + 1

        log.info(
            "accept created session_id=%s status=%s source=%s backend=%s",
            session.id,
            session.status,
            req.source,
            backend,
        )
        return WorkAcceptResult(
            session_id=session.id,
            status=session.status,
            reused=False,
            item=session.to_dict(),
            queue=self.coding.spawn_queue.stats(),
        )

    def _claim_key(self, key: str, session_id: str, req: WorkRequest) -> WorkAcceptResult | None:
        """Bind key to our new session; if another live session owns it, drop ours and reuse it.

        An owner whose session no longer exists (e.g. memory store after a restart) is
        replaced conditionally, so concurrent accepts still agree on one winner.
        """
        assert self.idempotency is not None
        winner = self.idempotency.put_if_absent(key, session_id)
        if winner != session_id and self.coding.get_session(winner) is None:
            log.info("accept idempotency stale owner=%s replaced_by=%s", winner, session_id)
            winner = self.idempotency.replace_if(key, winner, session_id)
        if winner == session_id:
            return None
        reused = self._reuse(winner, req)
        if reused is not None:
            # Lost a race with a concurrent accept of the same key: drop our duplicate.
            log.warning(
                "accept idempotency race key_owner=%s duplicate=%s cancelled", winner, session_id
            )
            self.coding.cancel_session(session_id)
        return reused

    def _reuse(self, session_id: str, req: WorkRequest) -> WorkAcceptResult | None:
        session = self.coding.get_session(session_id)
        if session is None:
            return None
        log.info(
            "accept reused session_id=%s status=%s source=%s",
            session.id,
            session.status,
            req.source,
        )
        return WorkAcceptResult(
            session_id=session.id,
            status=session.status,
            reused=True,
            item=session.to_dict(),
            queue=self.coding.spawn_queue.stats(),
        )

    def stats(self) -> dict[str, Any]:
        return {
            "admittedBySource": self.source_counts(),
            "queue": self.coding.spawn_queue.stats(),
        }
