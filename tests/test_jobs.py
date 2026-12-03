"""P14: background analysis jobs, the run lease and the CLI's job-mode exit contract.

Jobs are queued by the backend (the schedule, report delivery); no HTTP route starts an
analysis. The operator can watch and cancel jobs with the admin token.

Every worker test uses ``tests/job_stub.py`` as the command, so no LLM is involved."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pulse.api import create_app
from pulse.jobs import Job, JobConflict, JobQueue, JobWorker
from pulse.store import PulseStore
from pulse.store import lease as leases
from tests.analytics_world import WEEK, build_run, make_world
from tests.conftest import REPO_CONFIG
from tests.test_api import AUTH, api_settings

STUB = Path(__file__).with_name("job_stub.py")
OPEN_WEEK = "2026-W46"  # not analysed yet


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class Plans:
    """Per-job stub plans; ``set(kind, steps)`` applies to jobs of that kind."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.by_kind: dict[str, list[dict]] = {}

    def set(self, kind: str, steps: list[dict]) -> None:
        self.by_kind[kind] = steps

    def path(self, job: Job) -> Path:
        p = self.root / f"plan-{job.job_id}.json"
        if not p.exists():
            steps = self.by_kind.get(job.kind, [{"exit": 0}])
            p.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        return p

    def calls(self, job: Job) -> list[str]:
        calls = self.path(job).with_name(self.path(job).name + ".calls")
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    def command(self, job: Job, result: Path) -> list[str]:
        return [sys.executable, str(STUB), str(self.path(job)), str(result)]


@pytest.fixture
def env(tmp_path: Path):
    settings = api_settings(tmp_path)
    with PulseStore(settings.storage.db_path) as store:
        build_run(store, make_world())  # W48: finalised
    clock = Clock()
    plans = Plans(tmp_path)
    queue = JobQueue(settings.storage.db_path, clock=clock)
    worker = JobWorker(
        settings.storage.db_path,
        settings.storage.data_dir,
        command=plans.command,
        queue=queue,
        clock=clock,
        poll_seconds=0.05,
        heartbeat_seconds=0.1,
        stop_grace_seconds=2,
    )
    return SimpleNamespace(
        settings=settings, clock=clock, plans=plans, queue=queue, worker=worker, tmp=tmp_path
    )


