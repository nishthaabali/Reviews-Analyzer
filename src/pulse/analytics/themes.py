"""Themes & Insights: the run's 5 themes plus the Other bucket, and one theme in detail.

Counts, shares and averages are computed from the labelled reviews exactly as the note's
aggregation does (``count / processed``, averages to 2 decimals, shares to 4), so they equal
the numbers in the note. A theme description ends with "Includes: ... Excludes: ..." (the
themes prompt asks for it); it is split into ``summary``, ``includes`` and ``excludes``.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter

from pulse.analysis.quotes import is_profane
from pulse.analytics.base import (
    OTHER_LABELS,
    OTHER_NAME,
    ItemNotFound,
    RunContext,
    load_run,
    mean,
    note_ranks,
    share,
)
from pulse.analytics.filters import EMPTY_FILTER, ReviewFilter, compile_filter
from pulse.analytics.metrics import (
    NO_REVIEWS,
    fetch_rows,
    other_breakdown,
    rating_distribution,
    sentiment_distribution,
)
from pulse.analytics.models import ReviewOut, ThemeDetail, ThemeInfo, ThemeWeek
from pulse.analytics.reviews import REVIEW_COLUMNS, review_out
from pulse.models import OTHER_THEME_ID

OTHER_SUMMARY = (
    "Specific issues no theme covers (OTHER) and general praise or anger with no topic (GENERIC)."
)
_INCLUDES = re.compile(r"\bIncludes?\s*:\s*", re.IGNORECASE)
_EXCLUDES = re.compile(r"\bExcludes?\s*:\s*", re.IGNORECASE)
EXAMPLES = 3


def _items(text: str) -> list[str]:
    parts = re.split(r"[;,]\s*", text.strip().rstrip("."))
    return [p.strip() for p in parts if p.strip()]


def split_description(description: str | None) -> tuple[str | None, list[str], list[str]]:
    """``"Lag and crashes. Includes: crashes, lag. Excludes: fees."`` ->
    ``("Lag and crashes.", ["crashes", "lag"], ["fees"])``."""
    if not description:
        return None, [], []
    text = description.strip()
    inc = _INCLUDES.search(text)
    exc = _EXCLUDES.search(text)
    cuts = [m.start() for m in (inc, exc) if m]
    summary = text[: min(cuts)].strip() if cuts else text
    includes: list[str] = []
    excludes: list[str] = []
    if inc:
        end = exc.start() if exc and exc.start() > inc.end() else len(text)
        includes = _items(text[inc.end() : end])
    if exc:
        end = inc.start() if inc and inc.start() > exc.end() else len(text)
        excludes = _items(text[exc.end() : end])
    return summary or None, includes, excludes


def _theme_rows(conn: sqlite3.Connection, run_week: str) -> dict[str, sqlite3.Row]:
    rows = conn.execute("SELECT * FROM theme WHERE run_week = ?", (run_week,)).fetchall()
    return {r["theme_id"]: r for r in rows}


def _info(
    run: RunContext,
    theme_id: str,
    stored: sqlite3.Row | None,
    members: list,
    processed: int,
    rank: int | None,
) -> ThemeInfo:
    is_other = theme_id == OTHER_THEME_ID
    if is_other:
        summary, includes, excludes, keywords = OTHER_SUMMARY, [], [], []
    else:
        summary, includes, excludes = split_description(stored["description"] if stored else None)
        keywords = json.loads(stored["keywords"]) if stored else []
    count = len(members)
    negative = sum(1 for r in members if r.sentiment == "negative")
    availability = {} if count else {"avg_rating": NO_REVIEWS, "neg_share": NO_REVIEWS}
    return ThemeInfo(
        theme_id=theme_id,
        name=OTHER_NAME if is_other else run.theme_names[theme_id],
        is_other=is_other,
        summary=summary,
        includes=includes,
        excludes=excludes,
        keywords=keywords,
        count=count,
        share=share(count, processed),
        avg_rating=mean(sum(r.rating for r in members), count),
        neg_share=share(negative, count),
        note_rank=rank,
        availability=availability,
    )


def _members(rows: list, theme_id: str) -> list:
    labels = OTHER_LABELS if theme_id == OTHER_THEME_ID else (theme_id,)
    return [r for r in rows if r.theme_id in labels]


def theme_list(conn: sqlite3.Connection, run_week: str) -> list[ThemeInfo]:
    """The named themes (most reviews first), then Other. Counts add up to processed."""
    run = load_run(conn, run_week)
    rows = fetch_rows(conn, run, EMPTY_FILTER)
    stored = _theme_rows(conn, run_week)
    ranks = note_ranks(conn, run_week)
    named = [
        _info(run, tid, stored.get(tid), _members(rows, tid), len(rows), ranks.get(tid))
        for tid in run.theme_names
    ]
    named.sort(key=lambda t: (-t.count, t.theme_id))
    other = _info(run, OTHER_THEME_ID, None, _members(rows, OTHER_THEME_ID), len(rows), None)
    return [*named, other]


def _examples(
    conn: sqlite3.Connection, run: RunContext, theme_id: str, sentiment: str, n: int
) -> list[ReviewOut]:
    """Up to ``n`` reviews of the theme with this sentiment: PII-free and clean first, then
    most helpful, then newest."""
    c = compile_filter(ReviewFilter(themes=(theme_id,), sentiments=(sentiment,)), run)
    rows = conn.execute(
        f"SELECT {REVIEW_COLUMNS} FROM review WHERE {c.where}"
        " ORDER BY pii_redacted ASC, thumbs_up DESC, date DESC, review_id",
        c.params,
    ).fetchall()
    clean = [r for r in rows if not is_profane(r["text"])]
    return [review_out(r, run) for r in clean[:n]]


def theme_detail(
    conn: sqlite3.Connection, run_week: str, theme_id: str, *, examples: int = EXAMPLES
) -> ThemeDetail:
    run = load_run(conn, run_week)
    if theme_id != OTHER_THEME_ID and theme_id not in run.theme_names:
        raise ItemNotFound(f"{theme_id} is not a theme of the {run_week} analysis")
    rows = fetch_rows(conn, run, EMPTY_FILTER)
    members = _members(rows, theme_id)
    stored = _theme_rows(conn, run_week).get(theme_id)
    info = _info(
        run, theme_id, stored, members, len(rows), note_ranks(conn, run_week).get(theme_id)
    )
    week_totals = Counter(r.week_id for r in rows)
    week_counts = Counter(r.week_id for r in members)
    return ThemeDetail(
        theme=info,
        sentiment=sentiment_distribution(members),
        rating_distribution=rating_distribution(members),
        weekly=[
            ThemeWeek(
                week_id=w.week_id,
                count=week_counts.get(w.week_id, 0),
                share=share(week_counts.get(w.week_id, 0), week_totals.get(w.week_id, 0)),
            )
            for w in run.weeks
        ],
        other_breakdown=other_breakdown(members) if theme_id == OTHER_THEME_ID else None,
        positive_examples=_examples(conn, run, theme_id, "positive", examples),
        negative_examples=_examples(conn, run, theme_id, "negative", examples),
    )
