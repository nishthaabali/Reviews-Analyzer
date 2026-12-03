"""Consistent backups and restores of ``pulse.db`` (deployment-plan §3.4, R6).

The database runs in WAL mode, so the ``.db`` file alone can miss recent commits that are
still in ``-wal``. It is never copied directly. Instead:

**Backup** (:func:`backup_database`, ``pulse backup``):

1. SQLite's online backup API (``sqlite3.Connection.backup``) copies a consistent snapshot of
   the live database, committed WAL content included, through SQLite's own locking, so the
   API and a running pipeline keep working meanwhile. The source connection is query-only.
2. On the copy (``<data_dir>/backups/pulse-<UTC stamp>-<label>.db.tmp``):
   ``journal_mode = DELETE`` (one self-contained file), ``integrity_check`` must say ``ok``,
   and the row counts of ``run``, ``review``, ``pulse`` and ``delivery_event`` are recorded.
3. An atomic rename to ``.db``. A failed check deletes the copy instead.
4. Retention: the newest :data:`KEEP_WEEKLY` weekly ``pre-<week>`` backups and the newest
   :data:`KEEP_PER_LABEL` of every other label are kept; older ones are deleted.

The job worker takes a ``pre-<week>`` backup before the first attempt of each scheduled
(delivering) run; ``manual`` and ``offsite`` are taken by hand.

**Restore** (:func:`restore_database`, ``pulse restore --from FILE``): refuses while a job
is running or any week's lease is held, checks the file's integrity, takes a
``pre-restore`` backup of the current database, then copies the file into the live
database with the same backup API, so open connections stay valid. Restart ``pulse serve``
afterwards so the worker and queue start from the restored state.

Backups hold review text, so retention bounds how long it outlives the review purge.
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pulse.store.db import SCHEMA_VERSION

COUNTED_TABLES = ("run", "review", "pulse", "delivery_event")
KEEP_WEEKLY = 4
"""Weekly ``pre-<week>`` backups kept: a month of scheduled runs."""
KEEP_PER_LABEL = 3
"""Backups kept for every other label (``manual``, ``offsite``, ``pre-restore``, ...)."""

LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
WEEKLY_LABEL = re.compile(r"^pre-\d{4}-W\d{2}$")
_BACKUP_NAME = re.compile(r"^pulse-(?P<stamp>\d{8}T\d{12}Z)-(?P<label>.+)\.db$")


class BackupError(RuntimeError):
    """The backup or restore could not be done safely; nothing was changed."""


@dataclass
class BackupReport:
    path: Path
    label: str
    counts: dict[str, int]
    size_bytes: int
    deleted: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {
            "backup": str(self.path),
            "label": self.label,
            "counts": self.counts,
            "size_bytes": self.size_bytes,
            "deleted_old_backups": self.deleted,
        }


@dataclass
class RestoreReport:
    source: Path
    pre_restore: Path | None
    counts_before: dict[str, int]
    counts_after: dict[str, int]

    def summary(self) -> dict[str, Any]:
        return {
            "restored_from": str(self.source),
            "pre_restore_backup": str(self.pre_restore) if self.pre_restore else None,
            "counts_before": self.counts_before,
            "counts_after": self.counts_after,
            "next": "restart `pulse serve` so the worker and queue start from this state",
        }


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _connect(path: Path, *, query_only: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=5)
    conn.execute("PRAGMA busy_timeout = 5000")
    if query_only:
        conn.execute("PRAGMA query_only = ON")
    return conn


def row_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Rows in the tables that matter for a restore check (missing tables count 0)."""
    present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return {
        t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) if t in present else 0
        for t in COUNTED_TABLES
    }


def _integrity(conn: sqlite3.Connection) -> str:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    return "ok" if [r[0] for r in rows] == ["ok"] else "; ".join(str(r[0]) for r in rows[:5])


def backup_name(label: str, now: datetime) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"pulse-{stamp}-{label}.db"


