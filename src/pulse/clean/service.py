"""Cleaning stage: raw reviews -> ``CleanReview`` set in ``data/clean/<run_week>.jsonl`` (§4.2).

Per review, in order:

1. Normalise (HTML unescape, NFC, invisible characters, **emoji removed**, whitespace).
2. Drop empty and emoji-only reviews.
3. Drop reviews with fewer than ``clean.min_words`` words (default 9, i.e. more than 8 kept).
4. Drop non-English reviews: non-Latin script, romanized Hindi, other languages.
5. Redact PII in text and title. Any change sets ``pii_redacted`` (never quote-eligible).

Then exact and near-duplicates are collapsed (newest copy kept) and bursts of identical
copies are flagged as possible spam (EC-PII-12). Finally every kept review is re-scanned and
the stage fails if any PII is still present.

The stage also counts the **collected** reviews (every in-window review, short and star-only
ones included) per IST week and per rating (:func:`collected_by_week`). The CLI saves these
aggregates to the store's ``week_stats`` table, so the dashboard keeps them after the raw file
is purged. No per-review data is kept for excluded reviews.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pulse.clean.language import detect_language
from pulse.clean.normalize import dedupe_key, has_content, normalize_text, word_count
from pulse.clean.pii import redact, scan_pii
from pulse.config import CleanConfig, Settings
from pulse.ingest.raw_cache import JsonlCache, RawCache, identity_field_leaks
from pulse.models import RATING_KEYS, CleanReview, RawReview, Stage, WeekStats, utcnow
from pulse.weeks import analysis_weeks, review_window, week_id_of

if TYPE_CHECKING:
    from pulse.store import PulseStore

log = logging.getLogger(__name__)

DROP_REASONS = (
    "empty",
    "emoji_only",
    "too_short",
    "non_latin_script",
    "hinglish",
    "not_english",
    "duplicate",
)
CLEAN_KEYS = frozenset(CleanReview.model_fields)


class PIILeakError(RuntimeError):
    """A cleaned review still contains PII. This is a bug in the scrub, so the stage stops."""


@dataclass
class CleanResult:
    reviews: list[CleanReview]
    input_count: int
    dropped: Counter[str] = field(default_factory=Counter)
    redacted_kinds: Counter[str] = field(default_factory=Counter)
    emoji_stripped: int = 0
    spam_groups: list[dict[str, Any]] = field(default_factory=list)
    raw_by_rating: dict[str, int] = field(default_factory=dict)

    @property
    def redacted(self) -> int:
        return sum(1 for r in self.reviews if r.pii_redacted)

    def summary(self) -> dict[str, Any]:
        by_rating = {str(n): 0 for n in range(1, 6)}
        for r in self.reviews:
            by_rating[str(r.rating)] += 1
        return {
            "input": self.input_count,
            "kept": len(self.reviews),
            "dropped": {reason: self.dropped.get(reason, 0) for reason in DROP_REASONS},
            "dropped_total": sum(self.dropped.values()),
            "emoji_stripped": self.emoji_stripped,
            "pii_redacted": self.redacted,
            "pii_redacted_by_kind": dict(sorted(self.redacted_kinds.items())),
            "quote_eligible": sum(1 for r in self.reviews if r.quote_eligible),
            "spam_groups": self.spam_groups,
            "by_rating": by_rating,
            # Ratings of every in-window review, star-only and short ones included, so the
            # period header can still use them (EC-ING-09).
            "raw_by_rating": self.raw_by_rating,
        }


def clean_reviews(raw: list[RawReview], run_week: str, cfg: CleanConfig) -> CleanResult:
    """Pure cleaning pipeline (no I/O). ``raw`` is expected newest first."""
    result = CleanResult(reviews=[], input_count=len(raw))
    raw_by_rating = Counter(str(r.rating) for r in raw)
    result.raw_by_rating = {str(n): raw_by_rating.get(str(n), 0) for n in range(1, 6)}

    staged: list[tuple[str, CleanReview]] = []
    for review in raw:
        norm = normalize_text(review.text, remove_emoji=cfg.strip_emoji)
        text = norm.text
        if not has_content(text):
            result.dropped["emoji_only" if norm.had_emoji else "empty"] += 1
            continue
        if word_count(text) < cfg.min_words:
            result.dropped["too_short"] += 1
            continue
        if cfg.english_only:
            verdict = detect_language(text, cfg.language)
            if not verdict.is_english:
                result.dropped[verdict.reason] += 1
                continue

        text_red = redact(text, names=cfg.redact_names)
        title = None
        title_red = None
        if review.title:
            title = normalize_text(review.title, remove_emoji=cfg.strip_emoji).text or None
            if title:
                title_red = redact(title, names=cfg.redact_names)
                title = title_red.text
        redacted = text_red.redacted or bool(title_red and title_red.redacted)
        if redacted:
            result.redacted_kinds.update(
                text_red.kinds() | (title_red.kinds() if title_red else set())
            )
        result.emoji_stripped += norm.had_emoji

        clean = CleanReview(
            **review.model_dump(exclude={"text", "title"}),
            text=text_red.text,
            title=title,
            run_week=run_week,
            pii_redacted=redacted,
            word_count=word_count(text_red.text),
        )
        staged.append((dedupe_key(text), clean))

    # Exact and near-duplicates (EC-PII-12, EC-ING-14): keep the first (newest) copy.
    groups: dict[str, list[CleanReview]] = {}
    for key, clean in staged:
        groups.setdefault(key, []).append(clean)
    for key, copies in groups.items():
        result.reviews.append(copies[0])
        if len(copies) > 1:
            result.dropped["duplicate"] += len(copies) - 1
        if len(copies) >= cfg.spam_duplicate_threshold:
            dates = [c.date for c in copies]
            result.spam_groups.append(
                {
                    "key": key[:12],
                    "copies": len(copies),
                    "ratings": dict(Counter(str(c.rating) for c in copies)),
                    "first_seen": min(dates).isoformat(),
                    "last_seen": max(dates).isoformat(),
                }
            )

    leaks = [
        r.review_id[:12] for r in result.reviews if scan_pii(r.text) or scan_pii(r.title or "")
    ]
    if leaks:
        raise PIILeakError(f"PII still present after scrub in {len(leaks)} reviews: {leaks[:5]}")
    return result


@dataclass
class WeeklyCollected:
    """Collected reviews per week of the window (``weeks``, oldest first) and the number of
    reviews whose date fell outside it (0 for any fetch made by ``pulse ingest``)."""

    weeks: list[WeekStats]
    outside_window: int = 0

    @property
    def total(self) -> int:
        return sum(w.collected for w in self.weeks)

    def summary(self) -> dict[str, Any]:
        return {
            "weeks": len(self.weeks),
            "collected": self.total,
            "outside_window": self.outside_window,
        }


def collected_by_week(raw: Iterable[RawReview], run_week: str, weeks: int) -> WeeklyCollected:
    """Count collected reviews per week (and per rating within each week) over the run's
    window. Every week of the window is present, empty ones with zero counts."""
    spans = analysis_weeks(run_week, weeks)
    counts = {s.week_id: Counter[str]() for s in spans}
    outside = 0
    for review in raw:
        week_id = week_id_of(review.date)
        if week_id not in counts:
            outside += 1
            continue
        counts[week_id][str(review.rating)] += 1
    stats = [
        WeekStats(
            run_week=run_week,
            week_id=s.week_id,
            start_date=s.start_date,
            end_date=s.end_date,
            collected=sum(counts[s.week_id].values()),
            collected_by_rating={k: counts[s.week_id].get(k, 0) for k in RATING_KEYS},
        )
        for s in spans
    ]
    return WeeklyCollected(stats, outside)


@dataclass
class CleanReport:
    run_week: str
    reviews: list[CleanReview]
    path: Path
    meta: dict[str, Any]
    from_cache: bool = False
    weekly: WeeklyCollected | None = None

    def summary(self) -> dict[str, Any]:
        body = {**self.meta, "from_cache": self.from_cache, "clean_path": str(self.path)}
        if self.weekly is not None:
            body["collected_by_week"] = self.weekly.summary()
        return body


def clean_cache(settings: Settings) -> JsonlCache[CleanReview]:
    return JsonlCache(settings.storage.data_dir / "clean", CleanReview)


def run_clean(settings: Settings, run_week: str, *, force: bool = False) -> CleanReport:
    """Clean the raw fetch for ``run_week``. Reuses the saved result unless the raw fetch
    changed or ``force`` is set."""
    raw_cache = RawCache(settings.storage.data_dir / "raw")
    if not raw_cache.exists(run_week):
        raise FileNotFoundError(
            f"No raw fetch for {run_week} at {raw_cache.path(run_week)}; run `pulse ingest` first."
        )
    raw_meta = raw_cache.load_meta(run_week)
    raw = raw_cache.load(run_week)
    weekly = weekly_collected(raw, run_week, settings.window.weeks)
    cache = clean_cache(settings)
    if cache.exists(run_week) and not force:
        meta = cache.load_meta(run_week)
        if meta.get("raw_fetched_at") == raw_meta.get("fetched_at"):
            log.info("clean %s: using saved clean set", run_week)
            return CleanReport(
                run_week, cache.load(run_week), cache.path(run_week), meta, True, weekly
            )
        log.info("clean %s: raw fetch changed since last clean; re-cleaning", run_week)

    result = clean_reviews(raw, run_week, settings.clean)
    cfg = settings.clean
    meta = {
        "run_week": run_week,
        **result.summary(),
        "pii_scan_hits": 0,  # verified in clean_reviews; it raises otherwise
        "config": {
            "min_words": cfg.min_words,
            "strip_emoji": cfg.strip_emoji,
            "english_only": cfg.english_only,
            "redact_names": cfg.redact_names,
        },
        "raw_fetched_at": raw_meta.get("fetched_at"),
        "cleaned_at": utcnow().isoformat(),
    }
    path = cache.save(run_week, result.reviews, meta)
    leaks = identity_field_leaks(path, CLEAN_KEYS)
    if leaks:
        path.unlink(missing_ok=True)
        raise PIILeakError(f"Unexpected fields in clean file: {leaks[:5]}")

    dropped = meta["dropped"]
    log.info(
        "clean %s: %d in -> %d kept | dropped: %s | emoji stripped %d | PII redacted %d %s",
        run_week,
        result.input_count,
        len(result.reviews),
        ", ".join(f"{k}={v}" for k, v in dropped.items() if v) or "none",
        result.emoji_stripped,
        result.redacted,
        meta["pii_redacted_by_kind"],
    )
    for group in result.spam_groups:
        log.warning("clean %s: possible spam burst, %d identical copies", run_week, group["copies"])
    return CleanReport(run_week, result.reviews, path, meta, weekly=weekly)


class BackfillError(RuntimeError):
    """The weekly counts rebuilt from the raw file don't match what the run recorded."""


