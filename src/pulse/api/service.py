"""API-level views built from the analytics service. The Overview is composed from exactly
the calls the individual routes make, so the two can never disagree."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from pulse import schedule
from pulse.analytics import (
    ItemNotFound,
    action_points,
    analytics,
    featured_reviews,
    latest_finalized,
    load_run,
    theme_list,
    weekly_trends,
)
from pulse.analytics.base import load_note, window_week_count
from pulse.analytics.models import Analytics
from pulse.api.schemas import (
    AnalysisInfo,
    CurrentRun,
    DocReport,
    EmailDraft,
    EmailReport,
    FeaturedSet,
    KeyMetrics,
    LatestAnalysis,
    NoteInfo,
    Overview,
    PipelineStatus,
    Product,
    Report,
    ReportStatus,
    RunProgress,
    ScheduleInfo,
    WeekSpan,
    Window,
)
from pulse.config import AnalyticsConfig, ScheduleConfig, Settings
from pulse.delivery.content import build_content
from pulse.models import OTHER_THEME_ID, PulseNote, RunStatus
from pulse.report.render import render_markdown, render_plain_text
from pulse.store.db import UNCONFIRMED_EVENT_STATUSES


def key_metrics(a: Analytics) -> KeyMetrics:
    other = next((t for t in a.theme_distribution if t.theme_id == OTHER_THEME_ID), None)
    return KeyMetrics(
        collected=a.collected,
        processed=a.processed,
        excluded=a.excluded,
        rated_count=a.rated_count,
        avg_rating=a.avg_rating,
        collected_avg_rating=a.collected_avg_rating,
        other_share=other.share if other else None,
        availability=a.availability,
    )


def analysis_info(
    conn: sqlite3.Connection, run_week: str, metrics: Analytics | None = None
) -> AnalysisInfo:
    run = load_run(conn, run_week)
    metrics = metrics or analytics(conn, run_week, run=run)
    assert run.finalized_at is not None  # load_run only returns finalised runs
    return AnalysisInfo(
        run_week=run.run_week,
        status=run.status,
        finalized_at=run.finalized_at,
        product=Product(
            name=run.product_name, package=run.product_package, country=run.product_country
        ),
        window=Window(
            start=run.window_start,
            end=run.window_end,
            weeks=window_week_count(run.window_start, run.window_end),
        ),
        weeks=[
            WeekSpan(week_id=w.week_id, start_date=w.start_date, end_date=w.end_date)
            for w in run.weeks
        ],
        key_metrics=key_metrics(metrics),
    )


def active_job_kinds(conn: sqlite3.Connection, run_week: str) -> set[str]:
    rows = conn.execute(
        "SELECT kind FROM job WHERE run_week = ? AND status IN ('queued', 'running', 'paused')",
        (run_week,),
    ).fetchall()
    return {r["kind"] for r in rows}


def _last_event(conn: sqlite3.Connection, run_week: str, channel: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM delivery_event WHERE run_week = ? AND channel = ?"
        " ORDER BY event_id DESC LIMIT 1",
        (run_week, channel),
    ).fetchone()


_EVENT_STATUS = {"failed": "failed", "unknown": "unknown", "pending": "unknown"}


def report_status(conn: sqlite3.Connection, run_week: str) -> ReportStatus:
    """Doc and draft status (implementation-plan §2.4), in this order of precedence:

    1. a queued or running report job for the channel -> ``pending``;
    2. what exists: the week's section in the master Doc -> ``generated`` (a section left
       ``pending`` by a crash -> ``unknown``, check the Doc); a draft ID -> ``drafted``,
       unless the last draft call never confirmed (``unknown``: check Gmail Drafts, R2);
    3. the channel's last delivery event: ``failed`` (the server refused) or ``unknown``
       (transport failure, or a call that never confirmed);
    4. no event at all: ``failed`` if the run's delivery failed (weeks delivered before
       events were recorded), else ``not_requested``.

    Nothing is ever sent (D5).
    """
    run = load_run(conn, run_week)
    pulse = conn.execute(
        "SELECT note, word_count, created_at FROM pulse WHERE run_week = ?", (run_week,)
    ).fetchone()
    note = None
    if pulse is not None:
        body = json.loads(pulse["note"])
        note = NoteInfo(
            title=body["title"],
            period=body["period"],
            summary_line=body["summary_line"],
            word_count=pulse["word_count"],
            created_at=datetime.fromisoformat(pulse["created_at"]),
            themes=[t["name"] for t in body["top_themes"]],
        )
    art = conn.execute("SELECT * FROM artifact WHERE run_week = ?", (run_week,)).fetchone()
    jobs = active_job_kinds(conn, run_week)
    failed_run = run.status == "delivery_failed"

    state = art["doc_append_state"] if art else "none"
    doc_event = _last_event(conn, run_week, "doc")
    if "report_doc" in jobs:
        doc_status = "pending"
    elif state == "appended":
        doc_status = "generated"
    elif state == "pending":
        doc_status = "unknown"
    elif doc_event is not None:
        doc_status = _EVENT_STATUS.get(doc_event["status"], "unknown")
    else:
        doc_status = "failed" if failed_run else "not_requested"

    draft_id = art["draft_id"] if art else None
    email_event = _last_event(conn, run_week, "email")
    if "report_draft" in jobs:
        email_status = "pending"
    elif email_event is not None and email_event["status"] in UNCONFIRMED_EVENT_STATUSES:
        email_status = "unknown"
    elif draft_id:
        email_status = "drafted"
    elif email_event is not None:
        email_status = _EVENT_STATUS.get(email_event["status"], "unknown")
    else:
        email_status = "failed" if failed_run and state == "appended" else "not_requested"

    return ReportStatus(
        run_week=run_week,
        note=note,
        doc=DocReport(
            status=doc_status,
            url=art["doc_url"] if art and state == "appended" else None,
            appended_at=(
                datetime.fromisoformat(art["appended_at"]) if art and art["appended_at"] else None
            ),
        ),
        email=EmailReport(status=email_status, draft_id=draft_id),
        updated_at=datetime.fromisoformat(art["updated_at"]) if art else None,
    )


def report(conn: sqlite3.Connection, run_week: str, *, include_doc_link: bool = True) -> Report:
    """The report as the dashboard shows it: the note and the Doc status and link. Never
    the draft or its recipient. A share link created without ``include_report_link`` hides
    the Doc link."""
    full = report_status(conn, run_week)
    doc = full.doc if include_doc_link else full.doc.model_copy(update={"url": None})
    return Report(run_week=run_week, note=full.note, doc=doc)


def note_or_404(conn: sqlite3.Connection, run_week: str) -> PulseNote:
    load_run(conn, run_week)  # 404 unless finalised
    note = load_note(conn, run_week)
    if note is None:
        raise ItemNotFound(f"{run_week} has no note")
    return note


def note_export(conn: sqlite3.Connection, run_week: str, fmt: str) -> str:
    """The validated note as Markdown or plain text, word for word what was delivered."""
    note = note_or_404(conn, run_week)
    return render_markdown(note) if fmt == "md" else render_plain_text(note)


def email_draft(conn: sqlite3.Connection, run_week: str, settings: Settings) -> EmailDraft:
    """Subject and body for the viewer's own mail app: the same text and privacy check as
    the Gmail draft delivery writes, without its recipient. Nothing is sent or stored."""
    note = note_or_404(conn, run_week)
    content = build_content(settings, run_week, note)
    doc = report_status(conn, run_week).doc
    doc_url = doc.url if doc.status == "generated" else None
    body = content.email_body(doc_url) if doc_url else content.note_text
    return EmailDraft(run_week=run_week, subject=content.subject, body=body, doc_url=doc_url)


def overview(
    conn: sqlite3.Connection, run_week: str, cfg: AnalyticsConfig, *, include_doc_link: bool = True
) -> Overview:
    metrics = analytics(conn, run_week)
    featured = featured_reviews(conn, run_week)
    return Overview(
        analysis=analysis_info(conn, run_week, metrics),
        metrics=metrics,
        themes=theme_list(conn, run_week),
        weekly=weekly_trends(conn, run_week, cfg),
        featured=FeaturedSet(
            best=[f for f in featured if f.kind == "best"],
            worst=[f for f in featured if f.kind == "worst"],
        ),
        actions=action_points(conn, run_week),
        report=report(conn, run_week, include_doc_link=include_doc_link),
    )


# --------------------------------------------------------------------------- status

_IN_PROGRESS = {s.value for s in RunStatus} - {
    RunStatus.DONE.value,
    RunStatus.ABORTED.value,
    RunStatus.DELIVERY_FAILED.value,
}


def _instant(value: str | None) -> datetime | None:
    if value is None:
        return None
    at = datetime.fromisoformat(value)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def current_run(
    conn: sqlite3.Connection, cfg: ScheduleConfig, now: datetime
) -> tuple[CurrentRun, bool]:
    """The current week's analysis as the schedule sees it, and whether the week is settled
    (no more scheduled work: finalised, or waiting for the operator)."""
    week = schedule.run_week_at(now)
    run = conn.execute("SELECT * FROM run WHERE run_week = ?", (week,)).fetchone()
    lease = conn.execute("SELECT expires_at FROM run_lease WHERE run_week = ?", (week,)).fetchone()
    job = conn.execute(
        "SELECT status, next_attempt_at FROM job WHERE run_week = ? AND kind = 'analysis'"
        " AND status IN ('queued', 'running', 'paused') ORDER BY requested_at DESC LIMIT 1",
        (week,),
    ).fetchone()
    held = lease is not None and (_instant(lease["expires_at"]) or now) > now
    over = now >= schedule.retry_window_end(week, cfg)

    stage = progress = resumes_at = None
    settled = False
    if run is not None and run["finalized_at"]:
        state, settled = "completed", True
    elif run is not None and run["status"] not in _IN_PROGRESS:
        # aborted, or done but not finalised (the numbers didn't add up): a person is needed
        state, settled = "needs_attention", True
    elif held or (job is not None and job["status"] == "running"):
        state = "running"
    elif run is not None:
        state = "stalled" if over and job is None else "waiting"
    else:
        state = "missed" if over and job is None else "scheduled"

    if state in ("running", "waiting", "stalled") and run is not None:
        stage = run["status"]
        if stage == RunStatus.CLASSIFYING.value:
            labelled, total = conn.execute(
                "SELECT COUNT(theme_id), COUNT(*) FROM review WHERE run_week = ?", (week,)
            ).fetchone()
            progress = RunProgress(labelled=labelled, total=total)
    if state == "waiting":
        if job is not None and job["next_attempt_at"]:
            resumes_at = _instant(job["next_attempt_at"])
        else:
            resumes_at = schedule.next_run(now, cfg, week_settled=False)[0]
    return (
        CurrentRun(
            run_week=week,
            state=state,
            stage=stage,
            progress=progress,
            started_at=_instant(run["started_at"]) if run is not None else None,
            updated_at=_instant(run["updated_at"]) if run is not None else None,
            resumes_at=resumes_at,
        ),
        settled,
    )


def pipeline_status(conn: sqlite3.Connection, cfg: ScheduleConfig, now: datetime) -> PipelineStatus:
    """The latest finalised analysis, the current week's run and the next scheduled run."""
    latest_week = latest_finalized(conn)
    latest = None
    if latest_week is not None:
        run = load_run(conn, latest_week)
        assert run.finalized_at is not None
        latest = LatestAnalysis(run_week=latest_week, finalized_at=run.finalized_at)
    current, settled = current_run(conn, cfg, now)
    next_at, next_week = schedule.next_run(now, cfg, week_settled=settled)
    return PipelineStatus(
        latest=latest,
        current=current,
        schedule=ScheduleInfo(
            weekday=cfg.weekday,
            time=cfg.time,
            retry_every_hours=cfg.retry_every_hours,
            retry_for_days=cfg.retry_for_days,
            next_run_at=next_at,
            next_run_week=next_week,
        ),
    )