def backup_database(
    db_path: Path | str,
    backups_dir: Path | str,
    label: str = "manual",
    *,
    clock: Callable[[], datetime] = _utcnow,
) -> BackupReport:
    """A verified, self-contained copy of the live database (see the module docstring)."""
    db_path, backups_dir = Path(db_path), Path(backups_dir)
    if not LABEL_PATTERN.match(label):
        raise BackupError(f"bad backup label {label!r}: letters, digits, '-' and '_' only")
    if not db_path.is_file():
        raise BackupError(f"no database at {db_path}")
    backups_dir.mkdir(parents=True, exist_ok=True)
    final = backups_dir / backup_name(label, clock())
    tmp = final.with_name(final.name + ".tmp")
    tmp.unlink(missing_ok=True)

    src = _connect(db_path, query_only=True)
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)  # one step: a consistent snapshot, WAL content included
            dst.execute("PRAGMA journal_mode = DELETE")
            check = _integrity(dst)
            counts = row_counts(dst) if check == "ok" else {}
        finally:
            dst.close()
    except sqlite3.Error as exc:
        tmp.unlink(missing_ok=True)
        raise BackupError(f"backup of {db_path} failed: {exc}") from exc
    finally:
        src.close()
    if check != "ok":
        tmp.unlink(missing_ok=True)
        raise BackupError(f"the backup copy failed its integrity check ({check}); none kept")
    os.replace(tmp, final)
    deleted = prune_backups(backups_dir)
    return BackupReport(final, label, counts, final.stat().st_size, deleted)


def list_backups(backups_dir: Path | str) -> list[tuple[str, str, Path]]:
    """``(stamp, label, path)`` of every finished backup, newest first."""
    out = []
    root = Path(backups_dir)
    if not root.is_dir():
        return []
    for path in root.iterdir():
        m = _BACKUP_NAME.match(path.name)
        if m and path.is_file():
            out.append((m["stamp"], m["label"], path))
    return sorted(out, key=lambda t: t[0], reverse=True)


def prune_backups(backups_dir: Path | str) -> list[str]:
    """Apply retention; returns the names deleted. Files not named by :func:`backup_name`
    (older hand-made copies) are never touched."""
    kept: dict[str, int] = {}
    deleted = []
    for _stamp, label, path in list_backups(backups_dir):
        group = "pre-<week>" if WEEKLY_LABEL.match(label) else label
        limit = KEEP_WEEKLY if group == "pre-<week>" else KEEP_PER_LABEL
        kept[group] = kept.get(group, 0) + 1
        if kept[group] > limit:
            path.unlink(missing_ok=True)
            deleted.append(path.name)
    return deleted


def has_backup(backups_dir: Path | str, label: str) -> bool:
    return any(lbl == label for _s, lbl, _p in list_backups(backups_dir))


def busy_reasons(db_path: Path | str, now: datetime) -> list[str]:
    """Why the database can't be replaced right now: running jobs and held leases."""
    conn = _connect(Path(db_path), query_only=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        reasons = []
        if "job" in tables:
            for job_id, kind, week in conn.execute(
                "SELECT job_id, kind, run_week FROM job WHERE status = 'running'"
            ):
                reasons.append(f"job {job_id} ({kind}, {week}) is running")
        if "run_lease" in tables:
            for week, owner, expires in conn.execute(
                "SELECT run_week, owner, expires_at FROM run_lease"
            ):
                if datetime.fromisoformat(expires) > now:
                    reasons.append(f"{week} is held by {owner}")
        return reasons
    finally:
        conn.close()


def restore_database(
    db_path: Path | str,
    source: Path | str,
    backups_dir: Path | str,
    *,
    clock: Callable[[], datetime] = _utcnow,
) -> RestoreReport:
    """Replace the live database's content with ``source`` (see the module docstring)."""
    db_path, source = Path(db_path), Path(source)
    if not source.is_file():
        raise BackupError(f"no backup file at {source}")
    if db_path.exists() and source.resolve() == db_path.resolve():
        raise BackupError("the backup file is the live database itself")
    if db_path.exists():
        busy = busy_reasons(db_path, clock())
        if busy:
            raise BackupError(
                "refusing to restore while the database is in use: " + "; ".join(busy)
            )

    src = _connect(source, query_only=True)
    try:
        check = _integrity(src)
        if check != "ok":
            raise BackupError(f"{source} failed its integrity check ({check})")
        version = src.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise BackupError(
                f"{source} has schema v{version}, newer than this code (v{SCHEMA_VERSION})"
            )
        if not db_path.exists():  # nothing to keep: a fresh volume
            db_path.parent.mkdir(parents=True, exist_ok=True)
            before: dict[str, int] = dict.fromkeys(COUNTED_TABLES, 0)
            pre = None
        else:
            live = _connect(db_path, query_only=True)
            try:
                before = row_counts(live)
            finally:
                live.close()
            pre = backup_database(db_path, backups_dir, "pre-restore", clock=clock).path
        dst = _connect(db_path)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = WAL")  # the live database runs in WAL mode
            after = row_counts(dst)
        finally:
            dst.close()
    except sqlite3.Error as exc:
        raise BackupError(f"restore from {source} failed: {exc}") from exc
    finally:
        src.close()
    return RestoreReport(source, pre, before, after)
