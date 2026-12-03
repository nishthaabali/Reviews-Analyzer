"""The job worker: one thread that runs queued jobs, one at a time, as CLI subprocesses.

* **Command:** ``python -m pulse --config <config> run --week W --dry-run --result-json <path>``
  for an analysis. An analysis queued with ``deliver: true`` (the weekly schedule, D14) drops
  ``--dry-run``, so the run finishes and delivers the week, and adds
  ``--log-file <data_dir>/logs/W.jsonl``. ``deliver --week W --only doc|draft --result-json
  <path>`` for the report buttons (plus ``--to <emails>`` for a draft queued with
  recipients). Output goes to
  ``data/logs/jobs/<job_id>.log`` (appended across attempts).
* **Exit codes:** ``0`` succeeded; ``75`` paused on the Groq cap: re-queued at
  ``next_attempt_at`` from the result's ``retry_after`` (a resume: finished stages are
  skipped); ``130`` interrupted; anything else failed.
* **Lease:** the subprocess holds the week's run lease as ``job:<id>:<attempt>``. Before
  starting, the worker checks nobody else (a manual CLI run) holds it; if someone does, the
  job waits until that lease expires.
* **Progress:** every few seconds the worker copies the run's stage into the job, plus
  ``labelled / total`` reviews while classifying.
* **Cancel:** stops the subprocess; the run stays resumable.
* **Recovery:** on start, a job left ``running`` by a server that died is resumed once
  (re-queued); a second time it becomes ``interrupted``. A graceful stop re-queues the
  running job without counting it.
* **Backup (R6):** before a scheduled (``deliver: true``) run first starts, the worker takes
  a verified ``pre-<week>`` backup of the database into ``<data_dir>/backups``. Resumes and
  later runs of the same week reuse it. A failed backup fails the job instead of running
  without one.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pulse import obs
from pulse.jobs.queue import Job, JobQueue, utcnow
from pulse.store.lease import OWNER_ENV
from pulse.store.lease import current as current_lease

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_PAUSED = 75
EXIT_INTERRUPTED = 130
DEFAULT_RETRY_SECONDS = 60.0
MIN_RETRY_SECONDS = 5.0
MAX_RESUMES = 1

Command = Callable[[Job, Path], list[str]]


def default_command(config_path: Path | None, data_dir: Path | None = None) -> Command:
    """The CLI line for a job. ``data_dir`` places a scheduled run's per-week JSON log
    (``<data_dir>/logs/<week>.jsonl``); without it, that log isn't written."""

    def build(job: Job, result_path: Path) -> list[str]:
        base = [sys.executable, "-m", "pulse"]
        if config_path is not None:
            base += ["--config", str(config_path)]
        tail = ["--week", job.run_week, "--result-json", str(result_path)]
        if job.kind == "analysis":
            if job.progress.get("deliver"):
                # The scheduled run (D14): finish the week and deliver it.
                if data_dir is not None:
                    log_file = Path(data_dir) / "logs" / f"{job.run_week}.jsonl"
                    base += ["--log-file", str(log_file)]
                return [*base, "run", *tail]
            return [*base, "run", *tail, "--dry-run"]
        step = {"report_doc": "doc", "report_draft": "draft"}[job.kind]
        argv = [*base, "deliver", *tail, "--only", step]
        if step == "draft" and job.progress.get("draft_to"):
            argv += ["--to", str(job.progress["draft_to"])]
        return argv

    return build


def owner_of(job: Job) -> str:
    return f"job:{job.job_id}:{job.attempt}"


