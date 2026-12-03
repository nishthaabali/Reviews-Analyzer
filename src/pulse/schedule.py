"""The weekly schedule (``config.yaml`` -> ``schedule:``): when the automated analysis runs.

An analysis starts only on this schedule. GitHub Actions is the only scheduler (D14): its
workflow (``.github/workflows/weekly-analysis.yml``) calls ``POST /api/v1/schedule/trigger``,
and the backend acts only inside the window computed here. Nothing in the dashboard can
start, restart or stop a run: ``GET /status`` only *reports* these times.

For run week ``W`` the first trigger is ``schedule.weekday`` of ``W`` at ``schedule.time``
IST. It then repeats every ``retry_every_hours`` for ``retry_for_days``, so a run paused by
Groq's daily cap resumes on its own. Once the week is delivered the repeats do nothing.

This module only computes times; it never starts anything.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

from pulse.config import ScheduleConfig
from pulse.weeks import IST, run_week_for, week_monday


def first_trigger(run_week: str, cfg: ScheduleConfig) -> datetime:
    """The week's first scheduled trigger, in UTC."""
    day = week_monday(run_week) + timedelta(days=cfg.weekday_index)
    hour, minute = (int(p) for p in cfg.time.split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=IST).astimezone(UTC)


def retry_window_end(run_week: str, cfg: ScheduleConfig) -> datetime:
    """After this instant no trigger of ``run_week`` fires any more."""
    return first_trigger(run_week, cfg) + timedelta(days=cfg.retry_for_days)


def triggers(run_week: str, cfg: ScheduleConfig) -> list[datetime]:
    """Every trigger of the week, in UTC: the first one, then the retries."""
    step = timedelta(hours=cfg.retry_every_hours)
    end = retry_window_end(run_week, cfg)
    out: list[datetime] = []
    at = first_trigger(run_week, cfg)
    while at < end:
        out.append(at)
        at += step
    return out


def run_week_at(now: datetime) -> str:
    """The run week that ``now`` falls in (IST calendar)."""
    return run_week_for(now.astimezone(IST).date())


def following_week(run_week: str) -> str:
    return run_week_for(week_monday(run_week) + timedelta(days=7))


def previous_week(run_week: str) -> str:
    return run_week_for(week_monday(run_week) - timedelta(days=7))


def in_window(run_week: str, cfg: ScheduleConfig, now: datetime) -> bool:
    """Whether ``now`` is inside the week's trigger window: from its first trigger up to
    (not including) :func:`retry_window_end`. The trigger route acts only inside it."""
    return first_trigger(run_week, cfg) <= now < retry_window_end(run_week, cfg)


def next_run(now: datetime, cfg: ScheduleConfig, *, week_settled: bool) -> tuple[datetime, str]:
    """When the schedule will next run an analysis, and for which run week.

    ``week_settled`` is true when the current week needs no more scheduled work (it is
    finalised, or it needs a person): its remaining retries skip, so the next real run is
    the following week's first trigger. Otherwise it is the current week's next trigger,
    or the following week's first one when the current week's triggers are used up."""
    week = run_week_at(now)
    if not week_settled:
        upcoming = [t for t in triggers(week, cfg) if t > now]
        if upcoming:
            return upcoming[0], week
    nxt = following_week(week)
    return first_trigger(nxt, cfg), nxt
