"""Shared end-to-end harness (Phases 8-9): the real CLI and every real stage, fakes only at
the edges.

* Play Store: :class:`PlayStorePages` stands in for ``google_play_scraper.reviews`` and
  returns items in the library's raw shape, identity fields (``userName``, ``userImage``)
  included, so the PII boundary at ingestion is exercised for real.
* LLM: one ``httpx.MockTransport`` (:class:`Router`) sends agent turns (requests with
  ``tools``) to :class:`ScriptedGroq` and every structured analysis call to
  :class:`FakeGroq`.
* Embeddings: the deterministic ``fake_embedder`` (no model download).
* MCP: the in-process fake ``gmail-docs`` server (:class:`FakeWorkspace`), reached through the
  real SDK client.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner, Result

from pulse.delivery import mcp_client
from pulse.llm import LLMClient
from pulse.main import app
from pulse.weeks import window_bounds_utc
from tests.analysis_fakes import WEEK, FakeGroq, fake_embedder, make_reviews
from tests.conftest import REPO_CONFIG
from tests.test_delivery import FakeWorkspace, ScriptedGroq

# No polite sleeping between pages or backoff in tests; a small min_reviews so the synthetic
# corpus (about 180 reviews) doesn't trigger the "too few reviews" fallbacks.
FAST_INGEST = {
    "sleep_seconds": 0.0,
    "jitter_seconds": 0.0,
    "backoff_base_seconds": 0.0,
    "min_reviews": 50,
}


class Router:
    """One LLM transport: agent turns (with tools) go to the scripted agent, every
    structured analysis call to FakeGroq."""

    def __init__(self, analysis: FakeGroq | None = None, agent: ScriptedGroq | None = None):
        self.analysis = analysis or FakeGroq()
        self.agent = agent or ScriptedGroq()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return (self.agent if "tools" in body else self.analysis)(request)

    def calls(self) -> int:
        return len(self.analysis.bodies) + len(self.agent.bodies)

    def all_bodies(self) -> list[dict]:
        return [*self.analysis.bodies, *self.agent.bodies]


def _deep_merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def write_config(directory: Path, **sections: dict[str, Any]) -> Path:
    """The repo's config.yaml with test overrides, written to ``directory``. Relative storage
    paths (``data/``, ``out/``) then resolve inside ``directory``."""
    data = yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))
    _deep_merge(data, {"ingest": FAST_INGEST})
    _deep_merge(data, sections)
    path = directory / "config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def corpus(per_topic: int = 30) -> list[tuple[str, int]]:
    """``(text, rating)`` pairs of the synthetic Groww corpus (5 topics + praise)."""
    return [(r.text, r.rating) for r in make_reviews(per_topic)]


class PlayStorePages:
    """Stands in for ``google_play_scraper.reviews``: newest-first pages of in-window reviews
    in the library's raw item shape, then one page older than the window.

    ``fail(call_no)`` may return an exception to raise on that call (1-based), e.g. a 429.
    The page is derived from the continuation token, so a retry asks for the same page.
    """

    def __init__(
        self,
        reviews: list[tuple[str, int]],
        *,
        week: str = WEEK,
        weeks: int = 10,
        page_size: int = 50,
        fail: Callable[[int], BaseException | None] | None = None,
    ) -> None:
        start, end = window_bounds_utc(week, weeks)
        span = (end - start) / (len(reviews) + 1)
        items = []
        for i, (text, rating) in enumerate(reviews):
            when = end - span * (i + 1)
            items.append(self._item(i, text, rating, when))
        old = start - (end - start) / 10
        self.pages = [items[i : i + page_size] for i in range(0, len(items), page_size)]
        self.pages.append([self._item(10_000, "an old review from before the window", 3, old)])
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _item(n: int, text: str, rating: int, when: datetime) -> dict[str, Any]:
        return {
            "reviewId": f"gp:{n:05d}",
            "userName": f"Ananya Iyer {n}",  # identity fields the library returns
            "userImage": f"https://play-lh.googleusercontent.com/a/user{n}",
            "content": text,
            "score": rating,
            "thumbsUpCount": n % 7,
            "reviewCreatedVersion": "26.11.0",
            "at": datetime.fromtimestamp(when.timestamp()),  # the library's naive local time
            "replyContent": f"Hi Ananya Iyer {n}, sorry for the trouble.",
            "repliedAt": None,
            "appVersion": "26.11.0",
        }

    def __call__(self, app_id: str, **kwargs: Any) -> tuple[list[dict[str, Any]], Any]:
        self.calls.append({"app_id": app_id, **kwargs})
        if self.fail is not None and (exc := self.fail(len(self.calls))) is not None:
            raise exc
        token = kwargs.get("continuation_token")
        page = 0 if token is None else int(token.token) + 1
        nxt = page if page + 1 < len(self.pages) else None
        return list(self.pages[page]), SimpleNamespace(token=None if nxt is None else str(nxt))


def install(
    monkeypatch: pytest.MonkeyPatch,
    router: Router,
    ws: FakeWorkspace | None,
    *,
    pages: PlayStorePages | None = None,
) -> None:
    """Point the pipeline's edges at the fakes. ``ws=None`` leaves the real MCP connect path
    in place (patch ``mcp_client._http_transport`` to decide what it reaches)."""

    def client_factory(settings):
        http = httpx.Client(base_url="https://groq.test/v1", transport=httpx.MockTransport(router))
        return lambda: LLMClient(settings.llm, client=http, sleep=lambda _s: None)

    real_open = mcp_client.open_toolbox
    monkeypatch.setattr("pulse.analysis.service.default_client_factory", client_factory)
    monkeypatch.setattr("pulse.delivery.service.default_client_factory", client_factory)
    if ws is not None:
        monkeypatch.setattr(
            "pulse.delivery.service.open_toolbox",
            lambda s, server=None: real_open(s, server=ws.server),
        )
    monkeypatch.setattr("pulse.analysis.cluster.fastembed_embedder", lambda *a: fake_embedder)
    if pages is not None:
        monkeypatch.setattr("pulse.ingest.play_store._library_fetch_page", pages)


def pulse(cfg: Path, *args: str, week: str = WEEK) -> Result:
    return CliRunner().invoke(app, ["--config", str(cfg), *args, "--week", week])


def status(cfg: Path, week: str = WEEK) -> dict[str, Any]:
    return json.loads(pulse(cfg, "status", week=week).stdout)
