"""Retention purge: drop review text older than ``storage.retention_weeks`` (EC-SEC-05).

The unit of retention is the run week. A week whose Monday is more than ``retention_weeks``
weeks before the reference week (normally the current one) is expired, and for it:

* its cleaned reviews are deleted from the ``review`` table;
* its ``data/raw/<week>.jsonl`` and ``data/clean/<week>.jsonl`` caches (and ``.meta.json``
  sidecars) are deleted, as are the files derived from review text: the embedding cache
  ``data/embeddings/<week>.npy`` and the label spot-check ``data/runs/<week>.spotcheck.csv``;
* its ``ingested`` and ``cleaned`` markers are cleared, so the week cannot be "resumed" on
  top of data that no longer exists. A **finalised** week keeps its markers (and their
  summaries, e.g. the run's exclusion reasons): it never runs those stages again anyway.

Aggregates are kept: run rows, theme definitions and stats, the published note and its
quotes, and artifact IDs. They hold no reviewer data and are needed for week-over-week
deltas and idempotent delivery.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from pulse.models import Stage
from pulse.store.db import PulseStore
from pulse.weeks import RUN_WEEK_PATTERN, week_monday

log = logging.getLogger(__name__)

CACHE_DIRS = ("raw", "clean", "embeddings", "runs")
# Run summaries (data/runs/<week>.json) are aggregates and are kept.
_CACHE_SUFFIXES = (".jsonl", ".meta.json", ".npy", ".spotcheck.csv")


@dataclass
class PurgeReport:
    reference_week: str
    cutoff_monday: str
    expired_weeks: list[str] = field(default_factory=list)
    reviews_deleted: int = 0
    files_deleted: list[str] = field(default_factory=list)
    dry_run: bool = False

    def summary(self) -> dict[str, Any]:
        return {
            "reference_week": self.reference_week,
            "cutoff_monday": self.cutoff_monday,
            "expired_weeks": self.expired_weeks,
            "reviews_deleted": self.reviews_deleted,
            "files_deleted": len(self.files_deleted),
            "dry_run": self.dry_run,
        }


def is_expired(run_week: str, reference_week: str, retention_weeks: int) -> bool:
    cutoff = week_monday(reference_week) - timedelta(weeks=retention_weeks)
    return week_monday(run_week) < cutoff


# Stages whose outputs are the purged review data. Re-running an expired week starts at
# ingestion again, which invalidates everything downstream; later markers stay as history.
DATA_STAGES = (Stage.INGESTED, Stage.CLEANED)
_WEEK_RE = re.compile(RUN_WEEK_PATTERN)


def _cache_weeks(data_dir: Path) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    for sub in CACHE_DIRS:
        folder = data_dir / sub
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if not path.is_file() or not path.name.endswith(_CACHE_SUFFIXES):
                continue
            stem = path.name.split(".", 1)[0]
            if _WEEK_RE.match(stem):
                found.setdefault(stem, []).append(path)
    return found


def purge_expired(
    store: PulseStore,
    data_dir: Path,
    *,
    reference_week: str,
    retention_weeks: int,
    dry_run: bool = False,
) -> PurgeReport:
    """Delete review data for weeks older than the retention window. Idempotent."""
    cutoff = week_monday(reference_week) - timedelta(weeks=retention_weeks)
    report = PurgeReport(reference_week, cutoff.isoformat(), dry_run=dry_run)

    caches = _cache_weeks(data_dir)
    weeks = sorted(set(store.review_weeks()) | set(caches))
    for week in weeks:
        try:
            expired = is_expired(week, reference_week, retention_weeks)
        except ValueError:  # e.g. 2026-W53 in a 52-week year: not a real week, leave it
            continue
        if not expired:
            continue
        report.expired_weeks.append(week)
        files = caches.get(week, [])
        if dry_run:
            report.reviews_deleted += store.count_reviews(week)
            report.files_deleted.extend(str(p) for p in files)
            continue
        report.reviews_deleted += store.delete_reviews(week)
        if store.get_run(week) is not None and not store.is_finalized(week):
            store.clear_stages(week, DATA_STAGES)
        for path in files:
            path.unlink(missing_ok=True)
            report.files_deleted.append(str(path))

    if report.expired_weeks:
        log.info(
            "retention: %s %d reviews and %d cache files for %s (cutoff %s)",
            "would delete" if dry_run else "deleted",
            report.reviews_deleted,
            len(report.files_deleted),
            ", ".join(report.expired_weeks),
            report.cutoff_monday,
        )
    return report
