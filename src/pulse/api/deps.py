"""Request dependencies: settings, a read connection per request, admin auth, filters."""

from __future__ import annotations

import hmac
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError

from pulse.analytics import ReviewFilter, connect
from pulse.api.envelope import ApiError
from pulse.config import Settings

_bearer = HTTPBearer(auto_error=False, description="The admin token (PULSE_ADMIN_TOKEN).")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_conn(request: Request) -> Iterator[sqlite3.Connection]:
    """A short-lived, read-only connection for this request, closed afterwards."""
    try:
        conn = connect(get_settings(request).storage.db_path)
    except sqlite3.Error as exc:
        raise ApiError(503, "database_unavailable", "The database can't be opened.") from exc
    try:
        yield conn
    finally:
        conn.close()


def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """Admin bearer token, compared in constant time."""
    expected = get_settings(request).admin_token
    given = credentials.credentials if credentials else ""
    if not (
        expected is not None
        and given
        and hmac.compare_digest(given.encode(), expected.get_secret_value().encode())
    ):
        raise ApiError(
            401,
            "unauthorized",
            "Missing or invalid admin token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
AppSettings = Annotated[Settings, Depends(get_settings)]

WEEK_PATH = r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$"
THEME_PATH = r"^(T[1-9]|OTHER)$"


def _csv(values: list[str] | str | None) -> list[str]:
    if values is None:
        return []
    items = values if isinstance(values, list) else [values]
    return [p.strip() for v in items for p in v.split(",") if p.strip()]


def review_filter(
    weeks_param: Annotated[
        list[str] | None,
        Query(
            alias="week",
            description="ISO week of the run's window; repeatable or comma-separated.",
        ),
    ] = None,
    date_from: Annotated[
        date | None, Query(alias="from", description="First IST day (YYYY-MM-DD), inclusive.")
    ] = None,
    date_to: Annotated[
        date | None, Query(alias="to", description="Last IST day (YYYY-MM-DD), inclusive.")
    ] = None,
    rating: Annotated[str | None, Query(description="Star ratings, e.g. 1,2.")] = None,
    theme: Annotated[str | None, Query(description="Theme ids, e.g. T1,OTHER.")] = None,
    sentiment: Annotated[
        str | None, Query(description="positive, neutral and/or negative.")
    ] = None,
) -> ReviewFilter:
    """The shared filters of ``/analytics`` and ``/reviews``.

    Malformed values are ``422``; a contradictory combination (``week`` with ``from``/``to``,
    or ``from`` after ``to``) is ``400 bad_filter``."""
    weeks = _csv(weeks_param)
    ratings_raw = _csv(rating)
    bad = [r for r in ratings_raw if not re.fullmatch(r"[1-5]", r)]
    if bad:
        raise ApiError(422, "validation_error", "rating must be 1-5", {"rating": bad})
    if weeks and (date_from or date_to):
        raise ApiError(400, "bad_filter", "Use either week or from/to, not both.")
    if date_from and date_to and date_from > date_to:
        raise ApiError(400, "bad_filter", "from must be on or before to.")
    try:
        return ReviewFilter(
            weeks=tuple(weeks),
            date_from=date_from,
            date_to=date_to,
            ratings=tuple(int(r) for r in ratings_raw),
            themes=tuple(_csv(theme)),
            sentiments=tuple(_csv(sentiment)),
        )
    except ValidationError as exc:
        raise ApiError(
            422,
            "validation_error",
            "Invalid filter value.",
            [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()],
        ) from exc


Filter = Annotated[ReviewFilter, Depends(review_filter)]


# --------------------------------------------------------------------------- writes (P14-P16)


def get_queue(request: Request):
    """The app's job queue (:class:`pulse.jobs.JobQueue`)."""
    return request.app.state.queue


def now(request: Request):
    """The app's clock (tests freeze it)."""
    return request.app.state.clock()


def require_worker(request: Request) -> None:
    worker = request.app.state.worker
    if worker is None or not worker.alive:
        raise ApiError(503, "worker_unavailable", "The job worker is not running.")


@contextmanager
def write_conn(settings: Settings) -> Iterator[sqlite3.Connection]:
    """A short write transaction on the existing database (never creates it)."""
    from pathlib import Path

    uri = Path(settings.storage.db_path).resolve().as_uri() + "?mode=rw"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error as exc:
        raise ApiError(503, "database_unavailable", "The database can't be opened.") from exc
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()
