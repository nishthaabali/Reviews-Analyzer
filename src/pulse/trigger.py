"""The weekly schedule's decisions (implementation-plan D14, P17; deployment-plan §3.1).

GitHub Actions is the only scheduler: it calls ``POST /api/v1/schedule/trigger``, and the
backend decides what happens. This module holds those decisions as plain functions, so the
route only turns them into HTTP and every rule is testable with a frozen clock.

The week is always ``W = schedule.run_week_at(now)``; the caller can't choose it. The first
matching row wins:

1. ``now`` is outside W's window -> skipped ``outside_window``;
2. W's run is ``done`` (the ``delivered`` stage completed) -> skipped ``delivered``;
3. W needs a person (:func:`needs_attention`) -> skipped ``needs_attention``;
4. a job for W is queued, running or paused (any kind) -> skipped ``active``;
5. W's lease is held by another process -> skipped ``busy``;
6. W already has :data:`MAX_FAILED_JOBS` delivering ``analysis`` jobs that ended
   ``failed`` -> skipped ``too_many_failures`` (logged at error level);
7. otherwise -> queued: one ``analysis`` job with ``deliver: true``.

A concurrent enqueue that loses the race (``JobConflict``) answers row 4, never an error.
"Delivered" means ``run.status = done``, never "finalised": a week is finalised at
validation, before delivery.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pulse import obs, schedule
from pulse.config import ScheduleConfig
from pulse.jobs.queue import JobConflict, JobQueue
from pulse.models import RunStatus
from pulse.store import PulseStore
from pulse.store import lease as leases

log = logging.getLogger(__name__)

MAX_FAILED_JOBS = 3
"""Row 6: after this many failed delivering jobs for a week, the trigger stops queueing it."""

Action = Literal["queued", "skipped"]
Reason = Literal[
    "outside_window", "delivered", "needs_attention", "active", "busy", "too_many_failures"
]


@dataclass(frozen=True)
class Decision:
    action: Action
    run_week: str
    reason: Reason | None = None
    job_id: str | None = None
    message: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "run_week": self.run_week,
            "reason": self.reason,
            "job_id": self.job_id,
            "message": self.message,
        }


def needs_attention(state: Any, artifact: Any, *, draft_unconfirmed: bool = False) -> str | None:
    """Why a week can't progress without a person, or ``None``.

    Automation never retries such a week. This is **not** ``GET /status``'s
    ``needs_attention`` state, which also covers a delivery that failed before the week was
    finalised; the trigger must use this function, never ``/status``.

    * the note failed validation after every repair (run ``aborted``);
    * the last append to the master Doc didn't finish cleanly (append ``pending``), so it
      may or may not be in the Doc;
    * the last Gmail draft call never confirmed (``draft_unconfirmed``: its event is
      ``unknown`` or was left ``pending``), so it may or may not be in Gmail Drafts. Ignored
      while the run is ``delivering``: that call may still be in flight.
    """
    if state is None:
        return None
    week = state.run_week
    if state.status is RunStatus.ABORTED:
        return (
            f"the {week} note failed validation after every repair ({state.error}). "
            f"Check `pulse status --week {week}`, then `pulse write --force --week {week}`."
        )
    if (
        state.status is RunStatus.DELIVERY_FAILED
        and artifact is not None
        and artifact.doc_append_state == "pending"
    ):
        return (
            f"the last append of {week} did not finish cleanly. Check the master Doc, then "
            f"`pulse deliver --week {week} --confirm-append` (section is there) or `--force`."
        )
    if draft_unconfirmed and state.status is not RunStatus.DELIVERING:
        return (
            f"the last Gmail draft of {week} did not confirm. Check Gmail Drafts, then "
            f"`pulse deliver --week {week} --confirm-draft` (draft is there) or "
            "`--retry-draft`."
        )
    return None


def week_needs_attention(store: PulseStore, run_week: str) -> str | None:
    """:func:`needs_attention` for a week in the store."""
    return needs_attention(
        store.get_run(run_week),
        store.load_artifact(run_week),
        draft_unconfirmed=store.draft_unconfirmed(run_week),
    )


def failed_delivering_jobs(queue: JobQueue, run_week: str) -> int:
    """Delivering ``analysis`` jobs of the week that ended ``failed``. ``paused`` (the Groq
    cap), ``cancelled`` and ``interrupted`` (the platform) don't count."""
    jobs, _ = queue.list(kind="analysis", run_week=run_week, limit=1000)
    return sum(1 for j in jobs if j.status == "failed" and j.progress.get("deliver"))


def decide(
    store: PulseStore, queue: JobQueue, cfg: ScheduleConfig, now: datetime
) -> Decision | None:
    """Rows 1-6 in order; ``None`` means row 7 (queue the week)."""
    week = schedule.run_week_at(now)
    if not schedule.in_window(week, cfg, now):
        return Decision("skipped", week, "outside_window")
    state = store.get_run(week)
    if state is not None and state.status is RunStatus.DONE:
        return Decision("skipped", week, "delivered")
    reason = week_needs_attention(store, week)
    if reason is not None:
        return Decision("skipped", week, "needs_attention", message=reason)
    active = queue.active(week)
    if active:
        job = active[0]
        return Decision("skipped", week, "active", job.job_id, f"a {job.kind} job is {job.status}")
    holder = leases.current(store.path, week, now=now)
    if holder is not None:
        return Decision("skipped", week, "busy", message=f"{week} is held by {holder.owner}")
    failed = failed_delivering_jobs(queue, week)
    if failed >= MAX_FAILED_JOBS:
        return Decision(
            "skipped",
            week,
            "too_many_failures",
            message=f"{failed} scheduled runs of {week} failed; read the job logs and fix it",
        )
    return None


def fire(store: PulseStore, queue: JobQueue, cfg: ScheduleConfig, now: datetime) -> Decision:
    """Decide, and queue the week's delivering ``analysis`` job when row 7 applies. Every
    call is logged as ``schedule.trigger`` (never with the token)."""
    decision = decide(store, queue, cfg, now)
    week = schedule.run_week_at(now)
    if decision is None or decision.reason == "too_many_failures":
        _warn_previous_unfinished(store, week)
    if decision is None:
        try:
            job = queue.enqueue("analysis", week, params={"deliver": True})
            decision = Decision("queued", week, job_id=job.job_id)
        except JobConflict as exc:  # a concurrent trigger won the race (O2)
            decision = Decision(
                "skipped",
                week,
                "active",
                exc.job.job_id,
                f"a {exc.job.kind} job is {exc.job.status}",
            )
    level = logging.ERROR if decision.reason == "too_many_failures" else logging.INFO
    log.log(
        level,
        "schedule: trigger for %s -> %s%s",
        week,
        decision.action,
        f" ({decision.reason})" if decision.reason else "",
        extra=obs.fields(
            event="schedule.trigger",
            run_week=week,
            action=decision.action,
            reason=decision.reason,
            job_id=decision.job_id,
        ),
    )
    return decision


def _warn_previous_unfinished(store: PulseStore, run_week: str) -> None:
    """O1: a warning when the week before was never delivered."""
    previous = schedule.previous_week(run_week)
    state = store.get_run(previous)
    if state is not None and state.status is RunStatus.DONE:
        return
    status = state.status.value if state is not None else "not_started"
    log.warning(
        "schedule: the previous week %s is not delivered (status %s)",
        previous,
        status,
        extra=obs.fields(event="schedule.previous_unfinished", run_week=previous, status=status),
    )
