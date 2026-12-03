from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pulse.config import CSVImportConfig
from pulse.ingest import (
    InsufficientDataError,
    RawCache,
    SourceFormatError,
    identity_field_leaks,
    ingest_reviews,
)
from pulse.ingest.base import dedupe_latest
from pulse.main import app
from pulse.models import RawReview
from pulse.weeks import window_bounds_utc
from tests.conftest import FIXTURES, make_settings
from tests.test_ingest_play_store import FakePager, item

WEEK = "2026-W48"
START, END = window_bounds_utc(WEEK, 10)


def pages(n_reviews: int, per_page: int = 50) -> FakePager:
    """Newest-first pages of in-window reviews, then one page older than the window."""
    span = (END - START) / max(n_reviews, 1)
    items = [item(i, END - span * (i + 0.5)) for i in range(n_reviews)]
    chunks = [items[i : i + per_page] for i in range(0, n_reviews, per_page)]
    scripted = [(chunk, f"t{k}") for k, chunk in enumerate(chunks)]
    scripted.append(([item(10_000, START - timedelta(days=1))], None))
    return FakePager(*scripted)


def test_fetch_saves_cache_and_second_call_reuses_it(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, min_reviews=100)
    report = ingest_reviews(settings, WEEK, play_fetch=pages(120))

    assert report.count == 120 and not report.from_cache and not report.partial
    assert report.raw_path == tmp_path / "data" / "raw" / f"{WEEK}.jsonl"
    assert identity_field_leaks(report.raw_path) == []
    raw = report.raw_path.read_text(encoding="utf-8")
    assert "Person " not in raw and "gp:" not in raw and "Dear" not in raw
    summary = report.summary()
    assert summary["covers_window"] and summary["by_source"] == {"play_store": 120}
    assert summary["sources"][0]["stop_reason"] == "passed_window_start"
    meta = json.loads(RawCache(tmp_path / "data" / "raw").meta_path(WEEK).read_text())
    assert meta["reviews"] == 120

    def must_not_fetch(*a, **k):
        raise AssertionError("cache should have been used")

    again = ingest_reviews(settings, WEEK, play_fetch=must_not_fetch)
    assert again.from_cache and again.count == 120
    assert [r.review_id for r in again.reviews] == [r.review_id for r in report.reviews]


def test_force_refetches(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, min_reviews=10)
    ingest_reviews(settings, WEEK, play_fetch=pages(20))
    report = ingest_reviews(settings, WEEK, force=True, play_fetch=pages(30))
    assert report.count == 30 and not report.from_cache


def test_short_forced_refetch_merges_cached_raw(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, min_reviews=100)
    ingest_reviews(settings, WEEK, play_fetch=pages(120))
    flaky = FakePager(*([[]] * 10))  # every attempt comes back empty
    report = ingest_reviews(settings, WEEK, force=True, play_fetch=flaky)
    assert report.fallbacks_used == ["cached_raw"] and report.count == 120 and report.partial


def test_falls_back_to_configured_csv_when_short(tmp_path: Path) -> None:
    csv_path = tmp_path / "export.csv"
    shutil.copy(FIXTURES / "reviews_export.csv", csv_path)
    settings = make_settings(
        tmp_path,
        min_reviews=50,
        abort_below_reviews=5,
        csv=CSVImportConfig(
            path=csv_path,
            columns={"review_id": "ID", "rating": "Stars", "text": "Review Text", "date": "Posted"},
            max_invalid_share=0.5,
        ),
    )
    report = ingest_reviews(settings, WEEK, play_fetch=pages(4))
    assert report.fallbacks_used == ["csv"]
    assert report.summary()["by_source"] == {"play_store": 4, "csv": 3}
    assert report.low_sample  # 7 < 30


def test_zero_reviews_aborts_and_saves_nothing(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, max_retries=1)
    with pytest.raises(InsufficientDataError, match="Aborted: insufficient data - 0 reviews"):
        ingest_reviews(settings, WEEK, play_fetch=FakePager([], []))
    assert not (tmp_path / "data" / "raw" / f"{WEEK}.jsonl").exists()


def test_format_change_fails_fast_with_csv_hint(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    broken = item(1, END - timedelta(days=1))
    del broken["at"]
    with pytest.raises(SourceFormatError, match="CSV fallback"):
        ingest_reviews(settings, WEEK, play_fetch=FakePager(([broken], None)))


def test_explicit_csv_replaces_live_sources(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, abort_below_reviews=1)
    path = tmp_path / "plain.csv"
    path.write_text(
        "review_id,rating,text,date\na,4,Easy to start SIP here,2026-11-01\n", encoding="utf-8"
    )

    def must_not_fetch(*a, **k):
        raise AssertionError("live source should not be called")

    report = ingest_reviews(settings, WEEK, csv_path=path, play_fetch=must_not_fetch)
    assert report.count == 1 and report.reviews[0].source == "csv"


def test_dedupe_latest_prefers_newest_edit() -> None:
    base = item(1, END - timedelta(days=3))
    from pulse.ingest.play_store import map_play_review

    old = map_play_review({**base, "content": "old"})
    new = map_play_review({**base, "content": "new", "at": END - timedelta(days=1)})
    assert [r.text for r in dedupe_latest([old, new])] == ["new"]
    assert [r.text for r in dedupe_latest([new, old])] == ["new"]


def test_leak_check_flags_identity_fields(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text('{"source": "play_store", "userName": "X"}\n', encoding="utf-8")
    problems = identity_field_leaks(path)
    assert any("userName" in p for p in problems)


def test_leak_check_ignores_key_like_text_inside_review(tmp_path: Path) -> None:
    from pulse.ingest.play_store import map_play_review

    review = map_play_review(item(1, END - timedelta(days=1), content='said "userName": hi'))
    path = tmp_path / "ok.jsonl"
    path.write_text(review.model_dump_json() + "\n", encoding="utf-8")
    assert identity_field_leaks(path) == []
    assert isinstance(RawReview.model_validate_json(path.read_text().strip()), RawReview)


def test_cli_ingest_with_csv(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        (Path(__file__).resolve().parents[1] / "config.yaml")
        .read_text(encoding="utf-8")
        .replace("abort_below_reviews: 10", "abort_below_reviews: 1"),
        encoding="utf-8",
    )
    path = tmp_path / "plain.csv"
    path.write_text("review_id,rating,text,date\na,4,Easy SIP setup,2026-11-01\n", "utf-8")
    result = CliRunner().invoke(
        app, ["--config", str(cfg), "ingest", "--week", WEEK, "--csv", str(path)]
    )
    assert result.exit_code == 0, result.output
    summary = json.loads(result.output[result.output.index("{") :])
    assert summary["reviews"] == 1 and (tmp_path / "data" / "raw" / f"{WEEK}.jsonl").is_file()
