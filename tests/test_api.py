"""P13: the dashboard's API. Contract tests for every route, errors, pagination, headers,
and a scan of every response for secrets.

The dashboard is a public, view-only website: its routes need no credentials and can't
change anything. Operator routes (jobs, delivery, share links) need the admin token, and no
route starts an analysis: that happens only on the backend's schedule."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from typer.testing import CliRunner

from pulse.analytics.base import connect
from pulse.api import create_app
from pulse.api.deps import require_admin
from pulse.api.service import report_status
from pulse.config import ApiConfig, ConfigError
from pulse.main import app as cli
from pulse.report.render import render_markdown, render_plain_text
from pulse.store import PulseStore
from pulse.weeks import analysis_weeks
from tests.analytics_world import WEEK, build_run, make_world
from tests.conftest import REPO_CONFIG, make_settings

TOKEN = "admin-token-for-tests-0123456789abcdef"
GROQ = "gsk_fake_groq_key_never_in_responses_12345"
MCP = "mcp-fake-token-never-in-responses-67890"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE = f"/api/v1/analyses/{WEEK}"
WEEKS = [w.week_id for w in analysis_weeks(WEEK, 10)]
EMPTY_WEEK = WEEKS[3]  # make_world leaves this week without processed reviews

# The dashboard's routes: public, GET only.
ROUTES = [
    "/api/v1/ready",
    "/api/v1/status",
    "/api/v1/analyses",
    "/api/v1/analyses/latest",
    BASE,
    f"{BASE}/overview",
    f"{BASE}/themes",
    f"{BASE}/themes/T1",
    f"{BASE}/themes/OTHER",
    f"{BASE}/analytics",
    f"{BASE}/analytics?week={WEEKS[1]}&week={WEEKS[2]}&rating=1,2",
    f"{BASE}/analytics?from={analysis_weeks(WEEK, 10)[2].start_date}&to=2026-11-01",
    f"{BASE}/analytics?theme=T1,OTHER&sentiment=negative",
    f"{BASE}/reviews",
    f"{BASE}/reviews?sort=helpful&page=2&page_size=10&theme=OTHER",
    f"{BASE}/weeks",
    f"{BASE}/weeks/{WEEKS[5]}",
    f"{BASE}/weeks/{EMPTY_WEEK}",
    f"{BASE}/featured-reviews",
    f"{BASE}/featured-reviews?kind=worst",
    f"{BASE}/actions",
    f"{BASE}/report",
    f"{BASE}/report/email",
]
# Operator routes: the admin token, never used by the dashboard.
JOB = "0123456789abcdef"
OPERATOR_ROUTES = [
    ("get", "/api/v1/analysis-jobs"),
    ("get", f"/api/v1/analysis-jobs/{JOB}"),
    ("post", f"/api/v1/analysis-jobs/{JOB}/cancel"),
    ("get", f"{BASE}/report/delivery"),
    ("post", f"{BASE}/report/doc"),
    ("post", f"{BASE}/report/draft"),
    ("get", "/api/v1/reports"),
    ("post", f"{BASE}/share-links"),
    ("get", f"{BASE}/share-links"),
    ("delete", f"/api/v1/share-links/{JOB}"),
    ("post", "/api/v1/schedule/trigger"),  # D14: GitHub Actions only, never the dashboard
]


def api_settings(tmp_path: Path, **api: Any):
    s = make_settings(tmp_path)
    return s.model_copy(
        update={
            "admin_token": SecretStr(TOKEN),
            "groq_api_key": SecretStr(GROQ),
            "mcp_token": SecretStr(MCP),
            "api": ApiConfig(**api) if api else s.api,
        }
    )


@pytest.fixture
def settings(tmp_path: Path):
    s = api_settings(tmp_path)
    with PulseStore(s.storage.db_path) as store:
        build_run(store, make_world())
        store.set_append_state(WEEK, "appended", doc_id="d1", doc_url="https://docs/d1")
        store.record_draft(WEEK, "draft-1")
    return s


@pytest.fixture
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def get(client: TestClient, path: str, **kw: Any):
    """A dashboard request: no credentials, as any visitor's browser sends it."""
    return client.get(path, **kw)


