"""Pydantic data contracts shared by every pipeline stage (architecture.md §4, §5).

Two kinds of model live here:

* **Pipeline records** (``RawReview``, ``CleanReview``, ``ThemeStats``, ``RunState``, ``Artifact``)
  are produced by code and persisted.
* **LLM output contracts** (``ThemeSet``, ``ClassificationBatch``, ``QuoteChoice``, ``PulseNote``)
  are sent to Claude as structured-output schemas and validated again in code on return.

Records use ``extra="forbid"``, so a field that is not declared, such as a reviewer
``userName``, cannot be stored by accident.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pulse.weeks import RUN_WEEK_PATTERN

Source = Literal["play_store", "app_store", "csv"]
Sentiment = Literal["positive", "neutral", "negative"]

OTHER_THEME_ID = "OTHER"
"""A specific issue no theme covers. Counts toward the ``Other`` share."""
GENERIC_THEME_ID = "GENERIC"
"""No specific topic, only overall praise or anger. Excluded from themes, ranking, quotes and
the ``Other`` share; still counted in the period header (EC-CLS-09)."""
RESERVED_LABELS: tuple[str, ...] = (OTHER_THEME_ID, GENERIC_THEME_ID)
THEME_ID_PATTERN = r"^T[1-9]$"
ASSIGNABLE_THEME_ID_PATTERN = r"^(T[1-9]|OTHER|GENERIC)$"
SHA256_HEX_PATTERN = r"^[0-9a-f]{64}$"

NOTE_THEMES = 3
NOTE_QUOTES = 3
NOTE_ACTIONS = 3


def utcnow() -> datetime:
    return datetime.now(UTC)


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _LLMContract(BaseModel):
    """Base for schemas Claude fills in. Kept flat and simple so they map onto JSON schema."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Run lifecycle (architecture.md §8)
# ---------------------------------------------------------------------------


class Stage(StrEnum):
    """Completed-stage markers stored per ``run_week``. Order matters: it is the pipeline order."""

    INGESTED = "ingested"
    CLEANED = "cleaned"
    THEMED = "themed"
    CLASSIFIED = "classified"
    WRITTEN = "written"
    VALIDATED = "validated"
    DELIVERED = "delivered"


class RunStatus(StrEnum):
    PENDING = "pending"
    INGESTING = "ingesting"
    CLEANING = "cleaning"
    THEMING = "theming"
    CLASSIFYING = "classifying"
    WRITING = "writing"
    VALIDATING = "validating"
    DELIVERING = "delivering"
    DONE = "done"
    ABORTED = "aborted"
    DELIVERY_FAILED = "delivery_failed"


class RunState(_Record):
    run_week: str = Field(pattern=RUN_WEEK_PATTERN)
    window_start: date
    window_end: date
    status: RunStatus = RunStatus.PENDING
    completed_stages: list[Stage] = Field(default_factory=list)
    started_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    error: str | None = None
    product_name: str | None = None
    product_package: str | None = None
    product_country: str | None = None
    finalized_at: datetime | None = None

    @model_validator(mode="after")
    def _window_order(self) -> RunState:
        if self.window_start > self.window_end:
            raise ValueError("window_start must be on or before window_end")
        return self

    def is_complete(self, stage: Stage) -> bool:
        return stage in self.completed_stages

    def with_stage_complete(self, stage: Stage) -> RunState:
        stages = (
            self.completed_stages
            if stage in self.completed_stages
            else [
                *self.completed_stages,
                stage,
            ]
        )
        return self.model_copy(update={"completed_stages": stages, "updated_at": utcnow()})


class ProductInfo(_Record):
    """The product a run analysed, copied onto the run when it is created (D9)."""

    name: str
    package: str | None = None
    country: str | None = None


RATING_KEYS: tuple[str, ...] = ("1", "2", "3", "4", "5")


