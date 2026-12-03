"""The FastAPI application (``pulse serve``), mounted under ``/api/v1``.

Two kinds of route:

* **Dashboard** (public, ``GET`` only): ``/health``, ``/ready``, ``/status`` and every
  ``/analyses/...`` read, including the report, its export and email text. The dashboard is a
  view-and-review website: anyone with its link gets the same read-only view, and no route
  it can reach starts, changes or stops an analysis.
* **Operator** (``Authorization: Bearer <PULSE_ADMIN_TOKEN>``): watching and cancelling jobs,
  delivering a week's Doc or draft, the delivery history, and pinned share links. For the
  person running the backend. The dashboard's Reports page calls the three report-delivery
  routes, and only after the operator enters the token there. The app refuses to start
  without a token of at least 32 characters.

An analysis starts only on the weekly schedule (:mod:`pulse.schedule`). GitHub Actions is the
only scheduler (D14): it calls the operator route ``POST /schedule/trigger``
(:mod:`pulse.trigger` decides). The dashboard can't start, restart or stop a run.

* **CORS:** only the origins in ``api.cors_origins`` (never ``*``); ``GET``, plus ``POST``
  with the ``Authorization`` header so the Reports page can deliver with the operator's
  token. Every write route still demands that token. The schedule trigger gets no CORS
  headers at all, preflight included, so no browser can call it.
* **Headers:** ``X-Request-ID`` on every response, plus ``nosniff``, ``DENY`` framing,
  ``no-referrer``, ``no-store`` and a ``default-src 'none'`` content security policy.
* **Errors:** every error, including validation errors, unknown routes and unexpected
  failures, uses the error envelope; internals are never returned.
* **Data:** reads finalised runs only, through a short-lived read-only connection per request.
  ``Settings`` is never serialised.
* **Jobs (P14-P15):** the operator's report routes queue jobs that one background worker
  thread runs as ``pulse`` CLI subprocesses; ``pulse serve`` starts it (``start_worker=True``).
* **Share links (P16):** ``/share/{token}/...`` is GET-only, needs no admin token, is rate
  limited per IP, and the token is masked in every log line.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from pulse import __version__, obs
from pulse.analytics import FilterError, ItemNotFound, RunNotFound
from pulse.api.envelope import (
    REQUEST_ID_HEADER,
    ApiError,
    error_response,
    new_request_id,
    set_request_id,
)
from pulse.api.routes import analyses, jobs, reports, schedule, share, system
from pulse.api.schemas import ErrorEnvelope
from pulse.config import MIN_ADMIN_TOKEN_LENGTH, ConfigError, Settings
from pulse.jobs import JobQueue, JobWorker, default_command
from pulse.jobs.queue import utcnow

log = logging.getLogger("pulse.api")

PREFIX = "/api/v1"
DOCS_PATHS = (f"{PREFIX}/docs", f"{PREFIX}/docs/oauth2-redirect")
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorEnvelope, "description": text}
    for code, text in (
        (400, "Bad filter combination"),
        (401, "Operator route: missing or invalid admin token"),
        (404, "Analysis, theme, week, job or link not found (or not finalised)"),
        (409, "Already analysed / already generated / a job is active"),
        (410, "Share link expired or revoked, or reviews purged"),
        (422, "Validation error"),
        (429, "Share link rate limit"),
        (503, "Database, job worker or MCP server unavailable"),
    )
}
_SHARE_PATH = re.compile(r"(/share/)[^/]+")


def safe_path(path: str) -> str:
    """The request path for logs: a share token never reaches a log line."""
    return _SHARE_PATH.sub(r"\1***", path)


def check_admin_token(settings: Settings) -> None:
    token = settings.admin_token.get_secret_value() if settings.admin_token else ""
    if len(token.strip()) < MIN_ADMIN_TOKEN_LENGTH:
        raise ConfigError(
            f"PULSE_ADMIN_TOKEN must be set (in .env) to at least {MIN_ADMIN_TOKEN_LENGTH} "
            'characters. Generate one: python -c "import secrets; '
            'print(secrets.token_urlsafe(32))"'
        )


class RequestContext(BaseHTTPMiddleware):
    """Request ID, security headers, an access log line, and a last-resort 500 envelope."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        rid = new_request_id(request.headers.get(REQUEST_ID_HEADER))
        set_request_id(rid)
        request.state.request_id = rid
        started = time.monotonic()
        try:
            response = await call_next(request)
        except Exception:  # anything the exception handlers didn't turn into a response
            log.exception(
                "api: unhandled error on %s %s", request.method, safe_path(request.url.path)
            )
            response = error_response(500, "internal_error", "Something went wrong.")
        response.headers[REQUEST_ID_HEADER] = rid
        for name, value in SECURITY_HEADERS.items():
            if name == "Content-Security-Policy" and request.url.path in DOCS_PATHS:
                continue  # Swagger UI loads its own scripts and styles
            response.headers.setdefault(name, value)
        if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        # Path only, share tokens masked: query strings and tokens never reach the log.
        path = safe_path(request.url.path)
        log.info(
            "api %s %s -> %d",
            request.method,
            path,
            response.status_code,
            extra=obs.fields(
                event="http.request",
                request_id=rid,
                method=request.method,
                path=path,
                status=response.status_code,
                duration_s=round(time.monotonic() - started, 4),
            ),
        )
        return response


