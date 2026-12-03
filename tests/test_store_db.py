from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from pulse.ingest import hash_source_id
from pulse.models import (
    ActionIdea,
    Artifact,
    CleanReview,
    PulseNote,
    Quote,
    ReviewLabel,
    RunStatus,
    Stage,
    Theme,
    ThemeSet,
    ThemeStats,
    ThemeSummary,
)
from pulse.store import PulseStore, StoreError
from pulse.store.db import SCHEMA_VERSION

WEEK = "2026-W48"
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)


def review(n: int, week: str = WEEK, *, rating: int = 2, redacted: bool = False) -> CleanReview:
    return CleanReview(
        source="play_store",
        review_id=hash_source_id("play_store", f"id-{n}"),
        rating=rating,
        title=None if n % 2 else "Withdrawal delay",
        text=f"review number {n} says the withdrawal to my bank took five whole days",
        date=NOW - timedelta(days=n),
        app_version="16.2.1" if n % 2 else None,
        thumbs_up=n,
        run_week=week,
        pii_redacted=redacted,
        word_count=13,
    )


def themes() -> ThemeSet:
    return ThemeSet(
        themes=[
            Theme(
                id="T1",
                name="Withdrawals",
                description="Money takes days to reach the bank.",
                keywords=["withdraw", "bank"],
            ),
            Theme(
                id="T2",
                name="App bugs",
                description="Crashes, freezes and login loops.",
                keywords=["crash"],
            ),
            Theme(
                id="T3",
                name="Support",
                description="Slow or unhelpful customer support.",
                keywords=[],
            ),
        ]
    )


@pytest.fixture
def store(tmp_path: Path):
    with PulseStore(tmp_path / "pulse.db") as s:
        s.ensure_run(WEEK, 10)
        yield s


def test_ensure_run_creates_pending_run_with_window(store: PulseStore) -> None:
    state = store.get_run(WEEK)
    assert state is not None
    assert (state.window_start, state.window_end) == (date(2026, 9, 14), date(2026, 11, 22))
    assert state.status is RunStatus.PENDING and state.completed_stages == []
    # Idempotent: a second call returns the same run.
    assert store.ensure_run(WEEK, 10).started_at == state.started_at


