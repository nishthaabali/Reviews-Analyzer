"""Review filters shared by the analytics and review-list queries (implementation-plan §2.4).

A :class:`ReviewFilter` is validated once, then compiled to a single parameterised SQL
``WHERE`` over the ``review`` table:

* a review must match **every** filter; values within one filter are alternatives;
* ``weeks`` (ISO week ids of the run's window) and ``date_from``/``date_to`` (IST calendar
  dates, inclusive) are mutually exclusive;
* ``themes=OTHER`` matches both ``OTHER`` and ``GENERIC`` (the "Other" bucket, D10).

Week and date bounds are compared as UTC ISO-8601 strings, which is how the store writes every
``review.date`` (always ``+00:00``), so string order equals time order.

Collected and excluded figures (which come from per-week aggregates, not review rows) can
follow the week, date and rating filters only: see :func:`collected_scope`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pulse.analytics.base import OTHER_LABELS, FilterError, RunContext
from pulse.models import OTHER_THEME_ID, Sentiment
from pulse.weeks import IST, RUN_WEEK_PATTERN

THEME_FILTER_PATTERN = r"^(T[1-9]|OTHER)$"

NOT_APPLICABLE = "not_applicable_to_filter"
PARTIAL_WEEKS = "date_range_splits_a_week"


class ReviewFilter(BaseModel):
    """Filters for analytics and review lists. Empty means "everything in the run"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    weeks: tuple[str, ...] = Field(default=(), description="ISO week ids, e.g. 2026-W45.")
    date_from: date | None = Field(default=None, description="First IST day, inclusive.")
    date_to: date | None = Field(default=None, description="Last IST day, inclusive.")
    ratings: tuple[int, ...] = ()
    themes: tuple[str, ...] = Field(default=(), description="T1..T9 or OTHER.")
    sentiments: tuple[Sentiment, ...] = ()

    @field_validator("weeks")
    @classmethod
    def _weeks(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        bad = [w for w in value if not re.match(RUN_WEEK_PATTERN, w)]
        if bad:
            raise ValueError(f"weeks must look like 2026-W45, got {bad}")
        return tuple(sorted(set(value)))

    @field_validator("ratings")
    @classmethod
    def _ratings(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(r not in range(1, 6) for r in value):
            raise ValueError("ratings must be between 1 and 5")
        return tuple(sorted(set(value)))

    @field_validator("themes")
    @classmethod
    def _themes(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        bad = [t for t in value if not re.match(THEME_FILTER_PATTERN, t)]
        if bad:
            raise ValueError(f"themes must be T1..T9 or OTHER, got {bad}")
        return tuple(sorted(set(value)))

    @field_validator("sentiments")
    @classmethod
    def _sentiments(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(value)))

    @model_validator(mode="after")
    def _combination(self) -> ReviewFilter:
        if self.weeks and (self.date_from or self.date_to):
            raise ValueError("use either weeks or date_from/date_to, not both")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must be on or before date_to")
        return self

    @property
    def is_empty(self) -> bool:
        return self == EMPTY_FILTER

    @property
    def by_review_label(self) -> bool:
        """Filters on the LLM's labels, which excluded reviews don't have."""
        return bool(self.themes or self.sentiments)


EMPTY_FILTER = ReviewFilter()


@dataclass(frozen=True)
class CompiledFilter:
    where: str
    params: tuple[object, ...]


def _utc(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat()


def _ist_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=IST)


def check_filter(f: ReviewFilter, run: RunContext) -> None:
    """Raise :class:`FilterError` for values that can't belong to this run."""
    unknown_weeks = [w for w in f.weeks if w not in run.week_ids]
    if unknown_weeks:
        raise FilterError(
            f"weeks {unknown_weeks} are not in the {run.run_week} analysis "
            f"({run.week_ids[0]} .. {run.week_ids[-1]})"
        )
    known = set(run.theme_names) | {OTHER_THEME_ID}
    unknown_themes = [t for t in f.themes if t not in known]
    if unknown_themes:
        raise FilterError(f"themes {unknown_themes} are not in the {run.run_week} analysis")


def compile_filter(f: ReviewFilter, run: RunContext, *, alias: str = "") -> CompiledFilter:
    """``f`` as one ``WHERE`` clause (without the keyword) plus its parameters."""
    check_filter(f, run)
    col = f"{alias}." if alias else ""
    clauses = [f"{col}run_week = ?"]
    params: list[object] = [run.run_week]

    if f.weeks:
        spans = [w for w in run.weeks if w.week_id in f.weeks]
        parts = [f"({col}date >= ? AND {col}date < ?)" for _ in spans]
        clauses.append("(" + " OR ".join(parts) + ")")
        for span in spans:
            params += [_utc(span.start_utc), _utc(span.end_utc)]
    if f.date_from:
        clauses.append(f"{col}date >= ?")
        params.append(_utc(_ist_midnight(f.date_from)))
    if f.date_to:
        clauses.append(f"{col}date < ?")
        params.append(_utc(_ist_midnight(f.date_to + timedelta(days=1))))
    if f.ratings:
        clauses.append(f"{col}rating IN ({','.join('?' * len(f.ratings))})")
        params += list(f.ratings)
    if f.themes:
        labels: list[str] = []
        for t in f.themes:
            labels += list(OTHER_LABELS) if t == OTHER_THEME_ID else [t]
        clauses.append(f"{col}theme_id IN ({','.join('?' * len(labels))})")
        params += labels
    if f.sentiments:
        clauses.append(f"{col}sentiment IN ({','.join('?' * len(f.sentiments))})")
        params += list(f.sentiments)
    return CompiledFilter(" AND ".join(clauses), tuple(params))


@dataclass(frozen=True)
class CollectedScope:
    """Which weekly aggregates the collected/excluded figures may use under a filter.
    ``week_ids`` is ``None`` when they can't be computed, with the reason."""

    week_ids: tuple[str, ...] | None
    ratings: tuple[int, ...]
    reason: str | None = None


def collected_scope(f: ReviewFilter, run: RunContext) -> CollectedScope:
    """Collected reviews are only known per week and rating (``week_stats``), so they follow
    the week, date and rating filters, and only date ranges made of whole weeks."""
    ratings = f.ratings or (1, 2, 3, 4, 5)
    if f.by_review_label:
        return CollectedScope(None, ratings, NOT_APPLICABLE)
    if f.weeks:
        return CollectedScope(f.weeks, ratings)
    if f.date_from or f.date_to:
        lo = f.date_from or run.window_start
        hi = f.date_to or run.window_end
        inside: list[str] = []
        for w in run.weeks:
            if w.end_date < lo or w.start_date > hi:
                continue  # no overlap
            if w.start_date < lo or w.end_date > hi:
                return CollectedScope(None, ratings, PARTIAL_WEEKS)
            inside.append(w.week_id)
        return CollectedScope(tuple(inside), ratings)
    return CollectedScope(run.week_ids, ratings)