class ScopedCORS(CORSMiddleware):
    """CORS for every route except ``no_cors_paths``: those get no CORS headers, and their
    preflight reaches the app (``405``), so a browser refuses to send the request."""

    def __init__(self, app: Any, *, no_cors_paths: tuple[str, ...], **options: Any) -> None:
        super().__init__(app, **options)
        self.no_cors_paths = no_cors_paths

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope.get("path", "").rstrip("/") in self.no_cors_paths:
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> Response:
        return error_response(exc.status, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(RunNotFound)
    async def not_found(_: Request, exc: RunNotFound) -> Response:
        return error_response(404, "not_found", str(exc))

    @app.exception_handler(ItemNotFound)
    async def item_not_found(_: Request, exc: ItemNotFound) -> Response:
        return error_response(404, "not_found", str(exc))

    @app.exception_handler(FilterError)
    async def bad_filter(_: Request, exc: FilterError) -> Response:
        return error_response(400, "bad_filter", str(exc))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> Response:
        details = [
            {"field": ".".join(str(p) for p in e.get("loc", ())), "message": e.get("msg", "")}
            for e in exc.errors()
        ]
        return error_response(422, "validation_error", "Invalid request.", details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> Response:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        message = "No such route." if exc.status_code == 404 else str(exc.detail)
        return error_response(exc.status_code, code, message, headers=exc.headers)

    @app.exception_handler(sqlite3.Error)
    async def database_error(_: Request, exc: sqlite3.Error) -> Response:
        log.error("api: database error: %s", exc)
        return error_response(503, "database_unavailable", "The database is unavailable.")


def create_app(
    settings: Settings,
    *,
    require_token: bool = True,
    config_path: Path | None = None,
    start_worker: bool = False,
    worker: JobWorker | None = None,
    clock: Callable[[], datetime] = utcnow,
) -> FastAPI:
    """Build the API. ``require_token=False`` only for generating the OpenAPI document.

    ``start_worker`` creates the job worker (running ``pulse`` subprocesses with
    ``config_path``); ``worker`` injects one (tests). Either is started with the app and
    stopped with it."""
    if require_token:
        check_admin_token(settings)
    queue = worker.queue if worker is not None else JobQueue(settings.storage.db_path, clock=clock)
    if worker is None and start_worker:
        worker = JobWorker(
            settings.storage.db_path,
            settings.storage.data_dir,
            command=default_command(config_path, settings.storage.data_dir),
            queue=queue,
            clock=clock,
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if worker is not None and not worker.alive:
            worker.start()
        try:
            yield
        finally:
            if worker is not None:
                worker.stop()

    app = FastAPI(
        lifespan=lifespan,
        title="Pulsator API",
        version=__version__,
        description=(
            "API for the Pulsator dashboard: finalised weekly analyses of Groww's public "
            "reviews. Dashboard routes are public and read-only; operator routes need the "
            "admin token. Analyses run only on the backend's schedule. See api.md."
        ),
        openapi_url=f"{PREFIX}/openapi.json",
        docs_url=f"{PREFIX}/docs",
        redoc_url=None,
        responses=ERROR_RESPONSES,
    )
    app.state.settings = settings
    app.state.queue = queue
    app.state.worker = worker
    app.state.clock = clock
    app.state.share_limiter = share.RateLimiter(settings.share.rate_limit_per_minute)
    _install_error_handlers(app)
    for router in (
        system.public,
        analyses.router,
        jobs.router,
        reports.router,
        schedule.router,
        share.admin,
        share.stakeholder,
    ):
        app.include_router(router, prefix=PREFIX)
    app.add_middleware(RequestContext)
    app.add_middleware(  # outermost: preflights and error responses get CORS headers too
        ScopedCORS,
        no_cors_paths=(PREFIX + schedule.TRIGGER_PATH,),
        allow_origins=settings.api.cors_origins,
        allow_credentials=False,
        # GET for viewers; POST + Authorization for the Reports page's delivery panel,
        # which sends the admin token the operator entered (every write route checks it)
        allow_methods=["GET", "POST"],
        allow_headers=[REQUEST_ID_HEADER, "Authorization", "Content-Type"],
        expose_headers=[REQUEST_ID_HEADER, "Content-Disposition"],
        max_age=600,
    )
    return app
