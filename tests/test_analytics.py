"""P12 analytics service: the §2.2 metric contract and validation items 1-10 (§2.7)."""

from __future__ import annotations

import itertools
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest

from pulse.analysis.quotes import is_profane
from pulse.analytics import (
    EMPTY_FILTER,
    FilterError,
    ItemNotFound,
    ReviewFilter,
    RunNotFound,
    action_points,
    analytics,
    connect,
    featured_reviews,
    finalized_runs,
    latest_finalized,
    list_reviews,
    split_description,
    theme_detail,
    theme_list,
    week_detail,
    weekly_trends,
)
from pulse.analytics.base import load_run
from pulse.analytics.filters import collected_scope, compile_filter
from pulse.analytics.weekly import theme_change
from pulse.config import AnalyticsConfig
from pulse.store import PulseStore
from pulse.weeks import IST, analysis_weeks
from tests.analytics_world import WEEK, World, build_run, make_world

OTHER = ("OTHER", "GENERIC")


@pytest.fixture(scope="module")
def world() -> World:
    return make_world()


@pytest.fixture
def store(tmp_path: Path, world: World):
    with PulseStore(tmp_path / "pulse.db") as s:
        build_run(s, world)
        yield s


@pytest.fixture
def conn(store: PulseStore) -> sqlite3.Connection:
    return store.connection


def ist_day(r) -> date:
    return r.date.astimezone(IST).date()


def ist_week(r) -> str:
    y, w, _ = ist_day(r).isocalendar()
    return f"{y}-W{w:02d}"


# --- 1, 2: counts ---------------------------------------------------------------------


def test_collected_and_processed_counts(conn, store, world: World) -> None:
    a = analytics(conn, WEEK)
    collected = sum(w.collected for w in world.week_stats)
    cleaned = store.stage_details(WEEK, "cleaned")
    assert a.collected == collected == cleaned["input"]  # 1: totals = the ingest count
    assert a.processed == len(world.reviews) == store.count_reviews(WEEK) == cleaned["kept"]  # 2
    assert a.processed + a.excluded == a.collected
    assert sum(v.collected for v in a.weekly_volume) == a.collected  # weekly sum = total
    assert sum(v.processed for v in a.weekly_volume) == a.processed
    assert sum(v.excluded for v in a.weekly_volume) == a.excluded
    assert a.exclusion_reasons == world.dropped and a.availability == {}


# --- 3, 4: averages ---------------------------------------------------------------------


def test_excluded_reviews_never_reach_processed_metrics(tmp_path: Path) -> None:
    results = []
    for short in (0, 400):  # the same processed reviews, many more short 5-star exclusions
        with PulseStore(tmp_path / f"p{short}.db") as s:
            build_run(s, make_world(short_five_star=short))
            results.append(analytics(s.connection, WEEK))
    few, many = results
    same = ("processed", "avg_rating", "rating_distribution", "sentiment_distribution")
    for key in same:
        assert getattr(few, key) == getattr(many, key), key
    assert few.theme_distribution == many.theme_distribution
    assert many.collected - few.collected == 400
    assert many.collected_avg_rating > few.collected_avg_rating  # only the collected avg moves


def test_average_uses_processed_rated_reviews_only(conn, world: World) -> None:
    a = analytics(conn, WEEK)
    direct = round(sum(r.rating for r in world.reviews) / len(world.reviews), 2)
    assert a.avg_rating == direct and a.rated_count == a.processed
    collected = Counter()
    for w in world.week_stats:
        collected.update({int(k): v for k, v in w.collected_by_rating.items()})
    expected = round(sum(k * v for k, v in collected.items()) / sum(collected.values()), 2)
    assert a.collected_avg_rating == expected


# --- 5: themes ---------------------------------------------------------------------------