def test_schema_version_is_recorded(store: PulseStore, tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "pulse.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    conn.close()


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "pulse.db"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(StoreError, match="newer"):
        PulseStore(path)


def test_changed_window_clears_stage_markers(store: PulseStore) -> None:
    store.complete_stage(WEEK, Stage.INGESTED)
    state = store.ensure_run(WEEK, 12)
    assert state.completed_stages == []
    assert state.window_start == date(2026, 8, 31)


def test_reviews_round_trip_newest_first(store: PulseStore) -> None:
    saved = [review(3), review(1), review(2, redacted=True)]
    assert store.save_reviews(WEEK, saved) == 3
    loaded = store.load_reviews(WEEK)
    assert [r.review_id for r in loaded] == [
        saved[1].review_id,
        saved[2].review_id,
        saved[0].review_id,
    ]
    assert {r.review_id: r for r in loaded} == {r.review_id: r for r in saved}
    assert loaded[1].pii_redacted and not loaded[1].quote_eligible
    assert all(r.date.tzinfo is not None for r in loaded)


def test_save_reviews_replaces_the_weeks_set(store: PulseStore) -> None:
    store.save_reviews(WEEK, [review(1), review(2)])
    store.save_reviews(WEEK, [review(3)])
    assert [r.review_id for r in store.load_reviews(WEEK)] == [review(3).review_id]


def test_reviews_for_another_week_are_rejected(store: PulseStore) -> None:
    with pytest.raises(StoreError, match="belongs to"):
        store.save_reviews(WEEK, [review(1, week="2026-W47")])


def test_writes_require_a_run(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "p.db") as s, pytest.raises(StoreError, match="ensure_run"):
        s.save_reviews(WEEK, [review(1)])


def test_same_review_can_belong_to_two_weeks(store: PulseStore) -> None:
    store.ensure_run("2026-W49", 10)
    store.save_reviews(WEEK, [review(1)])
    store.save_reviews("2026-W49", [review(1, week="2026-W49")])
    assert store.count_reviews(WEEK) == store.count_reviews("2026-W49") == 1


def test_labels_round_trip_and_unknown_ids_fail(store: PulseStore) -> None:
    store.save_reviews(WEEK, [review(1), review(2)])
    label = ReviewLabel(
        review_id=review(1).review_id, theme_id="T1", sentiment="negative", confidence=0.9
    )
    store.save_labels(WEEK, [label])
    assert store.load_labels(WEEK) == [label]
    assert store.unlabeled_review_ids(WEEK) == [review(2).review_id]

    with pytest.raises(StoreError, match="unknown review"):
        store.save_labels(WEEK, [label.model_copy(update={"review_id": "f" * 64})])

    store.clear_labels(WEEK)
    assert store.load_labels(WEEK) == []


def test_themes_and_stats_round_trip(store: PulseStore) -> None:
    store.save_themes(WEEK, themes())
    assert store.load_themes(WEEK) == themes()

    stats = [
        ThemeStats(
            theme_id="T1",
            name="Withdrawals",
            count=40,
            share=0.4,
            avg_rating=1.8,
            neg_share=0.8,
            wow_delta=None,
            rank_score=72.0,
        ),
        ThemeStats(
            theme_id="OTHER",
            name="Other",
            count=10,
            share=0.1,
            avg_rating=3.0,
            neg_share=0.3,
            rank_score=13.0,
        ),
        ThemeStats(
            theme_id="T2",
            name="App bugs",
            count=30,
            share=0.3,
            avg_rating=2.1,
            neg_share=0.6,
            wow_delta=0.05,
            rank_score=48.0,
        ),
    ]
    store.save_theme_stats(WEEK, stats)
    assert [s.theme_id for s in store.load_theme_stats(WEEK)] == ["T1", "T2", "OTHER"]
    assert store.load_theme_stats(WEEK)[1] == stats[2]
    # OTHER is a stats-only row; it never becomes a theme definition.
    assert store.load_themes(WEEK) == themes()

    # New definitions reset stale stats.
    store.save_themes(WEEK, themes())
    assert store.load_theme_stats(WEEK) == []


def test_previous_run_week_crosses_year_boundary(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "p.db") as s:
        for week in ("2026-W52", "2026-W53", "2027-W01"):
            s.ensure_run(week, 10)
        s.save_themes("2026-W52", themes())
        assert s.previous_run_week("2027-W01") == "2026-W52"  # W53 has no themes
        assert s.previous_run_week("2027-W01", with_themes=False) == "2026-W53"
        assert s.previous_run_week("2026-W52") is None
        with pytest.raises(ValueError):
            s.previous_run_week("2027-1")


def _note() -> PulseNote:
    ids = ["T1", "T2", "T3"]
    return PulseNote(
        title="Groww Weekly Review Pulse",
        period="14 Sep - 22 Nov 2026",
        summary_line="Withdrawals dominate this week.",
        top_themes=[ThemeSummary(theme_id=t, name=t, share=0.2, insight="x") for t in ids],
        quotes=[
            Quote(theme_id=t, text=f"quote {t}", rating=2, review_id=review(i).review_id)
            for i, t in enumerate(ids)
        ],
        actions=[
            ActionIdea(theme_id=t, owner_team="Payments", action="do", rationale="why") for t in ids
        ],
    )


def test_pulse_and_quotes_round_trip(store: PulseStore, tmp_path: Path) -> None:
    note = _note()
    store.save_pulse(WEEK, note, word_count=180, markdown="# Pulse")
    assert store.load_pulse(WEEK) == note
    assert store.load_pulse_markdown(WEEK) == "# Pulse"
    store.save_pulse(WEEK, note, word_count=181)  # re-save replaces, never duplicates quotes
    conn = sqlite3.connect(tmp_path / "pulse.db")
    rows = conn.execute("SELECT position, review_id FROM quote WHERE run_week = ?", (WEEK,))
    assert [(p, r) for p, r in rows] == [(i, q.review_id) for i, q in enumerate(note.quotes)]
    conn.close()


def test_artifacts_round_trip_and_supersede_drafts(store: PulseStore) -> None:
    assert store.load_artifact(WEEK) is None
    store.record_doc(WEEK, "doc-1", "https://docs.example/doc-1")
    store.record_draft(WEEK, "draft-1")
    store.record_draft(WEEK, "draft-1")  # same draft again: nothing superseded
    art = store.record_draft(WEEK, "draft-2")
    assert (art.doc_id, art.draft_id, art.superseded_draft_ids) == ("doc-1", "draft-2", ["draft-1"])
    assert store.load_artifact(WEEK) == art

    store.save_artifact(Artifact(run_week=WEEK, doc_id="doc-9"))
    assert store.load_artifact(WEEK).doc_id == "doc-9"


def test_delete_run_cascades(store: PulseStore) -> None:
    store.save_reviews(WEEK, [review(1)])
    store.save_themes(WEEK, themes())
    store.complete_stage(WEEK, Stage.INGESTED)
    store.record_doc(WEEK, "d", None)
    store.delete_run(WEEK)
    assert store.get_run(WEEK) is None
    assert store.count_reviews(WEEK) == 0 and store.load_themes(WEEK) is None
    assert store.completed_stages(WEEK) == [] and store.load_artifact(WEEK) is None


def test_corrupt_database_is_moved_aside_and_recreated(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "pulse.db"
    path.write_bytes(b"this is not a sqlite database" * 100)
    with PulseStore(path) as s:
        assert s.recovered_from is not None and s.recovered_from.is_file()
        assert s.list_runs() == []
        s.ensure_run(WEEK, 10)  # usable again
    assert "unreadable" in caplog.text


def test_state_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "pulse.db"
    with PulseStore(path) as s:
        s.ensure_run(WEEK, 10)
        s.complete_stage(WEEK, Stage.INGESTED, {"reviews": 5})
    with PulseStore(path) as s:
        assert s.completed_stages(WEEK) == [Stage.INGESTED]
        assert s.stage_details(WEEK, Stage.INGESTED) == {"reviews": 5}
