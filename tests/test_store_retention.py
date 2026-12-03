from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from pulse.ingest import RawCache, hash_source_id
from pulse.models import CleanReview, Stage, Theme, ThemeSet
from pulse.store import PulseStore, is_expired, purge_expired


def review(week: str) -> CleanReview:
    return CleanReview(
        source="play_store",
        review_id=hash_source_id("play_store", week),
        rating=1,
        text="the withdrawal to my bank account took five whole days",
        date=datetime(2026, 1, 1, tzinfo=UTC),
        run_week=week,
        word_count=10,
    )


@pytest.mark.parametrize(
    ("week", "reference", "expired"),
    [
        ("2026-W36", "2026-W48", False),  # exactly 12 weeks back: kept
        ("2026-W35", "2026-W48", True),
        ("2026-W48", "2026-W48", False),
        ("2026-W42", "2027-W02", True),  # across the year boundary (2026 has 53 weeks)
        ("2026-W43", "2027-W02", False),
    ],
)
def test_is_expired(week: str, reference: str, expired: bool) -> None:
    assert is_expired(week, reference, 12) is expired


def _seed(store: PulseStore, data: Path, week: str) -> None:
    store.ensure_run(week, 10)
    store.save_reviews(week, [review(week)])
    store.save_themes(
        week,
        ThemeSet(
            themes=[Theme(id="T1", name="Withdrawals", description="Money takes days to arrive.")]
        ),
    )
    store.complete_stage(week, Stage.INGESTED)
    store.complete_stage(week, Stage.CLEANED)
    store.complete_stage(week, Stage.DELIVERED)
    store.record_doc(week, f"doc-{week}", None)
    RawCache(data / "raw").save(week, [], {"fetched_at": "t"})
    (data / "clean").mkdir(parents=True, exist_ok=True)
    (data / "clean" / f"{week}.jsonl").write_text("", encoding="utf-8")


def test_purge_deletes_review_data_but_keeps_aggregates(tmp_path: Path) -> None:
    data = tmp_path / "data"
    (data / "raw").mkdir(parents=True)
    (data / "raw" / "notes.txt").write_text("keep me", encoding="utf-8")
    with PulseStore(tmp_path / "p.db") as store:
        for week in ("2026-W30", "2026-W36", "2026-W48"):
            _seed(store, data, week)
        # A stray cache with no run row is purged too.
        RawCache(data / "raw").save("2026-W20", [], {})

        dry = purge_expired(
            store, data, reference_week="2026-W48", retention_weeks=12, dry_run=True
        )
        assert dry.expired_weeks == ["2026-W20", "2026-W30"] and dry.reviews_deleted == 1
        assert store.count_reviews("2026-W30") == 1 and (data / "raw" / "2026-W30.jsonl").exists()

        report = purge_expired(store, data, reference_week="2026-W48", retention_weeks=12)
        assert report.expired_weeks == ["2026-W20", "2026-W30"]
        assert report.reviews_deleted == 1 and len(report.files_deleted) == 5

        assert store.count_reviews("2026-W30") == 0
        assert not (data / "raw" / "2026-W30.jsonl").exists()
        assert not (data / "raw" / "2026-W30.meta.json").exists()
        assert not (data / "clean" / "2026-W30.jsonl").exists()
        assert (data / "raw" / "notes.txt").exists()
        # Aggregates and history stay; data stages are no longer "complete".
        assert store.load_themes("2026-W30") is not None
        assert store.load_artifact("2026-W30").doc_id == "doc-2026-W30"
        assert store.completed_stages("2026-W30") == [Stage.DELIVERED]

        # Weeks inside retention are untouched.
        for week in ("2026-W36", "2026-W48"):
            assert store.count_reviews(week) == 1
            assert (data / "raw" / f"{week}.jsonl").exists()
            assert store.completed_stages(week) == [Stage.INGESTED, Stage.CLEANED, Stage.DELIVERED]

        # Idempotent: nothing left to purge.
        again = purge_expired(store, data, reference_week="2026-W48", retention_weeks=12)
        assert again.expired_weeks == [] and again.reviews_deleted == 0
