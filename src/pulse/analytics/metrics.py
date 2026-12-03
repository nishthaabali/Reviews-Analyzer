"""Key metrics and Review Analytics for a finalised run (implementation-plan §2.2).

One implementation for every number: the unfiltered Overview is :func:`analytics` with an
empty filter. Processed figures come from the ``review`` rows that match the filter;
collected figures come from ``week_stats`` (aggregates written by the clean stage) and follow
only the week, date and rating filters (:func:`pulse.analytics.filters.collected_scope`).
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime

from pulse.analytics.base import (
    OTHER_LABELS,
    OTHER_NAME,
    RATINGS,
    SENTIMENTS,
    RunContext,
    load_run,
    mean,
    note_ranks,
    share,
    stage_details,
)
from pulse.analytics.filters import (
    EMPTY_FILTER,
    NOT_APPLICABLE,
    PARTIAL_WEEKS,
    ReviewFilter,
    collected_scope,
    compile_filter,
)
from pulse.analytics.models import Analytics, ThemeCount, WeekVolume
from pulse.models import GENERIC_THEME_ID, OTHER_THEME_ID, WeekStats
from pulse.weeks import week_id_of

NO_REVIEWS = "no_reviews"
UNAVAILABLE = "not_recorded"


@dataclass(frozen=True)
class Row:
    """The columns the aggregates need, one per processed review."""

    review_id: str
    rating: int
    sentiment: str | None
    theme_id: str | None
    week_id: str
    thumbs_up: int


def fetch_rows(conn: sqlite3.Connection, run: RunContext, f: ReviewFilter) -> list[Row]:
    c = compile_filter(f, run)
    rows = conn.execute(
        "SELECT review_id, rating, sentiment, theme_id, date, thumbs_up FROM review"
        f" WHERE {c.where}",
        c.params,
    ).fetchall()
    return [
        Row(
            r["review_id"],
            r["rating"],
            r["sentiment"],
            r["theme_id"],
            week_id_of(datetime.fromisoformat(r["date"])),
            r["thumbs_up"],
        )
        for r in rows
    ]


def load_week_stats(conn: sqlite3.Connection, run_week: str) -> dict[str, WeekStats]:
    rows = conn.execute("SELECT * FROM week_stats WHERE run_week = ?", (run_week,)).fetchall()
    return {
        r["week_id"]: WeekStats(
            run_week=r["run_week"],
            week_id=r["week_id"],
            start_date=date.fromisoformat(r["start_date"]),
            end_date=date.fromisoformat(r["end_date"]),
            collected=r["collected"],
            collected_by_rating=json.loads(r["collected_by_rating"]),
        )
        for r in rows
    }


def rating_distribution(rows: list[Row]) -> dict[str, int]:
    counts = Counter(r.rating for r in rows)
    return {str(n): counts.get(n, 0) for n in RATINGS}


def sentiment_distribution(rows: list[Row]) -> dict[str, int]:
    counts = Counter(r.sentiment for r in rows)
    return {s: counts.get(s, 0) for s in SENTIMENTS}


def avg_rating(rows: list[Row]) -> float | None:
    return mean(sum(r.rating for r in rows), len(rows))


def collected_avg(stats: list[WeekStats], ratings: tuple[int, ...]) -> tuple[int, float | None]:
    """Collected count and mean star rating over ``stats``, limited to ``ratings``."""
    n = sum(s.collected_by_rating[str(k)] for s in stats for k in ratings)
    total = sum(k * s.collected_by_rating[str(k)] for s in stats for k in ratings)
    return n, mean(total, n)


def theme_distribution(
    rows: list[Row], run: RunContext, ranks: dict[str, int] | None = None
) -> list[ThemeCount]:
    """The named themes (most reviews first) and then the Other bucket. Adds up to
    ``len(rows)``: every processed review has exactly one label."""
    counts = Counter(r.theme_id for r in rows)
    total = len(rows)
    ranks = ranks or {}
    named = [
        ThemeCount(
            theme_id=tid,
            name=name,
            count=counts.get(tid, 0),
            share=share(counts.get(tid, 0), total),
            note_rank=ranks.get(tid),
        )
        for tid, name in run.theme_names.items()
    ]
    named.sort(key=lambda t: (-t.count, t.theme_id))
    other = sum(counts.get(label, 0) for label in OTHER_LABELS)
    return [
        *named,
        ThemeCount(
            theme_id=OTHER_THEME_ID,
            name=OTHER_NAME,
            count=other,
            share=share(other, total),
            is_other=True,
        ),
    ]


def other_breakdown(rows: list[Row]) -> dict[str, int]:
    counts = Counter(r.theme_id for r in rows)
    return {
        OTHER_THEME_ID: counts.get(OTHER_THEME_ID, 0),
        GENERIC_THEME_ID: counts.get(GENERIC_THEME_ID, 0),
    }


def analytics(
    conn: sqlite3.Connection,
    run_week: str,
    f: ReviewFilter = EMPTY_FILTER,
    *,
    run: RunContext | None = None,
) -> Analytics:
    run = run or load_run(conn, run_week)
    rows = fetch_rows(conn, run, f)
    stats = load_week_stats(conn, run.run_week)
    availability: dict[str, str] = {}
    processed = len(rows)
    avg = avg_rating(rows)
    if avg is None:
        availability["avg_rating"] = NO_REVIEWS

    # Collected and excluded (week, date and rating filters only).
    scope = collected_scope(f, run)
    collected: int | None = None
    collected_mean: float | None = None
    if scope.week_ids is None:
        for key in ("collected", "excluded", "collected_avg_rating"):
            availability[key] = scope.reason or NOT_APPLICABLE
    elif any(w not in stats for w in scope.week_ids):
        for key in ("collected", "excluded", "collected_avg_rating"):
            availability[key] = UNAVAILABLE
    else:
        collected, collected_mean = collected_avg([stats[w] for w in scope.week_ids], scope.ratings)
        if collected_mean is None:
            availability["collected_avg_rating"] = NO_REVIEWS
    excluded = None if collected is None else collected - processed

    # Weekly volume, limited to the weeks the filter touches.
    by_week = Counter(r.week_id for r in rows)
    volume = []
    for span in run.weeks:
        if f.weeks and span.week_id not in f.weeks:
            continue
        if (f.date_from and span.end_date < f.date_from) or (
            f.date_to and span.start_date > f.date_to
        ):
            continue
        partial = bool(
            (f.date_from and span.start_date < f.date_from)
            or (f.date_to and span.end_date > f.date_to)
        )
        week_collected = None
        if not f.by_review_label and not partial and span.week_id in stats:
            week_collected, _ = collected_avg([stats[span.week_id]], scope.ratings)
        n = by_week.get(span.week_id, 0)
        volume.append(
            WeekVolume(
                week_id=span.week_id,
                start_date=span.start_date,
                end_date=span.end_date,
                processed=n,
                collected=week_collected,
                excluded=None if week_collected is None else week_collected - n,
            )
        )
    if any(v.collected is None for v in volume):
        availability["weekly_volume.collected"] = (
            NOT_APPLICABLE if f.by_review_label else PARTIAL_WEEKS
        )

    reasons = None
    if not f.is_empty:
        availability["exclusion_reasons"] = NOT_APPLICABLE
    else:
        cleaned = stage_details(conn, run.run_week, "cleaned") or {}
        if isinstance(cleaned.get("dropped"), dict):
            reasons = {k: int(v) for k, v in cleaned["dropped"].items()}
        else:
            availability["exclusion_reasons"] = UNAVAILABLE

    themes = theme_distribution(rows, run, note_ranks(conn, run.run_week))
    if processed == 0:
        availability["theme_distribution.share"] = NO_REVIEWS
    return Analytics(
        run_week=run.run_week,
        filter=f.model_dump(mode="json", exclude_defaults=True),
        processed=processed,
        rated_count=sum(1 for r in rows if r.rating is not None),
        avg_rating=avg,
        collected=collected,
        excluded=excluded,
        collected_avg_rating=collected_mean,
        rating_distribution=rating_distribution(rows),
        sentiment_distribution=sentiment_distribution(rows),
        theme_distribution=themes,
        other_breakdown=other_breakdown(rows),
        weekly_volume=volume,
        exclusion_reasons=reasons,
        availability=availability,
    )