ISO_INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def walk(value: Any, path: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, value


# --- contract ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ROUTES)
def test_every_route_returns_the_envelope(client: TestClient, path: str) -> None:
    r = get(client, path)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"data", "meta"}
    meta = body["meta"]
    assert meta["request_id"] == r.headers["X-Request-ID"]
    assert meta["timezone"] == "Asia/Kolkata" and meta["api_version"] == "v1"
    if path.startswith(BASE):
        assert meta["run_week"] == WEEK
    for where, value in walk(body):
        if isinstance(value, str) and ISO_INSTANT.match(value):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            assert parsed.utcoffset().total_seconds() == 0, f"{where} is not UTC: {value}"
        if where.endswith(("_date", ".start", ".end", "date_from", "date_to")) and value:
            assert ISO_DATE.match(value), f"{where}: {value}"
        assert not (isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value)), (
            f"{where} is a number formatted as a string: {value!r}"
        )
    for header in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"):
        assert header in r.headers
    assert r.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/api/v1/analyses", f"{BASE}/reviews"])
def test_lists_carry_pagination_meta(client: TestClient, path: str) -> None:
    meta = get(client, path).json()["meta"]
    assert {"page", "page_size", "total", "total_pages"} <= set(meta)
    assert meta["page"] == 1 and meta["page_size"] == 25


