"""Resumable, idempotent stage execution on top of :class:`PulseStore` (architecture.md §8).

A stage is **skipped** when its marker is set for the week, its outputs are still present,
and ``force`` is not set. Otherwise it runs:

1. ``begin_stage`` clears the stage's marker and every downstream marker, so a crash
   mid-stage means the stage re-runs, and later stages never reuse stale inputs;
2. the action runs;
3. on success the marker is written with a JSON summary; on failure the error is recorded
   on the run, no marker is written, and the exception propagates.

A **finalised** week (implementation-plan D3) never runs ``ingested`` .. ``validated`` again:
completed stages are skipped without checking their outputs, and a forced or incomplete stage
raises :class:`RunFinalizedError`. Delivery is still allowed.

Every outcome is logged as a structured event (``stage.skip``, ``stage.start``, ``stage.done``
with ``duration_s`` and counts, ``stage.fail`` / ``stage.interrupted``), with ``run_week`` and
``stage`` in the log context, so LLM calls made by the action are attributed to the stage.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from pulse import obs
from pulse.models import Stage
from pulse.store.db import ANALYSIS_STAGES, PulseStore, RunFinalizedError

log = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass
class StageOutcome(Generic[T]):
    stage: Stage
    skipped: bool
    value: T | None = None
    details: dict[str, Any] = field(default_factory=dict)


def should_run(
    store: PulseStore,
    run_week: str,
    stage: Stage,
    *,
    force: bool = False,
    outputs_present: Callable[[], bool] | None = None,
) -> bool:
    if force or not store.is_complete(run_week, stage):
        return True
    if outputs_present is not None and not outputs_present():
        log.warning(
            "stage %s %s: marked complete but outputs are missing; re-running",
            run_week,
            stage.value,
        )
        return True
    return False


def run_stage(
    store: PulseStore,
    run_week: str,
    stage: Stage,
    action: Callable[[], T],
    *,
    force: bool = False,
    outputs_present: Callable[[], bool] | None = None,
    details: Callable[[T], dict[str, Any]] | None = None,
) -> StageOutcome[T]:
    """Run ``action`` as ``stage`` of ``run_week`` unless it is already complete.

    When skipped, ``value`` is ``None`` and ``details`` holds the summary saved when the
    stage last completed; callers load the stage's outputs from the store or cache.
    """
    with obs.log_context(run_week=run_week, stage=stage.value):
        if stage in ANALYSIS_STAGES and store.is_finalized(run_week):
            # D3: a finalised week is analysed once. Its completed stages are final even if
            # their files were purged since; nothing re-runs them, --force included.
            if force or not store.is_complete(run_week, stage):
                log.warning(
                    "stage %s %s: refused, the run is finalised",
                    run_week,
                    stage.value,
                    extra=obs.fields(event="stage.refused", force=force),
                )
                raise RunFinalizedError(run_week)
            log.info(
                "stage %s %s: finalised, skipping",
                run_week,
                stage.value,
                extra=obs.fields(event="stage.skip"),
            )
            return StageOutcome(stage, True, None, store.stage_details(run_week, stage) or {})
        if not should_run(store, run_week, stage, force=force, outputs_present=outputs_present):
            log.info(
                "stage %s %s: already complete, skipping (use --force to re-run)",
                run_week,
                stage.value,
                extra=obs.fields(event="stage.skip"),
            )
            return StageOutcome(stage, True, None, store.stage_details(run_week, stage) or {})

        store.begin_stage(run_week, stage)
        log.info(
            "stage %s %s: started",
            run_week,
            stage.value,
            extra=obs.fields(event="stage.start", force=force),
        )
        started = time.monotonic()
        try:
            value = action()
        except BaseException as exc:
            elapsed = round(time.monotonic() - started, 3)
            store.record_error(run_week, f"{stage.value}: {type(exc).__name__}: {exc}")
            interrupted = isinstance(exc, KeyboardInterrupt | SystemExit)
            log.log(
                logging.WARNING if interrupted else logging.ERROR,
                "stage %s %s: %s after %.1fs: %s: %s",
                run_week,
                stage.value,
                "interrupted" if interrupted else "failed",
                elapsed,
                type(exc).__name__,
                str(exc)[:300],
                extra=obs.fields(
                    event="stage.interrupted" if interrupted else "stage.fail",
                    duration_s=elapsed,
                    error_type=type(exc).__name__,
                    error=str(exc)[:500],
                ),
            )
            raise
        summary = details(value) if details is not None else {}
        store.complete_stage(run_week, stage, summary)
        elapsed = round(time.monotonic() - started, 3)
        log.info(
            "stage %s %s: complete in %.1fs",
            run_week,
            stage.value,
            elapsed,
            extra=obs.fields(
                event="stage.done",
                duration_s=elapsed,
                metrics=obs.stage_metrics(stage.value, summary),
            ),
        )
        return StageOutcome(stage, False, value, summary)
