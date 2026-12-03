"""Typed results of the analytics service. The API (P13) serialises these as they are.

Conventions (implementation-plan §2.2): counts are integers; shares are fractions 0..1 of
the processed reviews under the same filter (``denominator: "processed_reviews"``); averages
and shares are ``null`` when there is nothing to divide by, and the reason is given in
``availability`` (field name -> reason). Nothing is interpolated.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Availability = dict[str, str]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ThemeCount(_Out):
    theme_id: str = Field(description="T1..T5, or OTHER for the Other bucket (OTHER+GENERIC).")
    name: str
    count: int
    share: float | None
    is_other: bool = False
    note_rank: int | None = Field(default=None, description="1-3 if the note features it.")


class WeekVolume(_Out):
    week_id: str
    start_date: date
    end_date: date
    processed: int
    collected: int | None
    excluded: int | None


class Analytics(_Out):
    """Review Analytics (and, unfiltered, the Overview's key metrics)."""

    run_week: str
    filter: dict
    denominator: Literal["processed_reviews"] = "processed_reviews"
    processed: int
    rated_count: int
    avg_rating: float | None
    collected: int | None
    excluded: int | None
    collected_avg_rating: float | None
    rating_distribution: dict[str, int]
    sentiment_distribution: dict[str, int]
    theme_distribution: list[ThemeCount]
    other_breakdown: dict[str, int] = Field(description="OTHER (specific) and GENERIC counts.")
    weekly_volume: list[WeekVolume]
    exclusion_reasons: dict[str, int] | None = Field(
        description="Whole-run totals by reason (D11); only without filters."
    )
    availability: Availability = Field(default_factory=dict)


class ThemeChange(_Out):
    theme_id: str
    name: str
    is_other: bool = False
    count: int
    share: float | None
    previous_count: int | None
    previous_share: float | None
    share_change: float | None = Field(
        description="Change in share vs the week before, as a fraction (0.05 = 5 points)."
    )
    significant: bool | None = Field(
        description="True/false when the sample guards pass; null otherwise (see reason)."
    )
    reason: str | None = None


class WeekRow(_Out):
    """One row of the Weekly Trends table (§2.5)."""

    week_id: str
    start_date: date
    end_date: date
    collected: int | None
    processed: int
    excluded: int | None
    rated_count: int
    avg_rating: float | None
    collected_avg_rating: float | None
    sentiment: dict[str, int]
    top_theme: ThemeCount | None = Field(description="The named theme with most reviews.")
    other: ThemeCount
    themes: list[ThemeChange]
    availability: Availability = Field(default_factory=dict)


class WeekOverWeek(_Out):
    week_id: str
    previous_week_id: str
    changes: list[ThemeChange]


class WeeklyTrends(_Out):
    run_week: str
    weeks: list[WeekRow]
    wow: WeekOverWeek | None
    thresholds: dict[str, int | float]


class WeekDetail(_Out):
    week: WeekRow
    analytics: Analytics


class ReviewOut(_Out):
    review_id: str
    source: str
    rating: int
    title: str | None
    text: str
    date: datetime
    week_id: str
    app_version: str | None
    thumbs_up: int
    theme_id: str | None
    theme_name: str | None
    sentiment: str | None
    pii_redacted: bool


class ReviewPage(_Out):
    items: list[ReviewOut]
    page: int
    page_size: int
    total: int
    total_pages: int
    sort: str


class ThemeInfo(_Out):
    theme_id: str
    name: str
    is_other: bool = False
    summary: str | None
    includes: list[str]
    excludes: list[str]
    keywords: list[str]
    count: int
    share: float | None
    avg_rating: float | None
    neg_share: float | None
    note_rank: int | None
    availability: Availability = Field(default_factory=dict)


class ThemeWeek(_Out):
    week_id: str
    count: int
    share: float | None = Field(description="Of the week's processed reviews.")


class ThemeDetail(_Out):
    theme: ThemeInfo
    sentiment: dict[str, int]
    rating_distribution: dict[str, int]
    weekly: list[ThemeWeek]
    other_breakdown: dict[str, int] | None
    positive_examples: list[ReviewOut]
    negative_examples: list[ReviewOut]


class FeaturedReview(_Out):
    kind: Literal["best", "worst"]
    position: int
    selection_reason: str | None
    review: ReviewOut


class ActionEvidence(_Out):
    theme_id: str
    theme_name: str | None
    count: int
    share: float | None
    neg_share: float | None
    avg_rating: float | None
    quote: dict | None = Field(description="The note's quote for the theme: text and rating.")
    example_review_ids: list[str]


class ActionPoint(_Out):
    position: int
    theme_id: str | None
    owner_team: str | None
    title: str
    description: str | None
    evidence: ActionEvidence | None
