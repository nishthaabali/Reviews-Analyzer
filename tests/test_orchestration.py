"""Phase 8: `pulse run` end to end through the CLI, resumable and idempotent.

Everything below the CLI is real (stages, store, validator, delivery executor, MCP SDK
client). Only the edges are faked: the Play Store fetch (a cached raw file), the embedder,
the LLM (analysis calls -> FakeGroq, agent turns -> ScriptedGroq) and the MCP server (the
in-process fake gmail-docs server).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from pulse.ingest import RawCache
from pulse.models import RawReview
from tests.analysis_fakes import WEEK, default_draft, make_reviews
from tests.conftest import REPO_CONFIG
from tests.pipeline_world import Router, install, pulse
from tests.test_delivery import FakeWorkspace


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    raw = [
        RawReview(**r.model_dump(exclude={"run_week", "pii_redacted", "word_count"}))
        for r in make_reviews(30)
    ]
    RawCache(tmp_path / "data" / "raw").save(WEEK, raw, {"fetched_at": "t"})

    router, ws = Router(), FakeWorkspace()
    install(monkeypatch, router, ws)
    return cfg, router, ws, raw


def test_run_from_scratch_to_delivered_then_rerun_is_a_no_op(world) -> None:
    cfg, router, ws, raw = world
    result = pulse(cfg, "run")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert all(body["stages"].values())  # ingested ... delivered
    d = body["delivered"]
    assert d["created_master_doc"] and d["appended"] and d["draft_id"] == "r-draft1"
    assert d["driver"] == "agent" and d["agent_fallback"] is None
    assert ws.names() == ["create_doc", "append_to_doc", "create_draft"]

    summary = json.loads(Path(body["run_summary"]).read_text(encoding="utf-8"))
    assert summary["status"] == "done" and summary["delivery"]["master_doc"] == d["doc_url"]
    assert summary["llm"]["by_stage"]["delivered"]["calls"] >= 1  # agent cost is counted
    assert summary["artifact"]["doc_append_state"] == "appended"
    assert all(r.text not in json.dumps(summary) for r in raw)  # no review text

    status = json.loads(pulse(cfg, "status").stdout)
    assert status["status"] == "done" and status["master_doc"] == d["doc_url"]
    assert status["delivery"]["draft_id"] == "r-draft1"

    llm_calls, mcp_calls = router.calls(), len(ws.calls)
    again = pulse(cfg, "run")
    assert again.exit_code == 0, again.output
    assert json.loads(again.stdout)["delivered"]["skipped"]
    assert router.calls() == llm_calls and len(ws.calls) == mcp_calls  # nothing redone


def test_run_killed_mid_way_resumes_from_the_last_completed_stage(world, monkeypatch) -> None:
    import pulse.report.service as report_service

    cfg, router, ws, _ = world
    real_writer = report_service.write_note

    def killed(*_a, **_k):
        raise KeyboardInterrupt  # Ctrl-C / the process dies while the note is being written

    monkeypatch.setattr(report_service, "write_note", killed)
    result = pulse(cfg, "run")
    assert result.exit_code == 130  # Ctrl-C: standard SIGINT exit code
    status = json.loads(pulse(cfg, "status").stdout)
    assert status["status"] == "writing" and status["next_stage"] == "written"
    assert "KeyboardInterrupt" in status["error"]
    done_at = {s["stage"]: s["completed_at"] for s in status["stages"] if s["complete"]}
    assert set(done_at) == {"ingested", "cleaned", "themed", "classified"}
    assert ws.calls == []  # nothing was delivered

    monkeypatch.setattr(report_service, "write_note", real_writer)
    before = {k: router.analysis.count(k) for k in ("ClusterProfile", "ClassificationRows")}
    result = pulse(cfg, "run")
    assert result.exit_code == 0, result.output
    after = json.loads(pulse(cfg, "status").stdout)
    assert after["status"] == "done" and after["error"] is None
    for s in after["stages"]:  # earlier stages were skipped, not redone
        if s["stage"] in done_at:
            assert s["completed_at"] == done_at[s["stage"]]
    assert {k: router.analysis.count(k) for k in before} == before
    assert ws.names() == ["create_doc", "append_to_doc", "create_draft"]


def test_delivery_failure_is_reported_and_deliver_retries_only_delivery(world) -> None:
    cfg, router, ws, _ = world
    ws.fail["create_draft"] = "Google API rate limit or quota hit. Wait a minute and retry."
    result = pulse(cfg, "run")
    assert result.exit_code == 1
    assert "quota" in result.stderr and f"pulse deliver --week {WEEK}" in result.stderr
    status = json.loads(pulse(cfg, "status").stdout)
    assert status["status"] == "delivery_failed" and "quota" in status["error"]
    assert status["delivery"]["doc_append_state"] == "appended"  # the Doc part succeeded

    del ws.fail["create_draft"]
    analysis_calls = len(router.analysis.bodies)
    retry = pulse(cfg, "deliver")
    assert retry.exit_code == 0, retry.output
    assert json.loads(retry.stdout)["delivered"]["draft_id"]
    assert len(router.analysis.bodies) == analysis_calls  # no analysis stage re-ran
    assert ws.names().count("append_to_doc") == 1 and ws.names().count("create_doc") == 1
    assert json.loads(pulse(cfg, "status").stdout)["status"] == "done"


def _unfinalize(cfg: Path) -> None:
    """Make the week a pre-P12 (never finalised) run, the only kind that can be re-written."""
    conn = sqlite3.connect(cfg.parent / "data" / "pulse.db")
    with conn:
        conn.execute("UPDATE run SET finalized_at = NULL")
    conn.close()


def test_rewritten_note_is_appended_as_a_revision_and_an_identical_one_is_not(world) -> None:
    cfg, router, ws, _ = world
    assert pulse(cfg, "run").exit_code == 0

    # A finalised week is analysed once (D3): re-writing it is refused, --force included.
    refused = pulse(cfg, "write", "--force")
    assert refused.exit_code == 1 and "is finalised; it is analysed once" in refused.stderr

    # The revision path below still applies to weeks that were never finalised.
    _unfinalize(cfg)

    # same inputs -> same note: delivery runs again (write cleared it) but appends nothing,
    # and the recorded draft is reused, never re-created (R2)
    assert pulse(cfg, "write", "--force").exit_code == 0
    same = json.loads(pulse(cfg, "run").stdout)["delivered"]
    assert not same["appended"] and not same["note_changed"] and same["reused_draft"]
    assert ws.names().count("append_to_doc") == 1 and len(ws.drafts) == 1

    # a different note -> a revised section; the first one stays
    def changed(body, n):
        content = next(m["content"] for m in body["messages"] if m["role"] == "user")
        draft = default_draft(content)
        draft["summary_line"] = "Complaints shifted towards slow withdrawals this week."
        return draft

    router.analysis.hooks["NoteDraft"] = changed
    _unfinalize(cfg)  # the run above finalised the week again
    assert pulse(cfg, "write", "--force").exit_code == 0
    revised = json.loads(pulse(cfg, "run").stdout)["delivered"]
    assert revised["appended"] and revised["note_changed"] and revised["revised_section"]
    (doc,) = ws.docs.values()
    assert doc["body"].count(f"({WEEK})") == 1 and f"({WEEK}, revised" in doc["body"]
    assert "slow withdrawals" in doc["body"].split("revised", 1)[1]
    assert ws.names().count("create_doc") == 1
