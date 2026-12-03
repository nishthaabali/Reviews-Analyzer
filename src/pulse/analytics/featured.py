"""Featured reviews for the Overview: chosen once, by code, when a run is finalised.

* **Candidates:** processed reviews that are not PII-redacted, not profane, and
  ``analytics.featured_min_words`` to ``featured_max_words`` words long.
* **Best:** positive sentiment and 5 stars, then 4 stars if there aren't enough.
  **Worst:** negative sentiment and 1 star, then 2 stars.
* **Ranking:** most helpful (``thumbs_up``) first, then a named theme over Other, then newest.
  At most 2 per theme (Other counts as one theme).
* **Text served:** the stored cleaned text (whitespace normalised, emoji stripped), never
  edited, so it always equals the review row.

No LLM is involved, so the choice is reproducible from the stored rows.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from pulse.analysis.quotes import is_profane
from pulse.analytics.base import OTHER_LABELS, RunContext, load_run
from pulse.analytics.models import FeaturedReview
from pulse.analytics.reviews import REVIEW_COLUMNS, review_out
from pulse.config import AnalyticsConfig
from pulse.models import OTHER_THEME_ID

Kind = Literal["best", "worst"]
TIERS: dict[str, tuple[tuple[str, int], ...]] = {
    "best": (("positive", 5), ("positive", 4)),
    "worst": (("negative", 1), ("negative", 2)),
}
MAX_PER_THEME = 2


@dataclass(frozen=True)
class FeaturedPick:
    kind: Kind
    position: int
    review_id: str
    selection_reason: str


def _bucket(theme_id: str | None) -> str:
    return OTHER_THEME_ID if theme_id in OTHER_LABELS or theme_id is None else theme_id


def select_featured(
    conn: sqlite3.Connection, run: RunContext, cfg: AnalyticsConfig
) -> list[FeaturedPick]:
    """The best and worst reviews of ``run`` (``cfg.featured_count`` of each at most)."""
    rows = conn.execute(
        "SELECT review_id, rating, sentiment, theme_id, text, date, thumbs_up FROM review"
        " WHERE run_week = ? AND pii_redacted = 0 AND word_count BETWEEN ? AND ?",
        (run.run_week, cfg.featured_min_words, cfg.featured_max_words),
    ).fetchall()
    candidates = [r for r in rows if not is_profane(r["text"])]
    picks: list[FeaturedPick] = []
    for kind, tiers in TIERS.items():
        per_theme: Counter[str] = Counter()
        chosen: list[FeaturedPick] = []
        for sentiment, stars in tiers:
            tier = [r for r in candidates if r["sentiment"] == sentiment and r["rating"] == stars]
            # most helpful, then a named theme over Other, then newest
            tier.sort(key=lambda r: r["review_id"])
            tier.sort(key=lambda r: r["date"], reverse=True)
            tier.sort(key=lambda r: (-r["thumbs_up"], _bucket(r["theme_id"]) == OTHER_THEME_ID))
            for r in tier:
                if len(chosen) >= cfg.featured_count:
                    break
                bucket = _bucket(r["theme_id"])
                if per_theme[bucket] >= MAX_PER_THEME:
                    continue
                per_theme[bucket] += 1
                theme = run.theme_name(r["theme_id"]) or "Other"
                helpful = r["thumbs_up"]
                chosen.append(
                    FeaturedPick(
                        kind=kind,  # type: ignore[arg-type]
                        position=len(chosen) + 1,
                        review_id=r["review_id"],
                        selection_reason=(
                            f"{stars}★ {sentiment} review about {theme}; "
                            f"{helpful} {'person' if helpful == 1 else 'people'} found it helpful"
                        ),
                    )
                )
        picks += chosen
    return picks


def featured_reviews(
    conn: sqlite3.Connection, run_week: str, kind: Kind | None = None
) -> list[FeaturedReview]:
    """The featured reviews stored when the run was finalised, best first, in order."""
    run = load_run(conn, run_week)
    sql = (
        "SELECT f.kind, f.position, f.selection_reason,"
        f" {', '.join('r.' + c.strip() for c in REVIEW_COLUMNS.split(','))}"
        " FROM featured_review f JOIN review r"
        " ON r.run_week = f.run_week AND r.review_id = f.review_id WHERE f.run_week = ?"
    )
    params: list[object] = [run_week]
    if kind is not None:
        sql += " AND f.kind = ?"
        params.append(kind)
    rows = conn.execute(sql + " ORDER BY f.kind = 'worst', f.position", params).fetchall()
    return [
        FeaturedReview(
            kind=r["kind"],
            position=r["position"],
            selection_reason=r["selection_reason"],
            review=review_out(r, run),
        )
        for r in rows
    ]
