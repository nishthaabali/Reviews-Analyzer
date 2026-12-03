"""Weekly Trends (implementation-plan §2.5): one row per week of the run's window.

Per week: collected, processed, excluded (``collected - processed``; no reasons per week,
D11), both averages, the sentiment split, the top **named** theme with the Other bucket beside
it, and each theme's change in share against the week before.

A change is flagged (``significant``) only when the share moves by at least
``analytics.significant_change_pts`` **and** both weeks have at least
``analytics.min_week_sample`` processed reviews **and** the theme has at least
``analytics.min_theme_week_count`` reviews in one of them. Otherwise ``significant`` is
``null`` with ``reason: "insufficient_sample"``: weekly theme counts are small and noisy.

Week-over-week (D12) is the latest week of the window against the one before it.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from pulse.analytics.base import OTHER_LABELS, OTHER_NAME, ItemNotFound, RunContext, load_run
from pulse.analytics.filters import EMPTY_FILTER, ReviewFilter
from pulse.analytics.metrics import (
    NO_REVIEWS,
    UNAVAILABLE,
    Row,
    analytics,
    avg_rating,
    collected_avg,
    fetch_rows,
    load_week_stats,
    sentiment_distribution,
)
from pulse.analytics.models import (
    ThemeChange,
    ThemeCount,
    WeekDetail,
    WeeklyTrends,
    WeekOverWeek,
    WeekRow,
)
from pulse.config import AnalyticsConfig
from pulse.models import OTHER_THEME_ID

INSUFFICIENT = "insufficient_sample"
NO_PREVIOUS = "no_previous_week"
_EPS = 1e-9


def _bucket(theme_id: str | None) -> str | None:
    return OTHER_THEME_ID if theme_id in OTHER_LABELS else theme_id


def theme_change(
    theme_id: str,
    name: str,
    count: int,
    total: int,
    previous: tuple[int, int] | None,
    cfg: AnalyticsConfig,
) -> ThemeChange:
    """``previous`` is ``(count, total)`` of the week before, ``None`` for the first week."""
    cur_share = count / total if total else None
    base = {
        "theme_id": theme_id,
        "name": name,
        "is_other": theme_id == OTHER_THEME_ID,
        "count": count,
        "share": None if cur_share is None else round(cur_share, 4),
    }
    if previous is None:
        return ThemeChange(
            **base,
            previous_count=None,
            previous_share=None,
            share_change=None,
            significant=None,
            reason=NO_PREVIOUS,
        )
    prev_count, prev_total = previous
    prev_share = prev_count / prev_total if prev_total else None
    change = None
    if cur_share is not None and prev_share is not None:
        change = round(cur_share - prev_share, 4)
    guarded = (
        change is not None
        and total >= cfg.min_week_sample
        and prev_total >= cfg.min_week_sample
        and max(count, prev_count) >= cfg.min_theme_week_count
    )
    return ThemeChange(
        **base,
        previous_count=prev_count,
        previous_share=None if prev_share is None else round(prev_share, 4),
        share_change=change,
        significant=(abs(change) + _EPS >= cfg.significant_change_pts) if guarded else None,
        reason=None if guarded else INSUFFICIENT,
    )


def _week_rows(
    conn: sqlite3.Connection, run: RunContext, rows: list[Row], cfg: AnalyticsConfig
) -> list[WeekRow]:
    stats = load_week_stats(conn, run.run_week)
    by_week: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        by_week[r.week_id].append(r)
    themes = [*run.theme_names.items(), (OTHER_THEME_ID, OTHER_NAME)]

    out: list[WeekRow] = []
    previous: Counter[str] | None = None
    previous_total = 0
    for span in run.weeks:
        week = by_week.get(span.week_id, [])
        processed = len(week)
        counts = Counter(_bucket(r.theme_id) for r in week)
        availability: dict[str, str] = {}
        avg = avg_rating(week)
        if avg is None:
            availability["avg_rating"] = NO_REVIEWS
        if span.week_id in stats:
            collected, collected_mean = collected_avg([stats[span.week_id]], (1, 2, 3, 4, 5))
            if collected_mean is None:
                availability["collected_avg_rating"] = NO_REVIEWS
        else:
            collected, collected_mean = None, None
            for key in ("collected", "excluded", "collected_avg_rating"):
                availability[key] = UNAVAILABLE

        changes = [
            theme_change(
                tid,
                name,
                counts.get(tid, 0),
                processed,
                None if previous is None else (previous.get(tid, 0), previous_total),
                cfg,
            )
            for tid, name in themes
        ]
        named = [c for c in changes if not c.is_other]
        top = max(named, key=lambda c: (c.count, -int(c.theme_id[1:])), default=None)
        other = changes[-1]
        out.append(
            WeekRow(
                week_id=span.week_id,
                start_date=span.start_date,
                end_date=span.end_date,
                collected=collected,
                processed=processed,
                excluded=None if collected is None else collected - processed,
                rated_count=processed,
                avg_rating=avg,
                collected_avg_rating=collected_mean,
                sentiment=sentiment_distribution(week),
                top_theme=(
                    ThemeCount(
                        theme_id=top.theme_id, name=top.name, count=top.count, share=top.share
                    )
                    if top is not None and top.count > 0
                    else None
                ),
                other=ThemeCount(
                    theme_id=OTHER_THEME_ID,
                    name=OTHER_NAME,
                    count=other.count,
                    share=other.share,
                    is_other=True,
                ),
                themes=changes,
                availability=availability,
            )
        )
        previous, previous_total = counts, processed
    return out


def weekly_trends(
    conn: sqlite3.Connection, run_week: str, cfg: AnalyticsConfig | None = None
) -> WeeklyTrends:
    cfg = cfg or AnalyticsConfig()
    run = load_run(conn, run_week)
    weeks = _week_rows(conn, run, fetch_rows(conn, run, EMPTY_FILTER), cfg)
    wow = None
    if len(weeks) >= 2:
        wow = WeekOverWeek(
            week_id=weeks[-1].week_id,
            previous_week_id=weeks[-2].week_id,
            changes=weeks[-1].themes,
        )
    return WeeklyTrends(
        run_week=run.run_week,
        weeks=weeks,
        wow=wow,
        thresholds={
            "min_week_sample": cfg.min_week_sample,
            "min_theme_week_count": cfg.min_theme_week_count,
            "significant_change_pts": cfg.significant_change_pts,
        },
    )


def week_detail(
    conn: sqlite3.Connection, run_week: str, week_id: str, cfg: AnalyticsConfig | None = None
) -> WeekDetail:
    """One week of the run: its trends row and its full analytics."""
    trends = weekly_trends(conn, run_week, cfg)
    row = next((w for w in trends.weeks if w.week_id == week_id), None)
    if row is None:
        raise ItemNotFound(f"{week_id} is not one of the weeks of the {run_week} analysis")
    return WeekDetail(week=row, analytics=analytics(conn, run_week, ReviewFilter(weeks=(week_id,))))
