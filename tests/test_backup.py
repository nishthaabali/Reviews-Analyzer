"""R5-R6 (deployment-plan §3.4): the volume guard, WAL-safe backups, restore, and the job
worker's ``pre-<week>`` backup before a scheduled run."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pulse.api import create_app
from pulse.config import StorageConfig
from pulse.jobs import JobQueue
from pulse.main import app as cli
from pulse.store import PulseStore
from pulse.store import lease as leases
from pulse.store.backup import (
    KEEP_PER_LABEL,
    KEEP_WEEKLY,
    BackupError,
    backup_database,
    list_backups,
    restore_database,
)
from pulse.store.volume import mount_problems
from tests.analytics_world import WEEK, build_run, make_world
from tests.conftest import REPO_CONFIG
from tests.test_api import AUTH, api_settings
from tests.test_jobs import OPEN_WEEK, env  # noqa: F401  (pytest fixture)


def runs(db: Path) -> list[str]:
    conn = sqlite3.connect(str(db))
    try:
        return [r[0] for r in conn.execute("SELECT run_week FROM run ORDER BY run_week")]
    finally:
        conn.close()


@pytest.fixture
def live(tmp_path: Path):
    db = tmp_path / "data" / "pulse.db"
    with PulseStore(db) as store:
        store.ensure_run("2026-W47", 10)
    return db


# --- backup -----------------------------------------------------------------------------------


def test_backup_is_a_verified_self_contained_snapshot(live: Path, tmp_path: Path) -> None:
    """Committed rows still only in the WAL file are included; an open write transaction is
    not; the copy is one file (no -wal) and passes integrity_check."""
    writer = sqlite3.connect(str(live), isolation_level=None)
    writer.execute("PRAGMA wal_autocheckpoint = 0")  # keep commits in the -wal file
    writer.execute(
        "INSERT INTO run (run_week, window_start, window_end, status, started_at, updated_at)"
        " VALUES ('2026-W48', '2026-09-14', '2026-11-22', 'pending', 'now', 'now')"
    )
    assert Path(str(live) + "-wal").stat().st_size > 0
    writer.execute("BEGIN IMMEDIATE")  # an open write: never in a backup
    writer.execute(
        "INSERT INTO run (run_week, window_start, window_end, status, started_at, updated_at)"
        " VALUES ('2026-W49', '2026-09-21', '2026-11-29', 'pending', 'now', 'now')"
    )
    report = backup_database(live, tmp_path / "backups", "manual")
    writer.execute("COMMIT")
    writer.close()

    assert report.path.name.startswith("pulse-") and report.path.name.endswith("-manual.db")
    assert report.counts == {"run": 2, "review": 0, "pulse": 0, "delivery_event": 0}
    assert runs(report.path) == ["2026-W47", "2026-W48"]
    copy = sqlite3.connect(str(report.path))
    assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    copy.close()
    assert not list((tmp_path / "backups").glob("*.tmp"))


def test_a_failed_integrity_check_keeps_no_file(live: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("pulse.store.backup._integrity", lambda conn: "page 3: btree corrupt")
    with pytest.raises(BackupError, match="integrity"):
        backup_database(live, tmp_path / "backups", "manual")
    assert list((tmp_path / "backups").iterdir()) == []


@pytest.mark.parametrize("label", ["", "../x", "a b", "x" * 60])
def test_bad_labels_are_refused(live: Path, tmp_path: Path, label: str) -> None:
    with pytest.raises(BackupError, match="label"):
        backup_database(live, tmp_path / "backups", label)


def test_retention_keeps_four_weekly_and_three_of_every_other_label(
    live: Path, tmp_path: Path
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "pulse.db.v5-2026-12-02").write_bytes(b"hand-made")  # never touched
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    labels = [f"pre-2026-W{w}" for w in range(40, 47)] + ["manual"] * 5 + ["offsite"] * 2
    labels += ["pre-restore"] * 4
    for i, label in enumerate(labels):
        backup_database(live, backups, label, clock=lambda i=i: t0 + timedelta(minutes=i))
    kept = [label for _s, label, _p in list_backups(backups)]
    weekly = [k for k in kept if k.startswith("pre-2026")]
    assert weekly == [f"pre-2026-W{w}" for w in (46, 45, 44, 43)]  # the newest 4
    assert len(weekly) == KEEP_WEEKLY
    assert kept.count("manual") == KEEP_PER_LABEL and kept.count("offsite") == 2
    assert kept.count("pre-restore") == KEEP_PER_LABEL
    assert (backups / "pulse.db.v5-2026-12-02").exists()


# --- restore ----------------------------------------------------------------------------------


def test_restore_brings_back_the_backup_and_keeps_a_pre_restore_copy(
    live: Path, tmp_path: Path
) -> None:
    saved = backup_database(live, tmp_path / "backups", "test")
    with PulseStore(live) as store:
        store.ensure_run("2026-W48", 10)  # a change made after the backup
    report = restore_database(live, saved.path, tmp_path / "backups")
    assert runs(live) == ["2026-W47"]
    assert report.counts_before["run"] == 2 and report.counts_after["run"] == 1
    assert report.pre_restore is not None and runs(report.pre_restore) == ["2026-W47", "2026-W48"]
    conn = sqlite3.connect(str(live))
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_restore_keeps_the_api_working(tmp_path: Path) -> None:
    """The API's connections stay valid: the same server answers from the restored data."""
    settings = api_settings(tmp_path)
    db = settings.storage.db_path
    with PulseStore(db) as store:
        build_run(store, make_world())
    saved = backup_database(db, tmp_path / "backups", "test")
    client = TestClient(create_app(settings))
    overview = client.get(f"/api/v1/analyses/{WEEK}/overview").json()["data"]
    link = client.post(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH)
    assert link.status_code == 201  # the harmless change of the restore drill
    restore_database(db, saved.path, tmp_path / "backups")
    links = client.get(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH).json()
    assert links["data"] == []  # the change is gone
    assert client.get(f"/api/v1/analyses/{WEEK}/overview").json()["data"] == overview
    assert client.get("/api/v1/status").json()["data"]["latest"]["run_week"] == WEEK


