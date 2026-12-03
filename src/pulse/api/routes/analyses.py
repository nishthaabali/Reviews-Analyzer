"""The dashboard's routes: finalised analyses (implementation-plan §2.4). Public, GET only.

The dashboard is a view-and-review website: anyone with its link sees the same thing, and
nothing here can start, change or stop an analysis (that happens only on the backend's
schedule, see :mod:`pulse.schedule`). ``{week}`` is the run week, which is the analysis ID
(e.g. ``2026-W48``)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query
from fastapi.responses import PlainTextResponse

from pulse.analytics import (
    RunNotFound,
    action_points,
    analytics,
    featured_reviews,
    finalized_runs,
    latest_finalized,
    list_reviews,
    theme_detail,
    theme_list,
    week_detail,
    weekly_trends,
)
from pulse.analytics.models import (
    ActionPoint,
    Analytics,
    FeaturedReview,
    ReviewOut,
    ThemeDetail,
    ThemeInfo,
    WeekDetail,
    WeeklyTrends,
)
from pulse.analytics.reviews import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, SORTS
from pulse.api import service
from pulse.api.deps import THEME_PATH, WEEK_PATH, AppSettings, Conn, Filter
from pulse.api.envelope import ok, page_meta
from pulse.api.schemas import AnalysisInfo, EmailDraft, Envelope, Overview, PageEnvelope, Report

router = APIRouter(tags=["analyses"])

Week = Annotated[str, Path(pattern=WEEK_PATH, description="Run week, e.g. 2026-W48.")]
WeekId = Annotated[str, Path(pattern=WEEK_PATH, description="A week of the window.")]
ThemeId = Annotated[str, Path(pattern=THEME_PATH, description="T1..T9 or OTHER.")]
Page = Annotated[int, Query(ge=1, description="1-based page number.")]
PageSize = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE, description="Items per page.")]
Sort = Literal["newest", "oldest", "rating_asc", "rating_desc", "helpful"]
assert set(Sort.__args__) == set(SORTS)  # type: ignore[attr-defined]


@router.get("/analyses", response_model=PageEnvelope[AnalysisInfo], summary="Finalised analyses")
def list_analyses(conn: Conn, page: Page = 1, page_size: PageSize = DEFAULT_PAGE_SIZE) -> dict:
    """Finalised analyses, newest first."""
    runs = finalized_runs(conn)
    chunk = runs[(page - 1) * page_size : page * page_size]
    body = ok([service.analysis_info(conn, w) for w in chunk])
    body["meta"] |= page_meta(page, page_size, len(runs))
    return body


@router.get("/analyses/latest", response_model=Envelope[AnalysisInfo], summary="Newest analysis")
def latest_analysis(conn: Conn) -> dict:
    week = latest_finalized(conn)
    if week is None:
        raise RunNotFound("no finalised analysis yet")
    return ok(service.analysis_info(conn, week), run_week=week)


@router.get("/analyses/{week}", response_model=Envelope[AnalysisInfo], summary="One analysis")
def get_analysis(conn: Conn, week: Week) -> dict:
    """Product, window, the weeks, ``finalized_at``, status and key metrics."""
    return ok(service.analysis_info(conn, week), run_week=week)


@router.get("/analyses/{week}/overview", response_model=Envelope[Overview], summary="Overview page")
def get_overview(conn: Conn, settings: AppSettings, week: Week) -> dict:
    """Everything the Overview page shows in one call, built from the same service calls as
    the routes below."""
    return ok(service.overview(conn, week, settings.analytics), run_week=week)


@router.get(
    "/analyses/{week}/themes", response_model=Envelope[list[ThemeInfo]], summary="Themes + Other"
)
def get_themes(conn: Conn, week: Week) -> dict:
    """The named themes (most reviews first), then Other. Counts add up to processed."""
    return ok(theme_list(conn, week), run_week=week)


@router.get(
    "/analyses/{week}/themes/{theme_id}",
    response_model=Envelope[ThemeDetail],
    summary="One theme",
)
def get_theme(conn: Conn, week: Week, theme_id: ThemeId) -> dict:
    """Sentiment split, ratings, weekly volume and positive and negative examples."""
    return ok(theme_detail(conn, week, theme_id), run_week=week)


@router.get(
    "/analyses/{week}/analytics", response_model=Envelope[Analytics], summary="Review analytics"
)
def get_analytics(conn: Conn, week: Week, f: Filter) -> dict:
    """Star distribution, both averages, sentiment, weekly volume, processed vs excluded and
    theme distribution, under the filters."""
    return ok(analytics(conn, week, f), run_week=week)


@router.get("/analyses/{week}/reviews", response_model=PageEnvelope[ReviewOut], summary="Reviews")
def get_reviews(
    conn: Conn,
    week: Week,
    f: Filter,
    sort: Sort = "newest",
    page: Page = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
) -> dict:
    """The processed reviews behind any chart segment or theme."""
    result = list_reviews(conn, week, f, sort=sort, page=page, page_size=page_size)
    body = ok(result.items, run_week=week)
    body["meta"] |= page_meta(page, page_size, result.total) | {
        "sort": sort,
        "filter": f.model_dump(mode="json", exclude_defaults=True),
    }
    return body


@router.get(
    "/analyses/{week}/weeks", response_model=Envelope[WeeklyTrends], summary="Weekly trends"
)
def get_weeks(conn: Conn, settings: AppSettings, week: Week) -> dict:
    return ok(weekly_trends(conn, week, settings.analytics), run_week=week)


@router.get(
    "/analyses/{week}/weeks/{week_id}", response_model=Envelope[WeekDetail], summary="One week"
)
def get_week(conn: Conn, settings: AppSettings, week: Week, week_id: WeekId) -> dict:
    return ok(week_detail(conn, week, week_id, settings.analytics), run_week=week)


@router.get(
    "/analyses/{week}/featured-reviews",
    response_model=Envelope[list[FeaturedReview]],
    summary="Featured reviews",
)
def get_featured(conn: Conn, week: Week, kind: Literal["best", "worst"] | None = None) -> dict:
    return ok(featured_reviews(conn, week, kind), run_week=week)


@router.get(
    "/analyses/{week}/actions", response_model=Envelope[list[ActionPoint]], summary="Actions"
)
def get_actions(conn: Conn, week: Week) -> dict:
    """The note's actions with evidence computed in code."""
    return ok(action_points(conn, week), run_week=week)