class WeekStats(_Record):
    """Collected (in-window, deduped) reviews of one week of a run's window. Aggregates only:
    written by the clean stage so they survive the raw file's retention purge."""

    run_week: str = Field(pattern=RUN_WEEK_PATTERN)
    week_id: str = Field(pattern=RUN_WEEK_PATTERN)
    start_date: date
    end_date: date
    collected: int = Field(ge=0)
    collected_by_rating: dict[str, int]

    @model_validator(mode="after")
    def _consistent(self) -> WeekStats:
        if set(self.collected_by_rating) != set(RATING_KEYS):
            raise ValueError(f"collected_by_rating needs exactly the keys {RATING_KEYS}")
        if any(v < 0 for v in self.collected_by_rating.values()):
            raise ValueError("collected_by_rating counts must be >= 0")
        if sum(self.collected_by_rating.values()) != self.collected:
            raise ValueError("collected_by_rating must add up to collected")
        if self.start_date > self.end_date:
            raise ValueError("start_date must be on or before end_date")
        return self


AppendState = Literal["none", "pending", "appended"]


class Artifact(_Record):
    """What delivery did for one week, so a re-run never duplicates it.

    ``doc_id`` is the master Doc the week's section went to. ``doc_append_state`` is
    ``pending`` while an append is in flight and ``appended`` once it succeeded; a week left
    ``pending`` (crash mid-call) is never appended again automatically.
    """

    run_week: str = Field(pattern=RUN_WEEK_PATTERN)
    doc_id: str | None = None
    doc_url: str | None = None
    doc_append_state: AppendState = "none"
    appended_at: datetime | None = None
    note_hash: str | None = Field(
        default=None, description="Fingerprint of the note in the appended section."
    )
    draft_id: str | None = None
    superseded_draft_ids: list[str] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utcnow)


class MasterDoc(_Record):
    """The single Google Doc every week is appended to."""

    doc_id: str = Field(min_length=10)
    doc_url: str
    created_at: datetime = Field(default_factory=utcnow)


# ---------------------------------------------------------------------------
# Reviews (architecture.md §4.1, §4.2)
# ---------------------------------------------------------------------------