def test_health_is_public_and_minimal(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json()["data"]["status"] == "ok"


def test_analysis_info_and_key_metrics(client: TestClient) -> None:
    world = make_world()
    data = get(client, BASE).json()["data"]
    assert data["run_week"] == WEEK and data["finalized_at"]
    assert data["product"] == {"name": "Groww", "package": "com.nextbillion.groww", "country": "in"}
    assert data["window"] == {"start": "2026-09-14", "end": "2026-11-22", "weeks": 10}
    assert [w["week_id"] for w in data["weeks"]] == WEEKS
    km = data["key_metrics"]
    assert km["processed"] == len(world.reviews)
    assert km["collected"] == sum(w.collected for w in world.week_stats)
    assert km["processed"] + km["excluded"] == km["collected"]
    assert isinstance(km["avg_rating"], float) and isinstance(km["processed"], int)
    assert 0 < km["other_share"] < 1


def test_overview_is_built_from_the_same_calls_as_the_routes(client: TestClient) -> None:
    ov = get(client, f"{BASE}/overview").json()["data"]
    assert ov["analysis"] == get(client, BASE).json()["data"]
    assert ov["metrics"] == get(client, f"{BASE}/analytics").json()["data"]
    assert ov["themes"] == get(client, f"{BASE}/themes").json()["data"]
    assert ov["weekly"] == get(client, f"{BASE}/weeks").json()["data"]
    assert ov["actions"] == get(client, f"{BASE}/actions").json()["data"]
    assert ov["report"] == get(client, f"{BASE}/report").json()["data"]
    best = get(client, f"{BASE}/featured-reviews?kind=best").json()["data"]
    assert ov["featured"]["best"] == best and all(f["kind"] == "best" for f in best)
    assert all(f["kind"] == "worst" for f in ov["featured"]["worst"])


def test_null_values_come_with_an_availability_reason(client: TestClient) -> None:
    row = get(client, f"{BASE}/weeks/{EMPTY_WEEK}").json()["data"]["week"]
    assert row["processed"] == 0 and row["avg_rating"] is None
    assert row["availability"]["avg_rating"] == "no_reviews"
    themed = get(client, f"{BASE}/analytics?theme=T1").json()["data"]
    assert themed["collected"] is None and themed["excluded"] is None
    assert themed["availability"]["excluded"] == "not_applicable_to_filter"
    split = get(client, f"{BASE}/analytics?from=2026-09-16").json()["data"]
    assert split["collected"] is None
    assert split["availability"]["collected"] == "date_range_splits_a_week"


def test_filters_reach_the_service(client: TestClient) -> None:
    world = make_world()
    data = get(client, f"{BASE}/analytics?week={WEEKS[1]},{WEEKS[2]}&rating=1").json()["data"]
    assert data["filter"] == {"weeks": [WEEKS[1], WEEKS[2]], "ratings": [1]}
    repeated = get(client, f"{BASE}/analytics?week={WEEKS[1]}&week={WEEKS[2]}&rating=1")
    assert repeated.json()["data"]["processed"] == data["processed"]
    other = [r for r in world.reviews if world.labels[r.review_id].theme_id in ("OTHER", "GENERIC")]
    page = get(client, f"{BASE}/reviews?theme=OTHER&page_size=100").json()
    assert page["meta"]["total"] == len(other)
    assert {r["theme_id"] for r in page["data"]} <= {"OTHER", "GENERIC"}
    assert page["meta"]["filter"] == {"themes": ["OTHER"]}


def test_report_shows_the_note_and_the_doc_but_no_draft(client: TestClient) -> None:
    report = get(client, f"{BASE}/report").json()["data"]
    assert set(report) == {"run_week", "note", "doc"}  # no draft, no recipient
    assert report["doc"] == {
        "status": "generated",
        "url": "https://docs/d1",
        "appended_at": report["doc"]["appended_at"],
    }
    assert report["note"]["word_count"] == 120 and len(report["note"]["themes"]) == 3
    # the operator still sees the Gmail draft, with the token
    assert get(client, f"{BASE}/report/delivery").status_code == 401
    delivery = get(client, f"{BASE}/report/delivery", headers=AUTH).json()["data"]
    assert delivery["email"] == {"status": "drafted", "draft_id": "draft-1"}
    assert delivery["doc"] == report["doc"] and delivery["note"] == report["note"]


@pytest.mark.parametrize("fmt", ["md", "txt"])
def test_export_downloads_the_delivered_note(client: TestClient, settings, fmt: str) -> None:
    r = get(client, f"{BASE}/report/export?format={fmt}")
    assert r.status_code == 200
    assert r.headers["Content-Disposition"] == f'attachment; filename="review-pulse-{WEEK}.{fmt}"'
    assert r.headers["Content-Type"].startswith("text/markdown" if fmt == "md" else "text/plain")
    with PulseStore(settings.storage.db_path) as store:
        note = store.load_pulse(WEEK)
    assert r.text == (render_markdown(note) if fmt == "md" else render_plain_text(note))
    assert get(client, f"{BASE}/report/export").headers["Content-Type"].startswith("text/markdown")
    assert error(client, "/api/v1/analyses/2026-W40/report/export", 404)["code"] == "not_found"
    assert error(client, f"{BASE}/report/export?format=pdf", 422)["code"] == "validation_error"


def test_email_text_is_for_the_viewers_own_mail_app(client: TestClient, settings) -> None:
    data = get(client, f"{BASE}/report/email").json()["data"]
    assert set(data) == {"run_week", "subject", "body", "doc_url"}  # no recipient
    assert data["subject"].startswith("Groww Review Pulse")
    assert data["doc_url"] == "https://docs/d1"
    assert data["body"].rstrip().endswith("https://docs/d1")
    assert settings.delivery.draft_to not in json.dumps(data)


def test_email_text_without_the_doc(tmp_path: Path) -> None:
    s = api_settings(tmp_path)
    with PulseStore(s.storage.db_path) as store:
        build_run(store, make_world())
        note = store.load_pulse(WEEK)
    data = get(TestClient(create_app(s)), f"{BASE}/report/email").json()["data"]
    assert data["doc_url"] is None
    assert data["body"] == render_plain_text(note).strip() + "\n"


def test_report_status_values(tmp_path: Path) -> None:
    db = tmp_path / "r.db"
    with PulseStore(db) as store:
        build_run(store, make_world())
        conn = store.connection
        none = report_status(conn, WEEK)
        assert (none.doc.status, none.email.status) == ("not_requested", "not_requested")
        store.set_append_state(WEEK, "pending", doc_id="d", doc_url="u")
        assert report_status(conn, WEEK).doc.status == "unknown"
        assert report_status(conn, WEEK).doc.url is None
        store.set_append_state(WEEK, "none")
        store.set_status(WEEK, "delivery_failed", "boom")
        failed = report_status(conn, WEEK)
        # delivery failed before the append: the draft was never attempted
        assert (failed.doc.status, failed.email.status) == ("failed", "not_requested")
        store.record_draft(WEEK, "d2")
        assert report_status(conn, WEEK).email.status == "drafted"


# --- access: a public, view-only dashboard; operator routes need the token --------------

BAD_CREDENTIALS = [
    {},
    {"Authorization": "Bearer wrong"},
    {"Authorization": f"Basic {TOKEN}"},
    {"Authorization": TOKEN},
]


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("headers", BAD_CREDENTIALS)
def test_dashboard_routes_are_public(client: TestClient, path: str, headers: dict) -> None:
    assert client.get(path, headers=headers).status_code == 200


@pytest.mark.parametrize(("method", "path"), OPERATOR_ROUTES)
@pytest.mark.parametrize("headers", BAD_CREDENTIALS)
def test_operator_routes_need_the_token(
    client: TestClient, method: str, path: str, headers: dict
) -> None:
    r = getattr(client, method)(path, headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"
    assert r.headers["WWW-Authenticate"] == "Bearer"


def api_routes(app) -> list[APIRoute]:
    """Every API route (paths without ``/api/v1``); this FastAPI keeps included routers
    wrapped (``original_router``)."""
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute):
            out.append(r)
        elif hasattr(r, "original_router"):
            out += [x for x in r.original_router.routes if isinstance(x, APIRoute)]
    return out


def test_route_scan_public_routes_can_only_read(client: TestClient) -> None:
    """Every route without the admin token is GET: nothing a visitor can reach changes
    anything. The operator routes are exactly the list above."""
    public, operator = [], []
    for route in api_routes(client.app):
        calls = {d.call for d in route.dependant.dependencies}
        (operator if require_admin in calls else public).append(route)
    assert len(public) == 28  # 18 dashboard + 10 pinned share-link reads
    for route in public:
        assert route.methods == {"GET"}, route.path
    assert {(m.lower(), r.path) for r in operator for m in r.methods} == {
        (
            m,
            p.removeprefix("/api/v1")
            .replace(BASE.removeprefix("/api/v1"), "/analyses/{week}")
            .replace(JOB, "{job_id}")
            .replace("share-links/{job_id}", "share-links/{link_id}"),
        )
        for m, p in OPERATOR_ROUTES
    }


def test_no_route_starts_an_analysis(client: TestClient) -> None:
    """Analyses run only on the backend's schedule: not even the admin token starts one for a
    week of its choosing. (The schedule trigger takes no week: tests/test_trigger.py.)"""
    for headers in ({}, AUTH):
        r = client.post("/api/v1/analysis-jobs", json={"run_week": WEEK}, headers=headers)
        assert r.status_code == 405, headers
    starts = [
        (r.path, r.methods)
        for r in api_routes(client.app)
        if "analysis" in r.path and r.methods & {"POST", "PUT", "PATCH"} and "cancel" not in r.path
    ]
    assert starts == []


def test_the_app_refuses_to_start_without_a_strong_token(tmp_path: Path) -> None:
    s = api_settings(tmp_path)
    for token in (None, SecretStr(""), SecretStr("short"), SecretStr(" " * 40)):
        with pytest.raises(ConfigError, match="PULSE_ADMIN_TOKEN"):
            create_app(s.model_copy(update={"admin_token": token}))
    create_app(s.model_copy(update={"admin_token": None}), require_token=False)  # openapi only


def test_cli_serve_refuses_without_a_token(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setenv("PULSE_ADMIN_TOKEN", "too-short")
    result = CliRunner().invoke(cli, ["--config", str(cfg), "serve"])
    assert result.exit_code == 2 and "PULSE_ADMIN_TOKEN" in result.stderr


# --- errors -----------------------------------------------------------------------------


def error(client: TestClient, path: str, status: int) -> dict:
    r = get(client, path)
    assert r.status_code == status, (path, r.text)
    body = r.json()
    assert set(body) == {"error"}
    err = body["error"]
    assert set(err) == {"code", "message", "details", "request_id"}
    assert err["request_id"] == r.headers["X-Request-ID"]
    return err


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/analyses/2026-W40",
        "/api/v1/analyses/2026-W40/overview",
        f"{BASE}/themes/T9",
        f"{BASE}/weeks/2026-W48",
        "/api/v1/nope",
        f"{BASE}/nope",
    ],
)
def test_not_found(client: TestClient, path: str) -> None:
    assert error(client, path, 404)["code"] == "not_found"


