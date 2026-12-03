"""Pinned share links (implementation-plan P16).

The dashboard is a public, read-only website, so the normal way to share an analysis is its
page URL. Share links are kept as an operator tool for a link pinned to one analysis that
expires or can be revoked; the dashboard doesn't create or manage them.

**Admin** (bearer token): create a link for a finalised analysis (``201``; the token is in
the response once and never again), list a week's links, revoke one (``204``).

**Stakeholder** (share token in the path, ``GET`` only): ``/share/{token}`` and its
sub-routes serve the same data as the admin routes, with the same serializers, for the one
analysis the link is pinned to. Never exposed: jobs, delivery triggers, the draft and its
recipient, share-link management, configuration and internal errors.

* unknown token -> ``404``; expired -> ``410 link_expired``; revoked -> ``410 link_revoked``;
* each client IP gets ``share.rate_limit_per_minute`` requests a minute (``429``);
* the token is never logged (the access log masks ``/share/<token>``);
* every successful request updates ``last_accessed_at`` and ``access_count``.
"""

from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Path, Request, Response

from pulse.analytics import (
    action_points,
    analytics,
    featured_reviews,
    list_reviews,
    load_run,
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
from pulse.analytics.reviews import DEFAULT_PAGE_SIZE
from pulse.api import service
from pulse.api.deps import (
    THEME_PATH,
    WEEK_PATH,
    AppSettings,
    Conn,
    Filter,
    now,
    require_admin,
    write_conn,
)
from pulse.api.envelope import ApiError, ok, page_meta
from pulse.api.routes.analyses import Page, PageSize, Sort
from pulse.api.schemas import (
    Envelope,
    Overview,
    PageEnvelope,
    Report,
    ShareLinkCreated,
    ShareLinkOut,
    ShareLinkRequest,
)
from pulse.sharing import (
    ShareError,
    ShareLink,
    create_link,
    find_by_token,
    get_link,
    list_links,
    record_access,
    revoke,
)

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")


# --------------------------------------------------------------------------- rate limit


class RateLimiter:
    """At most ``limit`` requests per ``window`` seconds per key (sliding window)."""

    def __init__(
        self, limit: int, window: float = 60.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window
        self.clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> float | None:
        """``None`` if allowed (and counted), else seconds until the next slot."""
        now_ = self.clock()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now_ - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(hits[0] + self.window - now_, 0.0)
            hits.append(now_)
            return None


# --------------------------------------------------------------------------- admin


admin = APIRouter(tags=["share links"], dependencies=[Depends(require_admin)])
Week = Annotated[str, Path(pattern=WEEK_PATH, description="Run week, e.g. 2026-W48.")]
LinkId = Annotated[str, Path(pattern=r"^[0-9a-f]{16}$", description="The link ID.")]


def link_out(link: ShareLink, at) -> ShareLinkOut:
    return ShareLinkOut(
        link_id=link.link_id,
        run_week=link.run_week,
        label=link.label,
        include_report_link=link.include_report_link,
        state=link.state(at),
        created_at=link.created_at,
        expires_at=link.expires_at,
        revoked_at=link.revoked_at,
        last_accessed_at=link.last_accessed_at,
        access_count=link.access_count,
    )


@admin.post(
    "/analyses/{week}/share-links",
    status_code=201,
    response_model=Envelope[ShareLinkCreated],
    summary="Create a read-only share link",
)
def create_share_link(
    request: Request,
    settings: AppSettings,
    conn: Conn,
    week: Week,
    body: Annotated[ShareLinkRequest | None, Body()] = None,
) -> dict:
    """Pinned to this analysis. Expires after ``expires_in_days`` (default
    ``share.default_days``, at most ``share.max_days``) and never after the run's reviews are
    purged. The token is returned once."""
    body = body or ShareLinkRequest()
    load_run(conn, week)  # 404 unless finalised
    cfg = settings.share
    days = body.expires_in_days or cfg.default_days
    if days > cfg.max_days:
        raise ApiError(
            422,
            "validation_error",
            f"A link lasts at most {cfg.max_days} days.",
            [{"field": "body.expires_in_days", "message": f"must be <= {cfg.max_days}"}],
        )
    at = now(request)
    try:
        with write_conn(settings) as wc:
            link, token = create_link(
                wc,
                week,
                now=at,
                days=days,
                max_days=cfg.max_days,
                retention_weeks=settings.storage.retention_weeks,
                label=body.label,
                include_report_link=body.include_report_link,
            )
    except ShareError as exc:
        raise ApiError(410, "reviews_purged", str(exc)) from exc
    data = ShareLinkCreated(
        **link_out(link, at).model_dump(),
        token=token,
        url=f"{cfg.frontend_base_url}/share/{token}",
    )
    return ok(data, run_week=week)


@admin.get(
    "/analyses/{week}/share-links",
    response_model=Envelope[list[ShareLinkOut]],
    summary="A week's share links",
)
def list_share_links(request: Request, conn: Conn, week: Week) -> dict:
    """Newest first, with state and access audit. Tokens are never shown again."""
    load_run(conn, week)
    at = now(request)
    return ok([link_out(link, at) for link in list_links(conn, week)], run_week=week)


@admin.delete("/share-links/{link_id}", status_code=204, summary="Revoke a share link")
def revoke_share_link(request: Request, settings: AppSettings, link_id: LinkId) -> Response:
    """Takes effect on the link's next request (``410``). Revoking twice is fine."""
    with write_conn(settings) as wc:
        if get_link(wc, link_id) is None:
            raise ApiError(404, "not_found", "no such share link")
        revoke(wc, link_id, now=now(request))
    return Response(status_code=204)


# --------------------------------------------------------------------------- stakeholder


@dataclass(frozen=True)
class SharedRun:
    run_week: str
    include_report_link: bool


def shared_run(request: Request, settings: AppSettings, token: str) -> SharedRun:
    """Resolve a share token: rate limit, lookup, expiry, revocation, access audit."""
    limiter: RateLimiter = request.app.state.share_limiter
    client = request.client.host if request.client else "unknown"
    wait = limiter.check(client)
    if wait is not None:
        raise ApiError(
            429,
            "rate_limited",
            "Too many requests; slow down.",
            headers={"Retry-After": str(int(wait) + 1)},
        )
    if not _TOKEN_RE.match(token):
        raise ApiError(404, "not_found", "unknown share link")
    at = now(request)
    with write_conn(settings) as wc:
        link = find_by_token(wc, token)
        if link is None:
            raise ApiError(404, "not_found", "unknown share link")
        state = link.state(at)
        if state != "active":
            raise ApiError(410, f"link_{state}", f"this share link has {state}")
        record_access(wc, link.link_id, now=at)
    return SharedRun(link.run_week, link.include_report_link)


Shared = Annotated[SharedRun, Depends(shared_run)]
stakeholder = APIRouter(prefix="/share/{token}", tags=["shared (stakeholder)"])
ThemeId = Annotated[str, Path(pattern=THEME_PATH, description="T1..T9 or OTHER.")]
WeekId = Annotated[str, Path(pattern=WEEK_PATH, description="A week of the window.")]


@stakeholder.get("", response_model=Envelope[Overview], summary="Shared overview")
def shared_overview(conn: Conn, settings: AppSettings, run: Shared) -> dict:
    data = service.overview(
        conn, run.run_week, settings.analytics, include_doc_link=run.include_report_link
    )
    return ok(data, run_week=run.run_week)


@stakeholder.get("/themes", response_model=Envelope[list[ThemeInfo]])
def shared_themes(conn: Conn, run: Shared) -> dict:
    return ok(theme_list(conn, run.run_week), run_week=run.run_week)


@stakeholder.get("/themes/{theme_id}", response_model=Envelope[ThemeDetail])
def shared_theme(conn: Conn, run: Shared, theme_id: ThemeId) -> dict:
    return ok(theme_detail(conn, run.run_week, theme_id), run_week=run.run_week)


@stakeholder.get("/analytics", response_model=Envelope[Analytics])
def shared_analytics(conn: Conn, run: Shared, f: Filter) -> dict:
    return ok(analytics(conn, run.run_week, f), run_week=run.run_week)


@stakeholder.get("/reviews", response_model=PageEnvelope[ReviewOut])
def shared_reviews(
    conn: Conn,
    run: Shared,
    f: Filter,
    sort: Sort = "newest",
    page: Page = 1,
    page_size: PageSize = DEFAULT_PAGE_SIZE,
) -> dict:
    result = list_reviews(conn, run.run_week, f, sort=sort, page=page, page_size=page_size)
    body = ok(result.items, run_week=run.run_week)
    body["meta"] |= page_meta(page, page_size, result.total) | {
        "sort": sort,
        "filter": f.model_dump(mode="json", exclude_defaults=True),
    }
    return body


@stakeholder.get("/weeks", response_model=Envelope[WeeklyTrends])
def shared_weeks(conn: Conn, settings: AppSettings, run: Shared) -> dict:
    return ok(weekly_trends(conn, run.run_week, settings.analytics), run_week=run.run_week)


@stakeholder.get("/weeks/{week_id}", response_model=Envelope[WeekDetail])
def shared_week(conn: Conn, settings: AppSettings, run: Shared, week_id: WeekId) -> dict:
    data = week_detail(conn, run.run_week, week_id, settings.analytics)
    return ok(data, run_week=run.run_week)


@stakeholder.get("/featured-reviews", response_model=Envelope[list[FeaturedReview]])
def shared_featured(conn: Conn, run: Shared, kind: Literal["best", "worst"] | None = None) -> dict:
    return ok(featured_reviews(conn, run.run_week, kind), run_week=run.run_week)


@stakeholder.get("/actions", response_model=Envelope[list[ActionPoint]])
def shared_actions(conn: Conn, run: Shared) -> dict:
    return ok(action_points(conn, run.run_week), run_week=run.run_week)


@stakeholder.get("/report", response_model=Envelope[Report])
def shared_report(conn: Conn, run: Shared) -> dict:
    """The note and the Doc status; the Doc link only if the link was created with
    ``include_report_link``. Never the draft or its recipient."""
    data = service.report(conn, run.run_week, include_doc_link=run.include_report_link)
    return ok(data, run_week=run.run_week)