def backfill_week_stats(store: PulseStore, settings: Settings, run_week: str) -> dict[str, Any]:
    """Rebuild ``week_stats`` for an existing run from ``data/raw/<run_week>.jsonl``.

    For runs cleaned before the clean stage saved weekly counts (W48). The weeks follow the
    window stored on the run, not the current config. Nothing is saved unless the weekly sum
    equals the collected count the run recorded (the clean stage's ``input``, else the raw
    fetch's ``reviews``) and no review falls outside the window. Also copies the configured
    product onto the run if it has none.
    """
    state = store.get_run(run_week)
    if state is None:
        raise BackfillError(f"no run for {run_week}; nothing to backfill")
    days = (state.window_end - state.window_start).days + 1
    weeks = days // 7
    if days % 7 or review_window(run_week, weeks) != (state.window_start, state.window_end):
        raise BackfillError(
            f"run {run_week} has an unexpected window {state.window_start}..{state.window_end}"
        )

    raw_cache = RawCache(settings.storage.data_dir / "raw")
    if not raw_cache.exists(run_week):
        raise FileNotFoundError(
            f"No raw fetch for {run_week} at {raw_cache.path(run_week)} (purged after "
            f"{settings.storage.retention_weeks} weeks?); weekly counts can't be rebuilt."
        )
    raw = raw_cache.load(run_week)
    weekly = collected_by_week(raw, run_week, weeks)

    clean_details = store.stage_details(run_week, Stage.CLEANED) or {}
    if "input" in clean_details:
        expected, source = int(clean_details["input"]), "clean_stage.input"
    elif "reviews" in (raw_meta := raw_cache.load_meta(run_week)):
        expected, source = int(raw_meta["reviews"]), "raw_meta.reviews"
    else:
        expected, source = len(raw), "raw_file.lines"
    if weekly.outside_window:
        raise BackfillError(
            f"{weekly.outside_window} raw reviews of {run_week} fall outside its "
            f"{weeks}-week window; week_stats not written"
        )
    if weekly.total != expected:
        raise BackfillError(
            f"weekly counts add up to {weekly.total}, but {run_week} recorded {expected} "
            f"collected reviews ({source}); week_stats not written"
        )

    store.save_week_stats(run_week, weekly.weeks)
    state = store.set_product(run_week, settings.product.info())
    log.info(
        "backfill %s: week_stats rebuilt for %d weeks, %d collected (matches %s)",
        run_week,
        len(weekly.weeks),
        weekly.total,
        source,
    )
    return {
        "run_week": run_week,
        "weeks": [
            {
                "week_id": w.week_id,
                "start_date": w.start_date.isoformat(),
                "end_date": w.end_date.isoformat(),
                "collected": w.collected,
                "collected_by_rating": w.collected_by_rating,
            }
            for w in weekly.weeks
        ],
        "collected": weekly.total,
        "expected": expected,
        "expected_source": source,
        "product": {
            "name": state.product_name,
            "package": state.product_package,
            "country": state.product_country,
        },
    }


def weekly_collected(raw: list[RawReview], run_week: str, weeks: int) -> WeeklyCollected:
    """:func:`collected_by_week`, warning when reviews fall outside the window (they are left
    out of the weekly counts, so the weekly sum would no longer equal the collected total)."""
    weekly = collected_by_week(raw, run_week, weeks)
    if weekly.outside_window:
        log.warning(
            "clean %s: %d of %d raw reviews fall outside the %d-week window; "
            "they are not counted in any week",
            run_week,
            weekly.outside_window,
            len(raw),
            weeks,
        )
    return weekly