def test_unfinalised_analyses_are_not_found(tmp_path: Path) -> None:
    s = api_settings(tmp_path)
    with PulseStore(s.storage.db_path) as store:
        build_run(store, make_world(), finalize=False)
    c = TestClient(create_app(s))
    for path in (BASE, f"{BASE}/themes", "/api/v1/analyses/latest"):
        assert error(c, path, 404)["code"] == "not_found"
    assert get(c, "/api/v1/analyses").json()["meta"]["total"] == 0


@pytest.mark.parametrize(
    "query",
    [
        f"week={WEEKS[1]}&from=2026-10-01",
        "from=2026-10-10&to=2026-10-01",
        "week=2026-W30",  # not a week of this analysis
        "theme=T7",  # not a theme of this analysis
    ],
)
def test_bad_filter_combinations(client: TestClient, query: str) -> None:
    for route in ("analytics", "reviews"):
        assert error(client, f"{BASE}/{route}?{query}", 400)["code"] == "bad_filter"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/analyses/2026-48",
        f"{BASE}/themes/GENERIC",
        f"{BASE}/weeks/W45",
        f"{BASE}/analytics?rating=9",
        f"{BASE}/analytics?rating=one",
        f"{BASE}/analytics?theme=GENERIC",
        f"{BASE}/analytics?sentiment=angry",
        f"{BASE}/analytics?week=W45",
        f"{BASE}/analytics?from=yesterday",
        f"{BASE}/reviews?page=0",
        f"{BASE}/reviews?page_size=101",
        f"{BASE}/reviews?page_size=0",
        f"{BASE}/reviews?sort=random",
        f"{BASE}/featured-reviews?kind=meh",
        "/api/v1/analyses?page=abc",
    ],
)
def test_validation_errors(client: TestClient, path: str) -> None:
    err = error(client, path, 422)
    assert err["code"] == "validation_error" and err["details"]


