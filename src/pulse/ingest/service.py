"""Ingestion stage: live sources -> fallbacks -> thresholds -> ``data/raw/<run_week>.jsonl``.

Order of sources:

1. Play Store (always) plus App Store (when configured).
2. If fewer than ``ingest.min_reviews`` arrived, the cached raw fetch for the same week is
   merged in (it exists when ``--force`` re-fetches a week), then ``ingest.csv.path``.
3. Fewer than ``ingest.abort_below_reviews`` after that aborts the run and saves nothing
   (EC-ING-01). Below ``ingest.low_sample_reviews`` the report sets ``low_sample`` so the note
   can flag it (EC-ING-02).

An explicit ``csv_path`` replaces the live sources (manual import).
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from pulse.config import Settings
from pulse.ingest.app_store import fetch_app_store
from pulse.ingest.base import (
    InsufficientDataError,
    SourceFormatError,
    SourceResult,
    dedupe_latest,
    sort_newest_first,
)
from pulse.ingest.csv_import import import_csv
from pulse.ingest.play_store import FetchPage, fetch_play_store
from pulse.ingest.raw_cache import RawCache
from pulse.models import RawReview, utcnow
from pulse.weeks import window_bounds_utc

log = logging.getLogger(__name__)

COVERAGE_SLACK = timedelta(days=2)  # eval.md P1 "window coverage"


@dataclass
class IngestReport:
    run_week: str
    window_start: datetime
    window_end: datetime
    reviews: list[RawReview]
    raw_path: Path
    from_cache: bool = False
    sources: list[dict[str, Any]] = field(default_factory=list)
    fallbacks_used: list[str] = field(default_factory=list)
    partial: bool = False
    low_sample: bool = False
    fetched_at: str | None = None

    @property
    def count(self) -> int:
        return len(self.reviews)

    def coverage(self) -> dict[str, Any]:
        if not self.reviews:
            return {"oldest": None, "newest": None, "covers_window": False}
        oldest = min(r.date for r in self.reviews)
        newest = max(r.date for r in self.reviews)
        return {
            "oldest": oldest.isoformat(),
            "newest": newest.isoformat(),
            "covers_window": oldest <= self.window_start + COVERAGE_SLACK
            and newest >= self.window_end - COVERAGE_SLACK,
        }

    def summary(self) -> dict[str, Any]:
        by_source: dict[str, int] = {}
        by_rating = {str(n): 0 for n in range(1, 6)}
        for r in self.reviews:
            by_source[r.source] = by_source.get(r.source, 0) + 1
            by_rating[str(r.rating)] += 1
        return {
            "run_week": self.run_week,
            "window_start_utc": self.window_start.isoformat(),
            "window_end_utc": self.window_end.isoformat(),
            "reviews": self.count,
            "by_source": by_source,
            "by_rating": by_rating,
            **self.coverage(),
            "partial": self.partial,
            "low_sample": self.low_sample,
            "fallbacks_used": self.fallbacks_used,
            "from_cache": self.from_cache,
            "fetched_at": self.fetched_at,
            "sources": self.sources,
            "raw_path": str(self.raw_path),
        }


def _merge(*groups: list[RawReview]) -> list[RawReview]:
    return sort_newest_first(dedupe_latest(r for group in groups for r in group))


def ingest_reviews(
    settings: Settings,
    run_week: str,
    *,
    force: bool = False,
    csv_path: Path | None = None,
    play_fetch: FetchPage | None = None,
    http_client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rand: Callable[[], float] = random.random,
) -> IngestReport:
    """Run the ingestion stage for ``run_week``. Returns the cached result unless ``force``."""
    start, end = window_bounds_utc(run_week, settings.window.weeks)
    cache = RawCache(settings.storage.data_dir / "raw")

    if cache.exists(run_week) and not force and csv_path is None:
        reviews = cache.load(run_week)
        meta = cache.load_meta(run_week)
        log.info("ingest %s: using cached raw fetch (%d reviews)", run_week, len(reviews))
        return IngestReport(
            run_week=run_week,
            window_start=start,
            window_end=end,
            reviews=reviews,
            raw_path=cache.path(run_week),
            from_cache=True,
            sources=meta.get("sources", []),
            fallbacks_used=meta.get("fallbacks_used", []),
            partial=meta.get("partial", False),
            low_sample=meta.get("low_sample", len(reviews) < settings.ingest.low_sample_reviews),
            fetched_at=meta.get("fetched_at"),
        )

    cfg = settings.ingest
    results: list[SourceResult] = []
    fallbacks: list[str] = []
    format_error: SourceFormatError | None = None

    if csv_path is not None:
        results.append(import_csv(csv_path, cfg.csv, start, end))
        reviews = _merge(results[0].reviews)
    else:
        try:
            results.append(
                fetch_play_store(
                    settings.product, cfg, start, end, fetch_page=play_fetch, sleep=sleep, rand=rand
                )
            )
        except SourceFormatError as exc:
            format_error = exc
            log.error("play_store: %s", exc)
            results.append(
                SourceResult(
                    source="play_store", partial=True, stop_reason="format_error", error=str(exc)
                )
            )
        ios = fetch_app_store(
            settings.product, cfg, start, end, client=http_client, sleep=sleep, rand=rand
        )
        if ios is not None:
            results.append(ios)
        reviews = _merge(*(r.reviews for r in results))

        if len(reviews) < cfg.min_reviews:
            log.warning(
                "ingest %s: %d reviews < min_reviews %d; trying fallbacks",
                run_week,
                len(reviews),
                cfg.min_reviews,
            )
            if cache.exists(run_week):
                reviews = _merge(reviews, cache.load(run_week))
                fallbacks.append("cached_raw")
            if len(reviews) < cfg.min_reviews and cfg.csv.path is not None:
                csv_result = import_csv(cfg.csv.path, cfg.csv, start, end)
                results.append(csv_result)
                reviews = _merge(reviews, csv_result.reviews)
                fallbacks.append("csv")

    n = len(reviews)
    if n < cfg.abort_below_reviews:
        if format_error is not None:
            raise format_error
        errors = "; ".join(f"{r.source}: {r.error}" for r in results if r.error) or "none"
        raise InsufficientDataError(
            f"Aborted: insufficient data - {n} reviews in {start:%Y-%m-%d}..{end:%Y-%m-%d} "
            f"(need >= {cfg.abort_below_reviews}). Source errors: {errors}. "
            "Set ingest.csv.path or run `pulse ingest --csv <file>`."
        )
    if n < cfg.min_reviews:
        log.warning("ingest %s: proceeding with %d reviews (below min_reviews)", run_week, n)

    report = IngestReport(
        run_week=run_week,
        window_start=start,
        window_end=end,
        reviews=reviews,
        raw_path=cache.path(run_week),
        sources=[r.summary() for r in results],
        fallbacks_used=fallbacks,
        # The optional iOS feed caps at 10 pages, so only the primary sources count here.
        partial=any(r.partial for r in results if r.source != "app_store"),
        low_sample=n < cfg.low_sample_reviews,
        fetched_at=utcnow().isoformat(),
    )
    summary = report.summary()
    cache.save(run_week, reviews, {k: v for k, v in summary.items() if k != "raw_path"})
    log.info(
        "ingest %s: saved %d reviews to %s (coverage ok: %s)",
        run_week,
        n,
        report.raw_path,
        summary["covers_window"],
    )
    return report