def wait_for(predicate, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


# --- queue ------------------------------------------------------------------------------


def test_duplicate_enqueue_is_refused_while_active(env) -> None:
    q = env.queue
    first = q.enqueue("analysis", OPEN_WEEK)
    with pytest.raises(JobConflict) as exc:
        q.enqueue("analysis", OPEN_WEEK)
    assert exc.value.job.job_id == first.job_id
    q.enqueue("report_doc", OPEN_WEEK)  # another kind is fine
    q.enqueue("analysis", "2026-W45")  # another week is fine
    q.finish(first.job_id, "succeeded")
    q.enqueue("analysis", OPEN_WEEK)  # finished jobs don't block


def test_no_http_route_starts_an_analysis(env) -> None:
    """Analyses start only on the backend's schedule: the API has no route that queues one,
    even with the admin token. Jobs are queued by the backend itself."""
    app = create_app(env.settings, clock=env.clock)
    app.state.worker = SimpleNamespace(alive=True, wake=lambda: None)  # idle: jobs stay queued
    with TestClient(app) as client:
        for body in (None, {"run_week": OPEN_WEEK}):
            r = client.post("/api/v1/analysis-jobs", json=body, headers=AUTH)
            assert r.status_code == 405 and r.json()["error"]["code"] == "method_not_allowed"
        assert env.queue.list()[1] == 0


def test_operator_can_watch_jobs(env) -> None:
    env.queue.enqueue("analysis", "2026-W40")
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    app = create_app(env.settings, clock=env.clock)
    with TestClient(app) as client:
        listed = client.get("/api/v1/analysis-jobs?kind=analysis", headers=AUTH).json()
        assert listed["meta"]["total"] == 2
        got = client.get(f"/api/v1/analysis-jobs/{job.job_id}", headers=AUTH).json()["data"]
        assert got["job_id"] == job.job_id and got["status"] == "queued"
        assert "log_path" not in got and "pid" not in got
        assert client.get("/api/v1/analysis-jobs/0123456789abcdef", headers=AUTH).status_code == 404
        assert client.get("/api/v1/analysis-jobs").status_code == 401  # never the dashboard's


# --- worker: outcomes -----------------------------------------------------------------


def test_success(env) -> None:
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    assert env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert (job.status, job.attempt, job.error) == ("succeeded", 1, None)
    assert job.finished_at == env.clock.now
    assert env.plans.calls(job) == [f"job:{job.job_id}:1"]  # the lease owner it was given
    log = Path(job.log_path)
    assert log.parent == env.settings.storage.data_dir / "logs" / "jobs" and log.is_file()
    assert not env.worker.run_once()  # nothing left


def test_paused_job_is_requeued_and_resumes(env) -> None:
    env.plans.set(
        "analysis", [{"exit": 75, "retry_after": 120, "error": "Groq daily cap"}, {"exit": 0}]
    )
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.status == "paused" and job.error == "Groq daily cap"
    assert job.next_attempt_at == env.clock.now + timedelta(seconds=120)
    assert not env.worker.run_once()  # not due yet
    env.clock.advance(121)
    assert env.worker.run_once()  # the same job resumes; nothing is re-queued as new
    job = env.queue.get(job.job_id)
    assert (job.status, job.attempt) == ("succeeded", 2)
    assert env.queue.list()[1] == 1


def test_a_tiny_retry_after_is_clamped(env) -> None:
    env.plans.set("analysis", [{"exit": 75, "retry_after": 0}])
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.run_once()
    assert env.queue.get(job.job_id).next_attempt_at == env.clock.now + timedelta(seconds=5)


def test_failure_keeps_the_cli_error(env) -> None:
    env.plans.set("analysis", [{"exit": 1, "error": "IngestError: too few reviews"}])
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert (job.status, job.error) == ("failed", "IngestError: too few reviews")


def test_failure_without_a_result_file(env) -> None:
    env.plans.set("analysis", [{"exit": 3, "no_result": True}])
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.status == "failed" and "exit code 3" in job.error


def test_interrupted_job_resumes_once(env) -> None:
    env.plans.set("analysis", [{"exit": 130}, {"exit": 130}])
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.status == "queued" and job.progress["resumes"] == 1
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.status == "interrupted" and job.attempt == 2


def test_progress_comes_from_the_run(env) -> None:
    world = make_world("2026-W45", empty_week=None)
    with PulseStore(env.settings.storage.db_path) as store:
        build_run(store, world, finalize=False)
        unlabel = [r.review_id for r in world.reviews[:40]]
        store.clear_labels("2026-W45", unlabel)
        store.set_status("2026-W45", "classifying")
    job = env.queue.enqueue("analysis", "2026-W45")
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.stage == "classifying"
    assert job.progress["labelled"] == len(world.reviews) - 40
    assert job.progress["total"] == len(world.reviews)


# --- recovery, cancel ---------------------------------------------------------------------


def test_orphaned_running_job_is_resumed_once(env) -> None:
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.queue.claim(job.job_id)  # the server died while this was running
    (recovered,) = env.worker.recover()
    assert recovered.status == "queued" and recovered.progress["resumes"] == 1
    env.queue.claim(job.job_id)  # and died again
    (again,) = env.worker.recover()
    assert again.status == "interrupted" and again.finished_at is not None


def test_restarting_the_server_resumes_the_run(env) -> None:
    """A job left running by a killed server is picked up by the next one's worker."""
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.queue.claim(job.job_id)
    app = create_app(env.settings, worker=env.worker, clock=env.clock)
    with TestClient(app) as client:  # startup: recover + start the worker thread
        done = wait_for(lambda: (j := env.queue.get(job.job_id)).status == "succeeded" and j)
        assert done.attempt == 2 and done.progress["resumes"] == 1
        body = client.get(f"/api/v1/analysis-jobs/{job.job_id}", headers=AUTH).json()["data"]
        assert body["status"] == "succeeded" and body["progress"]["resumes"] == 1
    assert not env.worker.alive  # stopped with the app


def test_cancel_a_queued_job(env) -> None:
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    cancelled = env.queue.request_cancel(job.job_id)
    assert cancelled.status == "cancelled"
    assert not env.worker.run_once()


def test_cancel_a_running_job_stops_its_process(env) -> None:
    env.plans.set("analysis", [{"exit": 0, "sleep": 60}])
    app = create_app(env.settings, worker=env.worker, clock=env.clock)
    with TestClient(app) as client:
        job_id = env.queue.enqueue("analysis", OPEN_WEEK).job_id  # as the schedule would
        env.worker.wake()
        wait_for(lambda: env.queue.get(job_id).status == "running" and env.queue.get(job_id).pid)
        started = time.monotonic()
        c = client.post(f"/api/v1/analysis-jobs/{job_id}/cancel", headers=AUTH)
        assert c.status_code == 202 and c.json()["data"]["cancel_requested"]
        job = wait_for(lambda: (j := env.queue.get(job_id)).status == "cancelled" and j)
        assert time.monotonic() - started < 15
        assert "resumable" in job.error
        again = client.post(f"/api/v1/analysis-jobs/{job_id}/cancel", headers=AUTH)
        assert again.status_code == 409 and again.json()["error"]["code"] == "job_finished"


def test_a_graceful_stop_requeues_without_using_the_resume(env) -> None:
    env.plans.set("analysis", [{"exit": 0, "sleep": 60}, {"exit": 0}])
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.start()
    wait_for(lambda: env.queue.get(job.job_id).pid)
    env.worker.stop()
    job = env.queue.get(job.job_id)
    assert job.status == "queued" and "resumes" not in job.progress


# --- lease --------------------------------------------------------------------------------


def test_worker_waits_while_a_cli_run_holds_the_lease(env) -> None:
    db = env.settings.storage.db_path
    held = leases.acquire(db, OPEN_WEEK, "cli:laptop:42", ttl=120, now=env.clock.now)
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    assert not env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.status == "queued" and job.next_attempt_at == held.expires_at
    assert "cli:laptop:42" in job.error and env.plans.calls(job) == []
    leases.release(db, OPEN_WEEK, "cli:laptop:42")
    env.clock.advance(121)
    assert env.worker.run_once()
    assert env.queue.get(job.job_id).status == "succeeded"


def test_cli_refuses_while_a_job_holds_the_lease(env, monkeypatch) -> None:
    cfg = env.tmp / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    db = env.tmp / "data" / "pulse.db"
    with PulseStore(db):
        pass
    leases.acquire(db, OPEN_WEEK, "job:abc:1", ttl=120)
    result = CliRunner().invoke(app_cli(), ["--config", str(cfg), "run", "--week", OPEN_WEEK])
    assert result.exit_code == 1
    assert f"{OPEN_WEEK} is being processed by job:abc:1" in result.stderr


def test_the_job_subprocess_holds_and_releases_the_lease(env) -> None:
    db = str(env.settings.storage.db_path)
    env.plans.set("analysis", [{"exit": 0, "sleep": 1.0, "lease_db": db, "run_week": OPEN_WEEK}])
    job = env.queue.enqueue("analysis", OPEN_WEEK)
    env.worker.start()
    try:
        held = wait_for(lambda: leases.current(db, OPEN_WEEK))
        assert held.owner == f"job:{job.job_id}:1"
        with pytest.raises(leases.LeaseConflict):
            leases.acquire(db, OPEN_WEEK, "cli:someone")
        wait_for(lambda: env.queue.get(job.job_id).status == "succeeded")
    finally:
        env.worker.stop()
    assert leases.current(db, OPEN_WEEK) is None  # released on exit


def test_lease_expiry_and_renewal(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    with PulseStore(db):
        pass
    t0 = datetime(2026, 12, 2, tzinfo=UTC)
    leases.acquire(db, WEEK, "a", ttl=60, now=t0)
    with pytest.raises(leases.LeaseConflict):
        leases.acquire(db, WEEK, "b", ttl=60, now=t0 + timedelta(seconds=30))
    leases.acquire(db, WEEK, "a", ttl=60, now=t0 + timedelta(seconds=50))  # renew
    with pytest.raises(leases.LeaseConflict):
        leases.acquire(db, WEEK, "b", ttl=60, now=t0 + timedelta(seconds=100))
    assert leases.acquire(db, WEEK, "b", ttl=60, now=t0 + timedelta(seconds=111)).owner == "b"
    with leases.hold(db, "2026-W40", "c", ttl=0.3):
        time.sleep(0.5)  # renewed in the background
        assert leases.current(db, "2026-W40").owner == "c"
    assert leases.current(db, "2026-W40") is None


# --- the CLI's job mode ---------------------------------------------------------------------


def app_cli():
    from pulse.main import app

    return app


@pytest.fixture
def cli_cfg(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    return cfg


def _run(cfg: Path, result: Path):
    return CliRunner().invoke(
        app_cli(),
        [
            "--config",
            str(cfg),
            "run",
            "--week",
            OPEN_WEEK,
            "--dry-run",
            "--result-json",
            str(result),
        ],
    )


def test_cli_exit_75_with_retry_after_on_the_groq_cap(cli_cfg, tmp_path, monkeypatch) -> None:
    from pulse.llm import LLMTransientError

    def capped(*a, **k):
        raise LLMTransientError(
            "Groq rate limit: next window in 3600s", stage="classify", retry_after=3600
        )

    monkeypatch.setattr("pulse.main._ingest_stage", capped)
    result = tmp_path / "r.json"
    out = _run(cli_cfg, result)
    assert out.exit_code == 75
    body = json.loads(result.read_text(encoding="utf-8"))
    assert (
        body["status"] == "paused" and body["retry_after"] == 3600 and body["run_week"] == OPEN_WEEK
    )


def test_cli_exit_1_on_failure_and_130_on_interrupt(cli_cfg, tmp_path, monkeypatch) -> None:
    from pulse.ingest import IngestError

    monkeypatch.setattr(
        "pulse.main._ingest_stage", lambda *a, **k: (_ for _ in ()).throw(IngestError("no reviews"))
    )
    result = tmp_path / "r.json"
    assert _run(cli_cfg, result).exit_code == 1
    assert json.loads(result.read_text(encoding="utf-8"))["status"] == "failed"

    def interrupt(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr("pulse.main._ingest_stage", interrupt)
    assert _run(cli_cfg, result).exit_code == 130
    assert json.loads(result.read_text(encoding="utf-8"))["status"] == "interrupted"
    db = tmp_path / "data" / "pulse.db"
    assert leases.current(db, OPEN_WEEK) is None  # the lease is released either way


def test_without_result_json_the_old_exit_codes_stay(cli_cfg, monkeypatch) -> None:
    from pulse.llm import LLMTransientError

    def capped(*a, **k):
        raise LLMTransientError("cap", stage="classify", retry_after=60)

    monkeypatch.setattr("pulse.main._ingest_stage", capped)
    out = CliRunner().invoke(app_cli(), ["--config", str(cli_cfg), "run", "--week", OPEN_WEEK])
    assert out.exit_code == 1


def test_cli_exit_0_writes_ok(cli_cfg, tmp_path, monkeypatch) -> None:
    done = SimpleNamespace(details={}, skipped=True)
    for name in ("_ingest_stage", "_clean_stage"):
        monkeypatch.setattr(f"pulse.main.{name}", lambda *a, **k: done)
    monkeypatch.setattr("pulse.analysis.service.themes_stage", lambda *a, **k: done)
    monkeypatch.setattr("pulse.analysis.service.classify_stage", lambda *a, **k: done)
    monkeypatch.setattr("pulse.main._report_stages", lambda *a, **k: (done, done))
    result = tmp_path / "r.json"
    out = _run(cli_cfg, result)
    assert out.exit_code == 0, out.output
    assert json.loads(result.read_text(encoding="utf-8"))["status"] == "ok"


def test_default_command_lines() -> None:
    from pulse.jobs import default_command

    build = default_command(Path("C:/cfg/config.yaml"))
    job = Job(job_id="ab" * 8, kind="analysis", run_week=WEEK, status="running")
    argv = build(job, Path("r.json"))
    assert argv[1:4] == ["-m", "pulse", "--config"]
    assert argv[5:] == ["run", "--week", WEEK, "--result-json", "r.json", "--dry-run"]
    for kind, step in (("report_doc", "doc"), ("report_draft", "draft")):
        argv = build(Job(job_id="cd" * 8, kind=kind, run_week=WEEK, status="running"), Path("r"))
        assert argv[5] == "deliver" and argv[-2:] == ["--only", step]
    to = "a@example.com, b@example.com"
    draft = Job(
        job_id="ef" * 8,
        kind="report_draft",
        run_week=WEEK,
        status="running",
        progress={"draft_to": to},
    )
    assert build(draft, Path("r"))[-4:] == ["--only", "draft", "--to", to]


def test_a_scheduled_analysis_job_delivers_and_logs_the_week() -> None:
    """D14: the weekly schedule queues an ``analysis`` job with ``deliver: true``."""
    from pulse.jobs import default_command

    build = default_command(Path("C:/cfg/config.yaml"), Path("D:/data"))
    job = Job(
        job_id="ab" * 8,
        kind="analysis",
        run_week=WEEK,
        status="running",
        progress={"deliver": True},
    )
    argv = build(job, Path("r.json"))
    assert argv[3] == "--config"
    assert argv[5:7] == ["--log-file", str(Path("D:/data") / "logs" / f"{WEEK}.jsonl")]
    assert argv[7:] == ["run", "--week", WEEK, "--result-json", "r.json"]
    assert "--dry-run" not in argv
    # Without a data dir the log flag is left out; a plain analysis job still dry-runs.
    assert "--log-file" not in default_command(None)(job, Path("r"))
    plain = Job(job_id="cd" * 8, kind="analysis", run_week=WEEK, status="running")
    assert build(plain, Path("r"))[-1] == "--dry-run"
    assert "--log-file" not in build(plain, Path("r"))


def test_enqueue_params_survive_progress_updates(env) -> None:
    job = env.queue.enqueue("report_draft", OPEN_WEEK, params={"draft_to": "a@example.com"})
    assert job.progress == {"draft_to": "a@example.com"}
    job = env.queue.merge_progress(job.job_id, labelled=1, total=2)
    assert job.progress["draft_to"] == "a@example.com"


def test_job_table_constraint_backs_the_one_active_rule(env) -> None:
    env.queue.enqueue("analysis", OPEN_WEEK)
    conn = sqlite3.connect(env.settings.storage.db_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO job (job_id, kind, run_week, status, requested_at)"
            " VALUES ('x', 'analysis', ?, 'paused', 'now')",
            (OPEN_WEEK,),
        )
    conn.close()
