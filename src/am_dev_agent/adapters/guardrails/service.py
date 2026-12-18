"""Guardrail evaluation & runtime control service."""

from __future__ import annotations

from datetime import datetime, time as dt_time, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from am_dev_agent.adapters.guardrails.models import GuardrailConfig, normalize_interval
from am_dev_agent.adapters.guardrails.store import GuardrailStorePort, build_guardrail_store
from am_dev_agent.shared.errors import GuardrailBlockedError

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def resolve_feature_key(
    *,
    slug: str | None = None,
    work_id: str | None = None,
    session_id: str | None = None,
) -> str:
    """Collapse multi-repo / multi-stage (plan->impl->review->PR) work into 1 feature key."""
    s = (slug or "").strip().lower()
    if s:
        return f"feature:{s}"
    w = (work_id or "").strip()
    if w:
        return f"work:{w}"
    sid = (session_id or "").strip() or "unknown"
    return f"session:{sid}"


def _tz(name: str) -> Any:
    try:
        return ZoneInfo(name or "UTC")
    except ZoneInfoNotFoundError:
        return timezone.utc


def _local_now(tz_name: str, now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(_tz(tz_name))


def _parse_time(hhmm: str) -> dt_time:
    h, m = hhmm.split(":", 1)
    return dt_time(int(h), int(m))


def active_blocked_interval(
    cfg: GuardrailConfig, now: datetime | None = None
) -> dict[str, Any] | None:
    """Return the matching blackout interval if `now` falls inside one, else None."""
    if not cfg.blocked_intervals:
        return None
    local = _local_now(cfg.timezone, now)
    cur_t = local.time().replace(second=0, microsecond=0)
    cur_day = _WEEKDAYS[local.weekday()]
    for raw in cfg.blocked_intervals:
        iv = normalize_interval(raw)
        days = iv.get("days")
        if days and cur_day not in days:
            continue
        start = _parse_time(iv["start"])
        end = _parse_time(iv["end"])
        if start == end:
            return iv
        if start < end:
            if start <= cur_t < end:
                return iv
        else:
            # Overnight wrap-around (e.g. 23:00-07:00)
            if cur_t >= start or cur_t < end:
                return iv
    return None


class GuardrailService:
    """Coordinates priority filtering, daily feature caps, and quiet-interval kill switches."""

    def __init__(self, store: GuardrailStorePort | None = None) -> None:
        self.store = store or build_guardrail_store()

    def get_config(self) -> GuardrailConfig:
        return self.store.get_config()

    def update_config(self, patch: dict[str, Any]) -> GuardrailConfig:
        cur = self.store.get_config().to_dict()
        merged = {**cur, **{k: v for k, v in patch.items() if v is not None}}
        if "pauseReason" in patch and patch["pauseReason"] is None:
            merged["pauseReason"] = None
        new_cfg = GuardrailConfig.from_dict(merged)
        try:
            ZoneInfo(new_cfg.timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone: {new_cfg.timezone!r}") from exc
        return self.store.put_config(new_cfg)

    def pause(self, reason: str | None = None) -> GuardrailConfig:
        return self.update_config(
            {"paused": True, "pauseReason": (reason or "manual pause").strip()}
        )

    def resume(self) -> GuardrailConfig:
        return self.update_config({"paused": False, "pauseReason": None})

    def reset_daily(self, now: datetime | None = None) -> dict[str, Any]:
        cfg = self.store.get_config()
        day = _local_now(cfg.timezone, now).date().isoformat()
        removed = self.store.reset_daily(day)
        return {"date": day, "clearedFeatures": removed}

    def can_dispatch_now(self, now: datetime | None = None) -> tuple[bool, str | None]:
        """Cheap check used by dispatch_loop before launching worker pods."""
        cfg = self.store.get_config()
        if cfg.paused:
            return False, f"paused: {cfg.pause_reason or 'manual pause'}"
        iv = active_blocked_interval(cfg, now)
        if iv is not None:
            return False, f"blocked_interval {iv['start']}-{iv['end']} ({cfg.timezone})"
        return True, None

    def check_and_record(
        self,
        feature_key: str,
        *,
        priority: int,
        session_id: str | None = None,
        active_sessions: int = 0,
        enforce_priority: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        cfg = self.store.get_config()
        if cfg.paused:
            raise GuardrailBlockedError(
                f"coding agents paused: {cfg.pause_reason or 'manual pause'}",
                reason="paused",
            )
        iv = active_blocked_interval(cfg, now)
        if iv is not None:
            raise GuardrailBlockedError(
                f"coding agents blocked during interval {iv['start']}-{iv['end']} ({cfg.timezone})",
                reason="blocked_interval",
            )
        if enforce_priority and priority < cfg.min_priority:
            raise GuardrailBlockedError(
                f"priority {priority} is below minPriority {cfg.min_priority}",
                reason="low_priority",
            )
        if cfg.max_concurrent_sessions > 0 and active_sessions >= cfg.max_concurrent_sessions:
            raise GuardrailBlockedError(
                f"maxConcurrentSessions reached ({active_sessions}/{cfg.max_concurrent_sessions})",
                reason="max_concurrent_sessions",
            )
        day = _local_now(cfg.timezone, now).date().isoformat()
        return self.store.record_feature_session(
            day=day,
            feature_key=feature_key,
            session_id=session_id,
            max_daily_features=cfg.max_daily_features,
            max_sessions_per_feature=cfg.max_sessions_per_feature,
        )

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        cfg = self.store.get_config()
        local = _local_now(cfg.timezone, now)
        day = local.date().isoformat()
        features = self.store.list_daily_features(day)
        used = len(features)
        remaining = (
            max(0, cfg.max_daily_features - used) if cfg.max_daily_features > 0 else None
        )
        iv = active_blocked_interval(cfg, now)
        blocked_reason: str | None = None
        if cfg.paused:
            blocked_reason = f"paused: {cfg.pause_reason or 'manual pause'}"
        elif iv is not None:
            blocked_reason = f"blocked_interval {iv['start']}-{iv['end']} ({cfg.timezone})"
        elif remaining == 0:
            blocked_reason = f"daily_feature_limit ({used}/{cfg.max_daily_features})"
        return {
            "config": cfg.to_dict(),
            "usage": {
                "date": day,
                "localTime": local.strftime("%Y-%m-%d %H:%M:%S %Z"),
                "featuresUsedToday": used,
                "remainingToday": remaining,
                "countedFeatures": features,
            },
            "status": {
                "allowedNow": not cfg.paused and iv is None and (remaining is None or remaining > 0),
                "blockedReason": blocked_reason,
                "activeInterval": iv,
            },
        }
