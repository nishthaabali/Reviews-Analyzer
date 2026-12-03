"""P16: pinned share links (validation items 13-15).

The dashboard itself is public and read-only, so a page URL is the normal way to share it.
Pinned share links remain an operator tool: created, listed and revoked with the admin
token, and read-only for whoever opens them."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from pulse.api import create_app
from pulse.api.deps import require_admin
from pulse.api.routes.share import RateLimiter
from pulse.sharing import hash_token, purge_at
from pulse.store import PulseStore
from tests.analytics_world import WEEK, build_run, make_world
from tests.test_api import AUTH, api_settings

NEXT_WEEK = "2026-W49"
SHARE_ROUTES = [
    "",
    "/themes",
    "/themes/T1",
    "/themes/OTHER",
    "/analytics",
    "/analytics?rating=1,2&theme=OTHER",
    "/reviews?page_size=5&sort=helpful",
    "/weeks",
    "/weeks/2026-W45",
    "/featured-reviews",
    "/featured-reviews?kind=best",
    "/actions",
    "/report",
]


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def env(tmp_path: Path):
    settings = api_settings(tmp_path)
    with PulseStore(settings.storage.db_path) as store:
        build_run(store, make_world())
        store.set_append_state(WEEK, "appended", doc_id="d" * 25, doc_url="https://docs/d")
        store.record_draft(WEEK, "draft-secret-id")
    clock = Clock(datetime(2026, 12, 2, 10, tzinfo=UTC))
    app = create_app(settings, clock=clock)
    return app, TestClient(app), clock, settings


def create(client: TestClient, week: str = WEEK, **body) -> dict:
    r = client.post(f"/api/v1/analyses/{week}/share-links", json=body or None, headers=AUTH)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def share(client: TestClient, token: str, path: str = ""):
    return client.get(f"/api/v1/share/{token}{path}")


# --- creating and listing -------------------------------------------------------------------


def test_create_returns_the_token_once_and_stores_only_its_hash(env) -> None:
    app, client, clock, settings = env
    link = create(client, label="Exec review")
    token = link["token"]
    assert len(token) >= 40 and link["url"] == f"http://localhost:5173/share/{token}"
    assert link["state"] == "active" and link["label"] == "Exec review"
    assert link["expires_at"] == (clock.now + timedelta(days=30)).isoformat().replace("+00:00", "Z")
    conn = sqlite3.connect(settings.storage.db_path)
    rows = conn.execute("SELECT * FROM share_link").fetchall()
    dump = repr(rows) + "".join(line for line in conn.iterdump())
    conn.close()
    assert token not in dump and hash_token(token) in dump
    listed = client.get(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH).json()["data"]
    assert [x["link_id"] for x in listed] == [link["link_id"]]
    assert "token" not in listed[0] and "url" not in listed[0]


def test_expiry_rules(env) -> None:
    app, client, clock, settings = env
    assert create(client)["expires_at"].startswith("2027-01-01")  # 30 days by default
    purge = purge_at(WEEK, settings.storage.retention_weeks)
    assert purge == datetime(2027, 2, 21, 18, 30, tzinfo=UTC)  # Mon 22 Feb 2027, IST
    # 90 days would be 2 Mar 2027, after the reviews are purged: capped at the purge date
    assert create(client, expires_in_days=90)["expires_at"] == "2027-02-21T18:30:00Z"
    r = client.post(
        f"/api/v1/analyses/{WEEK}/share-links", json={"expires_in_days": 91}, headers=AUTH
    )
    assert r.status_code == 422
    clock.now = purge - timedelta(days=10)
    capped = create(client, expires_in_days=30)
    assert capped["expires_at"] == purge.isoformat().replace("+00:00", "Z")
    clock.now = purge
    r = client.post(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH)
    assert r.status_code == 410 and r.json()["error"]["code"] == "reviews_purged"


def test_only_finalised_analyses_can_be_shared(env, tmp_path) -> None:
    app, client, clock, settings = env
    assert client.post("/api/v1/analyses/2026-W40/share-links", headers=AUTH).status_code == 404
    with PulseStore(settings.storage.db_path) as store:
        build_run(store, make_world("2026-W47"), finalize=False)
    assert client.post("/api/v1/analyses/2026-W47/share-links", headers=AUTH).status_code == 404


# --- 13: pinned to its week -----------------------------------------------------------------


def test_every_shared_route_serves_the_pinned_week(env) -> None:
    app, client, clock, settings = env
    token = create(client)["token"]
    with PulseStore(settings.storage.db_path) as store:  # the next week's analysis lands
        build_run(store, make_world(NEXT_WEEK, empty_week=None))
    assert (
        client.get("/api/v1/analyses/latest", headers=AUTH).json()["data"]["run_week"] == NEXT_WEEK
    )
    for path in SHARE_ROUTES:
        r = share(client, token, path)
        assert r.status_code == 200, (path, r.text)
        assert r.json()["meta"]["run_week"] == WEEK, path
    admin = client.get(f"/api/v1/analyses/{WEEK}/themes", headers=AUTH).json()["data"]
    assert share(client, token, "/themes").json()["data"] == admin
    admin = client.get(f"/api/v1/analyses/{WEEK}/analytics?rating=1", headers=AUTH).json()["data"]
    assert share(client, token, "/analytics?rating=1").json()["data"] == admin


def test_the_shared_report_hides_the_draft_and_optionally_the_doc_link(env) -> None:
    app, client, clock, settings = env
    plain = create(client)["token"]
    report = share(client, plain, "/report").json()["data"]
    assert set(report) == {"run_week", "note", "doc"}
    assert report["doc"]["status"] == "generated" and report["doc"]["url"] is None
    with_doc = create(client, include_report_link=True)["token"]
    assert share(client, with_doc, "/report").json()["data"]["doc"]["url"] == "https://docs/d"
    overview = share(client, plain, "").json()["data"]
    assert overview["report"]["doc"]["url"] is None and "email" not in overview["report"]
    for token in (plain, with_doc):
        for path in SHARE_ROUTES:
            text = share(client, token, path).text
            assert "draft-secret-id" not in text and settings.delivery.draft_to not in text


# --- 14: revoked, expired, unknown -------------------------------------------------------------


def test_revoked_links_fail_immediately(env) -> None:
    app, client, clock, settings = env
    link = create(client)
    assert share(client, link["token"]).status_code == 200
    r = client.delete(f"/api/v1/share-links/{link['link_id']}", headers=AUTH)
    assert r.status_code == 204
    gone = share(client, link["token"], "/themes")
    assert gone.status_code == 410 and gone.json()["error"]["code"] == "link_revoked"
    assert client.delete(f"/api/v1/share-links/{link['link_id']}", headers=AUTH).status_code == 204
    listed = client.get(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH).json()["data"]
    assert listed[0]["state"] == "revoked" and listed[0]["revoked_at"]
    assert client.delete("/api/v1/share-links/0123456789abcdef", headers=AUTH).status_code == 404


def test_expired_links_fail_with_a_frozen_clock(env) -> None:
    app, client, clock, settings = env
    link = create(client, expires_in_days=1)
    clock.now += timedelta(hours=23, minutes=59)
    assert share(client, link["token"]).status_code == 200
    clock.now += timedelta(minutes=1)
    r = share(client, link["token"])
    assert r.status_code == 410 and r.json()["error"]["code"] == "link_expired"


@pytest.mark.parametrize("token", ["x" * 43, "short", "has.dots.in.it.and.more.than.twenty"])
def test_unknown_tokens_are_404(env, token) -> None:
    app, client, clock, settings = env
    r = share(client, token)
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_access_is_audited(env) -> None:
    app, client, clock, settings = env
    link = create(client)
    for _ in range(3):
        share(client, link["token"], "/themes")
    clock.now += timedelta(hours=1)
    share(client, link["token"], "/weeks")
    listed = client.get(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH).json()["data"][0]
    assert listed["access_count"] == 4
    assert listed["last_accessed_at"] == clock.now.isoformat().replace("+00:00", "Z")
    share(client, "y" * 43)  # failures are not counted
    assert (
        client.get(f"/api/v1/analyses/{WEEK}/share-links", headers=AUTH).json()["data"][0][
            "access_count"
        ]
        == 4
    )


# --- 15: stakeholders can't modify anything ---------------------------------------------------


def api_routes(app) -> list[APIRoute]:
    """Every API route; this FastAPI keeps included routers wrapped (``original_router``)."""
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute):
            out.append(r)
        elif hasattr(r, "original_router"):
            out += [x for x in r.original_router.routes if isinstance(x, APIRoute)]
    return out


def test_route_scan_share_routes_are_get_only_and_need_no_admin(env) -> None:
    app, *_ = env
    routes = api_routes(app)
    share_routes = [r for r in routes if r.path.startswith("/share/")]
    assert len(share_routes) == 10
    for route in share_routes:
        assert route.methods == {"GET"}, route.path
        calls = {d.call for d in route.dependant.dependencies}
        assert require_admin not in calls, route.path
    link_admin = [r for r in routes if "share-links" in r.path]
    assert len(link_admin) == 3  # create, list, revoke: operator only
    for route in link_admin:
        calls = {d.call for d in route.dependant.dependencies}
        assert require_admin in calls, route.path
    for path, methods in app.openapi()["paths"].items():
        if path.startswith("/api/v1/share/"):
            assert set(methods) == {"get"}, path


def test_writes_with_a_share_token_are_refused(env) -> None:
    app, client, clock, settings = env
    link = create(client)
    token = link["token"]
    for method in ("post", "put", "delete", "patch"):
        r = getattr(client, method)(f"/api/v1/share/{token}/themes")
        assert r.status_code == 405, method
    as_bearer = {"Authorization": f"Bearer {token}"}
    for method, path in (
        ("post", f"/api/v1/analyses/{WEEK}/report/doc"),
        ("post", f"/api/v1/analyses/{WEEK}/share-links"),
        ("delete", f"/api/v1/share-links/{link['link_id']}"),
        ("get", f"/api/v1/analyses/{WEEK}/report/delivery"),
        ("get", "/api/v1/analysis-jobs"),
    ):
        r = getattr(client, method)(path, headers=as_bearer)
        assert r.status_code == 401, (method, path)
    assert share(client, token).status_code == 200  # still valid: nothing was changed


# --- rate limit, logs, headers -------------------------------------------------------------------


def test_share_requests_are_rate_limited_per_ip(env) -> None:
    app, client, clock, settings = env
    token = create(client)["token"]
    app.state.share_limiter = RateLimiter(3)
    for _ in range(3):
        assert share(client, token).status_code == 200
    r = share(client, token)
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    assert int(r.headers["Retry-After"]) >= 1
    assert share(client, "z" * 43).status_code == 429  # guessing tokens is limited too
    assert client.get(f"/api/v1/analyses/{WEEK}", headers=AUTH).status_code == 200


def test_rate_limiter_window() -> None:
    t = [0.0]
    limiter = RateLimiter(2, window=60, clock=lambda: t[0])
    assert limiter.check("a") is None and limiter.check("a") is None
    assert limiter.check("a") == 60 and limiter.check("b") is None
    t[0] = 60.0
    assert limiter.check("a") is None


def test_the_token_never_appears_in_logs(env, caplog) -> None:
    app, client, clock, settings = env
    link = create(client)
    token = link["token"]
    with caplog.at_level(logging.DEBUG):
        for path in SHARE_ROUTES:
            share(client, token, path)
        share(client, token, "/themes/T9")  # an error path too
        client.delete(f"/api/v1/share-links/{link['link_id']}", headers=AUTH)
        share(client, token)
    server = [r for r in caplog.records if not r.name.startswith("httpx")]  # the test client
    text = "\n".join(f"{r.getMessage()} {getattr(r, '__dict__', {})}" for r in server)
    assert "/api/v1/share/***" in text
    assert token not in text


def test_shared_responses_are_not_cached_and_send_no_referrer(env) -> None:
    app, client, clock, settings = env
    r = share(client, create(client)["token"])
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Referrer-Policy"] == "no-referrer"