def test_theme_counts_and_shares_match_the_note(conn, store, world: World) -> None:
    a = analytics(conn, WEEK)
    dist = {t.theme_id: t for t in a.theme_distribution}
    assert list(dist)[-1] == "OTHER" and len(dist) == 4  # 3 themes + Other here
    assert sum(t.count for t in a.theme_distribution) == a.processed
    for t in a.theme_distribution:
        assert t.share == round(t.count / a.processed, 4)
    counts = Counter(lab.theme_id for lab in world.labels.values())
    assert dist["OTHER"].count == counts["OTHER"] + counts["GENERIC"]
    assert a.other_breakdown == {"OTHER": counts["OTHER"], "GENERIC": counts["GENERIC"]}
    stats = {s.theme_id: s for s in store.load_theme_stats(WEEK)}
    for tid in ("T1", "T2", "T3"):
        assert (dist[tid].count, dist[tid].share) == (stats[tid].count, stats[tid].share)
    note = store.load_pulse(WEEK)
    for rank, t in enumerate(note.top_themes, 1):
        assert dist[t.theme_id].share == t.share and dist[t.theme_id].note_rank == rank
    for info in theme_list(conn, WEEK):
        if not info.is_other:
            s = stats[info.theme_id]
            assert (info.count, info.share, info.avg_rating, info.neg_share) == (
                s.count,
                s.share,
                s.avg_rating,
                s.neg_share,
            )
    assert sum(i.count for i in theme_list(conn, WEEK)) == a.processed


# --- 6: weekly window ---------------------------------------------------------------------


def test_weekly_trends_cover_ten_contiguous_weeks(conn, world: World) -> None:
    trends = weekly_trends(conn, WEEK)
    assert [w.week_id for w in trends.weeks] == [s.week_id for s in analysis_weeks(WEEK, 10)]
    for a, b in itertools.pairwise(trends.weeks):
        assert b.start_date - a.end_date == timedelta(days=1)
    empty = trends.weeks[3]  # make_world leaves week index 3 without processed reviews
    assert empty.processed == 0 and empty.avg_rating is None
    assert empty.availability["avg_rating"] == "no_reviews"
    assert empty.excluded == empty.collected and empty.top_theme is None
    assert all(c.share is None for c in empty.themes)

    by_week = Counter(ist_week(r) for r in world.reviews)
    stats = {w.week_id: w for w in world.week_stats}
    for row in trends.weeks:
        members = [r for r in world.reviews if ist_week(r) == row.week_id]
        assert row.processed == by_week[row.week_id] == len(members)
        assert row.collected == stats[row.week_id].collected
        assert row.excluded == row.collected - row.processed
        if members:
            assert row.avg_rating == round(sum(r.rating for r in members) / len(members), 2)
        assert sum(row.sentiment.values()) == row.processed
        assert sum(c.count for c in row.themes) == row.processed
        named = [c for c in row.themes if not c.is_other]
        if row.top_theme:
            assert row.top_theme.count == max(c.count for c in named)
    assert trends.wow.week_id == trends.weeks[-1].week_id
    assert trends.wow.previous_week_id == trends.weeks[-2].week_id


def test_week_detail_is_the_week_row_plus_its_analytics(conn) -> None:
    week_id = analysis_weeks(WEEK, 10)[5].week_id
    detail = week_detail(conn, WEEK, week_id)
    assert detail.week.week_id == week_id
    assert detail.analytics.processed == detail.week.processed
    assert detail.analytics.collected == detail.week.collected
    with pytest.raises(ItemNotFound):
        week_detail(conn, WEEK, "2026-W48")


@pytest.mark.parametrize(
    "count, total, previous, expected",
    [
        (20, 100, (10, 100), (0.1, True, None)),  # +10 pts, both weeks big enough
        (14, 100, (10, 100), (0.04, False, None)),  # below 5 points: not significant
        (15, 100, (10, 100), (0.05, True, None)),  # exactly 5 points counts
        (20, 100, (10, 29), (None, None, "insufficient_sample")),  # previous week too small
        (9, 100, (4, 100), (None, None, "insufficient_sample")),  # theme < 10 in both
        (5, 40, None, (None, None, "no_previous_week")),
        (0, 0, (5, 40), (None, None, "insufficient_sample")),  # empty week: no share
    ],
)
def test_significance_guards(count, total, previous, expected) -> None:
    change = theme_change("T1", "X", count, total, previous, AnalyticsConfig())
    share_change, significant, reason = expected
    if share_change is not None:
        assert change.share_change == pytest.approx(share_change)
    else:
        assert change.significant is None
    assert (change.significant, change.reason) == (significant, reason)