def test_unexpected_failures_return_an_envelope_without_internals(client, monkeypatch) -> None:
    def boom(*a, **k):
        raise RuntimeError("secret internal detail /path/to/pulse.db")

    monkeypatch.setattr("pulse.api.routes.analyses.theme_list", boom)
    err = error(client, f"{BASE}/themes", 500)
    assert err["code"] == "internal_error" and "secret" not in json.dumps(err)


def test_missing_database_is_503_and_not_ready(tmp_path: Path) -> None:
    s = api_settings(tmp_path)
    c = TestClient(create_app(s))
    assert error(c, BASE, 503)["code"] == "database_unavailable"
    ready = get(c, "/api/v1/ready").json()["data"]
    assert ready["status"] == "not_ready" and ready["database"] == "unavailable"
    assert not s.storage.db_path.exists()  # the API never creates the database


def test_ready_reports_an_outdated_schema(tmp_path: Path) -> None:
    s = api_settings(tmp_path)
    s.storage.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(s.storage.db_path)
    conn.execute("PRAGMA user_version = 5")
    conn.close()
    ready = get(TestClient(create_app(s)), "/api/v1/ready").json()["data"]
    assert (ready["status"], ready["database"], ready["schema_version"]) == (
        "not_ready",
        "outdated",
        5,
    )


