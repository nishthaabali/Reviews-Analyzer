"""Phase 9: every failure path of architecture.md §12, driven end to end through the CLI.

The unit tests next to each component check the mechanics (backoff maths, retry counts, repair
prompts). These tests check what the operator sees when it happens during a real ``pulse run``:
the run takes the documented path, the state left behind is right, and the next command
recovers without redoing finished work.

| §12 failure                         | Tests here                                            |
|-------------------------------------|-------------------------------------------------------|
| Play Store throttled / failing      | test_play_store_*                                     |
| LLM 5xx / connection errors         | test_llm_5xx_*, test_llm_down_*                       |
| Invalid structured output           | test_malformed_output_*, test_writer_*                |
| Validator failure                   | test_note_that_never_validates_*                      |
| MCP server unavailable / cold start | test_mcp_*                                            |

Daily-cap stops, duplicate runs, crashes mid-append and a missing master Doc are covered in
test_analysis_service.py, test_orchestration.py and test_delivery.py.
"""

from __future__ import annotations

import contextlib
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pulse.ingest import RawCache
from pulse.weeks import window_bounds_utc
from tests.analysis_fakes import REVIEW_RE, WEEK, default_draft, first_user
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

THROTTLED = "429 Too Many Requests"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    router, ws, pages = Router(), FakeWorkspace(), PlayStorePages(corpus(30))
    install(monkeypatch, router, ws, pages=pages)
    return SimpleNamespace(
        tmp=tmp_path, cfg=write_config(tmp_path), router=router, ws=ws, pages=pages
    )


def raw_meta(env: SimpleNamespace) -> dict:
    return RawCache(env.tmp / "data" / "raw").load_meta(WEEK)


def out_md(env: SimpleNamespace) -> Path:
    return env.tmp / "out" / f"{WEEK}.md"


def stage_done(env: SimpleNamespace) -> dict[str, bool]:
    return {s["stage"]: s["complete"] for s in status(env.cfg)["stages"]}


def always(exc_text: str):
    return lambda _n: ConnectionError(exc_text)


def groq_503() -> httpx.Response:
    return httpx.Response(503, json={"error": {"message": "Service unavailable (over capacity)"}})


# ---------------------------------------------------------------------------
# Play Store throttled or failing
# ---------------------------------------------------------------------------


def test_play_store_429s_are_retried_on_the_same_page_and_the_run_completes(env) -> None:
    env.pages.fail = lambda n: ConnectionError(THROTTLED) if n in (1, 3, 4) else None
    result = pulse(env.cfg, "run", "--dry-run")
    assert result.exit_code == 0, result.output

    meta = raw_meta(env)
    assert meta["reviews"] == len(corpus(30)) and not meta["partial"]
    assert meta["fallbacks_used"] == []
    tokens = [getattr(c["continuation_token"], "token", None) for c in env.pages.calls]
    assert tokens[:2] == [None, None]  # page 1 asked again after the 429
    assert tokens[2] == tokens[3] == tokens[4]  # page 2: two 429s, then success
    assert out_md(env).exists()


def test_play_store_throttled_for_good_falls_back_to_the_csv_export(env) -> None:
    start, end = window_bounds_utc(WEEK, 10)
    export = env.tmp / "export.csv"
    with export.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["review_id", "rating", "text", "date"])
        rows = corpus(30)
        for i, (text, rating) in enumerate(rows):
            when = end - (end - start) * (i + 1) / (len(rows) + 1)
            w.writerow([f"csv-{i}", rating, text, when.isoformat()])
    env.cfg = write_config(env.tmp, ingest={"csv": {"path": str(export)}})
    env.pages.fail = always(THROTTLED)

    result = pulse(env.cfg, "run", "--dry-run")
    assert result.exit_code == 0, result.output
    meta = raw_meta(env)
    assert meta["fallbacks_used"] == ["csv"] and meta["partial"]
    play = next(s for s in meta["sources"] if s["source"] == "play_store")
    assert play["stop_reason"] == "source_unavailable" and THROTTLED in play["error"]
    assert meta["reviews"] == len(corpus(30))
    assert out_md(env).exists()


