"""Optional iOS source: Apple's public customer-reviews RSS feed in JSON form (§4.1).

``https://itunes.apple.com/{country}/rss/customerreviews/page={n}/id={app_id}/sortby=mostrecent/json``

The feed needs no login and serves at most 10 pages of 50 reviews. When
``product.app_store_app_id`` is unset, or the feed is unavailable, the source is skipped and
Play Store alone is used (EC-ING-11). ``author`` (name and profile URI) is never read.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from pydantic import ValidationError

from pulse.config import IngestConfig, ProductConfig
from pulse.ingest.base import (
    SourceResult,
    dedupe_latest,
    hash_source_id,
    in_window,
    sort_newest_first,
    to_utc,
)
from pulse.models import RawReview

log = logging.getLogger(__name__)

SOURCE = "app_store"
FEED_URL = (
    "https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app_id}"
    "/sortby=mostrecent/json"
)
USER_AGENT = "groww-pulse/0.1 (public review digest)"


def _label(entry: dict[str, Any], key: str) -> str | None:
    node = entry.get(key)
    if isinstance(node, dict):
        value = node.get("label")
        return value if isinstance(value, str) else None
    return None


def map_app_store_entry(entry: dict[str, Any]) -> RawReview | None:
    """Map one feed entry. Returns ``None`` for non-review entries (the app-info header)."""
    rating, raw_id, updated = (_label(entry, k) for k in ("im:rating", "id", "updated"))
    if rating is None or raw_id is None or updated is None:
        return None
    try:
        when = to_utc(datetime.fromisoformat(updated))
        votes = _label(entry, "im:voteSum")
        return RawReview(
            source=SOURCE,
            review_id=hash_source_id(SOURCE, raw_id),
            rating=int(rating),
            title=_label(entry, "title") or None,
            text=_label(entry, "content") or "",
            date=when,
            app_version=_label(entry, "im:version") or None,
            thumbs_up=max(0, int(votes)) if votes and votes.lstrip("-").isdigit() else 0,
        )
    except (ValueError, ValidationError) as exc:
        log.debug("app_store: skipping malformed entry (%s)", exc)
        return None


def fetch_app_store(
    product: ProductConfig,
    cfg: IngestConfig,
    start: datetime,
    end: datetime,
    *,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rand: Callable[[], float] = random.random,
) -> SourceResult | None:
    """Fetch recent iOS reviews in the window. Returns ``None`` when not configured."""
    app_id = product.app_store_app_id
    if not app_id:
        log.info("app_store: no app_store_app_id configured; skipping iOS reviews")
        return None

    result = SourceResult(source=SOURCE)
    kept: list[RawReview] = []
    own_client = client is None
    http = client or httpx.Client(
        timeout=20.0, headers={"User-Agent": USER_AGENT}, follow_redirects=True
    )
    try:
        for page in range(1, cfg.app_store_max_pages + 1):
            url = FEED_URL.format(country=product.country, page=page, app_id=app_id)
            try:
                payload = _get_json(http, url, cfg, sleep, rand)
            except (httpx.HTTPError, ValueError) as exc:
                result.error = f"{type(exc).__name__}: {exc}"
                result.stop_reason = "source_unavailable"
                result.partial = True
                log.info("app_store: feed unavailable (%s); continuing without it", result.error)
                break
            entries = (payload.get("feed") or {}).get("entry") or []
            if isinstance(entries, dict):  # a single entry is not wrapped in a list
                entries = [entries]
            reviews = [r for r in (map_app_store_entry(e) for e in entries) if r is not None]
            result.pages += 1
            result.fetched += len(reviews)
            if not reviews:
                result.stop_reason = "end_of_reviews"
                break
            for review in reviews:
                if in_window(review.date, start, end):
                    kept.append(review)
                else:
                    result.out_of_window += 1
            if max(r.date for r in reviews) < start:
                result.stop_reason = "passed_window_start"
                break
            sleep(cfg.sleep_seconds + rand() * cfg.jitter_seconds)
        else:
            result.stop_reason = "max_pages"  # Apple's feed limit; older reviews are not served
    finally:
        if own_client:
            http.close()

    before = len(kept)
    result.reviews = sort_newest_first(dedupe_latest(kept))
    result.duplicate_ids = before - result.kept
    log.info("app_store: %d pages, %d kept in window", result.pages, result.kept)
    return result


def _get_json(
    http: httpx.Client,
    url: str,
    cfg: IngestConfig,
    sleep: Callable[[float], None],
    rand: Callable[[], float],
) -> dict[str, Any]:
    last: Exception | None = None
    for attempt in range(cfg.max_retries + 1):
        if attempt:
            sleep(
                min(cfg.backoff_max_seconds, cfg.backoff_base_seconds * 2 ** (attempt - 1))
                + rand() * cfg.jitter_seconds
            )
        try:
            response = http.get(url)
            if response.status_code == 429 or response.status_code >= 500:
                last = httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
                continue
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("feed is not a JSON object")
            return data
        except httpx.TransportError as exc:
            last = exc
    assert last is not None
    raise last
