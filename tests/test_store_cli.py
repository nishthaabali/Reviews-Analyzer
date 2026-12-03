"""Phase 3 through the CLI: stage markers, skip/force, status and purge."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from typer.testing import CliRunner

from pulse.ingest import RawCache, hash_source_id
from pulse.main import app
from pulse.models import RawReview, Stage
from pulse.store import PulseStore
from tests.conftest import REPO_CONFIG

WEEK = "2026-W48"
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
TEXT = "the withdrawal to my bank account took five whole days"


def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    return cfg


def _seed_raw(tmp_path: Path, week: str = WEEK, fetched_at: str = "t1") -> None:
    reviews = [
        RawReview(
            source="play_store",
            review_id=hash_source_id("play_store", f"{week}-{n}"),
            rating=2,
            text=f"{TEXT} number {n}",
            date=NOW - timedelta(days=n),
        )
        for n in range(3)
    ]
    RawCache(tmp_path / "data" / "raw").save(week, reviews, {"fetched_at": fetched_at})


def _invoke(cfg: Path, *args: str) -> dict:
    result = CliRunner().invoke(app, ["--config", str(cfg), *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output[result.output.index("{") :])


def test_clean_records_stages_and_stores_reviews(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    _seed_raw(tmp_path)  # a cached fetch from before the store existed

    first = _invoke(cfg, "clean", "--week", WEEK)
    assert first["stage"] == "cleaned" and not first["skipped"] and first["kept"] == 3

    with PulseStore(tmp_path / "data" / "pulse.db") as store:
        assert store.completed_stages(WEEK) == [Stage.INGESTED, Stage.CLEANED]
        assert store.count_reviews(WEEK) == 3

    again = _invoke(cfg, "clean", "--week", WEEK)
    assert again["skipped"] and again["kept"] == 3  # no-op, summary from the store

    forced = _invoke(cfg, "clean", "--week", WEEK, "--force")
    assert not forced["skipped"]


def test_forced_ingest_invalidates_clean(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    _seed_raw(tmp_path)
    _invoke(cfg, "clean", "--week", WEEK)

    csv = tmp_path / "import.csv"
    csv.write_text(
        "review_id,rating,text,date\n"
        + "".join(f"r{n},4,{TEXT} and SIP number {n},2026-11-1{n}\n" for n in range(1, 4))
        + "r9,5,another one about mutual funds and SIP being easy to start,2026-11-19\n"
        + "".join(f"x{n},5,{TEXT} filler {n},2026-11-0{n}\n" for n in range(1, 8)),
        encoding="utf-8",
    )
    out = _invoke(cfg, "ingest", "--week", WEEK, "--csv", str(csv))
    assert out["stage"] == "ingested" and not out["skipped"]

    status = _invoke(cfg, "status", "--week", WEEK)
    assert status["next_stage"] == "cleaned"
    assert [s["stage"] for s in status["stages"] if s["complete"]] == ["ingested"]

    cleaned = _invoke(cfg, "clean", "--week", WEEK)
    assert not cleaned["skipped"] and cleaned["kept"] == 11


def test_status_for_unknown_and_known_weeks(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    assert _invoke(cfg, "status", "--week", "2026-W40") == {
        "run_week": "2026-W40",
        "status": "not_started",
    }
    _seed_raw(tmp_path)
    _invoke(cfg, "clean", "--week", WEEK)
    status = _invoke(cfg, "status", "--week", WEEK)
    assert status["window"] == "2026-09-14 .. 2026-11-22"
    assert status["reviews_stored"] == 3 and status["reviews_labeled"] == 0
    assert status["next_stage"] == "themed" and status["delivery"] is None


def test_purge_command(tmp_path: Path) -> None:
    cfg = _config(tmp_path)
    _seed_raw(tmp_path, "2026-W30")
    _invoke(cfg, "clean", "--week", "2026-W30")
    _seed_raw(tmp_path, WEEK)
    _invoke(cfg, "clean", "--week", WEEK)

    dry = _invoke(cfg, "purge", "--week", WEEK, "--dry-run")
    assert dry["expired_weeks"] == ["2026-W30"] and dry["dry_run"]
    assert (tmp_path / "data" / "raw" / "2026-W30.jsonl").exists()

    done = _invoke(cfg, "purge", "--week", WEEK)
    assert done["reviews_deleted"] == 3 and done["files_deleted"] == 4
    assert not (tmp_path / "data" / "raw" / "2026-W30.jsonl").exists()
    assert (tmp_path / "data" / "raw" / f"{WEEK}.jsonl").exists()