class JobWorker:
    def __init__(
        self,
        db_path: Path,
        data_dir: Path,
        *,
        command: Command,
        queue: JobQueue | None = None,
        poll_seconds: float = 1.0,
        heartbeat_seconds: float = 2.0,
        stop_grace_seconds: float = 10.0,
        clock: Callable[[], datetime] = utcnow,
        env: dict[str, str] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.queue = queue or JobQueue(db_path, clock=clock)
        self.jobs_dir = Path(data_dir) / "jobs"
        self.logs_dir = Path(data_dir) / "logs" / "jobs"
        self.backups_dir = Path(data_dir) / "backups"
        self.command = command
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.stop_grace_seconds = stop_grace_seconds
        self.clock = clock
        self.env = env or {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None

    # ------------------------------------------------------------------ lifecycle

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        self.recover()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="pulse-job-worker", daemon=True)
        self._thread.start()
        log.info("jobs: worker started", extra=obs.fields(event="jobs.worker_start"))

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
        log.info("jobs: worker stopped", extra=obs.fields(event="jobs.worker_stop"))

    def wake(self) -> None:
        """A job was queued or cancelled: look now instead of at the next poll."""
        self._wake.set()

    def recover(self) -> list[Job]:
        """Jobs left ``running`` by a process that died: resume each once."""
        recovered = []
        for job in self.queue.running():
            resumes = int(job.progress.get("resumes", 0))
            if resumes < MAX_RESUMES:
                job = self.queue.update(
                    job.job_id,
                    status="queued",
                    pid=None,
                    error="interrupted (the server stopped); resuming",
                    progress={**job.progress, "resumes": resumes + 1},
                )
                event = "jobs.orphan_resumed"
            else:
                job = self.queue.finish(
                    job.job_id,
                    "interrupted",
                    error="interrupted again; start the job again to resume the run",
                )
                event = "jobs.orphan_interrupted"
            log.warning(
                "jobs: %s %s for %s was running when the server stopped -> %s",
                job.kind,
                job.job_id,
                job.run_week,
                job.status,
                extra=obs.fields(event=event, job_id=job.job_id, run_week=job.run_week),
            )
            recovered.append(job)
        return recovered

    # ------------------------------------------------------------------ loop

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                ran = self.run_once()
            except Exception:  # keep the worker alive; the job is marked failed in run_job
                log.exception("jobs: worker loop error")
                ran = False
            if not ran:
                self._wake.wait(self.poll_seconds)
                self._wake.clear()

    def run_once(self) -> bool:
        """Run the next due job, if any. Returns whether one ran."""
        for job in self.queue.due():
            if self._stop.is_set():
                return False
            holder = current_lease(self.db_path, job.run_week, now=self.clock())
            if holder is not None and not holder.owner.startswith(f"job:{job.job_id}:"):
                # Someone else (a manual CLI run) is working on the week: wait for it.
                if job.next_attempt_at != holder.expires_at:
                    self.queue.update(
                        job.job_id,
                        next_attempt_at=holder.expires_at,
                        error=f"waiting: {job.run_week} is being processed by {holder.owner}",
                    )
                continue
            if holder is not None:
                # An earlier attempt of this job may still be running: wait for its lease.
                self.queue.update(job.job_id, next_attempt_at=holder.expires_at)
                continue
            claimed = self.queue.claim(job.job_id)
            if claimed is not None:
                self.run_job(claimed)
                return True
        return False

    # ------------------------------------------------------------------ one job

    def _pre_run_backup(self, job: Job) -> Job | None:
        """R6: a ``pre-<week>`` backup before a scheduled run's first attempt. Returns the
        failed job if the backup couldn't be made, else ``None``."""
        if job.kind != "analysis" or not job.progress.get("deliver"):
            return None
        if job.progress.get("pre_backup"):
            return None
        from pulse.store.backup import BackupError, backup_database, has_backup

        label = f"pre-{job.run_week}"
        context = {"job_id": job.job_id, "run_week": job.run_week}
        if has_backup(self.backups_dir, label):  # an earlier job of this week took it
            self.queue.merge_progress(job.job_id, pre_backup="existing")
            return None
        try:
            report = backup_database(self.db_path, self.backups_dir, label, clock=self.clock)
        except (BackupError, OSError, sqlite3.Error) as exc:
            log.error(
                "jobs: pre-run backup for %s failed: %s",
                job.run_week,
                exc,
                extra=obs.fields(event="jobs.backup_failed", **context),
            )
            return self.queue.finish(job.job_id, "failed", error=f"pre-run backup failed: {exc}")
        self.queue.merge_progress(job.job_id, pre_backup=report.path.name)
        log.info(
            "jobs: backed up the database before %s: %s",
            job.run_week,
            report.path.name,
            extra=obs.fields(
                event="jobs.backup", backup=report.path.name, counts=report.counts, **context
            ),
        )
        return None

    def run_job(self, job: Job) -> Job:
        failed = self._pre_run_backup(job)
        if failed is not None:
            return failed
        job = self.queue.get(job.job_id) or job
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        result_path = self.jobs_dir / f"{job.job_id}.result.json"
        result_path.unlink(missing_ok=True)
        log_path = self.logs_dir / f"{job.job_id}.log"
        env = {
            **os.environ,
            **self.env,
            OWNER_ENV: owner_of(job),
            "PULSE_JOB_ID": job.job_id,
            "PYTHONIOENCODING": "utf-8",
        }
        context = {"job_id": job.job_id, "run_week": job.run_week, "kind": job.kind}
        try:
            argv = self.command(job, result_path)
            with log_path.open("ab") as out:
                out.write(f"\n=== attempt {job.attempt} at {self.clock().isoformat()}\n".encode())
                out.flush()
                self._proc = subprocess.Popen(
                    argv, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=os.getcwd()
                )
        except Exception as exc:
            log.exception("jobs: could not start %s", job.job_id)
            self._proc = None
            return self.queue.finish(job.job_id, "failed", error=f"could not start: {exc}")
        job = self.queue.update(job.job_id, pid=self._proc.pid, log_path=str(log_path))
        log.info(
            "jobs: %s %s for %s started (attempt %d)",
            job.kind,
            job.job_id,
            job.run_week,
            job.attempt,
            extra=obs.fields(event="jobs.start", attempt=job.attempt, **context),
        )
        stopped_by = self._watch(job)
        code = self._proc.returncode
        self._proc = None
        result = self._read_result(result_path)
        job = self._settle(job, code, result, stopped_by)
        self._update_progress(job)
        log.info(
            "jobs: %s %s for %s -> %s (exit %s)",
            job.kind,
            job.job_id,
            job.run_week,
            job.status,
            code,
            extra=obs.fields(event="jobs.end", status=job.status, exit_code=code, **context),
        )
        return job

    def _watch(self, job: Job) -> str | None:
        """Wait for the subprocess, heartbeating. Returns ``"cancel"`` or ``"stop"`` if the
        worker ended it, else ``None``."""
        assert self._proc is not None
        last_beat = 0.0
        while True:
            try:
                self._proc.wait(timeout=0.2)
                return None
            except subprocess.TimeoutExpired:
                pass
            if self._stop.is_set():
                self._terminate()
                return "stop"
            if time.monotonic() - last_beat >= self.heartbeat_seconds:
                last_beat = time.monotonic()
                current = self.queue.get(job.job_id)
                if current is not None and current.cancel_requested:
                    self._terminate()
                    return "cancel"
                self.queue.update(job.job_id, heartbeat_at=self.clock())
                self._update_progress(job)

    def _terminate(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        if os.name != "nt":  # let the CLI write its result and release the lease
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=self.stop_grace_seconds)
                return
            except subprocess.TimeoutExpired:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=self.stop_grace_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    @staticmethod
    def _read_result(path: Path) -> dict[str, Any]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _settle(
        self, job: Job, code: int | None, result: dict[str, Any], stopped_by: str | None
    ) -> Job:
        error = result.get("error")
        if stopped_by == "cancel":
            return self.queue.finish(
                job.job_id, "cancelled", error="cancelled; the run is resumable"
            )
        if stopped_by == "stop":
            return self.queue.update(
                job.job_id,
                status="queued",
                pid=None,
                error="the server stopped; the job resumes when it starts again",
            )
        if code == EXIT_OK:
            return self.queue.finish(job.job_id, "succeeded")
        if code == EXIT_PAUSED:
            retry = result.get("retry_after")
            seconds = max(
                float(retry) if retry is not None else DEFAULT_RETRY_SECONDS, MIN_RETRY_SECONDS
            )
            return self.queue.update(
                job.job_id,
                status="paused",
                pid=None,
                next_attempt_at=self.clock() + timedelta(seconds=seconds),
                error=error or "paused on the LLM provider's rate limit",
            )
        if code == EXIT_INTERRUPTED:
            resumes = int(job.progress.get("resumes", 0))
            if resumes < MAX_RESUMES:
                return self.queue.update(
                    job.job_id,
                    status="queued",
                    pid=None,
                    error="interrupted; resuming",
                    progress={**job.progress, "resumes": resumes + 1},
                )
            return self.queue.finish(job.job_id, "interrupted", error="interrupted again")
        return self.queue.finish(
            job.job_id, "failed", error=error or f"exit code {code}; see the job log"
        )

    def _update_progress(self, job: Job) -> None:
        """Copy the run's stage (and classification progress) into the job."""
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=5)
            try:
                row = conn.execute(
                    "SELECT status FROM run WHERE run_week = ?", (job.run_week,)
                ).fetchone()
                labelled, total = conn.execute(
                    "SELECT COUNT(theme_id), COUNT(*) FROM review WHERE run_week = ?",
                    (job.run_week,),
                ).fetchone()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            log.debug("jobs: progress read failed: %s", exc)
            return
        current = self.queue.get(job.job_id)
        if current is None or row is None:
            return
        progress = {**current.progress, "labelled": int(labelled), "total": int(total)}
        self.queue.update(job.job_id, stage=row[0], progress=progress)