def test_restore_refuses_while_a_job_runs_or_a_lease_is_held(live: Path, tmp_path: Path) -> None:
    saved = backup_database(live, tmp_path / "backups", "test")
    queue = JobQueue(live)
    job = queue.claim(queue.enqueue("analysis", OPEN_WEEK).job_id)
    with pytest.raises(BackupError, match="is running"):
        restore_database(live, saved.path, tmp_path / "backups")
    queue.finish(job.job_id, "succeeded")
    leases.acquire(live, OPEN_WEEK, "cli:laptop:1", ttl=120)
    with pytest.raises(BackupError, match="held by cli:laptop:1"):
        restore_database(live, saved.path, tmp_path / "backups")
    leases.release(live, OPEN_WEEK, "cli:laptop:1")
    restore_database(live, saved.path, tmp_path / "backups")


def test_restore_refuses_a_bad_file_and_the_live_database(live: Path, tmp_path: Path) -> None:
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"SQLite format 3\x00" + b"\xff" * 5000)
    with pytest.raises(BackupError):
        restore_database(live, junk, tmp_path / "backups")
    with pytest.raises(BackupError, match="live database itself"):
        restore_database(live, live, tmp_path / "backups")
    assert runs(live) == ["2026-W47"]
    assert not (tmp_path / "backups").exists() or not list_backups(tmp_path / "backups")


