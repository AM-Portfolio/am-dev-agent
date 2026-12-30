"""Daily metrics: read the runs and work items the rollup needs."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import TYPE_CHECKING

from am_dev_agent.features.metrics.rollup import IST, rollup
from am_dev_agent.shared.errors import BadRequestError

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.registry import CodingBackendRegistry

MAX_DAYS = 90


def _date(value: str | None, today: date) -> date:
    if not value:
        return today
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise BadRequestError("dates must be YYYY-MM-DD") from exc


def daily(
    coding: CodingBackendRegistry,
    *,
    date_from: str | None,
    date_to: str | None,
    repo: str | None,
    include_eval: bool,
    now: float,
) -> dict:
    """Both dates are IST days, inclusive, and default to today."""
    today = datetime.fromtimestamp(now, IST).date()
    first, last = _date(date_from, today), _date(date_to, today)
    if first > last:
        raise BadRequestError("from is after to")
    if (last - first).days >= MAX_DAYS:
        raise BadRequestError(f"a range is at most {MAX_DAYS} days")
    # Live first: a run that finishes between the two reads is then in both (the
    # finished copy wins), never in neither. All history: retries need it.
    live = coding.store.list_live()
    sessions = {s.id: s for s in [*live, *coding.store.list_between(0, now + 1)]}
    work = coding.work_store
    items = {
        i.id: i
        for i in [
            *work.get_many(sorted({s.work_id for s in sessions.values() if s.work_id})),
            *work.list_open(),
            *work.list_updated_since(datetime.combine(first, time.min, IST).timestamp()),
        ]
    }
    return rollup(
        list(sessions.values()),
        list(items.values()),
        now=now,
        date_from=first,
        date_to=last,
        repo=repo,
        include_eval=include_eval,
    )
