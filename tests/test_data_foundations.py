"""P11 data foundations: week partition, collected-per-week counts, schema v6, WAL, backfill."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pulse.clean.service import (
    BackfillError,
    backfill_week_stats,
    collected_by_week,
    run_clean,
)
from pulse.config import AnalyticsConfig, ConfigError, load_settings
from pulse.ingest import RawCache, hash_source_id
from pulse.main import app
from pulse.models import ProductInfo, RawReview, Stage, WeekStats
from pulse.store import PulseStore
from pulse.store.db import SCHEMA_VERSION
from pulse.weeks import IST, analysis_weeks, week_id_of, window_bounds_utc
from tests.conftest import REPO_CONFIG, make_settings

WEEK = "2026-W48"
NINE = "the withdrawal to my bank account took five whole days"  # 10 words
PRODUCT = ProductInfo(name="Groww", package="com.nextbillion.groww", country="in")


def raw(n: int, when: datetime, rating: int = 3, text: str = NINE) -> RawReview:
    return RawReview(
        source="play_store",
        review_id=hash_source_id("play_store", f"id-{n}"),
        rating=rating,
        title=None,
        text=text,
        date=when,
    )


# --- week partition ---------------------------------------------------------------------


def test_analysis_weeks_are_ten_contiguous_ist_weeks() -> None:
    spans = analysis_weeks(WEEK, 10)
    assert [s.week_id for s in spans] == [f"2026-W{n}" for n in range(38, 48)]
    assert (spans[0].start_date, spans[-1].end_date) == (date(2026, 9, 14), date(2026, 11, 22))
    for span in spans:
        assert span.start_date.weekday() == 0 and span.end_date - span.start_date == timedelta(6)
        # Monday 00:00 IST is Sunday 18:30 UTC.
        assert span.start_utc == datetime.combine(span.start_date, datetime.min.time(), IST)
        assert span.start_utc.tzinfo is UTC and span.start_utc.hour == 18
        assert span.end_utc - span.start_utc == timedelta(weeks=1)
    for earlier, later in zip(spans, spans[1:], strict=False):
        assert earlier.end_utc == later.start_utc  # no gaps, no overlaps
    assert (spans[0].start_utc, spans[-1].end_utc) == window_bounds_utc(WEEK, 10)


def test_analysis_weeks_cross_a_year_boundary() -> None:
    # 2026 has 53 ISO weeks; run 2027-W03 covers 2026-W46 .. 2027-W02.
    ids = [s.week_id for s in analysis_weeks("2027-W03", 10)]
    assert ids == [
        *(f"2026-W{n}" for n in range(46, 54)),
        "2027-W01",
        "2027-W02",
    ]


@pytest.mark.parametrize("weeks", [8, 12])
def test_analysis_weeks_follow_the_window_length(weeks: int) -> None:
    spans = analysis_weeks(WEEK, weeks)
    assert len(spans) == weeks and spans[-1].week_id == "2026-W47"


def test_analysis_weeks_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        analysis_weeks(WEEK, 0)
    with pytest.raises(ValueError):
        analysis_weeks("2026-48", 10)


@pytest.mark.parametrize(
    "instant, expected",
    [
        (datetime(2026, 11, 22, 18, 29, 59, tzinfo=UTC), "2026-W47"),  # Sun 23:59:59 IST
        (datetime(2026, 11, 22, 18, 30, tzinfo=UTC), "2026-W48"),  # Mon 00:00 IST
        (datetime(2026, 11, 23, 0, 0, tzinfo=IST), "2026-W48"),
        (datetime(2026, 11, 22, 18, 30), "2026-W48"),  # naive = UTC
        (datetime(2026, 12, 31, 18, 30, tzinfo=UTC), "2026-W53"),  # 1 Jan 2027 IST
        (datetime(2027, 1, 3, 18, 30, tzinfo=UTC), "2027-W01"),  # Mon 4 Jan 2027 IST
    ],
)
def test_week_id_of_uses_ist_edges(instant: datetime, expected: str) -> None:
    assert week_id_of(instant) == expected


def test_every_week_contains_exactly_its_own_instants() -> None:
    for span in analysis_weeks(WEEK, 10):
        assert span.contains(span.start_utc) and not span.contains(span.end_utc)
        assert week_id_of(span.start_utc) == span.week_id
        assert week_id_of(span.end_utc - timedelta(microseconds=1)) == span.week_id


# --- collected per week -----------------------------------------------------------------


def _spread(n: int) -> list[RawReview]:
    """``n`` reviews spread over the W48 window, edges of each week included."""
    spans = analysis_weeks(WEEK, 10)
    out = []
    for i in range(n):
        span = spans[i % len(spans)]
        when = span.start_utc if i % 3 == 0 else span.end_utc - timedelta(seconds=1 + i)
        out.append(raw(i, when, rating=1 + i % 5))
    return out


def test_weekly_counts_add_up_to_the_totals() -> None:
    reviews = _spread(137)
    weekly = collected_by_week(reviews, WEEK, 10)
    assert weekly.outside_window == 0
    assert [w.week_id for w in weekly.weeks] == [s.week_id for s in analysis_weeks(WEEK, 10)]
    assert weekly.total == sum(w.collected for w in weekly.weeks) == len(reviews)
    for key in "12345":
        expected = sum(1 for r in reviews if str(r.rating) == key)
        assert sum(w.collected_by_rating[key] for w in weekly.weeks) == expected
    for w in weekly.weeks:
        assert sum(w.collected_by_rating.values()) == w.collected


def test_empty_weeks_are_present_with_zero_counts() -> None:
    w45 = analysis_weeks(WEEK, 10)[7]
    weekly = collected_by_week([raw(1, w45.start_utc, rating=5)], WEEK, 10)
    assert len(weekly.weeks) == 10
    assert [w.collected for w in weekly.weeks] == [0] * 7 + [1] + [0] * 2
    assert weekly.weeks[0].collected_by_rating == {k: 0 for k in "12345"}


def test_reviews_outside_the_window_are_counted_separately() -> None:
    start, end = window_bounds_utc(WEEK, 10)
    weekly = collected_by_week(
        [raw(1, start - timedelta(seconds=1)), raw(2, end), raw(3, start)], WEEK, 10
    )
    assert weekly.outside_window == 2 and weekly.total == 1


def test_week_stats_model_rejects_inconsistent_counts() -> None:
    base = {
        "run_week": WEEK,
        "week_id": "2026-W47",
        "start_date": date(2026, 11, 16),
        "end_date": date(2026, 11, 22),
    }
    with pytest.raises(ValueError, match="add up"):
        WeekStats(**base, collected=3, collected_by_rating={k: 0 for k in "12345"})
    with pytest.raises(ValueError, match="keys"):
        WeekStats(**base, collected=0, collected_by_rating={"1": 0})


def _seed_raw(root: Path, reviews: list[RawReview], fetched_at: str = "t1") -> None:
    meta = {"fetched_at": fetched_at, "reviews": len(reviews)}
    RawCache(root / "data" / "raw").save(WEEK, reviews, meta)


def test_run_clean_reports_weekly_counts_from_cache_too(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    reviews = [*_spread(20), raw(99, analysis_weeks(WEEK, 10)[0].start_utc, text="too short")]
    _seed_raw(tmp_path, reviews)
    first = run_clean(settings, WEEK)
    assert first.weekly is not None and first.weekly.total == len(reviews) == 21
    assert first.summary()["collected_by_week"] == {
        "weeks": 10,
        "collected": 21,
        "outside_window": 0,
    }
    cached = run_clean(settings, WEEK)
    assert cached.from_cache and cached.weekly is not None and cached.weekly.total == 21


def _cli_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    return cfg


def test_clean_stage_saves_week_stats_and_product(tmp_path: Path) -> None:
    cfg = _cli_config(tmp_path)
    reviews = _spread(30)
    _seed_raw(tmp_path, reviews)
    result = CliRunner().invoke(app, ["--config", str(cfg), "clean", "--week", WEEK])
    assert result.exit_code == 0, result.output
    with PulseStore(tmp_path / "data" / "pulse.db") as store:
        stats = store.load_week_stats(WEEK)
        state = store.get_run(WEEK)
        details = store.stage_details(WEEK, Stage.CLEANED)
    assert len(stats) == 10 and sum(s.collected for s in stats) == 30
    assert details is not None and details["input"] == 30
    assert state is not None and state.product_name == "Groww"
    assert (state.product_package, state.product_country) == ("com.nextbillion.groww", "in")
    assert state.finalized_at is None


# --- store: schema v6, WAL, product -----------------------------------------------------


def test_new_database_is_v6_in_wal_mode(tmp_path: Path) -> None:
    db = tmp_path / "pulse.db"
    with PulseStore(db) as store:
        store.ensure_run(WEEK, 10)
        conn = store._conn
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert SCHEMA_VERSION == 6
    assert {
        "week_stats",
        "featured_review",
        "action_point",
        "job",
        "run_lease",
        "delivery_event",
        "share_link",
        "review_week_theme",
        "review_week_date",
        "job_one_active",
    } <= tables


def test_week_stats_round_trip_and_replace(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "pulse.db") as store:
        store.ensure_run(WEEK, 10)
        weekly = collected_by_week(_spread(25), WEEK, 10)
        assert store.save_week_stats(WEEK, weekly.weeks) == 10
        assert store.load_week_stats(WEEK) == weekly.weeks
        store.save_week_stats(WEEK, weekly.weeks[:3])
        assert len(store.load_week_stats(WEEK)) == 3
        store.delete_run(WEEK)
        assert store.load_week_stats(WEEK) == []


def test_week_stats_must_belong_to_the_run(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "pulse.db") as store:
        store.ensure_run(WEEK, 10)
        other = collected_by_week([], "2026-W49", 10).weeks
        with pytest.raises(Exception, match="belong"):
            store.save_week_stats(WEEK, other)


def test_product_is_copied_once_and_never_overwritten(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "pulse.db") as store:
        state = store.ensure_run(WEEK, 10)
        assert state.product_name is None
        state = store.ensure_run(WEEK, 10, PRODUCT)
        assert (state.product_name, state.product_package) == ("Groww", "com.nextbillion.groww")
        renamed = ProductInfo(name="Other", package="x.y", country="us")
        state = store.ensure_run(WEEK, 10, renamed)
        assert (state.product_name, state.product_country) == ("Groww", "in")


def _downgrade_to_v5(db: Path) -> None:
    """Turn a v6 file back into the exact v5 layout (P10's schema)."""
    conn = sqlite3.connect(db)
    for name in ("review_week_theme", "review_week_date", "job_one_active", "job_requested"):
        conn.execute(f"DROP INDEX {name}")
    for name in (
        "week_stats",
        "featured_review",
        "action_point",
        "job",
        "run_lease",
        "delivery_event",
        "share_link",
    ):
        conn.execute(f"DROP TABLE {name}")
    for col in ("product_name", "product_package", "product_country", "finalized_at"):
        conn.execute(f"ALTER TABLE run DROP COLUMN {col}")
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()


def _dump(db: Path) -> dict[str, list[tuple]]:
    conn = sqlite3.connect(db)
    tables = ["stage", "review", "theme", "pulse", "quote", "artifact", "checkpoint", "llm_call"]
    out = {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall()) for t in tables}
    out["run"] = conn.execute(
        "SELECT run_week, window_start, window_end, status, started_at, error FROM run"
    ).fetchall()
    conn.close()
    return out