def test_cli_backup_and_restore(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    db = tmp_path / "data" / "pulse.db"
    with PulseStore(db) as store:
        store.ensure_run("2026-W47", 10)
    made = CliRunner().invoke(cli, ["--config", str(cfg), "backup", "--label", "seed"])
    assert made.exit_code == 0, made.output
    (path,) = (tmp_path / "data" / "backups").glob("pulse-*-seed.db")
    assert '"run": 1' in made.output
    with PulseStore(db) as store:
        store.ensure_run("2026-W48", 10)
    back = CliRunner().invoke(cli, ["--config", str(cfg), "restore", "--from", str(path)])
    assert back.exit_code == 0, back.output
    assert runs(db) == ["2026-W47"] and "restart" in back.output
    bad = CliRunner().invoke(cli, ["--config", str(cfg), "backup", "--label", "a b"])
    assert bad.exit_code == 1


# --- the volume guard -------------------------------------------------------------------------


def storage(root: Path, **paths: Path) -> StorageConfig:
    base = {"data_dir": root / "data", "out_dir": root / "out", "db_path": root / "data" / "p.db"}
    return StorageConfig(**(base | paths), require_mount=root)


def test_no_guard_without_require_mount(tmp_path: Path) -> None:
    assert mount_problems(StorageConfig(data_dir=tmp_path), ismount=lambda p: False) == []


def test_the_guard_needs_a_mount_and_every_path_on_it(tmp_path: Path) -> None:
    vol = tmp_path / "vol"
    assert mount_problems(storage(vol), ismount=lambda p: True) == []
    (problem,) = mount_problems(storage(vol), ismount=lambda p: False)
    assert "not a mount point" in problem
    outside = storage(vol, out_dir=tmp_path / "elsewhere")
    (problem,) = mount_problems(outside, ismount=lambda p: True)
    assert "storage.out_dir" in problem and "PULSE_STORAGE__OUT_DIR" in problem


def test_serve_and_doctor_refuse_without_the_volume(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("PULSE_STORAGE__REQUIRE_MOUNT", str(tmp_path / "vol"))
    monkeypatch.setenv("PULSE_ADMIN_TOKEN", "x" * 40)
    served = CliRunner().invoke(cli, ["--config", str(cfg), "serve"])
    assert served.exit_code == 2 and "volume guard" in served.stderr
    doctor = CliRunner().invoke(cli, ["--config", str(cfg), "doctor"])
    assert doctor.exit_code == 1 and "not a mount point" in doctor.stderr
    assert '"volume_ok": false' in doctor.stdout


# --- the worker's pre-<week> backup -----------------------------------------------------------


def test_a_scheduled_run_is_backed_up_once_before_it_starts(env) -> None:  # noqa: F811
    backups = env.settings.storage.data_dir / "backups"
    env.plans.set("analysis", [{"exit": 75, "retry_after": 5}, {"exit": 0}])
    job = env.queue.enqueue("analysis", OPEN_WEEK, params={"deliver": True})
    env.worker.run_once()
    (first,) = list_backups(backups)
    assert first[1] == f"pre-{OPEN_WEEK}"
    assert env.queue.get(job.job_id).progress["pre_backup"] == first[2].name
    env.clock.advance(10)
    env.worker.run_once()  # the resume: no second backup
    assert env.queue.get(job.job_id).status == "succeeded"
    env.queue.enqueue("analysis", OPEN_WEEK, params={"deliver": True})  # a later retry
    env.worker.run_once()
    assert len(list_backups(backups)) == 1
    env.queue.enqueue("analysis", "2026-W45")  # a dry-run analysis: never backed up
    env.worker.run_once()
    assert len(list_backups(backups)) == 1


def test_a_failed_backup_fails_the_job_and_runs_nothing(env, monkeypatch) -> None:  # noqa: F811
    def broken(*a, **k):
        raise BackupError("disk full")

    monkeypatch.setattr("pulse.store.backup.backup_database", broken)
    job = env.queue.enqueue("analysis", OPEN_WEEK, params={"deliver": True})
    env.worker.run_once()
    job = env.queue.get(job.job_id)
    assert job.status == "failed" and "pre-run backup failed: disk full" in job.error
    assert env.plans.calls(job) == []
