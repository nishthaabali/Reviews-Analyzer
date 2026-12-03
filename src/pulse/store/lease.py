"""Run leases: at most one process works on a run week at a time (implementation-plan P14).

Both the CLI (``pulse run``, ``pulse deliver`` and the single-stage commands) and the job
worker take the lease of the week before touching it, so a manual run can't race a
background job. A lease has an owner and an expiry. The holder renews it while it works,
from a background thread, so a process that dies frees the week within one TTL.

Leases use their own short-lived connections, so they work from any thread.
"""

from __future__ import annotations

import logging
import os
import socket
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 120
OWNER_ENV = "PULSE_LEASE_OWNER"


class LeaseConflict(RuntimeError):
    """Another process holds the week's lease."""

    def __init__(self, run_week: str, holder: str, expires_at: datetime) -> None:
        super().__init__(
            f"{run_week} is being processed by {holder} (lease until "
            f"{expires_at.isoformat(timespec='seconds')}); try again when it has finished"
        )
        self.run_week = run_week
        self.holder = holder
        self.expires_at = expires_at


@dataclass(frozen=True)
class Lease:
    run_week: str
    owner: str
    expires_at: datetime


def default_owner() -> str:
    """``PULSE_LEASE_OWNER`` (set by the job worker for its subprocess), else this CLI."""
    return os.environ.get(OWNER_ENV) or f"cli:{socket.gethostname()}:{os.getpid()}"


def _now() -> datetime:
    return datetime.now(UTC)


def _connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def current(db_path: Path | str, run_week: str, *, now: datetime | None = None) -> Lease | None:
    """The week's unexpired lease, if any."""
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM run_lease WHERE run_week = ?", (run_week,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    expires = datetime.fromisoformat(row["expires_at"])
    if expires <= (now or _now()):
        return None
    return Lease(run_week, row["owner"], expires)


def acquire(
    db_path: Path | str,
    run_week: str,
    owner: str,
    *,
    ttl: float = DEFAULT_TTL_SECONDS,
    now: datetime | None = None,
) -> Lease:
    """Take (or renew) the week's lease for ``owner``. Raises :class:`LeaseConflict` if
    someone else holds an unexpired one."""
    now = now or _now()
    expires = now + timedelta(seconds=ttl)
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM run_lease WHERE run_week = ?", (run_week,)).fetchone()
        if row is not None and row["owner"] != owner:
            held_until = datetime.fromisoformat(row["expires_at"])
            if held_until > now:
                conn.execute("ROLLBACK")
                raise LeaseConflict(run_week, row["owner"], held_until)
        conn.execute(
            "INSERT INTO run_lease (run_week, owner, expires_at) VALUES (?, ?, ?)"
            " ON CONFLICT (run_week) DO UPDATE SET owner = excluded.owner,"
            " expires_at = excluded.expires_at",
            (run_week, owner, expires.isoformat()),
        )
        conn.execute("COMMIT")
    finally:
        conn.close()
    return Lease(run_week, owner, expires)


def release(db_path: Path | str, run_week: str, owner: str) -> None:
    conn = _connect(db_path)
    try:
        conn.execute("DELETE FROM run_lease WHERE run_week = ? AND owner = ?", (run_week, owner))
    finally:
        conn.close()


@contextmanager
def hold(
    db_path: Path | str,
    run_week: str,
    owner: str | None = None,
    *,
    ttl: float = DEFAULT_TTL_SECONDS,
    clock: Callable[[], datetime] = _now,
) -> Iterator[Lease]:
    """Hold the week's lease for the ``with`` block, renewing it every ``ttl / 3`` seconds."""
    owner = owner or default_owner()
    lease = acquire(db_path, run_week, owner, ttl=ttl, now=clock())
    stop = threading.Event()

    def renew() -> None:
        while not stop.wait(ttl / 3):
            try:
                acquire(db_path, run_week, owner, ttl=ttl, now=clock())
            except LeaseConflict as exc:  # someone took it after it expired: stop renewing
                log.error("lease %s: lost to %s", run_week, exc.holder)
                return
            except sqlite3.Error as exc:
                log.warning("lease %s: renewal failed: %s", run_week, exc)

    thread = threading.Thread(target=renew, name=f"lease-{run_week}", daemon=True)
    thread.start()
    try:
        yield lease
    finally:
        stop.set()
        thread.join(timeout=5)
        try:
            release(db_path, run_week, owner)
        except sqlite3.Error as exc:
            log.warning("lease %s: release failed (it expires on its own): %s", run_week, exc)
