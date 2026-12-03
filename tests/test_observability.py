"""Phase 10: structured logs, the LLM usage ledger and cost line, and the scheduled job's CLI.

Unit tests cover the formatter, handler lifecycle, usage hook and the store's ledger
(including calls made on another thread, as the delivery agent does). End-to-end tests drive
the real CLI on the shared harness (fake Play Store, LLM and MCP server) and check that:

* every stage logs ``stage.start`` / ``stage.done`` with a duration, and no review text;
* every LLM call is in the ledger, across a pause and resume, and the cost line and run
  summary report the full total;
* the command line the worker runs for a scheduled (``deliver: true``) analysis job finishes
  and delivers the week, writes the per-week JSON log, and does nothing for a delivered week.

``pulse scheduled-run`` was removed (D14: GitHub Actions is the only scheduler). Its
"needs a person" rule is tested in ``tests/test_trigger.py``.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from pulse import obs
from pulse.jobs import Job, default_command
from pulse.main import app
from pulse.store import PulseStore
from tests.analysis_fakes import WEEK
from tests.pipeline_world import (
    PlayStorePages,
    Router,
    corpus,
    install,
    pulse,
    status,
    write_config,
)
from tests.test_delivery import FakeWorkspace
from tests.test_resilience import groq_503


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The real CLI with fakes at the edges (as in test_resilience)."""
    router, ws = Router(), FakeWorkspace()
    install(monkeypatch, router, ws, pages=PlayStorePages(corpus(30)))
    return SimpleNamespace(tmp=tmp_path, cfg=write_config(tmp_path), router=router, ws=ws)


def events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def store_of(env: SimpleNamespace) -> PulseStore:
    return PulseStore(env.tmp / "data" / "pulse.db")


def week_log(env: SimpleNamespace) -> Path:
    return env.tmp / "data" / "logs" / f"{WEEK}.jsonl"


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------


def test_json_formatter_has_context_fields_and_exception() -> None:
    fmt = obs.JsonFormatter()
    with obs.log_context(run_week=WEEK, stage="cleaned"):
        record = logging.LogRecord("pulse.x", logging.INFO, __file__, 1, "kept %d", (7,), None)
        record.__dict__.update(obs.fields(event="stage.done", duration_s=1.5))
        line = json.loads(fmt.format(record))
    assert line["msg"] == "kept 7" and line["level"] == "INFO" and line["logger"] == "pulse.x"
    assert line["run_week"] == WEEK and line["stage"] == "cleaned"
    assert line["event"] == "stage.done" and line["duration_s"] == 1.5
    assert line["ts"].endswith("Z")

    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "bad", (), sys.exc_info())
    line = json.loads(fmt.format(record))
    assert line["exc_type"] == "ValueError" and "boom" in line["exc"]
    assert "run_week" not in line  # context ended with the block


