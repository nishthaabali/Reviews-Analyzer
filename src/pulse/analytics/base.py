"""Shared pieces of the analytics service: errors, read connections and the run context.

Every public analytics function reads a **finalised** run only (D3): a run that is still
being analysed, or one that never finished, is invisible to the dashboard. The functions take
a plain ``sqlite3.Connection`` (``PulseStore.connection`` or :func:`connect`), so the API can
use a short-lived read connection per request.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from pulse.models import GENERIC_THEME_ID, OTHER_THEME_ID, PulseNote
from pulse.weeks import WeekSpan, analysis_weeks

OTHER_LABELS: tuple[str, ...] = (OTHER_THEME_ID, GENERIC_THEME_ID)
"""Labels shown together as the "Other" bucket (D10)."""
OTHER_NAME = "Other"
SENTIMENTS: tuple[str, ...] = ("positive", "neutral", "negative")
RATINGS: tuple[int, ...] = (1, 2, 3, 4, 5)
SHARE_DIGITS = 4  # same rounding as the note (pulse.analysis.aggregate)
RATING_DIGITS = 2


class AnalyticsError(RuntimeError):
    """Base class for analytics failures."""


class RunNotFound(AnalyticsError):
    """No run with this week, or the run is not finalised (the dashboard can't see it)."""


class ItemNotFound(AnalyticsError):
    """The run exists, but the theme or week asked for is not part of it."""


class FilterError(AnalyticsError, ValueError):
    """The filter, sort or page asked for is invalid for this run."""


def connect(db_path: Path | str) -> sqlite3.Connection:
    """A read-only connection to ``data/pulse.db`` for one request.

    ``query_only`` stops any write; ``busy_timeout`` waits out a writer's commit (WAL).
    A missing file is an error (``sqlite3.OperationalError``), never silently created.

    ``check_same_thread=False``: FastAPI opens a request's connection (a dependency) in one
    worker thread and may run the route in another. The connection still belongs to that one
    request and is used by one thread at a time, so this is safe; without it, concurrent
    requests failed with 503."""
    uri = Path(db_path).resolve().as_uri() + "?mode=rw"
    conn = sqlite3.connect(uri, uri=True, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA query_only = ON")
    return conn


def share(count: int, total: int) -> float | None:
    return round(count / total, SHARE_DIGITS) if total else None


def mean(total: float, count: int) -> float | None:
    return round(total / count, RATING_DIGITS) if count else None


@dataclass(frozen=True)
class RunContext:
    """What every analytics query needs to know about one finalised run."""

    run_week: str
    window_start: date
    window_end: date
    weeks: tuple[WeekSpan, ...]
    status: str
    finalized_at: datetime | None
    product_name: str | None
    product_package: str | None
    product_country: str | None
    theme_names: dict[str, str]  # named themes only, T1..T5, in id order

    @property
    def week_ids(self) -> tuple[str, ...]:
        return tuple(w.week_id for w in self.weeks)

    def theme_name(self, theme_id: str | None) -> str | None:
        if theme_id is None:
            return None
        if theme_id in OTHER_LABELS:
            return OTHER_NAME
        return self.theme_names.get(theme_id)


def window_week_count(window_start: date, window_end: date) -> int:
    return ((window_end - window_start).days + 1) // 7


def load_run(conn: sqlite3.Connection, run_week: str, *, finalized: bool = True) -> RunContext:
    """The run's context. Raises :class:`RunNotFound` for an unknown run and, unless
    ``finalized=False`` (used while finalising), for a run that is not finalised."""
    row = conn.execute("SELECT * FROM run WHERE run_week = ?", (run_week,)).fetchone()
    if row is None:
        raise RunNotFound(f"no analysis for {run_week}")
    if finalized and not row["finalized_at"]:
        raise RunNotFound(f"the analysis of {run_week} is not finalised yet")
    start = date.fromisoformat(row["window_start"])
    end = date.fromisoformat(row["window_end"])
    themes = conn.execute(
        "SELECT theme_id, name FROM theme WHERE run_week = ? AND theme_id NOT IN (?, ?)"
        " ORDER BY theme_id",
        (run_week, *OTHER_LABELS),
    ).fetchall()
    return RunContext(
        run_week=run_week,
        window_start=start,
        window_end=end,
        weeks=tuple(analysis_weeks(run_week, window_week_count(start, end))),
        status=row["status"],
        finalized_at=datetime.fromisoformat(row["finalized_at"]) if row["finalized_at"] else None,
        product_name=row["product_name"],
        product_package=row["product_package"],
        product_country=row["product_country"],
        theme_names={r["theme_id"]: r["name"] for r in themes},
    )


def finalized_runs(conn: sqlite3.Connection) -> list[str]:
    """Finalised run weeks, newest first."""
    rows = conn.execute(
        "SELECT run_week FROM run WHERE finalized_at IS NOT NULL ORDER BY run_week DESC"
    ).fetchall()
    return [r["run_week"] for r in rows]


def latest_finalized(conn: sqlite3.Connection) -> str | None:
    runs = finalized_runs(conn)
    return runs[0] if runs else None


def load_note(conn: sqlite3.Connection, run_week: str) -> PulseNote | None:
    row = conn.execute("SELECT note FROM pulse WHERE run_week = ?", (run_week,)).fetchone()
    return None if row is None else PulseNote.model_validate_json(row["note"])


def note_ranks(conn: sqlite3.Connection, run_week: str) -> dict[str, int]:
    """Theme id -> its 1-based position among the note's top themes."""
    note = load_note(conn, run_week)
    return {} if note is None else {t.theme_id: i for i, t in enumerate(note.top_themes, 1)}


def stage_details(conn: sqlite3.Connection, run_week: str, stage: str) -> dict | None:
    row = conn.execute(
        "SELECT details FROM stage WHERE run_week = ? AND stage = ?", (run_week, stage)
    ).fetchone()
    return None if row is None else json.loads(row["details"])