# --- 7: filters, brute-force oracle -----------------------------------------------------


def oracle(world: World, f: ReviewFilter) -> set[str]:
    out = set()
    for r in world.reviews:
        lab = world.labels[r.review_id]
        if f.weeks and ist_week(r) not in f.weeks:
            continue
        if f.date_from and ist_day(r) < f.date_from:
            continue
        if f.date_to and ist_day(r) > f.date_to:
            continue
        if f.ratings and r.rating not in f.ratings:
            continue
        if f.themes:
            wanted = {x for t in f.themes for x in (OTHER if t == "OTHER" else (t,))}
            if lab.theme_id not in wanted:
                continue
        if f.sentiments and lab.sentiment not in f.sentiments:
            continue
        out.add(r.review_id)
    return out


def _time_filters() -> list[dict]:
    spans = analysis_weeks(WEEK, 10)
    return [
        {},
        {"weeks": (spans[0].week_id,)},
        {"weeks": (spans[2].week_id, spans[3].week_id, spans[9].week_id)},
        {"date_from": spans[4].start_date + timedelta(days=2)},
        {"date_to": spans[1].end_date},
        {"date_from": spans[2].start_date, "date_to": spans[6].end_date - timedelta(days=3)},
    ]


TIME = _time_filters()
RATINGS = [(), (1,), (1, 2), (5,), (3, 4)]
THEMES = [(), ("T1",), ("OTHER",), ("T2", "OTHER"), ("T1", "T2", "T3")]
SENTIMENTS = [(), ("negative",), ("positive", "neutral")]


def test_every_filter_combination_matches_the_oracle(conn, world: World) -> None:
    checked = 0
    for t, ratings, themes, sentiments in itertools.product(TIME, RATINGS, THEMES, SENTIMENTS):
        f = ReviewFilter(**t, ratings=ratings, themes=themes, sentiments=sentiments)
        expected = oracle(world, f)
        got: list[str] = []
        page = 1
        while True:
            p = list_reviews(conn, WEEK, f, page=page, page_size=100)
            got += [r.review_id for r in p.items]
            if page >= max(p.total_pages, 1):
                break
            page += 1
        assert p.total == len(expected), f
        assert len(got) == len(set(got)) and set(got) == expected, f

        a = analytics(conn, WEEK, f)
        members = [r for r in world.reviews if r.review_id in expected]
        assert a.processed == len(expected), f
        assert a.rating_distribution == {
            str(k): sum(1 for r in members if r.rating == k) for k in range(1, 6)
        }, f
        sentiments_seen = Counter(world.labels[r.review_id].sentiment for r in members)
        assert a.sentiment_distribution == {
            s: sentiments_seen.get(s, 0) for s in ("positive", "neutral", "negative")
        }, f
        assert sum(x.count for x in a.theme_distribution) == len(expected), f
        expected_avg = round(sum(r.rating for r in members) / len(members), 2) if members else None
        assert a.avg_rating == expected_avg, f
        assert sum(v.processed for v in a.weekly_volume) == len(expected), f
        checked += 1
    assert checked == len(TIME) * len(RATINGS) * len(THEMES) * len(SENTIMENTS) == 450


def test_excluded_figures_follow_week_date_and_rating_filters_only(conn, world: World) -> None:
    spans = analysis_weeks(WEEK, 10)
    stats = {w.week_id: w for w in world.week_stats}

    by_week = analytics(conn, WEEK, ReviewFilter(weeks=(spans[1].week_id,), ratings=(5,)))
    assert by_week.collected == stats[spans[1].week_id].collected_by_rating["5"]
    assert by_week.excluded == by_week.collected - by_week.processed

    whole = ReviewFilter(date_from=spans[2].start_date, date_to=spans[4].end_date)
    assert analytics(conn, WEEK, whole).collected == sum(
        stats[s.week_id].collected for s in spans[2:5]
    )

    split = analytics(conn, WEEK, ReviewFilter(date_from=spans[2].start_date + timedelta(1)))
    assert split.collected is None and split.excluded is None
    assert split.availability["collected"] == "date_range_splits_a_week"

    themed = analytics(conn, WEEK, ReviewFilter(themes=("T1",)))
    assert themed.collected is None and themed.collected_avg_rating is None
    assert themed.availability["excluded"] == "not_applicable_to_filter"
    assert all(v.collected is None for v in themed.weekly_volume)
    assert themed.exclusion_reasons is None
    assert themed.availability["exclusion_reasons"] == "not_applicable_to_filter"