def test_play_store_throttled_on_a_refetch_falls_back_to_the_cached_fetch(env) -> None:
    assert pulse(env.cfg, "ingest").exit_code == 0
    env.pages.fail = always(THROTTLED)
    result = pulse(env.cfg, "ingest", "--force")
    assert result.exit_code == 0, result.output
    meta = raw_meta(env)
    assert meta["fallbacks_used"] == ["cached_raw"] and meta["reviews"] == len(corpus(30))


def test_play_store_down_with_no_fallback_aborts_before_any_llm_call(env) -> None:
    env.pages.fail = always(THROTTLED)
    result = pulse(env.cfg, "run")
    assert result.exit_code == 1
    assert "insufficient data" in result.stderr and "--csv" in result.stderr
    assert THROTTLED in result.stderr
    assert not RawCache(env.tmp / "data" / "raw").exists(WEEK)  # nothing half-saved
    assert env.router.calls() == 0 and env.ws.calls == []
    assert not stage_done(env)["ingested"]


# ---------------------------------------------------------------------------
# LLM 5xx / connection errors
# ---------------------------------------------------------------------------


def test_llm_5xx_is_retried_and_the_run_completes(env) -> None:
    env.router.analysis.hooks["ClassificationRows"] = lambda b, n: groq_503() if n <= 2 else None
    env.router.analysis.hooks["NoteDraft"] = lambda b, n: groq_503() if n == 1 else None
    result = pulse(env.cfg, "run")
    assert result.exit_code == 0, result.output
    assert status(env.cfg)["status"] == "done"
    assert env.ws.names() == ["create_doc", "append_to_doc", "create_draft"]


def test_llm_down_for_longer_stops_the_stage_and_the_next_run_resumes(env) -> None:
    outage = {"on": True}

    def classify(body: dict, n: int):
        return groq_503() if outage["on"] and n >= 2 else None  # batch 1 lands, then down

    env.router.analysis.hooks["ClassificationRows"] = classify
    result = pulse(env.cfg, "run")
    assert result.exit_code == 1
    assert "503" in result.stderr and "Progress is saved" in result.stderr
    st = status(env.cfg)
    assert st["status"] != "done" and "503" in st["error"]
    done = stage_done(env)
    assert done["themed"] and not done["classified"] and not done["delivered"]
    assert env.ws.calls == []

    a = env.router.analysis
    first_batch = {m[2] for m in REVIEW_RE.findall(first_user(a.requests("ClassificationRows")[0]))}
    discovery = (a.count("ClusterProfile"), a.count("ThemeSynthesis"))
    before = len(a.requests("ClassificationRows"))

    outage["on"] = False
    result = pulse(env.cfg, "run")
    assert result.exit_code == 0, result.output
    assert status(env.cfg)["status"] == "done"
    assert (a.count("ClusterProfile"), a.count("ThemeSynthesis")) == discovery  # not redone
    resumed = a.requests("ClassificationRows")[before:]
    assert resumed
    for body in resumed:  # the batch saved before the outage is never labelled again
        texts = {m[2] for m in REVIEW_RE.findall(first_user(body))}
        assert not texts & first_batch
    assert env.ws.names() == ["create_doc", "append_to_doc", "create_draft"]


# ---------------------------------------------------------------------------
# Invalid structured output
# ---------------------------------------------------------------------------


def test_malformed_output_gets_one_repair_turn_per_stage_and_the_run_completes(env) -> None:
    garbage = 'Sure! Here are the results: {"themes": ['
    for name in ("ThemeSynthesis", "QuoteChoice", "NoteDraft"):
        env.router.analysis.hooks[name] = lambda b, n: garbage if n == 1 else None
    result = pulse(env.cfg, "run")
    assert result.exit_code == 0, result.output
    a = env.router.analysis
    # LLM-client repair turn: the bad reply is echoed back, then the parse error.
    first, repair = a.requests("ThemeSynthesis")[:2]
    assert len(repair["messages"]) == len(first["messages"]) + 2
    assert repair["messages"][-2]["role"] == "assistant"
    assert "did not pass validation" in repair["messages"][-1]["content"]
    assert "Invalid JSON" in repair["messages"][-1]["content"]
    # Writer repair: the prompt is rebuilt with the exact errors.
    first, repair = a.requests("NoteDraft")[:2]
    assert "<validator_errors>" not in first_user(first)
    assert "<validator_errors>" in first_user(repair)
    assert a.count("NoteDraft") == 2 and a.count("ThemeSynthesis") >= 2
    assert status(env.cfg)["status"] == "done"


