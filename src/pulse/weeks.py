"""ISO-week helpers. ``run_week`` (e.g. ``2026-W48``) is the idempotency key for every run."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

RUN_WEEK_PATTERN = r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$"
_RUN_WEEK_RE = re.compile(RUN_WEEK_PATTERN)


def run_week_for(day: date) -> str:
    """ISO week string for ``day``, e.g. ``date(2026, 11, 23) -> "2026-W48"``."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def current_run_week(today: date | None = None) -> str:
    return run_week_for(today or date.today())


def week_monday(run_week: str) -> date:
    """Monday that starts ``run_week``. Raises ``ValueError`` on a malformed or impossible week."""
    if not _RUN_WEEK_RE.match(run_week):
        raise ValueError(f"run_week must look like 2026-W48, got {run_week!r}")
    year, week = int(run_week[:4]), int(run_week[6:])
    monday = date.fromisocalendar(year, week, 1)  # raises for W53 in 52-week years
    return monday


def review_window(run_week: str, weeks: int) -> tuple[date, date]:
    """Inclusive review window for a run: the ``weeks`` full weeks before ``run_week`` starts.

    ``review_window("2026-W48", 10) == (date(2026, 9, 14), date(2026, 11, 22))``
    """
    monday = week_monday(run_week)
    return monday - timedelta(weeks=weeks), monday - timedelta(days=1)


def window_bounds_utc(run_week: str, weeks: int) -> tuple[datetime, datetime]:
    """The review window as UTC instants: ``[start, end)``, inclusive start, exclusive end.

    Week boundaries are IST midnights (Groww's users and stakeholders are in India), converted
    to UTC so every stored timestamp and comparison is in one zone (EC-ING-07).

    ``window_bounds_utc("2026-W48", 10)`` is ``2026-09-13 18:30 UTC .. 2026-11-22 18:30 UTC``.
    """
    first_day, last_day = review_window(run_week, weeks)
    return _ist_midnight_utc(first_day), _ist_midnight_utc(last_day + timedelta(days=1))


def _ist_midnight_utc(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=IST).astimezone(UTC)


@dataclass(frozen=True)
class WeekSpan:
    """One ISO week of a run's window. ``start_date``/``end_date`` are the IST calendar days
    (Monday .. Sunday, inclusive); ``start_utc``/``end_utc`` are the same week as UTC instants
    ``[start, end)``."""

    week_id: str
    start_date: date
    end_date: date
    start_utc: datetime
    end_utc: datetime

    def contains(self, instant: datetime) -> bool:
        return self.start_utc <= _as_utc(instant) < self.end_utc


def analysis_weeks(run_week: str, weeks: int) -> list[WeekSpan]:
    """The ``weeks`` complete weeks a run covers, oldest first, contiguous and non-overlapping.

    ``analysis_weeks("2026-W48", 10)`` is ``2026-W38 .. 2026-W47``; together they span exactly
    :func:`window_bounds_utc`. ``run_week`` itself is still in progress and is excluded.
    """
    if weeks < 1:
        raise ValueError(f"weeks must be at least 1, got {weeks}")
    first_day, _ = review_window(run_week, weeks)
    spans = []
    for i in range(weeks):
        monday = first_day + timedelta(weeks=i)
        sunday = monday + timedelta(days=6)
        spans.append(
            WeekSpan(
                week_id=run_week_for(monday),
                start_date=monday,
                end_date=sunday,
                start_utc=_ist_midnight_utc(monday),
                end_utc=_ist_midnight_utc(sunday + timedelta(days=1)),
            )
        )
    return spans


def week_id_of(instant: datetime) -> str:
    """ISO week (IST boundaries) that ``instant`` falls in. A naive ``instant`` is taken as UTC.

    ``week_id_of(datetime(2026, 11, 22, 18, 29, tzinfo=UTC)) == "2026-W47"`` (Sunday 23:59
    IST), one minute later it is ``"2026-W48"``.
    """
    return run_week_for(_as_utc(instant).astimezone(IST).date())


def _as_utc(instant: datetime) -> datetime:
    if instant.tzinfo is None:
        return instant.replace(tzinfo=UTC)
    return instant.astimezone(UTC)
