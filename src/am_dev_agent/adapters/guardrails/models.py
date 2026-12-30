"""Token-saving & safety guardrail models."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_VALID_DAYS = frozenset({"mon", "tue", "wed", "thu", "fri", "sat", "sun"})


def _parse_hhmm(value: str) -> tuple[int, int]:
    m = _TIME_RE.match((value or "").strip())
    if not m:
        raise ValueError(f"invalid time {value!r}; expected HH:MM")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid time {value!r}; hour 0-23, minute 0-59")
    return hour, minute


def normalize_interval(raw: str | dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a blackout interval ('HH:MM-HH:MM' or dict)."""
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split("-", 1)]
        if len(parts) != 2:
            raise ValueError(f"invalid interval {raw!r}; expected HH:MM-HH:MM")
        start_s, end_s = parts
        days: list[str] = []
        label = ""
    elif isinstance(raw, dict):
        start_s = str(raw.get("start") or "").strip()
        end_s = str(raw.get("end") or "").strip()
        raw_days = raw.get("days") or []
        days = [str(d).strip().lower()[:3] for d in raw_days if str(d).strip()]
        invalid = [d for d in days if d not in _VALID_DAYS]
        if invalid:
            raise ValueError(f"invalid days {invalid}; expected mon..sun")
        label = str(raw.get("label") or "").strip()
    else:
        raise ValueError(f"invalid interval type: {type(raw).__name__}")

    sh, sm = _parse_hhmm(start_s)
    eh, em = _parse_hhmm(end_s)
    out: dict[str, Any] = {
        "start": f"{sh:02d}:{sm:02d}",
        "end": f"{eh:02d}:{em:02d}",
    }
    if days:
        out["days"] = days
    if label:
        out["label"] = label
    return out


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return max(0, int(raw))


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_intervals(name: str) -> list[dict[str, Any]]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return []
    if raw.startswith("["):
        items = json.loads(raw)
        return [normalize_interval(item) for item in items]
    return [normalize_interval(part) for part in raw.split(",") if part.strip()]


@dataclass
class GuardrailConfig:
    """Runtime-configurable safety & token-budget guardrails."""

    paused: bool = False
    pause_reason: str | None = None
    max_daily_features: int = 10  # 0 = unlimited; 1 feature across repos/stages = 1
    min_priority: int = 50  # 100 = P0 only, 50 = P0+P1, 0 = allow all
    max_sessions_per_feature: int = 0  # 0 = unlimited
    max_concurrent_sessions: int = 0  # 0 = unlimited
    timezone: str = "Asia/Kolkata"
    blocked_intervals: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_env(cls) -> "GuardrailConfig":
        return cls(
            paused=_env_bool("DEV_AGENT_PAUSED", False),
            pause_reason=os.environ.get("DEV_AGENT_PAUSE_REASON", "").strip() or None,
            max_daily_features=_env_int("DEV_AGENT_MAX_DAILY_FEATURES", 10),
            min_priority=_env_int("DEV_AGENT_MIN_PRIORITY", 50),
            max_sessions_per_feature=_env_int("DEV_AGENT_MAX_SESSIONS_PER_FEATURE", 0),
            max_concurrent_sessions=_env_int("DEV_AGENT_MAX_CONCURRENT_SESSIONS", 0),
            timezone=os.environ.get("DEV_AGENT_GUARDRAIL_TZ", "Asia/Kolkata").strip()
            or "Asia/Kolkata",
            blocked_intervals=_env_intervals("DEV_AGENT_BLOCKED_INTERVALS"),
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GuardrailConfig":
        intervals = [
            normalize_interval(item)
            for item in (data.get("blockedIntervals") or data.get("blocked_intervals") or [])
        ]
        return cls(
            paused=bool(data.get("paused", False)),
            pause_reason=(
                str(data.get("pauseReason") or data.get("pause_reason") or "").strip()
                or None
            ),
            max_daily_features=max(
                0,
                int(
                    data.get("maxDailyFeatures")
                    if data.get("maxDailyFeatures") is not None
                    else data.get("max_daily_features", 10)
                ),
            ),
            min_priority=max(
                0,
                int(
                    data.get("minPriority")
                    if data.get("minPriority") is not None
                    else data.get("min_priority", 50)
                ),
            ),
            max_sessions_per_feature=max(
                0,
                int(
                    data.get("maxSessionsPerFeature")
                    if data.get("maxSessionsPerFeature") is not None
                    else data.get("max_sessions_per_feature", 0)
                ),
            ),
            max_concurrent_sessions=max(
                0,
                int(
                    data.get("maxConcurrentSessions")
                    if data.get("maxConcurrentSessions") is not None
                    else data.get("max_concurrent_sessions", 0)
                ),
            ),
            timezone=str(data.get("timezone") or "Asia/Kolkata").strip() or "Asia/Kolkata",
            blocked_intervals=intervals,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "paused": self.paused,
            "pauseReason": self.pause_reason,
            "maxDailyFeatures": self.max_daily_features,
            "minPriority": self.min_priority,
            "maxSessionsPerFeature": self.max_sessions_per_feature,
            "maxConcurrentSessions": self.max_concurrent_sessions,
            "timezone": self.timezone,
            "blockedIntervals": list(self.blocked_intervals),
        }

    def clone(self) -> "GuardrailConfig":
        return GuardrailConfig.from_dict(asdict(self))
