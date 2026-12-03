"""Liveness, readiness and the analysis status. Public, GET only.

``/status`` is how the dashboard shows the automated analysis: the latest finalised one,
the current week's run (running, waiting, ...) and when the schedule runs next. It only
reports; an analysis starts only on the backend's schedule (:mod:`pulse.schedule`)."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request

from pulse import __version__
from pulse.analytics import connect, finalized_runs
from pulse.api import service
from pulse.api.deps import AppSettings, Conn, now
from pulse.api.envelope import ok
from pulse.api.schemas import Envelope, Health, PipelineStatus, Readiness
from pulse.store.db import SCHEMA_VERSION

public = APIRouter(tags=["system"])


@public.get("/health", response_model=Envelope[Health], summary="Liveness")
def health() -> dict:
    """The process is up. Public, touches nothing."""
    return ok(Health(version=__version__))


@public.get("/ready", response_model=Envelope[Readiness], summary="Readiness")
def ready(settings: AppSettings) -> dict:
    """The database opens, has the schema this code expects, and how many analyses it holds.
    Always ``200``; ``status`` says whether the API can serve data."""
    try:
        conn = connect(settings.storage.db_path)
    except sqlite3.Error:
        body = Readiness(
            status="not_ready",
            database="unavailable",
            schema_version=None,
            finalized_runs=0,
            latest=None,
        )
        return ok(body)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < SCHEMA_VERSION:
            body = Readiness(
                status="not_ready",
                database="outdated",
                schema_version=version,
                finalized_runs=0,
                latest=None,
            )
            return ok(body)
        runs = finalized_runs(conn)
        return ok(
            Readiness(
                status="ready",
                database="ok",
                schema_version=version,
                finalized_runs=len(runs),
                latest=runs[0] if runs else None,
            )
        )
    finally:
        conn.close()


@public.get("/status", response_model=Envelope[PipelineStatus], summary="Analysis status")
def status(request: Request, conn: Conn, settings: AppSettings) -> dict:
    """The latest finalised analysis, the state of the current week's run, and when the
    schedule runs next. Poll it (e.g. every minute) to notice a newly finished analysis."""
    data = service.pipeline_status(conn, settings.schedule, now(request))
    return ok(data, run_week=data.current.run_week)
