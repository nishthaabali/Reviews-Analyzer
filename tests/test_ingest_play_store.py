from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from pulse.config import IngestConfig, ProductConfig
from pulse.ingest.base import SourceFormatError
from pulse.ingest.play_store import fetch_play_store, map_play_review
from pulse.weeks import window_bounds_utc
from tests.conftest import FIXTURES

START, END = window_bounds_utc("2026-W48", 10)
PRODUCT = ProductConfig()


def cfg(**overrides: Any) -> IngestConfig:
    base = {"sleep_seconds": 0, "jitter_seconds": 0, "backoff_base_seconds": 0, "max_retries": 2}
    return IngestConfig(**{**base, **overrides})


def fixture_page() -> list[dict[str, Any]]:
    """The recorded page, with ``at`` rebuilt the way the library does (naive local time)."""
    items = json.loads((FIXTURES / "play_store_page.json").read_text())
    for item in items:
        for key in ("at", "repliedAt"):
            if item[key] is not None:
                item[key] = datetime.fromtimestamp(item[key])
    return items


def item(n: int, when: datetime, **extra: Any) -> dict[str, Any]:
    return {
        "reviewId": f"gp:{n}",
        "userName": f"Person {n}",
        "userImage": f"https://img/{n}",
        "content": f"review number {n} text",
        "score": (n % 5) + 1,
        "thumbsUpCount": n,
        "reviewCreatedVersion": "1.0",
        "at": when,
        "replyContent": f"Dear Person {n}",
        "repliedAt": when,
        "appVersion": "1.0",
        **extra,
    }


class FakePager:
    """Scripted ``fetch_page``. Each entry is ``(items, next_token)``, ``[]`` or an exception."""

    def __init__(self, *pages: Any) -> None:
        self.pages = list(pages)
        self.tokens: list[Any] = []

    def __call__(self, app_id: str, *, lang: str, country: str, count: int, continuation_token):
        assert app_id == "com.nextbillion.groww" and lang == "en" and country == "in"
        self.tokens.append(getattr(continuation_token, "token", None))
        page = self.pages.pop(0)
        if isinstance(page, BaseException):
            raise page
        if page == []:
            return [], SimpleNamespace(token=None)
        items, token = page
        return items, SimpleNamespace(token=token)


def day(offset_days: float) -> datetime:
    return END - timedelta(days=offset_days)


# --- mapping / PII boundary ------------------------------------------------------------


def test_recorded_page_maps_only_allowed_fields() -> None:
    reviews = [map_play_review(i) for i in fixture_page()]
    dumped = json.dumps([r.model_dump(mode="json") for r in reviews])
    for forbidden in ("Fixture Person", "fixture-avatar", "sorry for the trouble", "AOqpTOFake"):
        assert forbidden not in dumped
    first = reviews[0]
    assert first.rating == 1 and first.thumbs_up == 12 and first.app_version == "8.91.1"
    assert first.date == datetime.fromtimestamp(1795000000, UTC)  # naive local -> UTC
    assert first.date.tzinfo is not None
    assert reviews[1].app_version is None
    assert reviews[2].text == "" and reviews[2].thumbs_up == 0  # star-only kept for stats


def test_review_id_is_sha256_of_source_id() -> None:
    review = map_play_review(fixture_page()[0])
    expected = hashlib.sha256(b"play_store:gp:AOqpTOFake0001").hexdigest()
    assert review.review_id == expected


def test_missing_expected_key_fails_fast() -> None:
    broken = fixture_page()[0]
    del broken["score"]
    with pytest.raises(SourceFormatError, match="CSV fallback"):
        map_play_review(broken)


def test_mostly_malformed_page_is_a_format_error() -> None:
    page = [item(i, day(1), score=None) for i in range(5)]
    with pytest.raises(SourceFormatError, match="malformed"):
        fetch_play_store(PRODUCT, cfg(), START, END, fetch_page=FakePager((page, None)))


# --- pagination & window -----------------------------------------------------------------