def test_migration_v5_to_v6_keeps_existing_data(tmp_path: Path) -> None:
    from tests.test_store_db import review, themes

    db = tmp_path / "pulse.db"
    with PulseStore(db) as store:
        store.ensure_run(WEEK, 10)
        store.save_reviews(WEEK, [review(n) for n in range(1, 6)])
        store.save_themes(WEEK, themes())
        store.complete_stage(WEEK, Stage.INGESTED, {"reviews": 5})
        store.save_checkpoint(WEEK, "k", {"v": 1})
        store.record_llm_call(WEEK, {"call_stage": "classify", "input_tokens": 10})
    _downgrade_to_v5(db)
    before = _dump(db)
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    conn.close()

    with PulseStore(db) as store:
        assert store.recovered_from is None
        state = store.get_run(WEEK)
        assert state is not None and state.product_name is None and state.finalized_at is None
        assert store.completed_stages(WEEK) == [Stage.INGESTED]
        assert store.load_week_stats(WEEK) == []
    assert _dump(db) == before
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    cols = {r[1] for r in conn.execute("PRAGMA table_info(run)")}
    conn.close()
    assert {"product_name", "product_package", "product_country", "finalized_at"} <= cols


def test_a_writer_commits_while_a_reader_is_mid_read(tmp_path: Path) -> None:
    db = tmp_path / "pulse.db"
    with PulseStore(db) as store:
        store.ensure_run(WEEK, 10)
    # An API request holding a read transaction while the pipeline commits. In rollback-journal
    # mode the commit needs an exclusive lock and fails with "database is locked".
    reader = sqlite3.connect(db, isolation_level=None)
    writer = sqlite3.connect(db, timeout=0.2)
    try:
        reader.execute("BEGIN")
        assert reader.execute("SELECT error FROM run").fetchone() == (None,)
        with writer:
            writer.execute("UPDATE run SET error = 'committed'")
        # The reader keeps its snapshot until its transaction ends.
        assert reader.execute("SELECT error FROM run").fetchone() == (None,)
        reader.execute("COMMIT")
        assert reader.execute("SELECT error FROM run").fetchone() == ("committed",)
    finally:
        reader.close()
        writer.close()


