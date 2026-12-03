"""Response models of the dashboard API. The analytics service's own models
(:mod:`pulse.analytics.models`) are reused as they are; this module adds the envelope and the
API-only shapes (analysis info, key metrics, report status, overview, health)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from pulse.analytics.models import (
    ActionPoint,
    Analytics,
    FeaturedReview,
    ThemeInfo,
    WeeklyTrends,
)

T = TypeVar("T")


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- envelope


class Meta(_Out):
    request_id: str
    generated_at: datetime
    timezone: Literal["Asia/Kolkata"] = "Asia/Kolkata"
    api_version: str = "v1"
    run_week: str | None = None


class PageMeta(Meta):
    page: int
    page_size: int
    total: int
    total_pages: int
    sort: str | None = None
    filter: dict[str, Any] | None = None


class Envelope(_Out, Generic[T]):
    data: T
    meta: Meta


class PageEnvelope(_Out, Generic[T]):
    data: list[T]
    meta: PageMeta


class ErrorBody(_Out):
    code: str = Field(description="Stable machine-readable code, e.g. not_found, bad_filter.")
    message: str
    details: Any | None = None
    request_id: str


class ErrorEnvelope(_Out):
    error: ErrorBody


# --------------------------------------------------------------------------- system


class Health(_Out):
    status: Literal["ok"] = "ok"
    version: str


class Readiness(_Out):
    status: Literal["ready", "not_ready"]
    database: Literal["ok", "unavailable", "outdated"]
    schema_version: int | None
    finalized_runs: int
    latest: str | None


# --------------------------------------------------------------------------- analyses


class Product(_Out):
    name: str | None
    package: str | None
    country: str | None


class Window(_Out):
    start: date = Field(description="First IST day of the window (a Monday).")
    end: date = Field(description="Last IST day of the window (a Sunday).")
    weeks: int


class WeekSpan(_Out):
    week_id: str
    start_date: date
    end_date: date


class KeyMetrics(_Out):
    collected: int | None
    processed: int
    excluded: int | None
    rated_count: int
    avg_rating: float | None = Field(description="Processed reviews only.")
    collected_avg_rating: float | None = Field(description="Every collected review (D6).")
    other_share: float | None = Field(description="Share of the Other bucket (D10).")
    availability: dict[str, str] = Field(default_factory=dict)


class AnalysisInfo(_Out):
    run_week: str = Field(description="The analysis ID, e.g. 2026-W48.")
    status: str = Field(description="The pipeline run's status (done once delivered).")
    finalized_at: datetime
    product: Product
    window: Window
    weeks: list[WeekSpan]
    key_metrics: KeyMetrics


# --------------------------------------------------------------------------- report

DocStatus = Literal["not_requested", "pending", "generated", "failed", "unknown"]
EmailStatus = Literal["not_requested", "pending", "drafted", "failed", "unknown"]


class NoteInfo(_Out):
    title: str
    period: str
    summary_line: str
    word_count: int
    created_at: datetime
    themes: list[str]


class DocReport(_Out):
    status: DocStatus
    url: str | None
    appended_at: datetime | None


class EmailReport(_Out):
    status: EmailStatus
    draft_id: str | None


class ReportStatus(_Out):
    """Operator view of delivery (``GET /analyses/{week}/report/delivery``, admin token):
    the Doc and the Gmail draft. The dashboard uses :class:`Report` instead."""

    run_week: str
    note: NoteInfo | None
    doc: DocReport
    email: EmailReport
    updated_at: datetime | None


class Report(_Out):
    """The report as the dashboard shows it: the note and the master Doc. No draft, no
    recipients: email drafting happens in the viewer's own mail app (``/report/email``)."""

    run_week: str
    note: NoteInfo | None
    doc: DocReport


class DraftRequest(BaseModel):
    """Body of ``POST /analyses/{week}/report/draft`` (optional)."""

    model_config = ConfigDict(extra="forbid")

    to: str | None = Field(
        default=None,
        max_length=1000,
        description="Recipients, comma-separated (at most 10). Omitted or empty: "
        "delivery.draft_to. The draft is only saved in Gmail, never sent.",
    )


class EmailDraft(_Out):
    """A ready-to-send email about the analysis, for the viewer's own mail app. The server
    sends nothing and stores nothing; there are no recipients here."""

    run_week: str
    subject: str
    body: str = Field(description="Plain text: the validated note, then the Doc link if any.")
    doc_url: str | None = Field(description="The master Doc, once the week is in it.")


# --------------------------------------------------------------------------- overview


class FeaturedSet(_Out):
    best: list[FeaturedReview]
    worst: list[FeaturedReview]


class Overview(_Out):
    analysis: AnalysisInfo
    metrics: Analytics
    themes: list[ThemeInfo]
    weekly: WeeklyTrends
    featured: FeaturedSet
    actions: list[ActionPoint]
    report: Report


