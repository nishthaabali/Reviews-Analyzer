"""Observability (Phase 10): structured JSON logs, a log context, and the LLM usage hook.

* :class:`JsonFormatter` writes one JSON object per log line: ``ts`` (UTC), ``level``,
  ``logger``, ``msg``, then the current :func:`log_context` (``run_week``, ``stage``, ...) and
  any ``extra=fields(...)`` the call site attached (``event``, ``duration_s``, ``metrics``).
* :func:`configure_logging` keeps the plain-text console as the default and adds JSON on
  request (``--log-format json`` / ``--log-file``). Handlers it installs are tagged so they
  can be removed again (the CLI does that when a command ends).
* :func:`usage_sink` / :func:`emit_usage` let the CLI record every LLM call durably (the
  ``llm_call`` table), so a run paused by Groq's daily cap and resumed later still reports its
  full token use and cost. A failing sink never breaks an LLM call.

Nothing here logs review text: stage events carry counts picked by :func:`stage_metrics`.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
FIELDS_ATTR = "pulse_fields"
_TAG = "_pulse_handler"

_context: ContextVar[dict[str, Any]] = ContextVar("pulse_log_context", default={})  # noqa: B039
_usage_sinks: list[Callable[[dict[str, Any]], None]] = []


# ---------------------------------------------------------------------------
# Context and structured fields
# ---------------------------------------------------------------------------


@contextmanager
def log_context(**values: Any) -> Iterator[None]:
    """Add ``values`` (e.g. ``run_week``, ``stage``) to every log line inside the block."""
    token = _context.set({**_context.get(), **{k: v for k, v in values.items() if v is not None}})
    try:
        yield
    finally:
        _context.reset(token)


def current_context() -> dict[str, Any]:
    return dict(_context.get())


def fields(**values: Any) -> dict[str, Any]:
    """``log.info(msg, extra=fields(event="stage.done", duration_s=1.2))``."""
    return {FIELDS_ATTR: values}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, UTC)
        out: dict[str, Any] = {
            "ts": ts.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        out.update(current_context())
        out.update(getattr(record, FIELDS_ATTR, None) or {})
        if record.exc_info and record.exc_info[0] is not None:
            out["exc_type"] = record.exc_info[0].__name__
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


class _StderrHandler(logging.StreamHandler):
    """Writes to whatever ``sys.stderr`` is at emit time (test runners swap it)."""

    def __init__(self) -> None:
        super().__init__()

    @property
    def stream(self):  # type: ignore[override]
        return sys.stderr

    @stream.setter
    def stream(self, _value) -> None:  # StreamHandler.__init__ assigns it
        pass


def _tag(handler: logging.Handler) -> logging.Handler:
    setattr(handler, _TAG, True)
    return handler


def remove_handlers() -> None:
    """Remove and close every handler :func:`configure_logging` / :func:`add_file_handler`
    installed on the root logger."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _TAG, False):
            root.removeHandler(handler)
            handler.close()


def add_file_handler(path: Path, level: int = logging.INFO) -> logging.Handler:
    """Append JSON lines to ``path`` (created with its folder if needed)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8", delay=True)
    handler.setFormatter(JsonFormatter())
    handler.setLevel(level)
    root = logging.getLogger()
    if root.level > level or root.level == logging.NOTSET:
        root.setLevel(level)
    root.addHandler(_tag(handler))
    return handler


def configure_logging(
    *, level: int = logging.INFO, fmt: str = "text", log_file: Path | None = None
) -> None:
    """Text to stderr by default (unchanged behaviour); ``fmt="json"`` switches the console
    to JSON lines; ``log_file`` additionally appends JSON lines to a file."""
    remove_handlers()
    if fmt not in ("text", "json"):
        raise ValueError(f"log format must be 'text' or 'json', got {fmt!r}")
    if fmt == "text":
        logging.basicConfig(level=level, format=TEXT_FORMAT)
    else:
        console = _StderrHandler()
        console.setFormatter(JsonFormatter())
        root = logging.getLogger()
        root.setLevel(level)
        root.addHandler(_tag(console))
    if log_file is not None:
        add_file_handler(log_file, level)


# ---------------------------------------------------------------------------
# LLM usage hook
# ---------------------------------------------------------------------------


@contextmanager
def usage_sink(sink: Callable[[dict[str, Any]], None]) -> Iterator[None]:
    """Call ``sink(payload)`` for every LLM call made inside the block."""
    _usage_sinks.append(sink)
    try:
        yield
    finally:
        _usage_sinks.remove(sink)


def emit_usage(payload: Mapping[str, Any]) -> None:
    """Hand one LLM call's usage to every sink.

    ``payload["stage"]`` is the LLM call's own stage (``classify``, ``writer`` ...); the
    body passed on names it ``call_stage`` and adds the pipeline ``stage`` (``classified``
    ...) and ``run_week`` from the current log context.
    """
    if not _usage_sinks:
        return
    ctx = current_context()
    body = {k: v for k, v in payload.items() if k != "stage"} | {
        "call_stage": payload.get("stage"),
        "pipeline_stage": ctx.get("stage"),
        "run_week": ctx.get("run_week"),
    }
    for sink in list(_usage_sinks):
        try:
            sink(body)
        except Exception as exc:  # accounting must never break the pipeline
            log.warning("usage sink failed: %s: %s", type(exc).__name__, exc)


# ---------------------------------------------------------------------------
# Stage metrics (counts only, never review text)
# ---------------------------------------------------------------------------

_METRIC_KEYS: dict[str, tuple[str, ...]] = {
    "ingested": (
        "reviews",
        "by_source",
        "covers_window",
        "partial",
        "low_sample",
        "fallbacks_used",
        "from_cache",
    ),
    "cleaned": ("input", "kept", "dropped_total", "pii_redacted", "quote_eligible", "from_cache"),
    "themed": ("merge_attempts", "profiles_from_checkpoint", "profile_fallbacks"),
    "classified": (),
    "written": ("writer_attempts", "other_share", "generic_share"),
    "validated": ("word_count", "quotes", "missing_quote_themes"),
    "delivered": (
        "appended",
        "created_master_doc",
        "revised_section",
        "note_changed",
        "driver",
        "draft_id",
    ),
}
_DIAGNOSTIC_KEYS = (
    "total",
    "other_share",
    "generic_share",
    "mean_confidence",
    "low_confidence_share",
    "fallback_labels",
    "cluster_agreement",
)
_USAGE_KEYS = (
    "calls",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cost_usd",
    "rate_limit_waits",
    "rate_limit_wait_seconds",
)


def stage_metrics(stage: str, details: Mapping[str, Any] | None) -> dict[str, Any]:
    """Scalar counts from a stage's summary, safe to log (no review text)."""
    d = details or {}
    out = {k: d[k] for k in _METRIC_KEYS.get(stage, ()) if k in d}
    if stage == "themed" and isinstance(d.get("themes"), list):
        out["themes"] = len(d["themes"])
    if stage == "classified":
        diag = d.get("diagnostics") or {}
        out |= {k: diag[k] for k in _DIAGNOSTIC_KEYS if k in diag}
        out["warnings"] = len(d.get("warnings") or [])
    usage = d.get("usage")
    if isinstance(usage, Mapping) and usage.get("calls"):
        out["llm"] = {k: usage[k] for k in _USAGE_KEYS if k in usage}
    return out