# --- backfill ---------------------------------------------------------------------------


def _cleaned_run(tmp_path: Path, reviews: list[RawReview]) -> Path:
    """A run whose clean stage ran before week_stats existed (like W48)."""
    _seed_raw(tmp_path, reviews)
    db = tmp_path / "data" / "pulse.db"
    with PulseStore(db) as store:
        store.ensure_run(WEEK, 10)
        store.complete_stage(WEEK, Stage.CLEANED, {"input": len(reviews), "kept": 0})
    return db


def test_backfill_rebuilds_week_stats_and_product(tmp_path: Path) -> None:
    reviews = _spread(43)
    db = _cleaned_run(tmp_path, reviews)
    settings = make_settings(tmp_path)
    with PulseStore(db) as store:
        report = backfill_week_stats(store, settings, WEEK)
        stats = store.load_week_stats(WEEK)
        state = store.get_run(WEEK)
        stages = store.completed_stages(WEEK)
    assert report["collected"] == report["expected"] == 43
    assert report["expected_source"] == "clean_stage.input"
    assert [w["week_id"] for w in report["weeks"]] == [s.week_id for s in stats]
    assert sum(s.collected for s in stats) == 43
    assert state is not None and state.product_name == settings.product.name
    assert stages == [Stage.CLEANED]  # no stage is touched