def test_configure_logging_writes_json_lines_and_removes_its_handlers(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "w.jsonl"
    obs.configure_logging(fmt="json", log_file=path)
    try:
        logging.getLogger("pulse.test").info("hello", extra=obs.fields(event="t"))
    finally:
        obs.remove_handlers()
    assert not [h for h in logging.getLogger().handlers if getattr(h, "_pulse_handler", False)]
    (line,) = [e for e in events(path) if e.get("event") == "t"]
    assert line["msg"] == "hello"
    with pytest.raises(ValueError):
        obs.configure_logging(fmt="xml")


def test_usage_sink_gets_call_and_pipeline_stage_and_a_failing_sink_is_harmless(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[dict] = []

    def broken(_call: dict) -> None:
        raise RuntimeError("disk full")

    with (
        obs.log_context(run_week=WEEK, stage="classified"),
        obs.usage_sink(seen.append),
        obs.usage_sink(broken),
    ):
        obs.emit_usage({"stage": "classify", "input_tokens": 10, "cost_usd": 0.1})
    assert seen == [
        {
            "input_tokens": 10,
            "cost_usd": 0.1,
            "call_stage": "classify",
            "pipeline_stage": "classified",
            "run_week": WEEK,
        }
    ]
    assert "usage sink failed: RuntimeError: disk full" in caplog.text
    obs.emit_usage({"stage": "x"})  # no sinks left: a no-op
    assert len(seen) == 1


def test_stage_metrics_are_counts_only() -> None:
    details = {
        "input": 10,
        "kept": 4,
        "dropped_total": 6,
        "pii_redacted": 1,
        "spam_groups": [{"key": "abc"}],
        "usage": {"calls": 2, "cost_usd": 0.01, "by_stage": {"x": {}}},
    }
    m = obs.stage_metrics("cleaned", details)
    assert m == {
        "input": 10,
        "kept": 4,
        "dropped_total": 6,
        "pii_redacted": 1,
        "llm": {"calls": 2, "cost_usd": 0.01},
    }
    classified = {"diagnostics": {"other_share": 0.1, "distribution": {}}, "warnings": ["w"]}
    assert obs.stage_metrics("classified", classified) == {"other_share": 0.1, "warnings": 1}


@pytest.mark.parametrize("db", ["file", ":memory:"])
def test_ledger_records_calls_from_any_thread(tmp_path: Path, db: str) -> None:
    store = PulseStore(tmp_path / "p.db" if db == "file" else ":memory:")
    store.ensure_run(WEEK, 10)
    call = {"call_stage": "delivery", "pipeline_stage": "delivered", "input_tokens": 5}
    store.record_llm_call(WEEK, call | {"cost_usd": 0.5})
    worker = threading.Thread(target=store.record_llm_call, args=(WEEK, call | {"cost_usd": 1}))
    worker.start()
    worker.join()
    usage = store.llm_usage(WEEK)
    assert usage["calls"] == 2 and usage["cost_usd"] == 1.5 and usage["input_tokens"] == 10
    assert usage["by_pipeline_stage"]["delivered"]["calls"] == 2
    assert store.llm_usage(WEEK, after_id=store.last_llm_call_id())["calls"] == 0
    store.close()


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------


def test_full_run_logs_every_stage_and_records_every_llm_call(env, tmp_path: Path) -> None:
    log_file = tmp_path / "run.jsonl"
    result = pulse(env.cfg, "--log-file", str(log_file), "run")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)

    lines = events(log_file)
    for stage in ("ingested", "cleaned", "themed", "classified", "written", "validated"):
        done = [e for e in lines if e.get("event") == "stage.done" and e.get("stage") == stage]
        assert len(done) == 1 and done[0]["duration_s"] >= 0 and done[0]["run_week"] == WEEK
        assert any(e.get("event") == "stage.start" and e.get("stage") == stage for e in lines)
    (cleaned,) = [e for e in lines if e.get("event") == "stage.done" and e["stage"] == "cleaned"]
    assert cleaned["metrics"]["kept"] > 0
    calls = [e for e in lines if e.get("event") == "llm.call"]
    assert calls and all(e["run_week"] == WEEK and e.get("stage") for e in calls)
    assert {e["call_stage"] for e in calls} >= {"profile", "themes", "classify", "writer"}

    text = log_file.read_text(encoding="utf-8")
    assert not [t for t, _ in corpus(30) if t in text]  # no review text in the logs

    with store_of(env) as store:
        ledger = store.llm_usage(WEEK)
    assert ledger["calls"] == env.router.calls() == len(calls)
    assert ledger["by_pipeline_stage"]["delivered"]["calls"] >= 1  # agent turns (worker thread)
    assert body["llm_cost"]["this_run"]["calls"] == ledger["calls"]
    assert body["llm_cost"]["week_total"]["cost_usd"] == ledger["cost_usd"] > 0
    (cost,) = [e for e in lines if e.get("event") == "run.cost"]
    assert cost["msg"].startswith("LLM cost 2026-W48") and cost["this_run"]["calls"] == len(calls)

    summary = json.loads(Path(body["run_summary"]).read_text(encoding="utf-8"))
    assert summary["llm"]["source"] == "ledger"
    assert summary["llm"]["calls"] == ledger["calls"]

    again = pulse(env.cfg, "run")  # a no-op re-run costs nothing
    cost = json.loads(again.stdout)["llm_cost"]
    assert cost["this_run"]["calls"] == 0 and cost["week_total"]["calls"] == ledger["calls"]


def test_cost_covers_every_session_of_a_paused_and_resumed_run(env) -> None:
    outage = {"on": True}
    env.router.analysis.hooks["ClassificationRows"] = lambda body, n: (
        groq_503() if outage["on"] and n >= 2 else None
    )
    assert pulse(env.cfg, "run").exit_code == 1
    with store_of(env) as store:
        first = store.llm_usage(WEEK)["by_pipeline_stage"]["classified"]["calls"]
    assert first >= 1  # the batch that landed before the outage is on the books

    outage["on"] = False
    result = pulse(env.cfg, "run")
    assert result.exit_code == 0, result.output
    with store_of(env) as store:
        ledger = store.llm_usage(WEEK)
        last_session = store.stage_details(WEEK, "classified")["usage"]["calls"]
    assert ledger["by_pipeline_stage"]["classified"]["calls"] == first + last_session
    summary = json.loads(Path(json.loads(result.stdout)["run_summary"]).read_text("utf-8"))
    assert summary["llm"]["calls"] == ledger["calls"]


def scheduled_job_argv(env: SimpleNamespace, result: Path) -> list[str]:
    """The CLI arguments the worker passes for the weekly schedule's job (without
    ``python -m pulse``)."""
    build = default_command(env.cfg, env.tmp / "data")
    job = Job(
        job_id="ab" * 8,
        kind="analysis",
        run_week=WEEK,
        status="running",
        progress={"deliver": True},
    )
    argv = build(job, result)
    assert argv[1:3] == ["-m", "pulse"]
    return argv[3:]


def test_the_scheduled_job_delivers_the_week_then_does_nothing(env) -> None:
    result = env.tmp / "result.json"
    out = CliRunner().invoke(app, scheduled_job_argv(env, result))
    assert out.exit_code == 0, out.output
    assert json.loads(result.read_text(encoding="utf-8"))["status"] == "ok"
    assert status(env.cfg)["status"] == "done"
    assert env.ws.calls, "the week was delivered through MCP"
    lines = events(week_log(env))
    assert any(e.get("event") == "stage.done" and e.get("stage") == "delivered" for e in lines)

    llm, mcp = env.router.calls(), len(env.ws.calls)
    again = CliRunner().invoke(app, scheduled_job_argv(env, result))
    assert again.exit_code == 0, again.output
    assert (env.router.calls(), len(env.ws.calls)) == (llm, mcp)
