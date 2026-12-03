"""The ``job`` table: background analyses and report deliveries (implementation-plan P14).

Statuses:

* ``queued`` - waiting for the worker (``next_attempt_at`` may delay it);
* ``running`` - a subprocess is working on it;
* ``paused`` - stopped by the Groq daily cap; re-queued automatically at ``next_attempt_at``
  (a resume, never a re-run);
* ``succeeded`` / ``failed`` / ``cancelled`` - finished;
* ``interrupted`` - the process died twice; start it again by hand.

At most one job per (run week, kind) is active (``queued``, ``running`` or ``paused``); a
partial unique index enforces it. Each call uses its own short-lived connection, so the API
threads and the worker thread can share one :class:`JobQueue`.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

JobKind = Literal["analysis", "report_doc", "report_draft"]
KINDS: tuple[str, ...] = ("analysis", "report_doc", "report_draft")
ACTIVE: tuple[str, ...] = ("queued", "running", "paused")
FINISHED: tuple[str, ...] = ("succeeded", "failed", "cancelled", "interrupted")


def utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


class JobConflict(RuntimeError):
    """A job of this kind is already active for the week."""

    def __init__(self, job: Job) -> None:
        super().__init__(
            f"a {job.kind} job for {job.run_week} is already {job.status} ({job.job_id})"
        )
        self.job = job


@dataclass
class Job:
    job_id: str
    kind: str
    run_week: str
    status: str
    stage: str | None = None
    progress: dict[str, Any] = field(default_factory=dict)
    attempt: int = 0
    next_attempt_at: datetime | None = None
    pid: int | None = None
    heartbeat_at: datetime | None = None
    requested_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    log_path: str | None = None

    @property
    def active(self) -> bool:
        return self.status in ACTIVE

    @property
    def cancel_requested(self) -> bool:
        return bool(self.progress.get("cancel_requested"))

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> Job:
        return cls(
            job_id=r["job_id"],
            kind=r["kind"],
            run_week=r["run_week"],
            status=r["status"],
            stage=r["stage"],
            progress=json.loads(r["progress_json"] or "{}"),
            attempt=r["attempt"],
            next_attempt_at=_dt(r["next_attempt_at"]),
            pid=r["pid"],
            heartbeat_at=_dt(r["heartbeat_at"]),
            requested_at=_dt(r["requested_at"]),
            started_at=_dt(r["started_at"]),
            finished_at=_dt(r["finished_at"]),
            error=r["error"],
            log_path=r["log_path"],
        )


_COLUMNS = {
    "status",
    "stage",
    "progress",
    "attempt",
    "next_attempt_at",
    "pid",
    "heartbeat_at",
    "started_at",
    "finished_at",
    "error",
    "log_path",
}


class JobQueue:
    def __init__(self, db_path: Path | str, *, clock: Callable[[], datetime] = utcnow) -> None:
        self.db_path = Path(db_path)
        self.clock = clock
        self._schema_ready = False

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        if not self._schema_ready:
            from pulse.store import PulseStore  # creates/migrates the schema once

            PulseStore(self.db_path).close()
            self._schema_ready = True
        conn = sqlite3.connect(str(self.db_path), timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ reads

    def get(self, job_id: str) -> Job | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM job WHERE job_id = ?", (job_id,)).fetchone()
        return None if row is None else Job.from_row(row)

    def is_finalized(self, run_week: str) -> bool:
        with self._conn() as c:
            row = c.execute(
                "SELECT finalized_at FROM run WHERE run_week = ?", (run_week,)
            ).fetchone()
        return bool(row and row["finalized_at"])

    def active(self, run_week: str, kind: str | None = None) -> list[Job]:
        sql = f"SELECT * FROM job WHERE run_week = ? AND status IN {ACTIVE}"
        params: list[Any] = [run_week]
        if kind is not None:
            sql += " AND kind = ?"
            params.append(kind)
        with self._conn() as c:
            return [Job.from_row(r) for r in c.execute(sql, params).fetchall()]

    def list(
        self,
        *,
        kind: str | None = None,
        run_week: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[Job], int]:
        where, params = [], []
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if run_week:
            where.append("run_week = ?")
            params.append(run_week)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        with self._conn() as c:
            total = c.execute(f"SELECT COUNT(*) FROM job{clause}", params).fetchone()[0]
            rows = c.execute(
                f"SELECT * FROM job{clause} ORDER BY requested_at DESC, job_id LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [Job.from_row(r) for r in rows], int(total)

    # ------------------------------------------------------------------ writes

    def enqueue(self, kind: str, run_week: str, *, params: dict[str, Any] | None = None) -> Job:
        """Queue a job. Raises :class:`JobConflict` if one of this kind is already active.

        ``params`` (e.g. a draft's ``draft_to``) start the job's ``progress`` and stay there,
        so the worker can build the command line from them."""
        if kind not in KINDS:
            raise ValueError(f"unknown job kind {kind!r}")
        job_id = secrets.token_hex(8)
        try:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO job (job_id, kind, run_week, status, requested_at, progress_json)"
                    " VALUES (?, ?, ?, 'queued', ?, ?)",
                    (job_id, kind, run_week, _iso(self.clock()), json.dumps(params or {})),
                )
        except sqlite3.IntegrityError:
            existing = self.active(run_week, kind)
            if existing:
                raise JobConflict(existing[0]) from None
            raise
        job = self.get(job_id)
        assert job is not None
        return job

    def update(self, job_id: str, **changes: Any) -> Job:
        unknown = set(changes) - _COLUMNS
        if unknown:
            raise ValueError(f"unknown job fields {sorted(unknown)}")
        cols, params = [], []
        for key, value in changes.items():
            if key == "progress":
                cols.append("progress_json = ?")
                params.append(json.dumps(value, sort_keys=True))
            else:
                cols.append(f"{key} = ?")
                params.append(_iso(value) if isinstance(value, datetime) else value)
        with self._conn() as c:
            c.execute(f"UPDATE job SET {', '.join(cols)} WHERE job_id = ?", (*params, job_id))
        job = self.get(job_id)
        assert job is not None
        return job

    def merge_progress(self, job_id: str, **values: Any) -> Job:
        job = self.get(job_id)
        assert job is not None
        return self.update(job_id, progress={**job.progress, **values})

    def claim(self, job_id: str) -> Job | None:
        """Mark a queued or due paused job ``running`` (atomically). ``None`` if it was
        cancelled or taken meanwhile."""
        now = self.clock()
        with self._conn() as c:
            cur = c.execute(
                "UPDATE job SET status = 'running', attempt = attempt + 1, error = NULL,"
                " next_attempt_at = NULL, started_at = COALESCE(started_at, ?),"
                " heartbeat_at = ? WHERE job_id = ? AND status IN ('queued', 'paused')",
                (_iso(now), _iso(now), job_id),
            )
        return self.get(job_id) if cur.rowcount == 1 else None

    def due(self) -> list[Job]:
        """Queued and paused jobs whose time has come, oldest request first."""
        now = _iso(self.clock())
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM job WHERE status IN ('queued', 'paused')"
                " AND (next_attempt_at IS NULL OR next_attempt_at <= ?)"
                " ORDER BY requested_at, job_id",
                (now,),
            ).fetchall()
        return [Job.from_row(r) for r in rows]

    def finish(self, job_id: str, status: str, *, error: str | None = None) -> Job:
        assert status in FINISHED
        return self.update(job_id, status=status, error=error, finished_at=self.clock(), pid=None)

    def request_cancel(self, job_id: str) -> Job | None:
        """Cancel a job: at once if it hasn't started (or is paused), else ask the worker to
        stop its subprocess. ``None`` for an unknown job. Finished jobs are left as they are."""
        job = self.get(job_id)
        if job is None or not job.active:
            return job
        if job.status in ("queued", "paused"):
            with self._conn() as c:
                cur = c.execute(
                    "UPDATE job SET status = 'cancelled', finished_at = ?, next_attempt_at = NULL"
                    " WHERE job_id = ? AND status IN ('queued', 'paused')",
                    (_iso(self.clock()), job_id),
                )
            if cur.rowcount == 1:
                return self.get(job_id)
        return self.merge_progress(job_id, cancel_requested=True)

    def running(self) -> list[Job]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM job WHERE status = 'running'").fetchall()
        return [Job.from_row(r) for r in rows]
