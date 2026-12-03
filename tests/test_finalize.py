"""P12 finalisation and the read-only guard (D3), plus validation item 16."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path

import pytest

from pulse.analytics.finalize import FinalizeError, finalize_run
from pulse.config import AnalyticsConfig
from pulse.ingest import RawCache
from pulse.models import RawReview, Stage
from pulse.report.service import finalize_validated
from pulse.store import PulseStore, RunFinalizedError, purge_expired, run_stage
from tests.analysis_fakes import make_reviews
from tests.analytics_world import WEEK, build_run, make_world
from tests.conftest import REPO_CONFIG, make_settings
from tests.pipeline_world import Router, install, pulse
from tests.test_delivery import FakeWorkspace

REFUSED = f"run {WEEK} is finalised; it is analysed once"


@pytest.fixture
def store(tmp_path: Path):
    with PulseStore(tmp_path / "pulse.db") as s:
        build_run(s, make_world())
        yield s


# --- the guard ----------------------------------------------------------------------------


@pytest.mark.parametrize("stage", [Stage.INGESTED, Stage.CLASSIFIED, Stage.VALIDATED])
def test_forced_analysis_stages_are_refused(store: PulseStore, stage: Stage) -> None:
    ran = []
    with pytest.raises(RunFinalizedError, match=REFUSED):
        run_stage(store, WEEK, stage, lambda: ran.append(1), force=True)
    assert ran == [] and store.is_complete(WEEK, stage)
    assert store.get_run(WEEK).error is None


def test_complete_stages_are_skipped_even_if_outputs_are_gone(store: PulseStore) -> None:
    outcome = run_stage(
        store, WEEK, Stage.CLEANED, lambda: pytest.fail("ran"), outputs_present=lambda: False
    )
    assert outcome.skipped and outcome.details["kept"] == len(make_world().reviews)


def test_an_incomplete_analysis_stage_is_refused(store: PulseStore) -> None:
    store.clear_stages(WEEK, [Stage.INGESTED])  # e.g. purged before P12 kept markers
    with pytest.raises(RunFinalizedError):
        run_stage(store, WEEK, Stage.INGESTED, lambda: None)


def test_store_refuses_to_begin_an_analysis_stage(store: PulseStore) -> None:
    with pytest.raises(RunFinalizedError):
        store.begin_stage(WEEK, Stage.THEMED)
    assert store.completed_stages(WEEK)[-1] is Stage.VALIDATED


def test_delivery_is_still_allowed(store: PulseStore) -> None:
    outcome = run_stage(store, WEEK, Stage.DELIVERED, lambda: {"ok": True}, details=lambda d: d)
    assert not outcome.skipped and store.is_complete(WEEK, Stage.DELIVERED)
    again = run_stage(store, WEEK, Stage.DELIVERED, lambda: {"ok": 2}, force=True, details=dict)
    assert not again.skipped


def test_a_changed_window_never_clears_a_finalised_week(store: PulseStore, caplog) -> None:
    before = store.get_run(WEEK)
    with caplog.at_level(logging.WARNING):
        after = store.ensure_run(WEEK, 12)
    assert (after.window_start, after.window_end) == (before.window_start, before.window_end)
    assert after.completed_stages == before.completed_stages
    assert "applies to new runs only" in caplog.text


def test_an_unfinalised_run_still_resumes_and_reruns(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "p.db") as s:
        build_run(s, make_world(), finalize=False)
        outcome = run_stage(s, WEEK, Stage.WRITTEN, lambda: {"note": 1}, force=True, details=dict)
        assert not outcome.skipped
        s.ensure_run(WEEK, 12)
        assert s.completed_stages(WEEK) == []  # window change clears an unfinalised week


def test_retention_keeps_the_markers_of_a_finalised_week(store: PulseStore, tmp_path) -> None:
    report = purge_expired(store, tmp_path / "data", reference_week="2027-W20", retention_weeks=12)
    assert WEEK in report.expired_weeks and store.count_reviews(WEEK) == 0
    assert store.is_complete(WEEK, Stage.CLEANED)
    assert store.stage_details(WEEK, Stage.CLEANED)["dropped"]  # exclusion reasons survive


# --- finalize_run -------------------------------------------------------------------------


def test_finalize_is_idempotent(store: PulseStore) -> None:
    first = store.get_run(WEEK).finalized_at
    featured = store.connection.execute("SELECT * FROM featured_review").fetchall()
    report = finalize_run(store, WEEK, AnalyticsConfig())
    assert report.already_finalized and report.finalized_at == first
    assert store.connection.execute("SELECT * FROM featured_review").fetchall() == featured
    with pytest.raises(RunFinalizedError):
        store.finalize(WEEK, featured=[], actions=[])


def test_finalize_writes_featured_actions_and_timestamp_together(tmp_path: Path) -> None:
    with PulseStore(tmp_path / "p.db") as s:
        build_run(s, make_world(), finalize=False)
        report = finalize_run(s, WEEK, AnalyticsConfig())
        assert s.get_run(WEEK).finalized_at == report.finalized_at
        n_featured = s.connection.execute("SELECT COUNT(*) FROM featured_review").fetchone()[0]
        n_actions = s.connection.execute("SELECT COUNT(*) FROM action_point").fetchone()[0]
    assert n_featured == sum(report.featured.values()) > 0 and n_actions == report.actions == 3
    checks = report.checks
    assert checks["processed"] + checks["excluded"] == checks["collected"]
    assert checks["themes"] + checks["other"] == checks["processed"]


def _unfinalised(tmp_path: Path) -> PulseStore:
    s = PulseStore(tmp_path / "p.db")
    build_run(s, make_world(), finalize=False)
    return s


@pytest.mark.parametrize(
    "breakage, message",
    [
        (lambda s: s.clear_stages(WEEK, [Stage.VALIDATED]), "not validated"),
        (lambda s: s.save_week_stats(WEEK, []), "backfill-weeks"),
        (
            lambda s: s.connection.execute(
                "UPDATE theme SET count = count + 1 WHERE theme_id='T1'"
            ),
            "theme T1",
        ),
        (
            lambda s: s.connection.execute(
                "UPDATE review SET sentiment = NULL"
                " WHERE rowid IN (SELECT rowid FROM review LIMIT 2)"
            ),
            "no theme or sentiment",
        ),
        (lambda s: s.complete_stage(WEEK, Stage.CLEANED, {"input": 1}), "clean stage saw 1"),
    ],
)
def test_finalize_refuses_a_run_whose_numbers_do_not_add_up(tmp_path, breakage, message) -> None:
    s = _unfinalised(tmp_path)
    try:
        breakage(s)
        s.connection.commit()
        if message != "not validated":
            s.complete_stage(WEEK, Stage.VALIDATED, {})
        with pytest.raises(FinalizeError, match=message):
            finalize_run(s, WEEK, AnalyticsConfig())
        assert not s.is_finalized(WEEK)
        assert s.connection.execute("SELECT COUNT(*) FROM featured_review").fetchone()[0] == 0
    finally:
        s.close()


def test_validation_finalises_but_a_failure_only_warns(tmp_path: Path, caplog) -> None:
    settings = make_settings(tmp_path)
    s = _unfinalised(tmp_path)
    try:
        s.save_week_stats(WEEK, [])
        with caplog.at_level(logging.WARNING):
            assert finalize_validated(settings, s, WEEK) is False
        assert "pulse finalize --week" in caplog.text and not s.is_finalized(WEEK)
        s.save_week_stats(WEEK, make_world().week_stats)
        assert finalize_validated(settings, s, WEEK) is True and s.is_finalized(WEEK)
    finally:
        s.close()


def test_cli_finalize(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    with PulseStore(tmp_path / "data" / "pulse.db") as s:
        build_run(s, make_world(), finalize=False)
    ok = pulse(cfg, "finalize")
    assert ok.exit_code == 0, ok.output
    body = json.loads(ok.stdout)
    assert not body["already_finalized"] and body["actions"] == 3
    assert json.loads(pulse(cfg, "finalize").stdout)["already_finalized"]
    status = json.loads(pulse(cfg, "status").stdout)
    assert status["finalized_at"] == body["finalized_at"]
    missing = pulse(cfg, "finalize", week="2026-W40")
    assert missing.exit_code == 1 and "no run" in missing.stderr


# --- 16: history stays unchanged ------------------------------------------------------------

TABLES = (
    "run",
    "stage",
    "review",
    "theme",
    "pulse",
    "quote",
    "artifact",
    "week_stats",
    "featured_review",
    "action_point",
)


def week_fingerprint(db: Path, week: str) -> dict[str, str]:
    conn = sqlite3.connect(db)
    try:
        out = {}
        for table in TABLES:
            rows = conn.execute(f"SELECT * FROM {table} WHERE run_week = ?", (week,)).fetchall()
            body = "\n".join(sorted(map(repr, rows)))
            out[table] = f"{len(rows)}:{hashlib.sha256(body.encode()).hexdigest()}"
        return out
    finally:
        conn.close()


def test_a_later_run_and_a_forced_rerun_leave_a_finalised_week_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    raw = [
        RawReview(**r.model_dump(exclude={"run_week", "pii_redacted", "word_count"}))
        for r in make_reviews(30)
    ]
    cache = RawCache(tmp_path / "data" / "raw")
    cache.save(WEEK, raw, {"fetched_at": "t"})
    cache.save("2026-W49", raw, {"fetched_at": "t"})  # the same dates fall in both windows
    install(monkeypatch, Router(), FakeWorkspace())
    db = tmp_path / "data" / "pulse.db"

    first = pulse(cfg, "run")
    assert first.exit_code == 0, first.output
    assert json.loads(pulse(cfg, "status").stdout)["finalized_at"]
    before = week_fingerprint(db, WEEK)
    assert all(not v.startswith("0:") for k, v in before.items())

    later = pulse(cfg, "run", week="2026-W49")
    assert later.exit_code == 0, later.output
    assert json.loads(pulse(cfg, "status", week="2026-W49").stdout)["finalized_at"]

    forced = pulse(cfg, "run", "--force")
    assert forced.exit_code == 1 and REFUSED in forced.stderr
    for command in ("ingest", "clean", "themes", "classify", "write"):
        refused = pulse(cfg, command, "--force")
        assert refused.exit_code == 1 and REFUSED in refused.stderr, command
    assert week_fingerprint(db, WEEK) == before
