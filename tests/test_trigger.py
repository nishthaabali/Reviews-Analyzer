"""D14: the weekly schedule's decisions (:mod:`pulse.trigger`), its route, and the workflow.

GitHub Actions is the only scheduler. It calls ``POST /api/v1/schedule/trigger``; the backend
decides (first matching row wins): outside_window, delivered, needs_attention, active, busy,
too_many_failures, else queued. Every row is checked here with a frozen clock, plus the
route's auth and CORS, the workflow's cron lines against ``config.yaml`` and the Thursday
completion check run against a local fake API.

Run week 2026-W48 (Monday 23 Nov 2026): its window is 03:30 UTC that Monday up to 03:30 UTC
on Thursday 26 Nov.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from pulse import schedule
from pulse.api import create_app
from pulse.config import ScheduleConfig, load_settings
from pulse.jobs import JobQueue
from pulse.models import RunStatus
from pulse.obs import FIELDS_ATTR
from pulse.store import PulseStore
from pulse.store import lease as leases
from pulse.trigger import MAX_FAILED_JOBS, decide, fire, needs_attention
from tests.analysis_fakes import WEEK
from tests.analytics_world import build_run, make_world
from tests.conftest import REPO_CONFIG, REPO_ROOT
from tests.test_api import AUTH, api_settings

CFG = ScheduleConfig()
FIRST = datetime(2026, 11, 23, 3, 30, tzinfo=UTC)  # W48: Monday 09:00 IST
END = FIRST + timedelta(days=3)  # Thursday 09:00 IST: the window closes
TUESDAY = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)  # inside W48's window
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "weekly-analysis.yml"


@pytest.fixture
def store(tmp_path: Path):
    with PulseStore(tmp_path / "pulse.db") as s:
        yield s


@pytest.fixture
def queue(store: PulseStore) -> JobQueue:
    return JobQueue(store.path)


def attention(store: PulseStore) -> str | None:
    return needs_attention(
        store.get_run(WEEK),
        store.load_artifact(WEEK),
        draft_unconfirmed=store.draft_unconfirmed(WEEK),
    )


def reason(store: PulseStore, queue: JobQueue, now: datetime = TUESDAY) -> str | None:
    d = decide(store, queue, CFG, now)
    return None if d is None else d.reason


def unknown_draft(store: PulseStore, status: RunStatus = RunStatus.DELIVERY_FAILED) -> None:
    store.ensure_run(WEEK, 10)
    store.set_append_state(WEEK, "appended", doc_id="d" * 20, doc_url="u")
    event = store.add_delivery_event(WEEK, "draft")
    store.finish_delivery_event(event, "unknown", error="create_draft failed in transport")
    store.set_status(WEEK, status, "delivered: timeout")


# --- "needs a person" -----------------------------------------------------------------------


def test_a_week_that_never_ran_needs_nobody(store) -> None:
    assert attention(store) is None


def test_an_aborted_note_needs_a_person(store) -> None:
    store.ensure_run(WEEK, 10)
    store.set_status(WEEK, RunStatus.ABORTED, "validated: 260 words")
    found = attention(store)
    assert found is not None
    assert "validation" in found and f"pulse write --force --week {WEEK}" in found


def test_an_append_left_pending_needs_a_person(store) -> None:
    store.ensure_run(WEEK, 10)
    store.set_append_state(WEEK, "pending", doc_id="d" * 20, doc_url="u")
    store.set_status(WEEK, RunStatus.DELIVERY_FAILED, "delivered: timeout")
    found = attention(store)
    assert found is not None and "--confirm-append" in found


def test_an_unconfirmed_draft_needs_a_person(store) -> None:
    unknown_draft(store)
    found = attention(store)
    assert found is not None and "--confirm-draft" in found and "--retry-draft" in found


def test_a_draft_call_in_flight_is_not_a_person_s_job(store) -> None:
    """A ``pending`` draft event while the run is delivering may still be in flight."""
    store.ensure_run(WEEK, 10)
    store.add_delivery_event(WEEK, "draft")
    store.set_status(WEEK, RunStatus.DELIVERING)
    assert attention(store) is None


@pytest.mark.parametrize(
    "status", [RunStatus.PENDING, RunStatus.DELIVERY_FAILED, RunStatus.DONE], ids=str
)
def test_other_states_are_left_to_automation(store, status: RunStatus) -> None:
    """A transient delivery failure (nothing left pending) is retried by the next trigger."""
    store.ensure_run(WEEK, 10)
    store.set_status(WEEK, status, None)
    assert attention(store) is None


# --- the decision rows, in order ---------------------------------------------------------------


def test_window_bounds() -> None:
    assert schedule.in_window(WEEK, CFG, FIRST)
    assert schedule.in_window(WEEK, CFG, END - timedelta(seconds=1))
    assert not schedule.in_window(WEEK, CFG, FIRST - timedelta(seconds=1))
    assert not schedule.in_window(WEEK, CFG, END)


@pytest.mark.parametrize(
    "now",
    [FIRST - timedelta(minutes=1), END, datetime(2026, 11, 28, 12, tzinfo=UTC)],
    ids=["monday-early", "thursday-09:00-ist", "saturday"],
)
def test_row1_outside_the_window_does_nothing(store, queue, now) -> None:
    store.ensure_run(WEEK, 10)
    store.set_status(WEEK, RunStatus.ABORTED)  # even a week that needs a person
    d = fire(store, queue, CFG, now)
    assert (d.action, d.reason) == ("skipped", "outside_window")
    assert queue.list()[1] == 0


def test_row2_a_delivered_week_is_left_alone(store, queue) -> None:
    store.ensure_run(WEEK, 10)
    store.set_status(WEEK, RunStatus.DONE)
    queue.enqueue("report_draft", WEEK)  # row 2 comes before row 4
    assert reason(store, queue) == "delivered"


def test_finalised_is_not_delivered(store, queue) -> None:
    """C3: a week is finalised at validation, before delivery: it is queued to deliver."""
    world = make_world(WEEK)
    build_run(store, world)
    assert store.is_finalized(WEEK) and store.get_run(WEEK).status is not RunStatus.DONE
    assert reason(store, queue) is None


@pytest.mark.parametrize("case", ["aborted", "append_pending", "draft_unknown"])
def test_row3_needs_a_person_beats_an_active_job(store, queue, case) -> None:
    store.ensure_run(WEEK, 10)
    if case == "aborted":
        store.set_status(WEEK, RunStatus.ABORTED, "validation")
    elif case == "append_pending":
        store.set_append_state(WEEK, "pending", doc_id="d" * 20, doc_url="u")
        store.set_status(WEEK, RunStatus.DELIVERY_FAILED)
    else:
        unknown_draft(store)
    queue.enqueue("report_doc", WEEK)
    d = decide(store, queue, CFG, TUESDAY)
    assert d.reason == "needs_attention" and d.message


def test_row4_any_active_job_of_the_week(store, queue) -> None:
    job = queue.enqueue("report_doc", WEEK)
    d = decide(store, queue, CFG, TUESDAY)
    assert (d.reason, d.job_id) == ("active", job.job_id)
    queue.update(job.job_id, status="paused")
    assert reason(store, queue) == "active"


def test_row5_a_held_lease(store, queue) -> None:
    leases.acquire(store.path, WEEK, "cli:laptop:1", ttl=120, now=TUESDAY)
    assert reason(store, queue) == "busy"
    assert reason(store, queue, TUESDAY + timedelta(seconds=121)) is None  # expired


def failed_job(queue: JobQueue, status: str = "failed", deliver: bool = True) -> None:
    job = queue.enqueue("analysis", WEEK, params={"deliver": True} if deliver else None)
    queue.finish(job.job_id, status)


def test_row6_three_failed_runs_stop_the_retries(store, queue, caplog) -> None:
    for _ in range(MAX_FAILED_JOBS - 1):
        failed_job(queue)
    for status in ("cancelled", "interrupted"):  # the platform or a person, not the run
        failed_job(queue, status)
    failed_job(queue, deliver=False)  # a dashboard-era dry run doesn't count
    assert reason(store, queue) is None
    failed_job(queue)
    with caplog.at_level(logging.INFO, logger="pulse.trigger"):
        d = fire(store, queue, CFG, TUESDAY)
    assert (d.action, d.reason) == ("skipped", "too_many_failures")
    (rec,) = [r for r in caplog.records if fields(r).get("event") == "schedule.trigger"]
    assert rec.levelno == logging.ERROR


def test_row6_a_pause_is_not_a_failure(store, queue) -> None:
    for _ in range(MAX_FAILED_JOBS):
        job = queue.enqueue("analysis", WEEK, params={"deliver": True})
        queue.update(job.job_id, status="paused")
        queue.finish(job.job_id, "succeeded")
    assert reason(store, queue) is None


def test_row7_queues_one_delivering_analysis_and_a_repeat_is_active(store, queue) -> None:
    d = fire(store, queue, CFG, TUESDAY)
    assert (d.action, d.run_week, d.reason) == ("queued", WEEK, None)
    job = queue.get(d.job_id)
    assert (job.kind, job.status, job.progress) == ("analysis", "queued", {"deliver": True})
    again = fire(store, queue, CFG, TUESDAY + timedelta(hours=3))
    assert (again.action, again.reason, again.job_id) == ("skipped", "active", d.job_id)
    assert queue.list()[1] == 1


def test_a_failed_run_is_queued_again_by_the_next_trigger(store, queue) -> None:
    first = fire(store, queue, CFG, TUESDAY)
    queue.finish(first.job_id, "failed", error="MCP server down")
    second = fire(store, queue, CFG, TUESDAY + timedelta(hours=3))
    assert second.action == "queued" and second.job_id != first.job_id


def test_a_concurrent_enqueue_answers_active(store, queue, monkeypatch) -> None:
    """O2: cron and a manual dispatch at once: the loser gets ``active``, never an error."""
    winner = queue.enqueue("analysis", WEEK, params={"deliver": True})
    # the other trigger enqueued between this one's decision and its own enqueue
    monkeypatch.setattr("pulse.trigger.decide", lambda *a, **k: None)
    d = fire(store, queue, CFG, TUESDAY)
    assert (d.action, d.reason, d.job_id) == ("skipped", "active", winner.job_id)


def fields(record: logging.LogRecord) -> dict:
    return getattr(record, FIELDS_ATTR, {})


def test_every_call_is_logged_and_an_unfinished_previous_week_warns(store, queue, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="pulse.trigger"):
        fire(store, queue, CFG, TUESDAY)
        fire(store, queue, CFG, TUESDAY)
    events = [fields(r) for r in caplog.records]
    triggers = [e for e in events if e.get("event") == "schedule.trigger"]
    assert [(e["action"], e["reason"]) for e in triggers] == [
        ("queued", None),
        ("skipped", "active"),
    ]
    assert all(e["run_week"] == WEEK for e in triggers)
    (warned,) = [e for e in events if e.get("event") == "schedule.previous_unfinished"]
    assert warned == {
        "event": "schedule.previous_unfinished",
        "run_week": "2026-W47",
        "status": "not_started",
    }


def test_a_delivered_previous_week_does_not_warn(store, queue, caplog) -> None:
    store.ensure_run("2026-W47", 10)
    store.set_status("2026-W47", RunStatus.DONE)
    with caplog.at_level(logging.INFO, logger="pulse.trigger"):
        fire(store, queue, CFG, TUESDAY)
    assert not [r for r in caplog.records if "previous_unfinished" in str(fields(r))]


# --- the route ---------------------------------------------------------------------------------

W49_TUESDAY = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
TRIGGER = "/api/v1/schedule/trigger"


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def api(tmp_path: Path):
    settings = api_settings(tmp_path)
    with PulseStore(settings.storage.db_path) as s:
        build_run(s, make_world())  # W48, finalised
    clock = Clock(W49_TUESDAY)
    app = create_app(settings, clock=clock)
    woken: list[bool] = []
    app.state.worker = SimpleNamespace(alive=True, wake=lambda: woken.append(True))
    return SimpleNamespace(
        client=TestClient(app), app=app, clock=clock, settings=settings, woken=woken
    )


def test_route_queues_then_answers_active(api) -> None:
    r = api.client.post(TRIGGER, headers=AUTH)
    assert r.status_code == 202, r.text
    data = r.json()["data"]
    assert (data["action"], data["run_week"], data["reason"]) == ("queued", "2026-W49", None)
    assert r.headers["Location"] == f"/api/v1/analysis-jobs/{data['job_id']}"
    assert api.woken == [True]
    again = api.client.post(TRIGGER, headers=AUTH)
    assert again.status_code == 200
    assert again.json()["data"] | {"message": None} == {
        "action": "skipped",
        "run_week": "2026-W49",
        "reason": "active",
        "job_id": data["job_id"],
        "message": None,
    }
    jobs = api.client.get("/api/v1/analysis-jobs", headers=AUTH).json()
    assert jobs["meta"]["total"] == 1 and jobs["data"][0]["kind"] == "analysis"


def test_route_outside_the_window(api) -> None:
    api.clock.now = datetime(2026, 12, 4, 12, tzinfo=UTC)  # Friday
    r = api.client.post(TRIGGER, headers=AUTH)
    assert r.status_code == 200 and r.json()["data"]["reason"] == "outside_window"


def test_route_takes_no_week(api) -> None:
    """Nothing the caller sends picks a week or forces a re-run."""
    r = api.client.post(f"{TRIGGER}?run_week=2026-W48&force=true", headers=AUTH, json={"x": 1})
    assert r.status_code == 202 and r.json()["data"]["run_week"] == "2026-W49"


def test_route_needs_the_admin_token_not_a_share_token(api) -> None:
    link = api.client.post(
        "/api/v1/analyses/2026-W48/share-links", headers=AUTH, json={"label": "x"}
    ).json()["data"]
    for headers in ({}, {"Authorization": f"Bearer {link['token']}"}, {"Authorization": "x"}):
        r = api.client.post(TRIGGER, headers=headers)
        assert r.status_code == 401, headers
    assert JobQueue(api.settings.storage.db_path).list()[1] == 0


def test_route_needs_the_worker(api) -> None:
    api.app.state.worker = None
    r = api.client.post(TRIGGER, headers=AUTH)
    assert r.status_code == 503 and r.json()["error"]["code"] == "worker_unavailable"


def test_route_is_not_reachable_from_a_browser(api) -> None:
    site = {"Origin": "http://localhost:5173"}  # an allowed dashboard origin
    pre = {**site, "Access-Control-Request-Method": "POST"}
    preflight = api.client.options(
        TRIGGER, headers={**pre, "Access-Control-Request-Headers": "authorization"}
    )
    assert preflight.status_code != 200
    assert "access-control-allow-origin" not in preflight.headers
    post = api.client.post(TRIGGER, headers={**site, **AUTH})
    assert "access-control-allow-origin" not in post.headers
    # the dashboard's own routes keep their CORS
    ok = api.client.options("/api/v1/analyses/2026-W48/report/doc", headers=pre)
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"


# --- one schedule: the workflow's cron lines match config.yaml ----------------------------------


def _expand(field: str, low: int, high: int) -> set[int]:
    if field == "*":
        return set(range(low, high + 1))
    out: set[int] = set()
    for part in field.split(","):
        if "-" in part:
            a, b = part.split("-")
            out |= set(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


def cron_times(expr: str, start: datetime, days: int) -> set[datetime]:
    """The UTC instants a 5-field cron expression fires in ``[start, start + days)``."""
    minute, hour, dom, month, dow = expr.split()
    assert dom == "*" and month == "*", "only weekday schedules are expected"
    minutes, hours = _expand(minute, 0, 59), _expand(hour, 0, 23)
    weekdays = {d % 7 for d in _expand(dow, 0, 7)}  # cron: 0 or 7 = Sunday
    out = set()
    day0 = start.replace(hour=0, minute=0, second=0, microsecond=0)
    for i in range(-1, days + 1):
        day = day0 + timedelta(days=i)
        if (day.weekday() + 1) % 7 not in weekdays:  # Python Monday=0 -> cron Monday=1
            continue
        for h in hours:
            for m in minutes:
                at = day.replace(hour=h, minute=m)
                if start <= at < start + timedelta(days=days):
                    out.add(at)
    return out


def workflow() -> dict:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    doc["on"] = doc.pop(True, None) or doc.get("on")  # YAML 1.1 reads "on" as True
    return doc


def test_the_workflow_fires_exactly_the_configured_schedule() -> None:
    wf = workflow()
    crons = [c["cron"] for c in wf["on"]["schedule"]]
    check = wf["jobs"]["completion-check"]["if"].split("'")[1]
    assert check in crons and wf["jobs"]["trigger"]["if"] == f"github.event.schedule != '{check}'"
    cfg = load_settings(REPO_CONFIG).schedule
    for week in ("2026-W48", "2027-W01", "2027-W27"):
        monday = schedule.first_trigger(week, cfg) - timedelta(days=cfg.weekday_index)
        start = monday.replace(hour=0, minute=0)
        fired = set().union(*(cron_times(c, start, 7) for c in crons if c != check))
        assert sorted(fired) == schedule.triggers(week, cfg), week
        (completion,) = cron_times(check, start, 7)
        assert completion >= schedule.retry_window_end(week, cfg)  # after the last retry
    assert "workflow_dispatch" in wf["on"]
    assert wf["permissions"] == {}


def test_the_workflow_holds_no_secret() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets.PULSE_ADMIN_TOKEN" in text and "vars.PULSE_API_URL" in text
    assert "GROQ" not in text and "MCP_TOKEN" not in text


# --- the Thursday completion check ---------------------------------------------------------------


def completion_script() -> str:
    (step,) = workflow()["jobs"]["completion-check"]["steps"]
    assert step["shell"] == "python"
    return step["run"]


class FakeAPI(BaseHTTPRequestHandler):
    routes: dict[str, tuple[int, dict]] = {}
    seen_auth: list[str | None] = []

    def do_GET(self) -> None:  # noqa: N802
        FakeAPI.seen_auth.append(self.headers.get("Authorization"))
        code, body = FakeAPI.routes.get(self.path, (404, {"error": {"code": "not_found"}}))
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def fake_api():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAPI)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    FakeAPI.routes, FakeAPI.seen_auth = {}, []
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def run_check(url: str, tmp_path: Path, *, delivery: tuple[int, dict] | None):
    FakeAPI.routes["/api/v1/status"] = (
        200,
        {"data": {"current": {"run_week": "2026-W49", "state": "completed"}}},
    )
    if delivery is not None:
        FakeAPI.routes["/api/v1/analyses/2026-W49/report/delivery"] = delivery
    script = tmp_path / "check.py"
    script.write_text(completion_script(), encoding="utf-8")
    summary = tmp_path / "summary.md"
    env = {
        "API": url + "/",
        "TOKEN": "t" * 40,
        "RETRY_DELAY": "0",
        "GITHUB_STEP_SUMMARY": str(summary),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    }
    done = subprocess.run(
        [sys.executable, str(script)], env=env, capture_output=True, text=True, timeout=60
    )
    return done, summary


def report(doc: str, email: str) -> tuple[int, dict]:
    return 200, {"data": {"doc": {"status": doc}, "email": {"status": email}}}


def test_completion_check_passes_only_when_finalised_and_delivered(fake_api, tmp_path) -> None:
    done, summary = run_check(fake_api, tmp_path, delivery=report("generated", "drafted"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2026-W49 is complete" in done.stdout
    assert "doc=generated, email=drafted" in summary.read_text(encoding="utf-8")
    assert FakeAPI.seen_auth == [None, f"Bearer {'t' * 40}"]  # /status is public


@pytest.mark.parametrize(
    ("delivery", "expect"),
    [
        (None, "is not finalised"),  # the delivery route answers 404
        (report("failed", "not_requested"), "doc=failed"),
        (report("unknown", "not_requested"), "doc=unknown"),
        (report("generated", "unknown"), "email=unknown"),
        (report("generated", "pending"), "email=pending"),
        (report("generated", "failed"), "email=failed"),
        ((401, {"error": {"code": "unauthorized"}}), "HTTP 401"),
    ],
    ids=["404", "doc-failed", "doc-unknown", "email-unknown", "pending", "email-failed", "401"],
)
def test_completion_check_fails_otherwise(fake_api, tmp_path, delivery, expect) -> None:
    done, _ = run_check(fake_api, tmp_path, delivery=delivery)
    assert done.returncode == 1
    assert "::error::" in done.stdout and expect in done.stdout


# --- the scheduled job on the dashboard ---------------------------------------------------------


def test_status_follows_the_scheduled_job_and_the_dashboard_stays_on_the_last_week(api) -> None:
    """``/status`` shows the delivering job like any analysis; meanwhile, and after it fails,
    every dashboard page stays on the last finalised week (validation item 16, extended)."""
    c = api.client
    job_id = c.post(TRIGGER, headers=AUTH).json()["data"]["job_id"]
    queue = JobQueue(api.settings.storage.db_path)
    with PulseStore(api.settings.storage.db_path) as s:
        s.ensure_run("2026-W49", 10)
        s.set_status("2026-W49", RunStatus.CLASSIFYING)
    queue.claim(job_id)
    assert c.get("/api/v1/status").json()["data"]["current"]["state"] == "running"

    resume = W49_TUESDAY + timedelta(hours=2)
    queue.update(job_id, status="paused", next_attempt_at=resume)
    current = c.get("/api/v1/status").json()["data"]["current"]
    assert current["state"] == "waiting"
    assert datetime.fromisoformat(current["resumes_at"].replace("Z", "+00:00")) == resume

    def on_last_week() -> None:
        assert c.get("/api/v1/analyses/latest").json()["data"]["run_week"] == "2026-W48"
        listed = c.get("/api/v1/analyses").json()
        assert [a["run_week"] for a in listed["data"]] == ["2026-W48"]
        assert c.get("/api/v1/analyses/2026-W49/overview").status_code == 404
        assert c.get("/api/v1/status").json()["data"]["latest"]["run_week"] == "2026-W48"

    on_last_week()
    queue.finish(job_id, "failed", error="IngestError")
    with PulseStore(api.settings.storage.db_path) as s:
        s.set_status("2026-W49", RunStatus.ABORTED, "validation")
    on_last_week()
    r = c.post(TRIGGER, headers=AUTH).json()["data"]
    assert r["reason"] == "needs_attention"