@router.get("/analyses/{week}/report", response_model=Envelope[Report], summary="Report")
def get_report(conn: Conn, week: Week) -> dict:
    """The note's details and the master Doc (status and link). No draft or recipient."""
    return ok(service.report(conn, week), run_week=week)


EXPORT_TYPES = {"md": "text/markdown; charset=utf-8", "txt": "text/plain; charset=utf-8"}


@router.get(
    "/analyses/{week}/report/export",
    response_class=PlainTextResponse,
    summary="Download the note",
    responses={200: {"content": {t: {} for t in EXPORT_TYPES.values()}}},
)
def export_report(conn: Conn, week: Week, format: Literal["md", "txt"] = "md") -> PlainTextResponse:
    """The week's validated note as a file (Markdown or plain text): the same text that was
    delivered to the master Doc."""
    text = service.note_export(conn, week, format)
    return PlainTextResponse(
        text,
        media_type=EXPORT_TYPES[format],
        headers={"Content-Disposition": (f'attachment; filename="review-pulse-{week}.{format}"')},
    )


@router.get(
    "/analyses/{week}/report/email",
    response_model=Envelope[EmailDraft],
    summary="Email draft for your own mail app",
)
def email_report(conn: Conn, settings: AppSettings, week: Week) -> dict:
    """Subject and plain-text body about the week, for the viewer to send from their own
    mail app. The server sends nothing, stores nothing and has no recipients here."""
    return ok(service.email_draft(conn, week, settings), run_week=week)
