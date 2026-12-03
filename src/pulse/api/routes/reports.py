"""Report delivery through the gmail-docs MCP server (implementation-plan P15): operator
routes, admin token only. Drafts only (D5).

The scheduled run delivers each week by itself (master Doc append, then a Gmail draft). The
operator can also deliver from the dashboard's Reports page, which calls the three
``/analyses/{week}/report/...`` routes below with the admin token once it is entered there.
Viewers without the token get the report from the public ``/analyses/{week}/report`` routes.

* ``GET /analyses/{week}/report/delivery``: Doc and Gmail draft status.
* ``POST /analyses/{week}/report/doc`` queues ``pulse deliver --only doc``: create the
  master Doc once if needed, then append the week's section.
* ``POST /analyses/{week}/report/draft`` queues ``pulse deliver --only draft``: a Gmail
  draft linking to the Doc, to ``delivery.draft_to`` or to the body's ``to``. Nothing is
  ever sent; ``send_email`` is on no allowlist. Refused (``409 needs_check``) while the last
  draft call never confirmed.
* ``GET /reports`` is the delivery history: one event per MCP call.
"""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from pulse.analytics import load_run
from pulse.analytics.reviews import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from pulse.api import service
from pulse.api.deps import (
    WEEK_PATH,
    AppSettings,
    Conn,
    get_queue,
    require_admin,
    require_worker,
)
from pulse.api.envelope import ApiError, ok, page_meta
from pulse.api.routes.jobs import accepted, enqueue
from pulse.api.schemas import (
    DeliveryEventOut,
    DraftRequest,
    Envelope,
    JobOut,
    PageEnvelope,
    ReportStatus,
)
from pulse.delivery.content import parse_recipients
from pulse.delivery.mcp_client import doc_url
from pulse.jobs import JobQueue

router = APIRouter(tags=["reports"], dependencies=[Depends(require_admin)])

Week = Annotated[str, Path(pattern=WEEK_PATH, description="Run week, e.g. 2026-W48.")]
Queue = Annotated[JobQueue, Depends(get_queue)]


def require_delivery(settings: AppSettings) -> None:
    """``503`` when delivery can't work: no MCP server or token."""
    if settings.mcp.server.is_placeholder or settings.mcp_token is None:
        raise ApiError(503, "mcp_unavailable", "The MCP server is not configured.")


def draft_recipients(settings: AppSettings, body: DraftRequest | None) -> str | None:
    """The body's ``to``, normalised (``None``: use ``delivery.draft_to``). ``422`` for a
    malformed list; ``503`` when neither is set."""
    raw = (body.to or "").strip() if body else ""
    if raw:
        try:
            return parse_recipients(raw)
        except ValueError as exc:
            raise ApiError(
                422, "validation_error", f"to: {exc}", [{"field": "body.to", "message": str(exc)}]
            ) from exc
    if settings.delivery.draft_to_is_placeholder:
        raise ApiError(
            503, "mcp_unavailable", "delivery.draft_to is not configured: give a recipient."
        )
    return None


def _event(row: sqlite3.Row) -> DeliveryEventOut:
    doc_id = (row["target"] or row["external_id"]) if row["channel"] == "doc" else None
    return DeliveryEventOut(
        event_id=row["event_id"],
        run_week=row["run_week"],
        channel=row["channel"],
        action=row["action"],
        status=row["status"],
        doc_url=doc_url(doc_id) if doc_id else None,
        external_id=row["external_id"],
        error=row["error"],
        requested_at=row["requested_at"],
        completed_at=row["completed_at"],
    )


@router.get(
    "/analyses/{week}/report/delivery",
    response_model=Envelope[ReportStatus],
    summary="Doc and Gmail draft status",
)
def delivery_status(conn: Conn, week: Week) -> dict:
    """Note info, Doc status and draft status (with the draft ID). Nothing is ever sent."""
    return ok(service.report_status(conn, week), run_week=week)


@router.post(
    "/analyses/{week}/report/doc",
    status_code=202,
    response_model=Envelope[JobOut],
    summary="Append the week's note to the master Doc",
    dependencies=[Depends(require_worker), Depends(require_delivery)],
)
def create_doc_report(
    request: Request, response: Response, conn: Conn, queue: Queue, week: Week
) -> dict:
    """``409`` if the section is already in the Doc, if a past append needs a manual check
    (status ``unknown``), or if a Doc job is already active."""
    load_run(conn, week)  # 404 unless finalised
    status = service.report_status(conn, week).doc.status
    if status == "generated":
        raise ApiError(409, "already_generated", f"{week} is already in the master Doc.")
    if status == "unknown":
        raise ApiError(
            409,
            "needs_check",
            f"The last append of {week} did not confirm. Check the master Doc, then run "
            f"`pulse deliver --week {week} --confirm-append` if the section is there, or "
            "`--force` if it is not.",
        )
    return accepted(response, enqueue(request, queue, "report_doc", week))


@router.post(
    "/analyses/{week}/report/draft",
    status_code=202,
    response_model=Envelope[JobOut],
    summary="Create the Gmail draft (never sent)",
    dependencies=[Depends(require_worker), Depends(require_delivery)],
)
def create_draft_report(
    request: Request,
    response: Response,
    conn: Conn,
    settings: AppSettings,
    queue: Queue,
    week: Week,
    body: DraftRequest | None = None,
) -> dict:
    """The draft links to the week's section, so the Doc must be ``generated`` first
    (``409 doc_required``). ``409 needs_check`` while the last draft call never confirmed
    (email status ``unknown``): it may be in Gmail Drafts already. ``to`` (optional)
    addresses it to up to 10 people instead of ``delivery.draft_to``. A new draft replaces
    the stored draft ID; the old one stays in Gmail."""
    to = draft_recipients(settings, body)
    load_run(conn, week)
    status = service.report_status(conn, week)
    if status.doc.status != "generated":
        raise ApiError(409, "doc_required", "Append the week to the master Doc first.")
    if status.email.status == "unknown":
        raise ApiError(
            409,
            "needs_check",
            f"The last draft of {week} did not confirm. Check Gmail Drafts, then run "
            f"`pulse deliver --week {week} --confirm-draft` if the draft is there, or "
            "`--retry-draft` if it is not.",
        )
    params = {"draft_to": to} if to else None
    return accepted(response, enqueue(request, queue, "report_draft", week, params))


@router.get("/reports", response_model=PageEnvelope[DeliveryEventOut], summary="Delivery history")
def delivery_history(
    conn: Conn,
    run_week: Annotated[str | None, Query(pattern=WEEK_PATH)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> dict:
    """Every Doc and draft MCP call, newest first: ``pending`` (in flight, or never
    confirmed), ``succeeded``, ``failed`` (the server refused) or ``unknown`` (transport
    failure: check by hand)."""
    where, params = ("WHERE run_week = ?", [run_week]) if run_week else ("", [])
    total = conn.execute(f"SELECT COUNT(*) FROM delivery_event {where}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM delivery_event {where} ORDER BY event_id DESC LIMIT ? OFFSET ?",
        (*params, page_size, (page - 1) * page_size),
    ).fetchall()
    body = ok([_event(r) for r in rows])
    body["meta"] |= page_meta(page, page_size, total)
    return body