def test_paginates_until_full_page_is_older_than_window() -> None:
    pager = FakePager(
        ([item(1, day(-1)), item(2, day(1)), item(3, day(10))], "t1"),  # day(-1) is after END
        # Out of order (EC-ING-06): an old review mid-page must not stop pagination.
        ([item(4, day(20)), item(5, START - timedelta(days=3)), item(6, day(30))], "t2"),
        ([item(7, day(60)), item(8, START), item(9, START - timedelta(seconds=1))], "t3"),
        ([item(10, START - timedelta(days=1)), item(11, START - timedelta(days=2))], "t4"),
        ([item(99, day(1))], None),  # must never be requested
    )
    result = fetch_play_store(PRODUCT, cfg(), START, END, fetch_page=pager)

    assert result.stop_reason == "passed_window_start"
    assert pager.tokens == [None, "t1", "t2", "t3"]
    kept_ids = {r.review_id for r in result.reviews}
    expected = {map_play_review(item(n, day(1))).review_id for n in (2, 3, 4, 6, 7, 8)}
    assert kept_ids == expected  # START inclusive, END exclusive, older ones dropped
    assert result.out_of_window == 5 and result.pages == 4 and not result.partial
    dates = [r.date for r in result.reviews]
    assert dates == sorted(dates, reverse=True)


def test_end_of_reviews_stops() -> None:
    pager = FakePager(([item(1, day(1))], None))
    result = fetch_play_store(PRODUCT, cfg(), START, END, fetch_page=pager)
    assert result.stop_reason == "end_of_reviews" and result.kept == 1


def test_repeated_token_stops_pagination() -> None:
    pager = FakePager(
        ([item(1, day(1))], "same"),
        ([item(2, day(2))], "same"),
        ([item(3, day(3))], "same"),
    )
    result = fetch_play_store(PRODUCT, cfg(), START, END, fetch_page=pager)
    assert result.stop_reason == "token_loop" and result.pages == 2 and result.partial


def test_page_of_already_seen_ids_stops_pagination() -> None:
    page = [item(1, day(1)), item(2, day(2))]
    pager = FakePager((page, "t1"), (list(page), "t2"), ([item(3, day(3))], None))
    result = fetch_play_store(PRODUCT, cfg(), START, END, fetch_page=pager)
    assert result.stop_reason == "token_loop"
    assert result.duplicate_ids == 2 and result.kept == 2


def test_max_pages_marks_partial_when_window_not_reached() -> None:
    pager = FakePager(([item(1, day(1))], "t1"), ([item(2, day(2))], "t2"))
    result = fetch_play_store(PRODUCT, cfg(max_pages=2), START, END, fetch_page=pager)
    assert result.stop_reason == "max_pages" and result.partial and result.kept == 2


# --- retries & partial data (EC-ING-03) ------------------------------------------------


def test_errors_and_empty_pages_are_retried_with_backoff_on_same_token() -> None:
    sleeps: list[float] = []
    pager = FakePager(
        ([item(1, day(1))], "t1"),
        ConnectionError("429 Too Many Requests"),
        [],  # library-style swallowed error
        ([item(2, day(2))], None),
    )
    result = fetch_play_store(
        PRODUCT,
        cfg(backoff_base_seconds=1.0, max_retries=3),
        START,
        END,
        fetch_page=pager,
        sleep=sleeps.append,
        rand=lambda: 0.0,
    )
    assert result.kept == 2 and result.stop_reason == "end_of_reviews"
    assert pager.tokens == [None, "t1", "t1", "t1"]  # retried against the previous token
    assert sleeps == [0.0, 1.0, 2.0]  # page gap, then exponential backoff


def test_retries_exhausted_keeps_partial_data() -> None:
    pager = FakePager(([item(1, day(1))], "t1"), [], [], [])
    result = fetch_play_store(PRODUCT, cfg(max_retries=2), START, END, fetch_page=pager)
    assert result.partial and result.stop_reason == "source_unavailable"
    assert result.kept == 1 and result.error == "empty page"


def test_edited_review_latest_version_wins() -> None:
    old = item(1, day(5), content="first version")
    new = item(1, day(2), content="edited version")
    pager = FakePager(([new, item(2, day(3))], "t1"), ([old], None))
    result = fetch_play_store(PRODUCT, cfg(), START, END, fetch_page=pager)
    texts = [r.text for r in result.reviews]
    assert "edited version" in texts and "first version" not in texts
