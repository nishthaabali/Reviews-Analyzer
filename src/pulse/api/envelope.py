"""Response envelope, API errors and request IDs (implementation-plan §2.4).

* Success: ``{"data": ..., "meta": {...}}``; lists add ``page``, ``page_size``, ``total`` and
  ``total_pages`` to ``meta``.
* Error: ``{"error": {"code", "message", "details", "request_id"}}``.

Every response carries an ``X-Request-ID`` header; the same ID is in ``meta`` or ``error``.
"""

from __future__ import annotations

import re
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

API_VERSION = "v1"
TIMEZONE = "Asia/Kolkata"
REQUEST_ID_HEADER = "X-Request-ID"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_request_id: ContextVar[str] = ContextVar("request_id", default="-")


def new_request_id(incoming: str | None) -> str:
    """Reuse a caller's well-formed ``X-Request-ID``; otherwise make one."""
    if incoming and _SAFE_REQUEST_ID.match(incoming):
        return incoming
    return uuid.uuid4().hex


def set_request_id(value: str) -> None:
    _request_id.set(value)


def request_id() -> str:
    return _request_id.get()


def meta(**extra: Any) -> dict[str, Any]:
    return {
        "request_id": request_id(),
        "generated_at": datetime.now(UTC).isoformat(),
        "timezone": TIMEZONE,
        "api_version": API_VERSION,
        **{k: v for k, v in extra.items() if v is not None},
    }


def ok(data: Any, **extra: Any) -> dict[str, Any]:
    """A success body. ``extra`` goes into ``meta`` (e.g. ``run_week``)."""
    return {"data": jsonable_encoder(data), "meta": meta(**extra)}


def page_meta(page: int, page_size: int, total: int) -> dict[str, int]:
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": -(-total // page_size) if page_size else 0,
    }


class ApiError(Exception):
    """An error the API reports as-is: ``status`` and a stable machine ``code``."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: Any | None = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def error_response(
    status: int,
    code: str,
    message: str,
    details: Any | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = {
        "error": {
            "code": code,
            "message": message,
            "details": jsonable_encoder(details),
            "request_id": request_id(),
        }
    }
    return JSONResponse(body, status_code=status, headers=headers)