def test_filter_validation() -> None:
    with pytest.raises(ValueError, match="either weeks"):
        ReviewFilter(weeks=("2026-W40",), date_from=date(2026, 10, 1))
    with pytest.raises(ValueError, match="on or before"):
        ReviewFilter(date_from=date(2026, 10, 2), date_to=date(2026, 10, 1))
    with pytest.raises(ValueError):
        ReviewFilter(ratings=(0,))
    with pytest.raises(ValueError):
        ReviewFilter(themes=("GENERIC",))
    assert ReviewFilter(ratings=(2, 1, 2)).ratings == (1, 2)
    assert ReviewFilter().is_empty and not ReviewFilter(ratings=(1,)).is_empty


def test_filters_unknown_to_the_run_are_rejected(conn) -> None:
    with pytest.raises(FilterError, match="not in the"):
        list_reviews(conn, WEEK, ReviewFilter(weeks=("2026-W48",)))
    with pytest.raises(FilterError, match="T5"):
        analytics(conn, WEEK, ReviewFilter(themes=("T5",)))
    for bad in ({"sort": "random"}, {"page": 0}, {"page_size": 101}, {"page_size": 0}):
        with pytest.raises(FilterError):
            list_reviews(conn, WEEK, **bad)


def test_compiled_filter_is_parameterised(conn) -> None:
    run = load_run(conn, WEEK)
    c = compile_filter(ReviewFilter(themes=("OTHER",), ratings=(1,)), run)
    assert "?" in c.where and "OTHER" not in c.where and "GENERIC" in c.params
    scope = collected_scope(ReviewFilter(sentiments=("negative",)), run)
    assert scope.week_ids is None and scope.reason == "not_applicable_to_filter"


def test_pagination_edges(conn, world: World) -> None:
    total = len(world.reviews)
    last = (total + 24) // 25
    page = list_reviews(conn, WEEK, page=last)
    assert page.total == total and page.total_pages == last
    assert len(page.items) == total - 25 * (last - 1)
    assert list_reviews(conn, WEEK, page=last + 1).items == []
    newest = list_reviews(conn, WEEK, page_size=100).items
    assert [r.date for r in newest] == sorted((r.date for r in newest), reverse=True)
    helpful = list_reviews(conn, WEEK, sort="helpful", page_size=100).items
    assert [r.thumbs_up for r in helpful] == sorted((r.thumbs_up for r in helpful), reverse=True)
    empty = list_reviews(conn, WEEK, ReviewFilter(weeks=(analysis_weeks(WEEK, 10)[3].week_id,)))
    assert (empty.total, empty.total_pages, empty.items) == (0, 0, [])


# --- 8: theme detail ---------------------------------------------------------------------


@pytest.mark.parametrize("theme_id", ["T1", "T2", "T3", "OTHER"])
def test_theme_detail_returns_the_right_reviews(conn, world: World, theme_id: str) -> None:
    labels = OTHER if theme_id == "OTHER" else (theme_id,)
    members = [r for r in world.reviews if world.labels[r.review_id].theme_id in labels]
    detail = theme_detail(conn, WEEK, theme_id)
    assert detail.theme.count == len(members)
    assert sum(detail.sentiment.values()) == len(members)
    assert sum(detail.rating_distribution.values()) == len(members)
    assert sum(w.count for w in detail.weekly) == len(members)
    for example in detail.positive_examples + detail.negative_examples:
        assert example.theme_id in labels and not is_profane(example.text)
    assert all(e.sentiment == "positive" for e in detail.positive_examples)
    assert all(e.sentiment == "negative" for e in detail.negative_examples)
    page = list_reviews(conn, WEEK, ReviewFilter(themes=(theme_id,)), page_size=100)
    assert page.total == len(members)
    assert all(r.theme_id in labels for r in page.items)
    if theme_id == "OTHER":
        assert detail.other_breakdown == {
            k: sum(1 for r in members if world.labels[r.review_id].theme_id == k) for k in OTHER
        }
        assert all(r.theme_name == "Other" for r in page.items)
    with pytest.raises(ItemNotFound):
        theme_detail(conn, WEEK, "T4")


