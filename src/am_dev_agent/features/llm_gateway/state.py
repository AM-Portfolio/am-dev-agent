"""Per-backend counters, cool-downs and daily caps. Memory, plus an optional small JSON file on the volume."""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable

from am_dev_agent.features.llm_gateway import settings


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _seconds_to_next_day(now: float) -> int:
    t = time.gmtime(now)
    return 86400 - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec)


class GatewayState:
    def __init__(self, clock: Callable[[], float] = time.time, path: Path | None = None) -> None:
        self._clock = clock
        self._path = path
        self._lock = threading.Lock()
        self._day: dict[str, str] = {}
        self._calls: dict[str, int] = defaultdict(int)
        self._until: dict[str, float] = defaultdict(float)
        self._reason: dict[str, str] = {}
        self._metrics: dict[tuple[str, str], int] = defaultdict(int)
        self._load()

    def _roll(self, backend: str, now: float) -> None:
        today = _day(now)
        if self._day.get(backend) != today:
            self._day[backend] = today
            self._calls[backend] = 0

    def available(self, backend: str) -> tuple[bool, str, int]:
        """(usable, why not, seconds until it may be tried again)."""
        now = self._clock()
        with self._lock:
            self._roll(backend, now)
            if self._until[backend] > now:
                return False, f"cool-down ({self._reason.get(backend, 'error')})", int(self._until[backend] - now) + 1
            cap = settings.daily_cap(backend)
            if cap and self._calls[backend] >= cap:
                return False, "daily cap reached", _seconds_to_next_day(now)
        return True, "", 0

    def count_call(self, backend: str) -> None:
        now = self._clock()
        with self._lock:
            self._roll(backend, now)
            self._calls[backend] += 1
            self._save()

    def cool(self, backend: str, kind: str) -> None:
        seconds = settings.cooldown_sec(kind)
        if seconds <= 0:
            return
        with self._lock:
            self._until[backend] = self._clock() + seconds
            self._reason[backend] = kind
            self._save()

    def metric(self, backend: str, name: str) -> None:
        with self._lock:
            self._metrics[(backend, name)] += 1

    def snapshot(self, backends: tuple[str, ...]) -> dict[str, dict]:
        now = self._clock()
        out: dict[str, dict] = {}
        with self._lock:
            for b in backends:
                self._roll(b, now)
                left = max(0, int(self._until[b] - now))
                out[b] = {
                    "calls_today": self._calls[b],
                    "daily_cap": settings.daily_cap(b),
                    "cooldown_sec": left,
                    "cooldown_reason": self._reason.get(b, "") if left else "",
                }
        return out

    def metrics_text(self) -> str:
        with self._lock:
            lines = [
                f'llm_gateway_events_total{{backend="{b}",event="{e}"}} {n}'
                for (b, e), n in sorted(self._metrics.items())
            ]
            lines += [f'llm_gateway_calls_today{{backend="{b}"}} {n}' for b, n in sorted(self._calls.items())]
        return "\n".join(lines) + "\n"

    def _save(self) -> None:
        if not self._path:
            return
        data = {
            b: {"day": self._day.get(b, ""), "calls": self._calls[b], "until": self._until[b], "reason": self._reason.get(b, "")}
            for b in set(self._day) | set(self._until)
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass  # counters are best effort; never fail a call over them

    def _load(self) -> None:
        if not self._path or not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            for b, row in data.items():
                self._day[b] = str(row.get("day", ""))
                self._calls[b] = int(row.get("calls", 0))
                self._until[b] = float(row.get("until", 0))
                self._reason[b] = str(row.get("reason", ""))
        except (OSError, ValueError, AttributeError):
            pass