# --------------------------------------------------------------------------- jobs (P14)

JobStatus = Literal[
    "queued", "running", "paused", "succeeded", "failed", "cancelled", "interrupted"
]


class JobProgress(_Out):
    labelled: int | None = Field(default=None, description="Reviews labelled so far.")
    total: int | None = Field(default=None, description="Processed reviews of the run.")
    resumes: int = Field(default=0, description="Automatic resumes after an interruption.")


class JobOut(_Out):
    job_id: str
    kind: Literal["analysis", "report_doc", "report_draft"]
    run_week: str
    status: JobStatus
    stage: str | None = Field(description="The run's current stage, e.g. classifying.")
    progress: JobProgress
    attempt: int
    cancel_requested: bool
    next_attempt_at: datetime | None = Field(description="When a paused job resumes.")
    requested_at: datetime
    started_at: datetime | None
    heartbeat_at: datetime | None
    finished_at: datetime | None
    error: str | None


# --------------------------------------------------------------------------- reports (P15)


class DeliveryEventOut(_Out):
    event_id: int
    run_week: str
    channel: Literal["doc", "email"]
    action: Literal["create_doc", "append", "draft"]
    status: Literal["pending", "succeeded", "failed", "unknown"]
    doc_url: str | None = Field(description="The master Doc, for Doc events.")
    external_id: str | None = Field(description="The Doc ID or Draft ID returned.")
    error: str | None
    requested_at: datetime
    completed_at: datetime | None


# --------------------------------------------------------------------------- share (P16)


class ShareLinkRequest(_Out):
    label: str | None = Field(default=None, max_length=100)
    expires_in_days: int | None = Field(
        default=None, ge=1, description="Default share.default_days; at most share.max_days."
    )
    include_report_link: bool = Field(
        default=False, description="Show the master Doc link on the shared report."
    )


class ShareLinkOut(_Out):
    link_id: str
    run_week: str
    label: str | None
    include_report_link: bool
    state: Literal["active", "expired", "revoked"]
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    last_accessed_at: datetime | None
    access_count: int


class ShareLinkCreated(ShareLinkOut):
    token: str = Field(description="Shown once; only its sha256 is stored.")
    url: str = Field(description="<share.frontend_base_url>/share/<token>")


# --------------------------------------------------------------------------- status


class ScheduleInfo(_Out):
    weekday: str = Field(description="Day of the week the analysis runs, e.g. monday.")
    time: str = Field(description="HH:MM, IST.")
    timezone: Literal["Asia/Kolkata"] = "Asia/Kolkata"
    retry_every_hours: int = Field(description="A run that stops is resumed this often ...")
    retry_for_days: int = Field(description="... for this many days after the first trigger.")
    next_run_at: datetime = Field(description="When the schedule next runs an analysis (UTC).")
    next_run_week: str = Field(description="The run week that run is for.")


class LatestAnalysis(_Out):
    run_week: str
    finalized_at: datetime


class RunProgress(_Out):
    labelled: int = Field(description="Reviews labelled so far.")
    total: int = Field(description="Processed reviews of the run.")


CurrentState = Literal[
    "scheduled", "running", "waiting", "completed", "needs_attention", "missed", "stalled"
]


class CurrentRun(_Out):
    run_week: str = Field(description="The current week's analysis.")
    state: CurrentState = Field(
        description=(
            "scheduled: not started yet; the next trigger starts it. running: being analysed now. "
            "waiting: started, resumes on the next trigger (e.g. after Groq's daily cap). "
            "completed: finalised and on the dashboard. needs_attention: stopped and needs the "
            "operator. missed: never started, and this week's triggers are over. stalled: "
            "started but did not finish before this week's triggers ran out."
        )
    )
    stage: str | None = Field(description="The pipeline stage while running or waiting.")
    progress: RunProgress | None = Field(description="While classifying reviews.")
    started_at: datetime | None
    updated_at: datetime | None
    resumes_at: datetime | None = Field(description="When a waiting run resumes (UTC).")


class TriggerResult(_Out):
    """What ``POST /schedule/trigger`` decided for the current week."""

    action: Literal["queued", "skipped"]
    run_week: str = Field(description="The current week (IST); the caller can't choose it.")
    reason: (
        Literal[
            "outside_window",
            "delivered",
            "needs_attention",
            "active",
            "busy",
            "too_many_failures",
        ]
        | None
    ) = Field(description="Why nothing was queued (null when queued).")
    job_id: str | None = Field(description="The queued job, or the active one.")
    message: str | None = Field(description="Details, e.g. what a person must check.")


class PipelineStatus(_Out):
    """What the dashboard shows about the automated analysis. Read-only: nothing here can
    start, restart or stop a run."""

    latest: LatestAnalysis | None = Field(description="Newest finalised analysis, if any.")
    current: CurrentRun
    schedule: ScheduleInfo
