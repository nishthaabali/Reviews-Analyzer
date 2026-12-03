"""Per-theme statistics, ranking and the period header (architecture.md §4.5). No LLM.

* Per theme: ``count``, ``share`` (of all reviews analysed, ``GENERIC`` included, so shares
  read as "% of reviews"), ``avg_rating``, ``neg_share`` (sentiment from the text) and the
  week-over-week change in share.
* ``rank_score = count * (1 + neg_share) * (1 + trend boost)``: frequent *and* painful themes
  rank highest, and a rising theme gets up to +25%. ``OTHER`` and ``GENERIC`` are never
  ranked (EC-AGG-02). Ties break on negative share, then count, then name (EC-AGG-01).
* Week-over-week deltas match the previous run's themes by id and name, then by name alone;
  an unmatched theme is "new", and the first week has no trend at all (EC-AGG-03/04).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from pulse.models import (
    GENERIC_THEME_ID,
    OTHER_THEME_ID,
    CleanReview,
    ReviewLabel,
    ThemeSet,
    ThemeStats,
)

TREND_WEIGHT = 2.0  # +5 points of share -> x1.10
TREND_CAP = 0.25


@dataclass
class PeriodMetrics:
    run_week: str
    window_start: date
    window_end: date
    analysed: int
    avg_rating: float | None
    rating_distribution: dict[str, int]
    all_ratings: int | None = None  # every in-window rating, star-only reviews included
    all_avg_rating: float | None = None
    other_share: float = 0.0
    generic_share: float = 0.0
    low_sample: bool = False


@dataclass
class Aggregation:
    period: PeriodMetrics
    stats: list[ThemeStats]  # ranked themes, then OTHER (stats-only)
    top: list[ThemeStats]
    trend: dict[str, str] = field(default_factory=dict)  # theme_id -> "+3.1 pts" | "new" | "—"
    previous_week: str | None = None

    def details(self) -> dict[str, Any]:
        p = asdict(self.period)
        p["window_start"], p["window_end"] = (
            str(self.period.window_start),
            str(self.period.window_end),
        )
        return {
            "period": p,
            "stats": [s.model_dump() for s in self.stats],
            "top": [s.theme_id for s in self.top],
            "trend": self.trend,
            "previous_week": self.previous_week,
        }


def _avg(values: Sequence[int]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _weighted_avg(dist: Mapping[str, int]) -> float | None:
    total = sum(dist.values())
    return round(sum(int(k) * v for k, v in dist.items()) / total, 2) if total else None


def _match_previous(
    themes: ThemeSet, previous: Sequence[ThemeStats] | None
) -> dict[str, ThemeStats | None]:
    if not previous:
        return {}
    by_key = {(s.theme_id, s.name.casefold()): s for s in previous}
    by_name = {s.name.casefold(): s for s in previous if s.theme_id != OTHER_THEME_ID}
    return {
        t.id: by_key.get((t.id, t.name.casefold())) or by_name.get(t.name.casefold())
        for t in themes.themes
    }


def aggregate(
    reviews: Sequence[CleanReview],
    labels: Sequence[ReviewLabel],
    themes: ThemeSet,
    *,
    run_week: str,
    window: tuple[date, date],
    raw_by_rating: Mapping[str, int] | None = None,
    previous: Sequence[ThemeStats] | None = None,
    previous_week: str | None = None,
    top_n: int = 3,
    low_sample_reviews: int = 30,
) -> Aggregation:
    by_id = {r.review_id: r for r in reviews}
    total = len(labels)
    groups: dict[str, list[ReviewLabel]] = defaultdict(list)
    for lab in labels:
        groups[lab.theme_id].append(lab)
    matched = _match_previous(themes, previous)

    def stats_for(tid: str, name: str) -> tuple[ThemeStats, str]:
        items = groups.get(tid, [])
        count = len(items)
        share = count / total if total else 0.0
        neg = sum(1 for x in items if x.sentiment == "negative") / count if count else 0.0
        delta: float | None = None
        trend = "—"
        if previous:
            prev = matched.get(tid)
            if prev is None:
                trend = "new"
            else:
                delta = round(share - prev.share, 4)
                trend = f"{delta * 100:+.1f} pts"
        boost = min(TREND_CAP, TREND_WEIGHT * max(0.0, delta or 0.0))
        return (
            ThemeStats(
                theme_id=tid,
                name=name,
                count=count,
                share=round(share, 4),
                avg_rating=_avg([by_id[x.review_id].rating for x in items]),
                neg_share=round(neg, 4),
                wow_delta=delta,
                rank_score=round(count * (1 + neg) * (1 + boost), 4),
            ),
            trend,
        )

    ranked: list[ThemeStats] = []
    trend: dict[str, str] = {}
    for t in themes.themes:
        s, tr = stats_for(t.id, t.name)
        ranked.append(s)
        trend[t.id] = tr
    ranked.sort(key=lambda s: (-s.rank_score, -s.neg_share, -s.count, s.name.casefold()))
    other, _ = stats_for(OTHER_THEME_ID, "Other")
    top = [s for s in ranked if s.count > 0][:top_n]

    counts = Counter(str(by_id[x.review_id].rating) for x in labels)
    dist = {str(n): counts.get(str(n), 0) for n in range(1, 6)}
    raw = {str(n): int((raw_by_rating or {}).get(str(n), 0)) for n in range(1, 6)}
    period = PeriodMetrics(
        run_week=run_week,
        window_start=window[0],
        window_end=window[1],
        analysed=total,
        avg_rating=_weighted_avg(dist),
        rating_distribution=dist,
        all_ratings=sum(raw.values()) if raw_by_rating else None,
        all_avg_rating=_weighted_avg(raw) if raw_by_rating else None,
        other_share=round(len(groups.get(OTHER_THEME_ID, [])) / total, 4) if total else 0.0,
        generic_share=round(len(groups.get(GENERIC_THEME_ID, [])) / total, 4) if total else 0.0,
        low_sample=total < low_sample_reviews,
    )
    return Aggregation(
        period=period,
        stats=[*ranked, other],
        top=top,
        trend=trend,
        previous_week=previous_week,
    )
