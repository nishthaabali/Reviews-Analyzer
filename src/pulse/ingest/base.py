"""Shared ingestion pieces: the PII boundary helpers, errors, and the per-source result.

Every source module maps its payload to :class:`~pulse.models.RawReview` by reading an explicit
list of fields. Reviewer names, avatars, developer replies and raw source IDs are never read,
so they cannot reach storage or the LLM (architecture.md §4.1, EC-ING-10).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pulse.models import RawReview, Source

log = logging.getLogger(__name__)


class IngestError(RuntimeError):
    """A source failed in a way the caller should handle (fallback or abort)."""


class SourceFormatError(IngestError):
    """The source payload no longer matches the expected shape (EC-ING-04). Never guessed at."""


class InsufficientDataError(IngestError):
    """Too few reviews in the window, even after fallbacks (EC-ING-01, EC-ING-02)."""


def hash_source_id(source: Source, raw_id: str) -> str:
    """sha256 of ``"<source>:<raw id>"``. The raw ID is never stored."""
    raw_id = str(raw_id).strip()
    if not raw_id:
        raise ValueError("cannot hash an empty source id")
    return hashlib.sha256(f"{source}:{raw_id}".encode()).hexdigest()


def to_utc(value: datetime) -> datetime:
    """Normalise to an aware UTC datetime. Naive values are taken as machine-local time,
    which is what ``google-play-scraper`` produces (``datetime.fromtimestamp``)."""
    return value.astimezone(UTC)


def in_window(when: datetime, start: datetime, end: datetime) -> bool:
    """Inclusive start, exclusive end, both UTC (EC-ING-07)."""
    return start <= when < end


@dataclass
class SourceResult:
    """What one source returned for the window, plus how the fetch went."""

    source: Source
    reviews: list[RawReview] = field(default_factory=list)
    fetched: int = 0  # items received before window filtering and dedupe
    pages: int = 0
    duplicate_ids: int = 0  # repeated IDs seen while paginating (EC-ING-05 signal)
    malformed: int = 0  # items skipped because they failed validation
    out_of_window: int = 0
    partial: bool = False  # the fetch stopped before it reached the window start
    stop_reason: str = ""
    error: str | None = None

    @property
    def kept(self) -> int:
        return len(self.reviews)

    def summary(self) -> dict[str, Any]:
        dates = [r.date for r in self.reviews]
        return {
            "source": self.source,
            "fetched": self.fetched,
            "kept": self.kept,
            "pages": self.pages,
            "duplicate_ids": self.duplicate_ids,
            "malformed": self.malformed,
            "out_of_window": self.out_of_window,
            "partial": self.partial,
            "stop_reason": self.stop_reason,
            "error": self.error,
            "oldest": min(dates).isoformat() if dates else None,
            "newest": max(dates).isoformat() if dates else None,
        }


def dedupe_latest(reviews: Iterable[RawReview]) -> list[RawReview]:
    """One review per ``review_id``; the latest ``date`` wins (edited reviews, EC-ING-08).

    Order of first appearance is kept, and on equal dates the first copy is kept.
    """
    best: dict[str, RawReview] = {}
    for review in reviews:
        current = best.get(review.review_id)
        if current is None or review.date > current.date:
            best[review.review_id] = review
    return list(best.values())


def sort_newest_first(reviews: Iterable[RawReview]) -> list[RawReview]:
    return sorted(reviews, key=lambda r: r.date, reverse=True)
