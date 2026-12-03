"""Label every clean review with one theme (or ``OTHER`` / ``GENERIC``) plus a sentiment
(architecture.md §4.4).

* Batches of up to ``classify_batch_size`` reviews, packed so each request (reply allowance
  and room for one repair turn included) stays under ``request_token_budget``.
* The system prompt plus the theme definitions form a static prefix, identical for every
  batch, so Groq's prompt cache reuses it.
* The reply is compact: one ``idx|label|sentiment|confidence`` row per review
  (:class:`ClassificationRows`), about a third of the tokens of named JSON fields.
* Every row is parsed and checked in code: well-formed, known ``idx``, first answer wins for
  duplicates (EC-CLS-01), the label must be a current theme or a reserved label (EC-CLS-02).
  A bad row only re-requests that one review.
* Missing or invalid items are re-requested once in smaller batches. Truncated replies are
  split and retried (EC-CLS-06). A refused batch is split until the offending review is
  isolated, and the rest are labelled normally (EC-CLS-07).
* A review still unlabelled after that gets its **cluster's mapped label** with
  ``confidence=None``, never a blanket ``OTHER``.
* ``save`` is called after every batch, so a run stopped by Groq's daily cap
  (``LLMTransientError``) resumes with only the unlabelled reviews.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from pulse.analysis.budget import clip_words, ensure_fits, input_tokens, user
from pulse.config import Settings
from pulse.llm import (
    LLMClient,
    LLMOutputError,
    LLMRefusalError,
    LLMTruncatedError,
    load_prompt,
    wrap_untrusted,
)
from pulse.models import (
    OTHER_THEME_ID,
    RESERVED_LABELS,
    Classification,
    ClassificationRows,
    CleanReview,
    ReviewLabel,
    Sentiment,
    ThemeSet,
)

log = logging.getLogger(__name__)

MAX_REVIEW_WORDS = 200  # a label needs the gist; very long reviews are clipped in the request
ITEM_REPLY_TOKENS = 12  # one "12|T3|neg|0.9" row, quotes and comma included
REPAIR_BASE_TOKENS = 200

SaveLabels = Callable[[list[ReviewLabel]], None]

_ROW_RE = re.compile(
    r"^\s*(\d+)\s*\|\s*([A-Za-z0-9_]+)\s*\|\s*(pos|neu|neg)[a-z]*\s*\|"
    r"\s*([01](?:\.\d+)?|\.\d+)\s*$",
    re.IGNORECASE,
)
_SENTIMENT: dict[str, Sentiment] = {"pos": "positive", "neu": "neutral", "neg": "negative"}


def parse_row(row: str) -> Classification | None:
    """``"12|T3|neg|0.9"`` -> :class:`Classification`; ``None`` if malformed."""
    m = _ROW_RE.match(row)
    if m is None:
        return None
    idx, label, sentiment, confidence = m.groups()
    try:
        return Classification(
            idx=int(idx),
            theme_id=label.upper(),
            sentiment=_SENTIMENT[sentiment[:3].lower()],
            confidence=float(confidence),
        )
    except ValueError:  # e.g. confidence 1.5 or an id outside the label pattern
        return None


def classify_system(themes: ThemeSet) -> list[dict[str, Any]]:
    """Static prefix: prompt + theme definitions. No run ids or dates, so it caches."""
    lines = [f"- `{t.id}` **{t.name}**: {t.description}" for t in themes.themes]
    lines += [
        "- `OTHER`: a specific issue none of the themes above covers.",
        "- `GENERIC`: overall praise or anger with no specific topic.",
    ]
    return LLMClient.system_blocks(load_prompt("classify").text, "## Labels\n" + "\n".join(lines))


def review_block(idx: int, review: CleanReview) -> str:
    return wrap_untrusted(
        "review", clip_words(review.text, MAX_REVIEW_WORDS), idx=idx, rating=review.rating
    )


def batch_message(reviews: Sequence[CleanReview]) -> str:
    body = "\n".join(review_block(i, r) for i, r in enumerate(reviews))
    return f"<reviews>\n{body}\n</reviews>"


def _headroom(n_items: int) -> int:
    """Room for one repair turn, which appends the previous reply to the conversation."""
    return REPAIR_BASE_TOKENS + n_items * ITEM_REPLY_TOKENS


def pack_batches(
    reviews: Sequence[CleanReview],
    system: Any,
    *,
    max_size: int,
    max_tokens: int,
    budget: int,
) -> list[list[CleanReview]]:
    """Greedy packing: up to ``max_size`` reviews per batch while the request fits."""
    batches: list[list[CleanReview]] = []
    current: list[CleanReview] = []
    for review in reviews:
        candidate = [*current, review]
        size = input_tokens(system, user(batch_message(candidate)), ClassificationRows)
        fits = size + max_tokens + _headroom(len(candidate)) <= budget
        if current and (len(candidate) > max_size or not fits):
            batches.append(current)
            current = [review]
        else:
            current = candidate
    if current:
        batches.append(current)
    return batches


def sentiment_from_rating(rating: int) -> Sentiment:
    return "negative" if rating <= 2 else "neutral" if rating == 3 else "positive"


@dataclass
class ClassifyReport:
    requested: int = 0
    labeled_by_llm: int = 0
    fallback: int = 0
    refused: int = 0
    calls: int = 0
    retried: int = 0
    splits: int = 0

    def summary(self) -> dict[str, int]:
        return asdict(self)

    def add(self, other: ClassifyReport) -> None:
        for key, value in asdict(other).items():
            setattr(self, key, getattr(self, key) + value)


@dataclass
class _BatchResult:
    labels: list[ReviewLabel]
    failed: list[CleanReview]
    refused: list[CleanReview]


class Classifier:
    """Labels reviews against one fixed theme set."""

    def __init__(
        self,
        client: LLMClient,
        themes: ThemeSet,
        settings: Settings,
        *,
        cluster_of: Mapping[str, int],
        cluster_map: Mapping[int, str],
    ) -> None:
        self.client = client
        self.themes = themes
        self.allowed = themes.ids() | set(RESERVED_LABELS)
        self.cluster_of = cluster_of
        self.cluster_map = cluster_map
        a = settings.analysis
        self.batch_size = a.classify_batch_size
        self.max_tokens = a.max_tokens.classify
        self.budget = a.request_token_budget
        self.system = classify_system(themes)

    # -- public -------------------------------------------------------------

    def run(self, reviews: Sequence[CleanReview], save: SaveLabels) -> ClassifyReport:
        report = ClassifyReport(requested=len(reviews))
        retry: list[CleanReview] = []
        refused: list[CleanReview] = []

        for batch in self._pack(reviews, self.batch_size):
            result = self._run_batch(batch, report)
            self._save(result.labels, save, report)
            retry += result.failed
            refused += result.refused

        unresolved: list[CleanReview] = []
        if retry:  # EC-CLS-01/02: one more try, in smaller batches
            report.retried += len(retry)
            log.info("classify: re-requesting %d missing or invalid reviews", len(retry))
            for batch in self._pack(retry, max(5, self.batch_size // 2)):
                result = self._run_batch(batch, report)
                self._save(result.labels, save, report)
                unresolved += result.failed
                refused += result.refused

        leftovers = unresolved + refused
        if leftovers:
            fallback = [self.fallback_label(r) for r in leftovers]
            save(fallback)
            report.fallback += len(fallback)
            report.refused += len(refused)
            log.warning(
                "classify: %d reviews got their cluster's label (%d refused)",
                len(fallback),
                len(refused),
            )
        return report

    def fallback_label(self, review: CleanReview) -> ReviewLabel:
        cluster = self.cluster_of.get(review.review_id)
        label = self.cluster_map.get(cluster, OTHER_THEME_ID) if cluster is not None else None
        if label not in self.allowed:
            label = OTHER_THEME_ID
        return ReviewLabel(
            review_id=review.review_id,
            theme_id=label,
            sentiment=sentiment_from_rating(review.rating),
            confidence=None,
        )

    # -- internals ----------------------------------------------------------

    def _pack(self, reviews: Sequence[CleanReview], size: int) -> list[list[CleanReview]]:
        return pack_batches(
            reviews, self.system, max_size=size, max_tokens=self.max_tokens, budget=self.budget
        )

    @staticmethod
    def _save(labels: list[ReviewLabel], save: SaveLabels, report: ClassifyReport) -> None:
        if labels:
            save(labels)
            report.labeled_by_llm += len(labels)

    def _run_batch(self, batch: list[CleanReview], report: ClassifyReport) -> _BatchResult:
        messages = user(batch_message(batch))
        ensure_fits(
            self.system,
            messages,
            ClassificationRows,
            max_tokens=self.max_tokens,
            budget=self.budget,
        )
        try:
            report.calls += 1
            out = self.client.structured(
                stage="classify",
                output_model=ClassificationRows,
                system=self.system,
                messages=messages,
                max_tokens=self.max_tokens,
            ).output
        except LLMTruncatedError:  # EC-CLS-06: never parse partial output; go smaller
            return self._split(batch, report, refused=False)
        except LLMRefusalError:  # EC-CLS-07: isolate the review that triggers it
            if len(batch) == 1:
                log.warning("classify: a review was refused; it gets its cluster's label")
                return _BatchResult([], [], list(batch))
            return self._split(batch, report, refused=True)
        except LLMOutputError as exc:
            log.warning("classify: batch of %d failed validation: %s", len(batch), exc.errors[:3])
            return _BatchResult([], list(batch), [])

        labels: dict[int, ReviewLabel] = {}
        invalid: set[int] = set()
        for row in out.rows:
            item = parse_row(row)
            if item is None:
                continue  # malformed row: that review counts as missing and is re-requested
            if not 0 <= item.idx < len(batch) or item.idx in labels or item.idx in invalid:
                continue  # unknown idx, or a duplicate: the first answer wins
            if item.theme_id not in self.allowed:
                invalid.add(item.idx)
                continue
            labels[item.idx] = ReviewLabel(
                review_id=batch[item.idx].review_id,
                theme_id=item.theme_id,
                sentiment=item.sentiment,
                confidence=item.confidence,
            )
        failed = [r for i, r in enumerate(batch) if i not in labels]
        if failed:
            log.info(
                "classify: %d of %d items missing or invalid in batch", len(failed), len(batch)
            )
        return _BatchResult(list(labels.values()), failed, [])

    def _split(
        self, batch: list[CleanReview], report: ClassifyReport, *, refused: bool
    ) -> _BatchResult:
        if len(batch) == 1:
            return _BatchResult([], list(batch), [])
        report.splits += 1
        mid = len(batch) // 2
        left = self._run_batch(batch[:mid], report)
        right = self._run_batch(batch[mid:], report)
        log.info(
            "classify: split a %s batch of %d", "refused" if refused else "truncated", len(batch)
        )
        return _BatchResult(
            left.labels + right.labels, left.failed + right.failed, left.refused + right.refused
        )