def test_theme_descriptions_are_split() -> None:
    assert split_description(
        "Lag and crashes. Includes: crashes, lag; freezes. Excludes: brokerage fees."
    ) == ("Lag and crashes.", ["crashes", "lag", "freezes"], ["brokerage fees"])
    assert split_description("Only a summary.") == ("Only a summary.", [], [])
    assert split_description(None) == (None, [], [])
    assert split_description("S. Excludes: a. Includes: b, c") == ("S.", ["b", "c"], ["a"])


# --- 9: featured reviews -----------------------------------------------------------------


def test_featured_reviews_are_real_and_follow_the_rules(conn, world: World) -> None:
    cfg = AnalyticsConfig()
    picks = featured_reviews(conn, WEEK)
    assert picks, "the fixture has candidates"
    by_id = world.by_id
    for kind in ("best", "worst"):
        chosen = [p for p in picks if p.kind == kind]
        assert [p.position for p in chosen] == list(range(1, len(chosen) + 1))
        assert len(chosen) <= cfg.featured_count
        buckets = Counter(
            "OTHER" if p.review.theme_id in OTHER else p.review.theme_id for p in chosen
        )
        assert max(buckets.values()) <= 2
        for p in chosen:
            stored = by_id[p.review.review_id]  # 9: the review exists ...
            assert p.review.text == stored.text  # ... with exactly the stored text
            assert not stored.pii_redacted and not is_profane(stored.text)
            assert cfg.featured_min_words <= stored.word_count <= cfg.featured_max_words
            label = world.labels[stored.review_id]
            if kind == "best":
                assert label.sentiment == "positive" and stored.rating in (4, 5)
            else:
                assert label.sentiment == "negative" and stored.rating in (1, 2)
            assert p.selection_reason
        # tiers: every 5-star (1-star) pick comes before any 4-star (2-star) pick
        tiers = [p.review.rating for p in chosen]
        top = 5 if kind == "best" else 1
        assert tiers == sorted(tiers, key=lambda r: r != top)
    assert [p.kind for p in featured_reviews(conn, WEEK, "worst")] == ["worst"] * len(
        [p for p in picks if p.kind == "worst"]
    )


def test_featured_ranking_prefers_helpful_then_named_then_newest(tmp_path: Path) -> None:
    from pulse.analytics.featured import select_featured

    world = make_world(seed=11, n=400)
    with PulseStore(tmp_path / "p.db") as s:
        build_run(s, world, finalize=False)
        run = load_run(s.connection, WEEK, finalized=False)
        picks = [
            p for p in select_featured(s.connection, run, AnalyticsConfig()) if p.kind == "best"
        ]
    rows = [world.by_id[p.review_id] for p in picks]
    five = [r for r in rows if r.rating == 5]
    keys = [
        (-r.thumbs_up, world.labels[r.review_id].theme_id in OTHER, -r.date.timestamp())
        for r in five
    ]
    assert keys == sorted(keys)


# --- 10: actions ---------------------------------------------------------------------------


def test_actions_round_trip_with_evidence(conn, store, world: World) -> None:
    note = store.load_pulse(WEEK)
    actions = action_points(conn, WEEK)
    stats = {s.theme_id: s for s in store.load_theme_stats(WEEK)}
    assert [(a.theme_id, a.owner_team, a.title, a.description) for a in actions] == [
        (x.theme_id, x.owner_team, x.action, x.rationale) for x in note.actions
    ]
    for a in actions:
        ev = a.evidence
        s = stats[a.theme_id]
        assert (ev.count, ev.share, ev.neg_share, ev.avg_rating) == (
            s.count,
            s.share,
            s.neg_share,
            s.avg_rating,
        )
        quote = next(q for q in note.quotes if q.theme_id == a.theme_id)
        assert ev.quote == {"text": quote.text, "rating": quote.rating}
        assert 1 <= len(ev.example_review_ids) <= 3
        for rid in ev.example_review_ids:  # evidence IDs belong to the theme
            assert world.labels[rid].theme_id == a.theme_id