class RawReview(_Record):
    """A public review normalised at the ingestion boundary.

    Only these fields are ever read from a source. Reviewer names, avatars and raw source IDs
    are never mapped. ``review_id`` is the sha256 of the source ID.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: Source
    review_id: str = Field(pattern=SHA256_HEX_PATTERN)
    rating: int = Field(ge=1, le=5)
    title: str | None = None
    text: str
    date: datetime
    app_version: str | None = None
    thumbs_up: int = Field(default=0, ge=0)


class CleanReview(RawReview):
    """A normalised, de-duplicated, PII-scrubbed review for one run week."""

    run_week: str = Field(pattern=RUN_WEEK_PATTERN)
    pii_redacted: bool = False
    word_count: int = Field(ge=0)

    @property
    def quote_eligible(self) -> bool:
        """Redacted reviews may be counted but never quoted (a quote must be unaltered text)."""
        return not self.pii_redacted


# ---------------------------------------------------------------------------
# Themes & classification (architecture.md §4.3, §4.4) - LLM contracts
# ---------------------------------------------------------------------------


class Theme(_LLMContract):
    id: str = Field(pattern=THEME_ID_PATTERN, description="Stable id: T1, T2, ...")
    name: str = Field(min_length=2, max_length=60, description="Short label, at most ~5 words.")
    description: str = Field(
        min_length=10,
        max_length=500,
        description="One-sentence definition precise enough to classify a review against, "
        "ending with 'Includes: ... Excludes: ...'.",
    )
    keywords: list[str] = Field(default_factory=list, max_length=10)


RESERVED_THEME_NAMES = frozenset({"other", "generic"})


def theme_set_errors(themes: list[Theme]) -> list[str]:
    """Uniqueness and reserved-name rules shared by ``ThemeSet`` and the merge checks."""
    errors: list[str] = []
    ids = [t.id for t in themes]
    names = [t.name.strip().casefold() for t in themes]
    if len(set(ids)) != len(ids):
        errors.append(f"theme ids must be unique, got {ids}")
    if len(set(names)) != len(names):
        errors.append("theme names must be unique")
    if RESERVED_THEME_NAMES & set(names):
        errors.append(
            "do not return an 'Other' or 'Generic' theme; those reviews map to the reserved "
            "labels OTHER and GENERIC"
        )
    return errors


class ThemeSet(_LLMContract):
    themes: list[Theme] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def _unique_and_not_reserved(self) -> ThemeSet:
        errors = theme_set_errors(self.themes)
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def ids(self) -> set[str]:
        return {t.id for t in self.themes}

    def by_id(self) -> dict[str, Theme]:
        return {t.id: t for t in self.themes}


class ClusterProfile(_LLMContract):
    """What one k-means cluster is about, from its top terms and the reviews nearest its centre.

    The cluster id, size and examples are known to code; the model only describes them.
    """

    topic: str = Field(
        min_length=2, max_length=60, description="At most 5 words, e.g. 'Withdrawal delays'."
    )
    kind: Literal["specific", "generic"] = Field(
        description="specific: most examples name a concrete feature, process or problem. "
        "generic: mostly overall praise or anger with no specific topic."
    )
    issue: str = Field(
        min_length=5, max_length=300, description="One sentence on what these users say."
    )
    owner_team: str = Field(
        max_length=40, description="Team that would act on it, e.g. Trading, Payments, None."
    )
    mixed: bool = Field(description="True if the examples clearly span several topics.")


class ClusterLabel(_LLMContract):
    cluster: int = Field(ge=0)
    label: str = Field(
        pattern=ASSIGNABLE_THEME_ID_PATTERN, description="A theme id, GENERIC or OTHER."
    )


class ThemeSynthesis(_LLMContract):
    """Merge-call output: <= 5 themes plus a map that sends every cluster to exactly one label.

    Only shape is enforced here. Count, uniqueness, map completeness and the coverage guard are
    code checks (``pulse.analysis.themes``), so a reply that breaks them can still be repaired
    or salvaged instead of being thrown away.
    """

    themes: list[Theme] = Field(min_length=1, description="At most 5 themes.")
    cluster_map: list[ClusterLabel]

    def theme_set(self) -> ThemeSet:
        return ThemeSet(themes=self.themes)

    def mapping(self) -> dict[int, str]:
        out: dict[int, str] = {}
        for item in self.cluster_map:
            out.setdefault(item.cluster, item.label)
        return out


class Classification(_LLMContract):
    idx: int = Field(ge=0, description="The index the review was sent with.")
    theme_id: str = Field(
        pattern=ASSIGNABLE_THEME_ID_PATTERN, description="A theme id, OTHER or GENERIC."
    )
    sentiment: Sentiment
    confidence: float = Field(ge=0.0, le=1.0)


class ClassificationBatch(_LLMContract):
    items: list[Classification]


class ClassificationRows(_LLMContract):
    """Compact classification output: one ``idx|label|sentiment|confidence`` string per review,
    e.g. ``"12|T3|neg|0.9"``. About a third of the tokens of :class:`ClassificationBatch`.

    Rows are deliberately unconstrained strings: code parses each one, so a single malformed
    row only re-requests that review instead of failing the whole batch.
    """

    rows: list[str] = Field(
        description="One row per review: idx|label|sentiment|confidence, where label is a "
        "theme id, OTHER or GENERIC; sentiment is pos, neu or neg; confidence is 0 to 1. "
        'Example: "12|T3|neg|0.9".'
    )


class ReviewLabel(_Record):
    """A review's stored theme assignment and sentiment (P4 output, P5 input)."""

    review_id: str = Field(pattern=SHA256_HEX_PATTERN)
    theme_id: str = Field(pattern=ASSIGNABLE_THEME_ID_PATTERN)
    sentiment: Sentiment
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# Aggregation & quotes (architecture.md §4.5, §4.6)
# ---------------------------------------------------------------------------


