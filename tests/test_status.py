"""The schedule and ``GET /status``: what the view-only dashboard shows about the automated
analysis. It only reports: an analysis starts on the backend's schedule, never from the API.

Clock times are around run week 2026-W48 (Monday 23 Nov 2026). With the default schedule
(Mondays 09:00 IST, retried every 3 hours for 3 days) its first trigger is 03:30 UTC that
Monday, and its last one is before 03:30 UTC on Thursday 26 Nov.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pulse import schedule
from pulse.api import create_app
from pulse.config import ScheduleConfig
from pulse.jobs import JobQueue
from pulse.store import PulseStore
from pulse.store import lease as leases
from tests.analytics_world import WEEK, build_run, make_world
from tests.test_api import api_settings

CFG = ScheduleConfig()
FIRST = datetime(2026, 11, 23, 3, 30, tzinfo=UTC)  # W48: Monday 09:00 IST
NEXT_WEEK_FIRST = datetime(2026, 11, 30, 3, 30, tzinfo=UTC)  # W49
TUESDAY = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)  # inside W48's retries
FRIDAY = datetime(2026, 11, 27, 0, 0, tzinfo=UTC)  # W48, its retries are over


# --- schedule math --------------------------------------------------------------------------


def test_triggers_follow_the_config() -> None:
    assert schedule.first_trigger(WEEK, CFG) == FIRST
    ts = schedule.triggers(WEEK, CFG)
    assert ts[0] == FIRST and len(ts) == 24  # every 3 hours for 3 days
    assert all(b - a == timedelta(hours=3) for a, b in zip(ts, ts[1:], strict=False))
    assert schedule.retry_window_end(WEEK, CFG) == FIRST + timedelta(days=3)
    custom = ScheduleConfig(weekday="wednesday", time="18:30", retry_every_hours=6)
    assert schedule.first_trigger(WEEK, custom) == datetime(2026, 11, 25, 13, 0, tzinfo=UTC)
    assert len(schedule.triggers(WEEK, custom)) == 12


def test_next_run() -> None:
    # before the first trigger: the first trigger
    assert schedule.next_run(FIRST - timedelta(hours=1), CFG, week_settled=False) == (FIRST, WEEK)
    # an unfinished week: its next retry
    assert schedule.next_run(TUESDAY, CFG, week_settled=False) == (
        datetime(2026, 11, 24, 12, 30, tzinfo=UTC),
        WEEK,
    )
    # a finished week, or one whose retries are over: next week's first trigger
    assert schedule.next_run(TUESDAY, CFG, week_settled=True) == (NEXT_WEEK_FIRST, "2026-W49")
    assert schedule.next_run(FRIDAY, CFG, week_settled=False) == (NEXT_WEEK_FIRST, "2026-W49")


def test_week_boundaries_are_ist() -> None:
    # Sunday 29 Nov 23:00 IST is still W48; Monday 00:30 IST is W49
    assert schedule.run_week_at(datetime(2026, 11, 29, 17, 30, tzinfo=UTC)) == WEEK
    assert schedule.run_week_at(datetime(2026, 11, 29, 19, 0, tzinfo=UTC)) == "2026-W49"
    assert schedule.following_week("2026-W53") == "2027-W01"


def test_schedule_time_is_validated() -> None:
    for bad in ("9:00", "24:00", "09:60", "noon"):
        with pytest.raises(ValueError):
            ScheduleConfig(time=bad)


# --- GET /status ------------------------------------------------------------------------------


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def status(settings, now: datetime) -> dict:
    r = TestClient(create_app(settings, clock=Clock(now))).get("/api/v1/status")
    assert r.status_code == 200, r.text
    return r.json()["data"]


@pytest.fixture
def settings(tmp_path: Path):
    s = api_settings(tmp_path)
    PulseStore(s.storage.db_path).close()  # an empty database: nothing analysed yet
    return s


def unfinished(settings, status_: str = "classifying", unlabelled: int = 40) -> int:
    """W48 started but not finished; returns its number of processed reviews."""
    world = make_world()
    with PulseStore(settings.storage.db_path) as store:
        build_run(store, world, finalize=False)
        store.clear_labels(WEEK, [r.review_id for r in world.reviews[:unlabelled]])
        store.set_status(WEEK, status_)
    return len(world.reviews)


def test_nothing_analysed_yet(settings) -> None:
    data = status(settings, FIRST - timedelta(hours=1))
    assert data["latest"] is None  # the dashboard shows its empty state
    assert data["current"] == {
        "run_week": WEEK,
        "state": "scheduled",
        "stage": None,
        "progress": None,
        "started_at": None,
        "updated_at": None,
        "resumes_at": None,
    }
    assert data["schedule"] == {
        "weekday": "monday",
        "time": "09:00",
        "timezone": "Asia/Kolkata",
        "retry_every_hours": 3,
        "retry_for_days": 3,
        "next_run_at": "2026-11-23T03:30:00Z",
        "next_run_week": WEEK,
    }


def test_a_week_that_never_started_is_missed(settings) -> None:
    data = status(settings, FRIDAY)
    assert data["current"]["state"] == "missed"
    assert data["schedule"]["next_run_week"] == "2026-W49"


def test_completed(settings) -> None:
    with PulseStore(settings.storage.db_path) as store:
        build_run(store, make_world())
    data = status(settings, TUESDAY)
    assert data["latest"]["run_week"] == WEEK and data["latest"]["finalized_at"]
    assert data["current"]["state"] == "completed"
    # the week's remaining retries do nothing, so the next run is next week's
    assert data["schedule"]["next_run_at"] == "2026-11-30T03:30:00Z"
    assert data["schedule"]["next_run_week"] == "2026-W49"


def test_latest_stays_while_the_next_week_waits_for_its_trigger(settings) -> None:
    with PulseStore(settings.storage.db_path) as store:
        build_run(store, make_world())
    data = status(settings, NEXT_WEEK_FIRST - timedelta(hours=1))
    assert data["latest"]["run_week"] == WEEK
    assert (data["current"]["run_week"], data["current"]["state"]) == ("2026-W49", "scheduled")


def test_running_shows_stage_and_progress(settings) -> None:
    total = unfinished(settings)
    leases.acquire(settings.storage.db_path, WEEK, "cli:test", ttl=600, now=TUESDAY)
    current = status(settings, TUESDAY)["current"]
    assert (current["state"], current["stage"]) == ("running", "classifying")
    assert current["progress"] == {"labelled": total - 40, "total": total}
    assert current["started_at"] and current["resumes_at"] is None


def test_an_expired_lease_is_not_running(settings) -> None:
    unfinished(settings)
    leases.acquire(settings.storage.db_path, WEEK, "cli:dead", ttl=60, now=TUESDAY)
    assert status(settings, TUESDAY + timedelta(minutes=5))["current"]["state"] == "waiting"


def test_waiting_resumes_on_the_next_trigger(settings) -> None:
    unfinished(settings, "theming")
    data = status(settings, TUESDAY)
    current = data["current"]
    assert (current["state"], current["stage"], current["progress"]) == ("waiting", "theming", None)
    assert current["resumes_at"] == "2026-11-24T12:30:00Z"
    assert data["schedule"]["next_run_at"] == "2026-11-24T12:30:00Z"
    assert data["latest"] is None  # an unfinished run is never on the dashboard


def test_waiting_on_a_paused_job(settings) -> None:
    unfinished(settings)
    queue = JobQueue(settings.storage.db_path, clock=Clock(TUESDAY))
    job = queue.enqueue("analysis", WEEK)
    resume = TUESDAY + timedelta(hours=7)
    queue.update(job.job_id, status="paused", next_attempt_at=resume)
    current = status(settings, TUESDAY)["current"]
    assert current["state"] == "waiting"
    assert current["resumes_at"] == "2026-11-24T17:00:00Z"


def test_stalled_when_the_retries_ran_out(settings) -> None:
    unfinished(settings)
    data = status(settings, FRIDAY)
    assert (data["current"]["state"], data["current"]["stage"]) == ("stalled", "classifying")
    assert data["schedule"]["next_run_week"] == "2026-W49"


@pytest.mark.parametrize("run_status", ["aborted", "done"])
def test_needs_attention(settings, run_status: str) -> None:
    unfinished(settings, run_status)  # aborted, or done but never finalised
    data = status(settings, TUESDAY)
    assert data["current"]["state"] == "needs_attention" and data["current"]["stage"] is None
    assert data["schedule"]["next_run_week"] == "2026-W49"


def test_status_reveals_no_error_text(settings) -> None:
    unfinished(settings)
    with PulseStore(settings.storage.db_path) as store:
        store.set_status(WEEK, "classifying", "secret internal /path/to/thing")
    r = TestClient(create_app(settings, clock=Clock(TUESDAY))).get("/api/v1/status")
    assert "secret internal" not in r.text


def test_cli_prints_the_schedule_the_task_scheduler_installs() -> None:
    import json

    from typer.testing import CliRunner

    from pulse.main import app as cli
    from tests.conftest import REPO_CONFIG

    result = CliRunner().invoke(cli, ["--config", str(REPO_CONFIG), "schedule"])
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert {k: body[k] for k in ("weekday", "time", "retry_every_hours", "retry_for_days")} == {
        "weekday": "monday",
        "time": "09:00",
        "retry_every_hours": 3,
        "retry_for_days": 3,
    }
    assert body["next_weekly_start"].endswith("T09:00+05:30")