# --- pagination -------------------------------------------------------------------------


def test_review_pagination_edges(client: TestClient) -> None:
    total = len(make_world().reviews)
    first = get(client, f"{BASE}/reviews?page_size=100").json()
    assert first["meta"]["total"] == total
    assert first["meta"]["total_pages"] == -(-total // 100)
    last_page = first["meta"]["total_pages"]
    last = get(client, f"{BASE}/reviews?page_size=100&page={last_page}").json()
    assert len(last["data"]) == total - 100 * (last_page - 1)
    beyond = get(client, f"{BASE}/reviews?page_size=100&page={last_page + 1}").json()
    assert beyond["data"] == [] and beyond["meta"]["total"] == total
    ones = get(client, f"{BASE}/reviews?page_size=1&page={total}").json()
    assert len(ones["data"]) == 1 and ones["meta"]["total_pages"] == total
    empty = get(client, f"{BASE}/reviews?week={EMPTY_WEEK}").json()
    assert empty["data"] == [] and (empty["meta"]["total"], empty["meta"]["total_pages"]) == (0, 0)
    ids = [
        r["review_id"]
        for p in range(1, last_page + 1)
        for r in get(client, f"{BASE}/reviews?page_size=100&page={p}").json()["data"]
    ]
    assert len(ids) == len(set(ids)) == total  # pages neither overlap nor skip


def test_analyses_pagination(tmp_path: Path) -> None:
    s = api_settings(tmp_path)
    with PulseStore(s.storage.db_path) as store:
        for week in ("2026-W46", "2026-W47", WEEK):
            build_run(store, make_world(week, empty_week=None))
    c = TestClient(create_app(s))
    page = get(c, "/api/v1/analyses?page_size=2").json()
    assert [a["run_week"] for a in page["data"]] == [WEEK, "2026-W47"]
    assert (page["meta"]["total"], page["meta"]["total_pages"]) == (3, 2)
    second = get(c, "/api/v1/analyses?page_size=2&page=2").json()
    assert [a["run_week"] for a in second["data"]] == ["2026-W46"]
    assert get(c, "/api/v1/analyses?page=3&page_size=2").json()["data"] == []
    assert get(c, "/api/v1/analyses/latest").json()["data"]["run_week"] == WEEK


# --- headers, CORS, request IDs -----------------------------------------------------------


def test_request_ids_are_echoed_only_when_safe(client: TestClient) -> None:
    r = get(client, BASE, headers={"X-Request-ID": "abc-123"})
    assert r.headers["X-Request-ID"] == "abc-123" and r.json()["meta"]["request_id"] == "abc-123"
    bad = get(client, BASE, headers={"X-Request-ID": "x" * 200})
    assert bad.headers["X-Request-ID"] != "x" * 200
    assert len({get(client, BASE).headers["X-Request-ID"] for _ in range(3)}) == 3


def test_cors_allows_only_configured_origins_reads_and_token_posts(tmp_path: Path) -> None:
    s = api_settings(tmp_path, cors_origins=["https://pulsator.example.app"])
    c = TestClient(create_app(s))
    site = {"Origin": "https://pulsator.example.app"}
    pre = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "x-request-id"}
    ok = c.options(BASE, headers={**site, **pre})
    assert ok.headers["access-control-allow-origin"] == "https://pulsator.example.app"
    evil = c.options(BASE, headers={"Origin": "https://evil.example", **pre})
    assert "access-control-allow-origin" not in evil.headers
    read = c.get("/api/v1/health", headers=site)
    assert read.status_code == 200
    assert read.headers["access-control-allow-origin"] == "https://pulsator.example.app"
    # the Reports page's delivery panel may POST with the operator's token ...
    post = {"Access-Control-Request-Method": "POST"}
    token = c.options(
        BASE, headers={**site, **post, "Access-Control-Request-Headers": "authorization"}
    )
    assert token.status_code == 200
    assert "POST" in token.headers["access-control-allow-methods"]
    # ... but never from another origin, and never with any other write method
    assert (
        "access-control-allow-origin"
        not in c.options(BASE, headers={"Origin": "https://evil.example", **post}).headers
    )
    for method in ("DELETE", "PUT", "PATCH"):
        r = c.options(
            f"{BASE}/share-links", headers={**site, "Access-Control-Request-Method": method}
        )
        assert r.status_code == 400, method
    # the POST itself still needs the token
    assert c.post(f"{BASE}/report/doc", headers=site).status_code == 401


