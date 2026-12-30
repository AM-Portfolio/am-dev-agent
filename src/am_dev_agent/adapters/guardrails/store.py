"""Shared guardrail config and daily feature counter stores (memory & Postgres)."""

from __future__ import annotations

import json
import threading
from typing import Any, Protocol

from am_dev_agent.adapters.guardrails.models import GuardrailConfig
from am_dev_agent.shared.config import work_store_mode
from am_dev_agent.shared.errors import GuardrailBlockedError


class GuardrailStorePort(Protocol):
    def get_config(self) -> GuardrailConfig: ...
    def put_config(self, cfg: GuardrailConfig) -> GuardrailConfig: ...
    def list_daily_features(self, day: str) -> dict[str, int]: ...
    def record_feature_session(
        self,
        *,
        day: str,
        feature_key: str,
        session_id: str | None,
        max_daily_features: int,
        max_sessions_per_feature: int,
    ) -> dict[str, Any]: ...
    def reset_daily(self, day: str) -> int: ...


class MemoryGuardrailStore:
    """In-process thread-safe guardrail config + daily feature usage store."""

    def __init__(self, initial: GuardrailConfig | None = None) -> None:
        self._lock = threading.Lock()
        self._config: GuardrailConfig = (initial or GuardrailConfig.from_env()).clone()
        # day -> {feature_key: session_count}
        self._daily: dict[str, dict[str, int]] = {}

    def get_config(self) -> GuardrailConfig:
        with self._lock:
            return self._config.clone()

    def put_config(self, cfg: GuardrailConfig) -> GuardrailConfig:
        with self._lock:
            self._config = cfg.clone()
            return self._config.clone()

    def list_daily_features(self, day: str) -> dict[str, int]:
        with self._lock:
            return dict(self._daily.get(day, {}))

    def record_feature_session(
        self,
        *,
        day: str,
        feature_key: str,
        session_id: str | None,
        max_daily_features: int,
        max_sessions_per_feature: int,
    ) -> dict[str, Any]:
        del session_id
        with self._lock:
            bucket = self._daily.setdefault(day, {})
            if feature_key in bucket:
                count = bucket[feature_key]
                if max_sessions_per_feature > 0 and count >= max_sessions_per_feature:
                    raise GuardrailBlockedError(
                        f"feature {feature_key} reached maxSessionsPerFeature ({count}/{max_sessions_per_feature})",
                        reason="feature_session_limit",
                    )
                bucket[feature_key] = count + 1
                return {"usedToday": len(bucket), "featureSessionCount": count + 1, "newFeature": False}

            used = len(bucket)
            if max_daily_features > 0 and used >= max_daily_features:
                raise GuardrailBlockedError(
                    f"daily feature limit reached ({used}/{max_daily_features}) for {day}",
                    reason="daily_feature_limit",
                )
            bucket[feature_key] = 1
            return {"usedToday": used + 1, "featureSessionCount": 1, "newFeature": True}

    def reset_daily(self, day: str) -> int:
        with self._lock:
            removed = len(self._daily.pop(day, {}))
            return removed


class PgGuardrailStore:
    """Postgres-backed guardrail config + atomic daily feature counter."""

    def __init__(self, pool: Any, initial: GuardrailConfig | None = None) -> None:
        self._pool = pool
        self._initial = initial or GuardrailConfig.from_env()

    def get_config(self) -> GuardrailConfig:
        with self._pool.connection() as conn:
            row = conn.execute(
                "select config from dev_agent.guardrail_config where id = 'default'"
            ).fetchone()
            if row is None:
                return self._initial.clone()
            data = row[0] if isinstance(row[0], dict) else json.loads(row[0])
            return GuardrailConfig.from_dict(data)

    def put_config(self, cfg: GuardrailConfig) -> GuardrailConfig:
        payload = json.dumps(cfg.to_dict())
        with self._pool.connection() as conn:
            conn.execute(
                """
                insert into dev_agent.guardrail_config (id, config, updated_at)
                values ('default', %s::jsonb, now())
                on conflict (id) do update
                set config = excluded.config, updated_at = now()
                """,
                (payload,),
            )
        return cfg.clone()

    def list_daily_features(self, day: str) -> dict[str, int]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "select feature_key, session_count from dev_agent.guardrail_daily_features where day = %s::date",
                (day,),
            ).fetchall()
            return {str(r[0]): int(r[1]) for r in rows}

    def record_feature_session(
        self,
        *,
        day: str,
        feature_key: str,
        session_id: str | None,
        max_daily_features: int,
        max_sessions_per_feature: int,
    ) -> dict[str, Any]:
        with self._pool.connection() as conn:
            with conn.transaction():
                # Serialize daily bucket updates for this day across pods.
                conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"guardrail:{day}",))
                existing = conn.execute(
                    """
                    select session_count from dev_agent.guardrail_daily_features
                    where day = %s::date and feature_key = %s
                    """,
                    (day, feature_key),
                ).fetchone()
                if existing is not None:
                    count = int(existing[0])
                    if max_sessions_per_feature > 0 and count >= max_sessions_per_feature:
                        raise GuardrailBlockedError(
                            f"feature {feature_key} reached maxSessionsPerFeature ({count}/{max_sessions_per_feature})",
                            reason="feature_session_limit",
                        )
                    conn.execute(
                        """
                        update dev_agent.guardrail_daily_features
                        set session_count = session_count + 1
                        where day = %s::date and feature_key = %s
                        """,
                        (day, feature_key),
                    )
                    used = conn.execute(
                        "select count(*) from dev_agent.guardrail_daily_features where day = %s::date",
                        (day,),
                    ).fetchone()[0]
                    return {
                        "usedToday": int(used),
                        "featureSessionCount": count + 1,
                        "newFeature": False,
                    }

                used = int(
                    conn.execute(
                        "select count(*) from dev_agent.guardrail_daily_features where day = %s::date",
                        (day,),
                    ).fetchone()[0]
                )
                if max_daily_features > 0 and used >= max_daily_features:
                    raise GuardrailBlockedError(
                        f"daily feature limit reached ({used}/{max_daily_features}) for {day}",
                        reason="daily_feature_limit",
                    )
                conn.execute(
                    """
                    insert into dev_agent.guardrail_daily_features
                        (day, feature_key, session_count, first_session_id)
                    values (%s::date, %s, 1, %s)
                    """,
                    (day, feature_key, session_id),
                )
                return {"usedToday": used + 1, "featureSessionCount": 1, "newFeature": True}

    def reset_daily(self, day: str) -> int:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "delete from dev_agent.guardrail_daily_features where day = %s::date",
                (day,),
            )
            return int(cur.rowcount or 0)


def build_guardrail_store() -> GuardrailStorePort:
    if work_store_mode() == "pg":
        from am_dev_agent.shared.config import pg_url

        if pg_url():
            from am_dev_agent.shared.pg import pg_pool

            return PgGuardrailStore(pg_pool())
    return MemoryGuardrailStore()
