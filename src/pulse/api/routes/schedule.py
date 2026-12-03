"""The weekly schedule's trigger (implementation-plan D14, P17): operator route, admin token.

GitHub Actions (``.github/workflows/weekly-analysis.yml``) is the only scheduler. It calls
``POST /api/v1/schedule/trigger`` every Monday at 09:00 IST and then every 3 hours for 3
days; the backend decides everything else (:mod:`pulse.trigger`): the week, the window,
idempotency and delivery. This is the one exception to D13 ("no route starts an analysis"),
and it is narrow:

* the admin token is required (``401`` without it, and with a share token);
* no body and no query parameters: the week is always the current one, so the caller can't
  pick a week or force a re-run;
* CORS never allows it (no browser can call it), and the dashboard never does;
* ``503`` when the job worker isn't running.

``202`` when the week's run is queued, ``200`` with ``action: skipped`` and a ``reason``
otherwise.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from pulse import trigger
from pulse.api.deps import AppSettings, get_queue, now, require_admin, require_worker
from pulse.api.envelope import ok
from pulse.api.schemas import Envelope, TriggerResult
from pulse.store import PulseStore

TRIGGER_PATH = "/schedule/trigger"

router = APIRouter(tags=["schedule"], dependencies=[Depends(require_admin)])


@router.post(
    TRIGGER_PATH,
    status_code=200,
    response_model=Envelope[TriggerResult],
    summary="Run the weekly schedule's decision (GitHub Actions calls this)",
    responses={202: {"model": Envelope[TriggerResult], "description": "The week was queued"}},
    dependencies=[Depends(require_worker)],
)
def schedule_trigger(request: Request, response: Response, settings: AppSettings) -> dict:
    """Queue the current week's scheduled run (an analysis that also delivers) if the rules
    allow; otherwise say why not. Idempotent: calling it again while the week runs, waits or
    is delivered changes nothing. Rules, first match wins: ``outside_window``, ``delivered``,
    ``needs_attention`` (a person must check; never retried), ``active``, ``busy``,
    ``too_many_failures`` (3 failed runs), else ``queued``."""
    queue = get_queue(request)
    with PulseStore(settings.storage.db_path) as store:
        decision = trigger.fire(store, queue, settings.schedule, now(request))
    if decision.action == "queued":
        response.status_code = 202
        response.headers["Location"] = f"/api/v1/analysis-jobs/{decision.job_id}"
        worker = request.app.state.worker
        if worker is not None:
            worker.wake()
    return ok(TriggerResult(**decision.as_dict()), run_week=decision.run_week)