def test_writer_that_never_returns_valid_output_publishes_nothing(env) -> None:
    env.router.analysis.hooks["NoteDraft"] = lambda b, n: "I cannot produce JSON today."
    result = pulse(env.cfg, "run")
    assert result.exit_code == 1
    assert "did not match the schema" in result.stderr
    st = status(env.cfg)
    assert st["status"] == "aborted" and "NoteRejected" in st["error"]
    done = stage_done(env)
    assert done["classified"] and not done["written"] and not done["delivered"]
    assert env.ws.calls == [] and env.router.agent.bodies == []
    assert not out_md(env).exists()


# ---------------------------------------------------------------------------
# Validator failure
# ---------------------------------------------------------------------------


def test_note_that_never_validates_is_aborted_after_two_repairs_and_not_published(env) -> None:
    def leaky(body: dict, n: int) -> dict:
        draft = default_draft(first_user(body))
        draft["summary_line"] = "Users asked us to call 9876543210 about withdrawals."
        return draft

    env.router.analysis.hooks["NoteDraft"] = leaky
    result = pulse(env.cfg, "run")
    assert result.exit_code == 1
    assert env.router.analysis.count("NoteDraft") == 3  # first try + 2 repairs
    st = status(env.cfg)
    assert st["status"] == "aborted"
    assert env.ws.calls == [] and not out_md(env).exists()


# ---------------------------------------------------------------------------
# MCP server unavailable / cold start
# ---------------------------------------------------------------------------


class Transport:
    """Replaces the Streamable HTTP transport. Each connect attempt either raises (server
    down / cold start) or hands the SDK client the in-process fake server."""

    def __init__(self, ws: FakeWorkspace, failures: list[BaseException | None]) -> None:
        self.ws, self.failures, self.attempts = ws, failures, 0

    def __call__(self, settings, stack):
        self.attempts += 1
        exc = self.failures.pop(0) if self.failures else None
        if exc is not None:
            raise exc
        return contextlib.nullcontext(), self.ws.server


@pytest.fixture
def remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Like ``env``, but delivery goes through the real connect-and-retry path."""
    router, ws, pages = Router(), FakeWorkspace(), PlayStorePages(corpus(30))
    install(monkeypatch, router, ws=None, pages=pages)
    transport = Transport(ws, [])
    monkeypatch.setattr("pulse.delivery.mcp_client._http_transport", transport)
    cfg = write_config(tmp_path)
    return SimpleNamespace(tmp=tmp_path, cfg=cfg, router=router, ws=ws, transport=transport)


def test_mcp_cold_start_is_retried_once_on_connect_and_delivery_completes(remote) -> None:
    remote.transport.failures = [httpx.ConnectTimeout("cold start")]
    result = pulse(remote.cfg, "run")
    assert result.exit_code == 0, result.output
    assert remote.transport.attempts == 2
    assert remote.ws.names() == ["create_doc", "append_to_doc", "create_draft"]
    assert status(remote.cfg)["status"] == "done"


def test_mcp_server_down_keeps_the_note_and_deliver_retries_only_delivery(remote) -> None:
    down = httpx.ConnectError("[Errno 111] Connection refused")
    remote.transport.failures = [down, down]
    result = pulse(remote.cfg, "run")
    assert result.exit_code == 1
    assert remote.transport.attempts == 2  # one connect retry, then give up
    assert "could not connect" in result.stderr
    assert f"pulse deliver --week {WEEK}" in result.stderr and "out/" in result.stderr
    st = status(remote.cfg)
    assert st["status"] == "delivery_failed" and "could not connect" in st["error"]
    assert (remote.tmp / "out" / f"{WEEK}.md").exists()  # the note is safe
    assert remote.ws.calls == [] and remote.router.agent.bodies == []
    summary = json.loads((remote.tmp / "data" / "runs" / f"{WEEK}.json").read_text("utf-8"))
    assert summary["status"] == "delivery_failed"

    analysis_calls = len(remote.router.analysis.bodies)
    retry = pulse(remote.cfg, "deliver")  # the server is back
    assert retry.exit_code == 0, retry.output
    assert len(remote.router.analysis.bodies) == analysis_calls  # nothing upstream re-ran
    assert remote.ws.names() == ["create_doc", "append_to_doc", "create_draft"]
    assert status(remote.cfg)["status"] == "done"
