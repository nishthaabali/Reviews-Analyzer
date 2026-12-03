from __future__ import annotations

import json

import httpx

from pulse.config import IngestConfig, ProductConfig
from pulse.ingest.app_store import fetch_app_store
from pulse.weeks import window_bounds_utc
from tests.conftest import FIXTURES

START, END = window_bounds_utc("2026-W48", 10)
CFG = IngestConfig(sleep_seconds=0, jitter_seconds=0, backoff_base_seconds=0, max_retries=1)
PRODUCT = ProductConfig(app_store_app_id="1404871703")


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_skipped_when_not_configured() -> None:
    assert fetch_app_store(ProductConfig(), CFG, START, END) is None


def test_parses_feed_and_drops_author() -> None:
    feed = json.loads((FIXTURES / "app_store_feed.json").read_text())
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json=feed if "page=1/" in str(request.url) else {"feed": {}})

    result = fetch_app_store(PRODUCT, CFG, START, END, client=client(handler))
    assert result is not None
    assert "/in/rss/customerreviews/page=1/id=1404871703/sortby=mostrecent/json" in urls[0]
    assert result.kept == 2  # the app-info header entry is not a review
    assert result.stop_reason == "end_of_reviews"
    first = result.reviews[0]
    assert first.source == "app_store" and first.rating == 2 and first.title == "Login loop"
    assert first.app_version == "8.12.0" and first.thumbs_up == 3
    assert first.date.utcoffset().total_seconds() == 0
    dumped = json.dumps([r.model_dump(mode="json") for r in result.reviews])
    assert "Fixture iOS Person" not in dumped and "13000000001" not in dumped


def test_feed_unavailable_is_skipped_not_raised() -> None:
    result = fetch_app_store(
        PRODUCT, CFG, START, END, client=client(lambda r: httpx.Response(503)), sleep=lambda s: None
    )
    assert result is not None and result.kept == 0
    assert result.stop_reason == "source_unavailable" and "503" in (result.error or "")