class ThemeStats(_Record):
    theme_id: str = Field(pattern=ASSIGNABLE_THEME_ID_PATTERN)
    name: str
    count: int = Field(ge=0)
    share: float = Field(ge=0.0, le=1.0)
    avg_rating: float | None = Field(default=None, ge=1.0, le=5.0)
    neg_share: float = Field(ge=0.0, le=1.0)
    wow_delta: float | None = Field(
        default=None, description="Change in share vs. the previous run (None if no history)."
    )
    rank_score: float = Field(ge=0.0)


class QuoteChoice(_LLMContract):
    """The quote selector names a candidate and one of its numbered sentences, never text.
    Code extracts the sentence, so the published quote is always the user's own words."""

    candidate: int = Field(ge=0, description="The candidate number shown in the input.")
    sentence_index: int = Field(ge=0, description="The number of the sentence to quote.")


class Quote(_Record):
    theme_id: str = Field(pattern=THEME_ID_PATTERN)
    text: str = Field(min_length=1)
    rating: int = Field(ge=1, le=5)
    review_id: str = Field(
        pattern=SHA256_HEX_PATTERN,
        repr=False,
        description="Internal audit trail only. Never rendered or published.",
    )


# ---------------------------------------------------------------------------
# The note (architecture.md §4.7)
# ---------------------------------------------------------------------------


class ThemeSummary(_Record):
    theme_id: str = Field(pattern=THEME_ID_PATTERN)
    name: str
    share: float = Field(ge=0.0, le=1.0)
    insight: str = Field(description="One line: what users are saying and how badly it hurts.")


class ActionIdea(_Record):
    theme_id: str = Field(pattern=THEME_ID_PATTERN, description="Top theme this action targets.")
    owner_team: str = Field(description="e.g. Payments, Platform, Onboarding, Support.")
    action: str = Field(description="What to do - concrete and testable.")
    rationale: str = Field(description="Why - the evidence from this week's reviews.")


class ThemeInsight(_LLMContract):
    theme_id: str = Field(pattern=THEME_ID_PATTERN)
    insight: str = Field(description="One line: what users report and how much it hurts.")


class NoteDraft(_LLMContract):
    """What the writer LLM produces. Everything else in the note (title, period, theme names,
    shares, quotes) is filled in by code, so the model can't alter quotes or statistics."""

    summary_line: str = Field(description="One sentence on overall health this period.")
    insights: list[ThemeInsight] = Field(description="One per top theme, in the given order.")
    actions: list[ActionIdea] = Field(description="One per top theme, in the given order.")


class PulseNote(_Record):
    """The one-page note. Normally 3 themes, 3 quotes and 3 actions; fewer only when the week
    has fewer themes (EC-THM-02) or a theme has no shareable quote (EC-QTE-03), which
    ``missing_quote_themes`` records explicitly. The validator enforces the exact counts."""

    title: str
    period: str
    summary_line: str
    top_themes: list[ThemeSummary] = Field(min_length=1, max_length=NOTE_THEMES)
    quotes: list[Quote] = Field(max_length=NOTE_QUOTES)
    actions: list[ActionIdea] = Field(min_length=1, max_length=NOTE_ACTIONS)
    missing_quote_themes: list[str] = Field(
        default_factory=list, description="Top themes with no shareable quote this week."
    )

    @field_validator("title", "period", "summary_line")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()

    @model_validator(mode="after")
    def _one_action_and_quote_per_theme(self) -> PulseNote:
        if len(self.actions) != len(self.top_themes):
            raise ValueError("actions: need exactly one action per top theme")
        if len(self.quotes) + len(self.missing_quote_themes) != len(self.top_themes):
            raise ValueError("quotes: need one quote per top theme, or a missing-quote reason")
        return self