def test_cors_wildcard_is_rejected() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        ApiConfig(cors_origins=["*"])


def test_content_security_policy(client: TestClient) -> None:
    assert "default-src 'none'" in get(client, BASE).headers["Content-Security-Policy"]
    docs = client.get("/api/v1/docs")
    assert docs.status_code == 200 and "Content-Security-Policy" not in docs.headers


# --- secrets ----------------------------------------------------------------------------


def test_no_response_ever_contains_a_secret(client: TestClient, settings) -> None:
    paths = [
        *ROUTES,
        "/api/v1/health",
        "/api/v1/openapi.json",
        f"{BASE}/themes/T9",
        f"{BASE}/analytics?rating=9",
        f"{BASE}/analytics?week={WEEKS[1]}&from=2026-10-01",
        "/api/v1/nope",
    ]
    secrets = [TOKEN, GROQ, MCP, settings.delivery.draft_to, str(settings.storage.db_path)]
    operator = [p for m, p in OPERATOR_ROUTES if m == "get"]
    responses = [get(client, p) for p in [*paths, f"{BASE}/report/export"]] + [
        client.get(p, headers=AUTH) for p in paths + operator
    ]
    for r in responses:
        text = r.text + json.dumps(dict(r.headers))
        for secret in secrets:
            assert secret not in text, (r.url, secret[:6])
    assert "admin_token" not in get(client, "/api/v1/openapi.json").text


# --- read-only, docs, entry points ------------------------------------------------------


def test_a_request_connection_works_across_threads(settings) -> None:
    """FastAPI opens a request's connection (a dependency) in one worker thread and may run
    the route in another. Without ``check_same_thread=False``, concurrent requests from a
    browser failed with ``503 database_unavailable``."""
    conn = connect(settings.storage.db_path)
    result: list[object] = []

    def use() -> None:
        try:
            result.append(conn.execute("SELECT COUNT(*) FROM run").fetchone()[0])
        except sqlite3.Error as exc:
            result.append(exc)

    worker = threading.Thread(target=use)
    worker.start()
    worker.join()
    conn.close()
    assert result == [1]


def test_the_api_cannot_write(settings) -> None:
    conn = connect(settings.storage.db_path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("UPDATE run SET finalized_at = NULL")
    conn.close()


def test_committed_openapi_matches_the_code(tmp_path: Path) -> None:
    committed = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    generated = create_app(api_settings(tmp_path), require_token=False).openapi()
    assert json.loads(committed.read_text(encoding="utf-8")) == json.loads(json.dumps(generated)), (
        "docs/openapi.json is stale: run `pulse openapi --out docs/openapi.json`"
    )


def test_python_dash_m_pulse_runs_the_cli() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pulse", "--help"],
        capture_output=True,
        encoding="utf-8",  # rich's UTF-8 panels don't decode in the Windows locale codepage
        timeout=120,
    )
    assert result.returncode == 0 and "serve" in result.stdout
