"""P15: delivery events, Doc/draft steps and the report endpoints (validation items 11, 12).

The pipeline runs for real through the CLI with fakes at the edges (``tests/pipeline_world``),
including the in-process fake ``gmail-docs`` MCP server."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from pulse.api import create_app
from pulse.api.service import report_status
from pulse.config import load_settings
from pulse.delivery.mcp_client import MCPError, MCPToolbox
from pulse.ingest import RawCache
from pulse.models import RawReview, Stage
from pulse.store import PulseStore
from tests.analysis_fakes import WEEK, make_reviews
from tests.conftest import REPO_CONFIG
from tests.pipeline_world import Router, install, pulse
from tests.test_api import AUTH, TOKEN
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
    analysed = pulse(cfg, "run", "--dry-run")
    assert analysed.exit_code == 0, analysed.output
    db = tmp_path / "data" / "pulse.db"
    with PulseStore(db) as store:
        assert store.is_finalized(WEEK)
    return SimpleNamespace(cfg=cfg, ws=ws, db=db, monkeypatch=monkeypatch)


def status(world) -> SimpleNamespace:
    with PulseStore(world.db) as store:
        report = report_status(store.connection, WEEK)
        events = store.delivery_events(WEEK)
        state = store.get_run(WEEK)
    return SimpleNamespace(doc=report.doc, email=report.email, events=events, run=state)


def deliver(world, *args: str):
    return pulse(world.cfg, "deliver", *args)


def break_transport(world, tool: str) -> None:
    real = MCPToolbox.call

    async def call(self, name, args):
        if name == tool:
            raise MCPError(f"{name} failed in transport: ReadTimeout")
        return await real(self, name, args)

    world.monkeypatch.setattr(MCPToolbox, "call", call)


# --- 11: Doc status -----------------------------------------------------------------------


def test_doc_success_is_generated(world) -> None:
    s = status(world)
    assert (s.doc.status, s.email.status) == ("not_requested", "not_requested")
    out = deliver(world, "--only", "doc")
    assert out.exit_code == 0, out.output
    s = status(world)
    assert s.doc.status == "generated" and s.doc.url and s.email.status == "not_requested"
    actions = [(e["action"], e["status"]) for e in s.events]
    assert actions == [("create_doc", "succeeded"), ("append", "succeeded")]
    doc_id = s.events[0]["external_id"]
    assert s.events[1]["target"] == doc_id == s.events[1]["external_id"]
    assert all(e["completed_at"] for e in s.events)
    assert world.ws.names() == ["create_doc", "append_to_doc"]  # no draft, no agent
    assert Stage.DELIVERED not in s.run.completed_stages  # no draft yet
    again = deliver(world, "--only", "doc")  # already in the Doc: no MCP call at all
    assert again.exit_code == 0 and world.ws.names() == ["create_doc", "append_to_doc"]


def test_doc_server_error_is_failed(world) -> None:
    world.ws.fail["append_to_doc"] = "Google API quota exceeded"
    out = deliver(world, "--only", "doc")
    assert out.exit_code == 1
    s = status(world)
    assert s.doc.status == "failed" and s.doc.url is None
    last = s.events[-1]
    assert (last["action"], last["status"]) == ("append", "failed")
    assert "quota" in last["error"]
    assert s.run.status == "delivery_failed"
    del world.ws.fail["append_to_doc"]
    assert deliver(world, "--only", "doc").exit_code == 0  # a retry just works
    assert status(world).doc.status == "generated"


def test_doc_transport_failure_is_unknown(world) -> None:
    break_transport(world, "append_to_doc")
    out = deliver(world, "--only", "doc")
    assert out.exit_code == 1 and "confirm-append" in out.stderr
    s = status(world)
    assert s.doc.status == "unknown"
    assert (s.events[-1]["action"], s.events[-1]["status"]) == ("append", "unknown")
    assert "transport" in s.events[-1]["error"]


def test_create_doc_transport_failure_is_recorded(world) -> None:
    break_transport(world, "create_doc")
    assert deliver(world, "--only", "doc").exit_code == 1
    s = status(world)
    assert s.doc.status == "unknown"
    assert (s.events[-1]["action"], s.events[-1]["status"]) == ("create_doc", "unknown")


# --- 12: draft status ---------------------------------------------------------------------


def test_draft_needs_the_doc_first(world) -> None:
    out = deliver(world, "--only", "draft")
    assert out.exit_code == 1 and "--only doc" in out.stderr
    assert world.ws.calls == [] and status(world).events == []


def test_draft_id_is_drafted_and_completes_delivery(world) -> None:
    assert deliver(world, "--only", "doc").exit_code == 0
    out = deliver(world, "--only", "draft")
    assert out.exit_code == 0, out.output
    s = status(world)
    assert s.email.status == "drafted" and s.email.draft_id == "r-draft1"
    assert (s.events[-1]["channel"], s.events[-1]["status"]) == ("email", "succeeded")
    assert s.events[-1]["external_id"] == "r-draft1"
    assert Stage.DELIVERED in s.run.completed_stages and s.run.status == "done"


def test_no_draft_id_is_not_drafted(world) -> None:
    assert deliver(world, "--only", "doc").exit_code == 0
    world.monkeypatch.setattr("pulse.delivery.executor.parse_draft_id", lambda text: None)
    assert deliver(world, "--only", "draft").exit_code == 1
    s = status(world)
    assert s.email.status == "unknown" and s.email.draft_id is None
    assert s.events[-1]["status"] == "unknown" and "no draft ID" in s.events[-1]["error"]


def test_draft_server_error_is_failed(world) -> None:
    assert deliver(world, "--only", "doc").exit_code == 0
    world.ws.fail["create_draft"] = "Gmail API error"
    assert deliver(world, "--only", "draft").exit_code == 1
    assert status(world).email.status == "failed"


def test_send_email_is_never_offered_or_called(world) -> None:
    assert deliver(world, "--only", "doc").exit_code == 0
    assert deliver(world, "--only", "draft").exit_code == 0
    assert pulse(world.cfg, "deliver", "--force").exit_code == 0  # the full agent path too
    assert "send_email" not in world.ws.names()
    with PulseStore(world.db) as store:
        offered = store.stage_details(WEEK, Stage.DELIVERED)["offered_tools"]
    assert "send_email" not in offered and "replace_doc_content" not in offered


def test_the_combined_run_still_delivers_both(world) -> None:
    out = pulse(world.cfg, "deliver")
    assert out.exit_code == 0, out.output
    s = status(world)
    assert (s.doc.status, s.email.status) == ("generated", "drafted")
    assert [e["action"] for e in s.events] == ["create_doc", "append", "draft"]


def test_only_cannot_be_combined(world) -> None:
    assert deliver(world, "--only", "doc", "--force").exit_code == 2


def test_draft_to_typed_recipients(world) -> None:
    assert deliver(world, "--only", "doc").exit_code == 0
    to = "pm@example.com; Lead@Example.com lead@example.com"
    out = deliver(world, "--only", "draft", "--to", to)
    assert out.exit_code == 0, out.output
    assert world.ws.drafts[-1]["to"] == "pm@example.com, Lead@Example.com"
    assert status(world).email.status == "drafted"


@pytest.mark.parametrize(
    "args",
    [
        ("--only", "draft", "--to", "not-an-email"),
        ("--only", "doc", "--to", "pm@example.com"),
        ("--to", "pm@example.com"),
    ],
)
def test_draft_to_is_checked(world, args) -> None:
    assert deliver(world, *args).exit_code == 2
    assert "create_draft" not in world.ws.names()


def test_result_json_for_deliver(world, tmp_path: Path) -> None:
    result = tmp_path / "r.json"
    out = deliver(world, "--only", "draft", "--result-json", str(result))
    assert out.exit_code == 1
    assert json.loads(result.read_text(encoding="utf-8"))["status"] == "failed"
    assert deliver(world, "--only", "doc", "--result-json", str(result)).exit_code == 0
    assert json.loads(result.read_text(encoding="utf-8"))["status"] == "ok"


# --- the API ------------------------------------------------------------------------------


def api(world, *, worker_alive: bool = True) -> TestClient:
    settings = load_settings(world.cfg, PULSE_ADMIN_TOKEN=TOKEN).model_copy(
        update={"mcp_token": SecretStr("mcp-test-token")}
    )
    app = create_app(settings)
    if worker_alive:
        app.state.worker = SimpleNamespace(alive=True, wake=lambda: None)
    return TestClient(app)


BASE = f"/api/v1/analyses/{WEEK}"


def test_report_jobs_are_queued_and_pending(world) -> None:
    client = api(world)
    r = client.post(f"{BASE}/report/draft", headers=AUTH)
    assert r.status_code == 409 and r.json()["error"]["code"] == "doc_required"
    r = client.post(f"{BASE}/report/doc", headers=AUTH)
    assert r.status_code == 202, r.text
    job = r.json()["data"]
    assert (job["kind"], job["status"]) == ("report_doc", "queued")
    report = client.get(f"{BASE}/report/delivery", headers=AUTH).json()["data"]
    assert report["doc"]["status"] == "pending"
    dup = client.post(f"{BASE}/report/doc", headers=AUTH)
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "job_active"


def test_report_endpoints_follow_delivery(world) -> None:
    client = api(world)
    assert deliver(world, "--only", "doc").exit_code == 0
    again = client.post(f"{BASE}/report/doc", headers=AUTH)
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_generated"
    r = client.post(f"{BASE}/report/draft", headers=AUTH)
    assert r.status_code == 202 and r.json()["data"]["kind"] == "report_draft"
    report = client.get(f"{BASE}/report/delivery", headers=AUTH).json()["data"]
    assert (report["doc"]["status"], report["email"]["status"]) == ("generated", "pending")
    history = client.get("/api/v1/reports", headers=AUTH).json()
    assert history["meta"]["total"] == 2
    newest = history["data"][0]
    assert (newest["channel"], newest["action"], newest["status"]) == ("doc", "append", "succeeded")
    assert newest["doc_url"].startswith("https://docs.google.com/document/d/")
    assert (
        client.get(f"/api/v1/reports?run_week={WEEK}&page_size=1", headers=AUTH).json()["meta"][
            "total_pages"
        ]
        == 2
    )


def test_draft_route_takes_recipients(world) -> None:
    client = api(world)
    assert deliver(world, "--only", "doc").exit_code == 0
    bad = client.post(f"{BASE}/report/draft", headers=AUTH, json={"to": "pm@example.com, nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"
    many = ", ".join(f"p{i}@example.com" for i in range(11))
    assert client.post(f"{BASE}/report/draft", headers=AUTH, json={"to": many}).status_code == 422
    r = client.post(f"{BASE}/report/draft", headers=AUTH, json={"to": " pm@example.com,qa@x.io "})
    assert r.status_code == 202, r.text
    with PulseStore(world.db) as store:
        row = store.connection.execute(
            "SELECT progress_json FROM job WHERE job_id = ?", (r.json()["data"]["job_id"],)
        ).fetchone()
    assert json.loads(row[0]) == {"draft_to": "pm@example.com, qa@x.io"}


def test_draft_route_without_recipients_uses_draft_to(world) -> None:
    client = api(world)
    assert deliver(world, "--only", "doc").exit_code == 0
    r = client.post(f"{BASE}/report/draft", headers=AUTH, json={"to": "  "})
    assert r.status_code == 202, r.text
    with PulseStore(world.db) as store:
        row = store.connection.execute("SELECT progress_json FROM job").fetchone()
    assert json.loads(row[0]) == {}


def test_an_unconfirmed_append_needs_a_manual_check(world) -> None:
    break_transport(world, "append_to_doc")
    deliver(world, "--only", "doc")
    r = api(world).post(f"{BASE}/report/doc", headers=AUTH)
    assert r.status_code == 409 and r.json()["error"]["code"] == "needs_check"
    assert "--confirm-append" in r.json()["error"]["message"]


def test_report_endpoints_need_the_worker_and_mcp(world) -> None:
    assert (
        api(world, worker_alive=False).post(f"{BASE}/report/doc", headers=AUTH).status_code == 503
    )
    settings = load_settings(world.cfg, PULSE_ADMIN_TOKEN=TOKEN)  # no MCP token in this .env
    app = create_app(settings)
    app.state.worker = SimpleNamespace(alive=True, wake=lambda: None)
    r = TestClient(app).post(f"{BASE}/report/doc", headers=AUTH)
    assert r.status_code == 503 and r.json()["error"]["code"] == "mcp_unavailable"
    assert api(world).post("/api/v1/analyses/2026-W40/report/doc", headers=AUTH).status_code == 404


# --- R2: a draft call that never confirmed -------------------------------------------------------


def test_an_unconfirmed_draft_blocks_the_route_and_the_cli_until_resolved(world) -> None:
    real = MCPToolbox.call
    break_transport(world, "create_draft")
    out = pulse(world.cfg, "deliver")
    assert out.exit_code == 1
    s = status(world)
    assert (s.doc.status, s.email.status) == ("generated", "unknown")
    world.monkeypatch.setattr(MCPToolbox, "call", real)  # mended; the outcome is still unknown

    client = api(world)
    r = client.post(f"{BASE}/report/draft", headers=AUTH)
    assert r.status_code == 409 and r.json()["error"]["code"] == "needs_check"
    assert "--confirm-draft" in r.json()["error"]["message"]

    again = pulse(world.cfg, "deliver")
    assert again.exit_code == 1 and "--retry-draft" in again.stderr
    assert "create_draft" not in world.ws.names()

    assert pulse(world.cfg, "deliver", "--confirm-draft", "--only", "draft").exit_code == 2
    assert pulse(world.cfg, "deliver", "--confirm-draft", "--retry-draft").exit_code == 2
    done = pulse(world.cfg, "deliver", "--confirm-draft")
    assert done.exit_code == 0, done.output
    s = status(world)
    assert s.email.status == "drafted" and s.run.status == "done"
    assert "create_draft" not in world.ws.names()


def test_retry_draft_from_the_cli(world) -> None:
    real = MCPToolbox.call
    break_transport(world, "create_draft")
    assert pulse(world.cfg, "deliver").exit_code == 1
    world.monkeypatch.setattr(MCPToolbox, "call", real)
    out = pulse(world.cfg, "deliver", "--retry-draft")
    assert out.exit_code == 0, out.output
    assert world.ws.names().count("create_draft") == 1
    assert status(world).email.status == "drafted"
