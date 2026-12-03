"""Google Play reviews via ``google-play-scraper``'s public, unauthenticated endpoint (§4.1).

Two library quirks shape this module:

* ``reviews()`` swallows network errors and returns ``([], token=None)``, which looks the same
  as "no more reviews". So an empty page is retried, with backoff, against the *previous*
  continuation token before it is accepted.
* ``at`` is a naive local-time datetime (``datetime.fromtimestamp``), so it is converted to UTC.

Only ``reviewId`` (hashed), ``score``, ``content``, ``at``, ``reviewCreatedVersion`` and
``thumbsUpCount`` are read. ``userName``, ``userImage``, ``replyContent`` and ``repliedAt`` are
never touched (EC-ING-10).
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from pulse.config import IngestConfig, ProductConfig
from pulse.ingest.base import (
    SourceFormatError,
    SourceResult,
    dedupe_latest,
    hash_source_id,
    in_window,
    sort_newest_first,
    to_utc,
)
from pulse.models import RawReview

log = logging.getLogger(__name__)

SOURCE = "play_store"
# Keys the library has always returned. A missing key means its format changed (EC-ING-04).
REQUIRED_KEYS = ("reviewId", "score", "content", "at")
# More malformed items than this on one page is treated as a format change, not noise.
MAX_MALFORMED_SHARE = 0.2

FetchPage = Callable[..., tuple[list[dict[str, Any]], Any]]


class _Malformed(ValueError):
    pass


def _library_fetch_page(
    app_id: str, *, lang: str, country: str, count: int, continuation_token: Any
) -> tuple[list[dict[str, Any]], Any]:
    from google_play_scraper import Sort, reviews

    return reviews(
        app_id,
        lang=lang,
        country=country,
        sort=Sort.NEWEST,
        count=count,
        continuation_token=continuation_token,
    )


def map_play_review(item: dict[str, Any]) -> RawReview:
    """Map one library review dict to ``RawReview``, reading only the allowed fields.

    Raises ``SourceFormatError`` if an expected key is missing, and ``_Malformed`` if the
    values are unusable (for example no ID or an impossible rating).
    """
    if not isinstance(item, dict):
        raise SourceFormatError(f"expected a review dict, got {type(item).__name__}")
    missing = [k for k in REQUIRED_KEYS if k not in item]
    if missing:
        raise SourceFormatError(
            f"Play Store review is missing keys {missing}; the scraper format may have changed. "
            "Use the CSV fallback (ingest.csv.path or `pulse ingest --csv`)."
        )

    raw_id, score, when = item["reviewId"], item["score"], item["at"]
    if not isinstance(raw_id, str) or not raw_id.strip():
        raise _Malformed("missing reviewId")
    if not isinstance(score, int) or isinstance(score, bool) or not 1 <= score <= 5:
        raise _Malformed(f"bad score {score!r}")
    if not isinstance(when, datetime):
        raise _Malformed(f"bad date {when!r}")

    content = item["content"]
    version = item.get("reviewCreatedVersion")
    thumbs = item.get("thumbsUpCount")
    try:
        return RawReview(
            source=SOURCE,
            review_id=hash_source_id(SOURCE, raw_id),
            rating=score,
            title=None,
            text=content if isinstance(content, str) else "",  # star-only -> "" (EC-ING-09)
            date=to_utc(when),
            app_version=version if isinstance(version, str) and version else None,
            thumbs_up=thumbs if isinstance(thumbs, int) and thumbs >= 0 else 0,
        )
    except ValidationError as exc:
        raise _Malformed(str(exc)) from exc


def _backoff(cfg: IngestConfig, attempt: int, rand: Callable[[], float]) -> float:
    base = min(cfg.backoff_max_seconds, cfg.backoff_base_seconds * (2**attempt))
    return base + rand() * cfg.jitter_seconds


def _fetch_with_retry(
    fetch_page: FetchPage,
    product: ProductConfig,
    cfg: IngestConfig,
    token: Any,
    page_no: int,
    sleep: Callable[[float], None],
    rand: Callable[[], float],
) -> tuple[list[dict[str, Any]], Any] | str:
    """Fetch one page. Returns ``(items, next_token)``, or an error string after max retries.

    An empty page is retried too, because the library reports errors as an empty page.
    """
    last_error = "empty page"
    for attempt in range(cfg.max_retries + 1):
        if attempt:
            delay = _backoff(cfg, attempt - 1, rand)
            log.warning(
                "play_store page %d: %s; retry %d/%d in %.1fs",
                page_no,
                last_error,
                attempt,
                cfg.max_retries,
                delay,
            )
            sleep(delay)
        try:
            items, next_token = fetch_page(
                product.play_store_app_id,
                lang=product.lang,
                country=product.country,
                count=cfg.page_size,
                continuation_token=token,
            )
        except SourceFormatError:
            raise
        except Exception as exc:  # network, 429, parser errors raised by the library
            last_error = f"{type(exc).__name__}: {exc}"
            continue
        if items:
            return list(items), next_token
        last_error = "empty page"
    return last_error


def fetch_play_store(
    product: ProductConfig,
    cfg: IngestConfig,
    start: datetime,
    end: datetime,
    *,
    fetch_page: FetchPage | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rand: Callable[[], float] = random.random,
) -> SourceResult:
    """Page through newest-first reviews until a whole page is older than ``start``.

    Reviews are filtered by date one by one (EC-ING-06). Pagination stops on a repeated token
    or a page of IDs already seen (EC-ING-05). After max retries the data collected so far is
    returned with ``partial=True`` (EC-ING-03), and the caller decides whether that is enough.
    """
    fetch_page = fetch_page or _library_fetch_page
    result = SourceResult(source=SOURCE)
    seen: set[str] = set()
    kept: list[RawReview] = []
    oldest: datetime | None = None
    token: Any = None
    token_value: Any = None

    while True:
        if result.pages >= cfg.max_pages:
            result.stop_reason = "max_pages"
            result.partial = oldest is None or oldest >= start
            break

        page_no = result.pages + 1
        fetched = _fetch_with_retry(fetch_page, product, cfg, token, page_no, sleep, rand)
        if isinstance(fetched, str):
            result.stop_reason = "source_unavailable"
            result.error = fetched
            result.partial = True
            break
        items, next_token = fetched
        result.pages += 1
        result.fetched += len(items)

        page_dates: list[datetime] = []
        new_ids = malformed = 0
        for item in items:
            try:
                review = map_play_review(item)
            except _Malformed as exc:
                malformed += 1
                log.debug("play_store page %d: skipping malformed review (%s)", page_no, exc)
                continue
            page_dates.append(review.date)
            if review.review_id in seen:
                result.duplicate_ids += 1
                continue
            seen.add(review.review_id)
            new_ids += 1
            if in_window(review.date, start, end):
                kept.append(review)
            else:
                result.out_of_window += 1

        if malformed / len(items) > MAX_MALFORMED_SHARE:
            raise SourceFormatError(
                f"{malformed}/{len(items)} Play Store reviews on page {page_no} are malformed; "
                "the scraper format may have changed. Use the CSV fallback."
            )
        result.malformed += malformed
        if page_dates:
            page_oldest = min(page_dates)
            oldest = page_oldest if oldest is None else min(oldest, page_oldest)
        log.debug(
            "play_store page %d: %d items, %d new, oldest %s",
            page_no,
            len(items),
            new_ids,
            min(page_dates).isoformat() if page_dates else "-",
        )

        next_value = getattr(next_token, "token", None)
        if page_dates and max(page_dates) < start:
            result.stop_reason = "passed_window_start"
            break
        if new_ids == 0:
            result.stop_reason = "token_loop"  # every ID on the page was already seen
            result.partial = oldest is None or oldest >= start
            break
        if next_value is None:
            result.stop_reason = "end_of_reviews"
            break
        if token_value is not None and next_value == token_value:
            result.stop_reason = "token_loop"  # the token did not advance
            result.partial = oldest is None or oldest >= start
            break

        token, token_value = next_token, next_value
        sleep(cfg.sleep_seconds + rand() * cfg.jitter_seconds)

    result.reviews = sort_newest_first(dedupe_latest(kept))
    log.info(
        "play_store: %d pages, %d fetched, %d kept in window, stop=%s%s",
        result.pages,
        result.fetched,
        result.kept,
        result.stop_reason,
        " (partial)" if result.partial else "",
    )
    return result