# --- finalised runs only ------------------------------------------------------------------


def test_unfinalised_runs_are_invisible(tmp_path: Path, world: World) -> None:
    with PulseStore(tmp_path / "p.db") as s:
        build_run(s, world, finalize=False)
        c = s.connection
        assert finalized_runs(c) == [] and latest_finalized(c) is None
        for call in (
            lambda: analytics(c, WEEK),
            lambda: weekly_trends(c, WEEK),
            lambda: theme_list(c, WEEK),
            lambda: list_reviews(c, WEEK),
            lambda: featured_reviews(c, WEEK),
            lambda: action_points(c, WEEK),
        ):
            with pytest.raises(RunNotFound, match="not finalised"):
                call()
        with pytest.raises(RunNotFound, match="no analysis"):
            analytics(c, "2026-W40")


def test_read_only_connection_refuses_writes(store: PulseStore) -> None:
    c = connect(store.path)
    try:
        assert analytics(c, WEEK, EMPTY_FILTER).processed > 0
        assert latest_finalized(c) == WEEK
        with pytest.raises(sqlite3.OperationalError):
            c.execute("DELETE FROM review")
    finally:
        c.close()


# --- the real W48 data (only where the local database has it) -----------------------------

REAL_DB = Path(__file__).resolve().parents[1] / "data" / "pulse.db"
SECTION_2_5 = {  # week: (collected, processed, excluded, avg, pos, neu, neg, top theme)
    "2026-W38": (997, 143, 854, 2.78, 43, 12, 88, "T2"),
    "2026-W39": (1048, 143, 905, 2.80, 36, 20, 87, "T2"),
    "2026-W40": (864, 81, 783, 3.06, 25, 11, 45, "T1"),
    "2026-W41": (893, 133, 760, 3.05, 39, 14, 80, "T2"),
    "2026-W42": (885, 104, 781, 3.12, 39, 11, 54, "T2"),
    "2026-W43": (889, 101, 788, 2.70, 22, 14, 65, "T5"),
    "2026-W44": (1004, 127, 877, 3.03, 46, 14, 67, "T2"),
    "2026-W45": (941, 93, 848, 2.66, 29, 6, 58, "T2"),
    "2026-W46": (928, 125, 803, 2.94, 41, 16, 68, "T2"),
    "2026-W47": (834, 97, 737, 2.91, 34, 9, 54, "T2"),
}


def _real_w48() -> sqlite3.Connection | None:
    if not REAL_DB.is_file():
        return None
    c = connect(REAL_DB)
    try:
        if "2026-W48" in finalized_runs(c):
            return c
    except sqlite3.Error:
        pass
    c.close()
    return None


def test_real_w48_matches_the_plan() -> None:
    c = _real_w48()
    if c is None:
        pytest.skip("no finalised W48 in data/pulse.db")
    try:
        a = analytics(c, "2026-W48")
        assert (a.collected, a.processed, a.excluded) == (9283, 1147, 8136)
        assert (a.avg_rating, a.collected_avg_rating) == (2.90, 4.42)
        dist = {t.theme_id: t for t in a.theme_distribution}
        assert dist["T2"].share == 0.1604
        assert (dist["OTHER"].count, dist["OTHER"].share) == (574, 0.5004)
        assert a.other_breakdown == {"OTHER": 221, "GENERIC": 353}
        for row in weekly_trends(c, "2026-W48").weeks:
            got = (
                row.collected,
                row.processed,
                row.excluded,
                row.avg_rating,
                row.sentiment["positive"],
                row.sentiment["neutral"],
                row.sentiment["negative"],
                row.top_theme.theme_id,
            )
            assert got == SECTION_2_5[row.week_id]
    finally:
        c.close()
