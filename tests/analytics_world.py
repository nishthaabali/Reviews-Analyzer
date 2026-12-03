"""A deterministic, finalised run for the analytics tests (P12): no LLM, no network.

``build_run`` writes everything the pipeline would have written for a validated week
(reviews with labels, themes, theme stats from the real aggregation, a valid note, stage
markers, weekly collected counts) and then finalises it with the real ``finalize_run``.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from pulse.analysis.aggregate import aggregate
from pulse.analytics.finalize import finalize_run
from pulse.config import AnalyticsConfig
from pulse.models import (
    ActionIdea,
    CleanReview,
    ProductInfo,
    PulseNote,
    Quote,
    ReviewLabel,
    Stage,
    Theme,
    ThemeSet,
    ThemeSummary,
    WeekStats,
)
from pulse.store import PulseStore
from pulse.weeks import analysis_weeks, week_id_of

WEEK = "2026-W48"
PRODUCT = ProductInfo(name="Groww", package="com.nextbillion.groww", country="in")
LABELS = ("T1", "T2", "T3", "OTHER", "GENERIC")
THEMES = ThemeSet(
    themes=[
        Theme(
            id="T1",
            name="Withdrawals",
            description=(
                "Money takes days to reach the bank. Includes: withdrawal delays, failed "
                "transfers. Excludes: brokerage fees."
            ),
            keywords=["withdraw", "bank"],
        ),
        Theme(
            id="T2",
            name="App bugs",
            description="Crashes and freezes. Includes: crashes, lag. Excludes: support.",
            keywords=["crash"],
        ),
        Theme(id="T3", name="Support", description="Slow support replies.", keywords=[]),
    ]
)
WORDS = "the app shows my order and the bank transfer again with some delay today".split()


@dataclass
class World:
    run_week: str
    reviews: list[CleanReview]
    labels: dict[str, ReviewLabel]
    week_stats: list[WeekStats]
    excluded_by_week: dict[str, Counter[str]] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)

    @property
    def by_id(self) -> dict[str, CleanReview]:
        return {r.review_id: r for r in self.reviews}


def make_world(
    run_week: str = WEEK,
    *,
    seed: int = 7,
    n: int = 240,
    empty_week: int | None = 3,
    short_five_star: int = 60,
) -> World:
    """``n`` processed reviews over the window (week ``empty_week`` gets none), plus
    excluded reviews (mostly short 5★ ones) that exist only in the weekly collected counts."""
    rng = random.Random(seed)
    spans = analysis_weeks(run_week, 10)
    usable = [i for i in range(len(spans)) if i != empty_week]
    reviews: list[CleanReview] = []
    labels: dict[str, ReviewLabel] = {}
    for i in range(n):
        span = spans[usable[i % len(usable)]]
        edge = i % 11
        if edge == 0:
            when = span.start_utc
        elif edge == 1:
            when = span.end_utc - timedelta(seconds=1)
        else:
            when = span.start_utc + timedelta(seconds=rng.randrange(7 * 86400))
        label = LABELS[rng.randrange(len(LABELS))]
        sentiment = rng.choice(("positive", "neutral", "negative", "negative"))
        rating = {"positive": rng.choice((4, 5, 5)), "neutral": 3}.get(
            sentiment, rng.choice((1, 1, 2))
        )
        words = 6 + rng.randrange(40)
        text = f"review {i} " + " ".join(WORDS[(i + k) % len(WORDS)] for k in range(words))
        if i % 37 == 0:
            text += " this is shit"  # profane: never featured
        rid = hashlib.sha256(f"{run_week}-{i}".encode()).hexdigest()
        reviews.append(
            CleanReview(
                source="play_store",
                review_id=rid,
                rating=rating,
                title=None,
                text=text,
                date=when,
                app_version=None,
                thumbs_up=rng.randrange(0, 50) if i % 5 else 0,
                run_week=run_week,
                pii_redacted=i % 29 == 0,
                word_count=len(text.split()),
            )
        )
        labels[rid] = ReviewLabel(
            review_id=rid, theme_id=label, sentiment=sentiment, confidence=0.9
        )

    by_week: dict[str, Counter[str]] = {s.week_id: Counter() for s in spans}
    for r in reviews:
        by_week[week_id_of(r.date)][str(r.rating)] += 1
    excluded: dict[str, Counter[str]] = {s.week_id: Counter() for s in spans}
    for k in range(short_five_star):
        excluded[spans[k % len(spans)].week_id]["5"] += 1
    for k in range(9):  # a few short low ratings too
        excluded[spans[(3 * k) % len(spans)].week_id][str(1 + k % 2)] += 1
    stats = []
    for s in spans:
        total = by_week[s.week_id] + excluded[s.week_id]
        stats.append(
            WeekStats(
                run_week=run_week,
                week_id=s.week_id,
                start_date=s.start_date,
                end_date=s.end_date,
                collected=sum(total.values()),
                collected_by_rating={k: total.get(k, 0) for k in "12345"},
            )
        )
    n_excluded = sum(sum(c.values()) for c in excluded.values())
    return World(
        run_week,
        reviews,
        labels,
        stats,
        excluded,
        {"too_short": n_excluded, "hinglish": 0, "duplicate": 0},
    )


def build_run(
    store: PulseStore,
    world: World,
    *,
    finalize: bool = True,
    cfg: AnalyticsConfig | None = None,
) -> None:
    week = world.run_week
    state = store.ensure_run(week, 10, PRODUCT)
    store.save_reviews(week, world.reviews)
    store.save_week_stats(week, world.week_stats)
    store.save_themes(week, THEMES)
    store.save_labels(week, world.labels.values())
    labels = list(world.labels.values())
    agg = aggregate(
        world.reviews,
        labels,
        THEMES,
        run_week=week,
        window=(state.window_start, state.window_end),
        raw_by_rating=None,
    )
    store.save_theme_stats(week, agg.stats)
    quotes = []
    for s in agg.top:
        source = next(r for r in world.reviews if world.labels[r.review_id].theme_id == s.theme_id)
        quotes.append(
            Quote(
                theme_id=s.theme_id,
                text=source.text,
                rating=source.rating,
                review_id=source.review_id,
            )
        )
    note = PulseNote(
        title="Groww — Weekly Review Pulse",
        period="Period: test",
        summary_line="Reviews lean negative.",
        top_themes=[
            ThemeSummary(theme_id=s.theme_id, name=s.name, share=s.share, insight="Bad.")
            for s in agg.top
        ],
        quotes=quotes,
        actions=[
            ActionIdea(
                theme_id=s.theme_id,
                owner_team="Platform",
                action=f"Fix {s.name}",
                rationale="Most complaints",
            )
            for s in agg.top
        ],
    )
    store.save_pulse(week, note, 120, "# note")
    collected = sum(w.collected for w in world.week_stats)
    for stage in (Stage.INGESTED, Stage.CLEANED, Stage.THEMED, Stage.CLASSIFIED):
        details = {}
        if stage is Stage.CLEANED:
            details = {"input": collected, "kept": len(world.reviews), "dropped": world.dropped}
        store.complete_stage(week, stage, details)
    store.complete_stage(week, Stage.WRITTEN, {"note": note.model_dump()})
    store.complete_stage(week, Stage.VALIDATED, {"word_count": 120})
    if finalize:
        finalize_run(store, week, cfg or AnalyticsConfig())