def test_backfill_refuses_a_mismatch_and_writes_nothing(tmp_path: Path) -> None:
    db = _cleaned_run(tmp_path, _spread(10))
    with PulseStore(db) as store:
        store.complete_stage(WEEK, Stage.CLEANED, {"input": 11})
        with pytest.raises(BackfillError, match="add up to 10.*recorded 11"):
            backfill_week_stats(store, make_settings(tmp_path), WEEK)
        assert store.load_week_stats(WEEK) == []


def test_backfill_refuses_reviews_outside_the_window(tmp_path: Path) -> None:
    start, _ = window_bounds_utc(WEEK, 10)
    db = _cleaned_run(tmp_path, [raw(1, start), raw(2, start - timedelta(days=1))])
    with PulseStore(db) as store, pytest.raises(BackfillError, match="outside"):
        backfill_week_stats(store, make_settings(tmp_path), WEEK)


def test_backfill_needs_a_run_and_its_raw_file(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    with PulseStore(tmp_path / "data" / "pulse.db") as store:
        with pytest.raises(BackfillError, match="no run"):
            backfill_week_stats(store, settings, WEEK)
        store.ensure_run(WEEK, 10)
        with pytest.raises(FileNotFoundError, match="purged"):
            backfill_week_stats(store, settings, WEEK)


def test_backfill_falls_back_to_the_raw_meta_count(tmp_path: Path) -> None:
    _seed_raw(tmp_path, _spread(12))
    with PulseStore(tmp_path / "data" / "pulse.db") as store:
        store.ensure_run(WEEK, 10)
        report = backfill_week_stats(store, make_settings(tmp_path), WEEK)
    assert report["expected_source"] == "raw_meta.reviews" and report["collected"] == 12


def test_cli_backfill_weeks(tmp_path: Path) -> None:
    cfg = _cli_config(tmp_path)
    _cleaned_run(tmp_path, _spread(17))
    runner = CliRunner()
    ok = runner.invoke(app, ["--config", str(cfg), "backfill-weeks", "--week", WEEK])
    assert ok.exit_code == 0, ok.output
    body = json.loads(ok.output[ok.output.index("{") :])
    assert body["collected"] == 17 and len(body["weeks"]) == 10

    missing = runner.invoke(app, ["--config", str(cfg), "backfill-weeks", "--week", "2026-W40"])
    assert missing.exit_code == 1 and "no run" in missing.output


# --- config -----------------------------------------------------------------------------


def test_analytics_config_defaults_match_the_plan(tmp_path: Path) -> None:
    analytics = load_settings(REPO_CONFIG).analytics
    assert analytics == AnalyticsConfig()
    assert analytics.model_dump() == {
        "min_week_sample": 30,
        "min_theme_week_count": 10,
        "significant_change_pts": 0.05,
        "featured_count": 5,
        "featured_min_words": 12,
        "featured_max_words": 150,
    }


def test_analytics_config_rejects_an_inverted_word_range(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        REPO_CONFIG.read_text(encoding="utf-8").replace(
            "featured_min_words: 12", "featured_min_words: 200"
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="featured_min_words"):
        load_settings(cfg)
