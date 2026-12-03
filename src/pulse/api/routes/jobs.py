"""Background jobs (implementation-plan P14): operator routes, admin token only.

The dashboard never calls these (its Reports page calls only the report routes). An
analysis starts **only** on the weekly schedule (:mod:`pulse.schedule`): the job queue is
fed by the report routes and by the schedule trigger (``POST /schedule/trigger``, which
GitHub Actions calls and :mod:`pulse.trigger` decides). There is no route that starts an
analysis for a week of the caller's choosing. These routes let the operator watch jobs and
stop one. A paused or interrupted analysis is resumed, never re-run.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from pulse.analytics.reviews import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from pulse.api.deps import WEEK_PATH, get_queue, require_admin
from pulse.api.envelope import ApiError, ok, page_meta
from pulse.api.schemas import Envelope, JobOut, JobProgress, PageEnvelope
from pulse.jobs import Job, JobConflict, JobQueue

router = APIRouter(tags=["jobs"], dependencies=[Depends(require_admin)])

Queue = Annotated[JobQueue, Depends(get_queue)]
JobId = Annotated[str, Path(pattern=r"^[0-9a-f]{16}$", description="The job ID.")]


def job_out(job: Job) -> JobOut:
    progress = job.progress
    return JobOut(
        job_id=job.job_id,
        kind=job.kind,  # type: ignore[arg-type]
        run_week=job.run_week,
        status=job.status,  # type: ignore[arg-type]
        stage=job.stage,
        progress=JobProgress(
            labelled=progress.get("labelled"),
            total=progress.get("total"),
            resumes=int(progress.get("resumes", 0)),
        ),
        attempt=job.attempt,
        cancel_requested=job.cancel_requested,
        next_attempt_at=job.next_attempt_at,
        requested_at=job.requested_at,
        started_at=job.started_at,
        heartbeat_at=job.heartbeat_at,
        finished_at=job.finished_at,
        error=job.error,
    )


def enqueue(
    request: Request,
    queue: JobQueue,
    kind: str,
    run_week: str,
    params: dict[str, Any] | None = None,
) -> Job:
    """Queue a job and wake the worker; ``409 job_active`` if one is already active."""
    try:
        job = queue.enqueue(kind, run_week, params=params)
    except JobConflict as exc:
        raise ApiError(
            409,
            "job_active",
            str(exc),
            {"job_id": exc.job.job_id, "status": exc.job.status},
        ) from exc
    worker = request.app.state.worker
    if worker is not None:
        worker.wake()
    return job


def accepted(response: Response, job: Job) -> dict:
    response.headers["Location"] = f"/api/v1/analysis-jobs/{job.job_id}"
    return ok(job_out(job), run_week=job.run_week)


@router.get("/analysis-jobs", response_model=PageEnvelope[JobOut], summary="Jobs, newest first")
def list_jobs(
    queue: Queue,
    kind: Literal["analysis", "report_doc", "report_draft"] | None = None,
    run_week: Annotated[str | None, Query(pattern=WEEK_PATH)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> dict:
    """Analysis and report jobs (``kind`` filters)."""
    jobs, total = queue.list(
        kind=kind, run_week=run_week, limit=page_size, offset=(page - 1) * page_size
    )
    body = ok([job_out(j) for j in jobs])
    body["meta"] |= page_meta(page, page_size, total)
    return body


@router.get("/analysis-jobs/{job_id}", response_model=Envelope[JobOut], summary="One job")
def get_job(queue: Queue, job_id: JobId) -> dict:
    """Status, stage, progress (``labelled / total`` while classifying), ``next_attempt_at``
    while paused on the Groq cap, and the error, if any."""
    job = queue.get(job_id)
    if job is None:
        raise ApiError(404, "not_found", "no such job")
    return ok(job_out(job), run_week=job.run_week)


@router.post(
    "/analysis-jobs/{job_id}/cancel",
    status_code=202,
    response_model=Envelope[JobOut],
    summary="Cancel a job",
)
def cancel_job(request: Request, queue: Queue, job_id: JobId) -> dict:
    """A queued or paused job is cancelled at once; a running one is stopped by the worker
    within seconds. The run stays resumable. ``409`` if the job has already finished."""
    job = queue.get(job_id)
    if job is None:
        raise ApiError(404, "not_found", "no such job")
    if not job.active:
        raise ApiError(409, "job_finished", f"the job has already {job.status}")
    job = queue.request_cancel(job_id)
    assert job is not None
    worker = request.app.state.worker
    if worker is not None:
        worker.wake()
    return ok(job_out(job), run_week=job.run_week)
