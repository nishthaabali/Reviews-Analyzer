"""Offline fakes for Phase 4 tests: synthetic reviews, a deterministic embedder and a fake
Groq endpoint that answers profile, merge and classify requests from the request content.

Nothing here touches the network or downloads a model.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from pulse.config import AnalysisConfig, LLMConfig, StorageConfig, load_settings
from pulse.llm import LLMClient
from pulse.models import CleanReview, Stage
from pulse.store import PulseStore
from tests.conftest import REPO_CONFIG

WEEK = "2026-W48"

PHRASES: dict[str, list[str]] = {
    "trading": [
        "chart indicators disappear every time",
        "stop loss order was not triggered",
        "option chain and chart tools are broken",
    ],
    "performance": [
        "app lags and crashes after the update",
        "app is slow and freezes on login",
        "screen keeps loading and the app hangs",
    ],
    "support": [
        "customer support never replies to me",
        "support ticket unresolved for many weeks",
        "no response from the customer care team",
    ],
    "charges": [
        "brokerage charges are far too high",
        "hidden fees are added on every trade",
        "charges are much higher than other brokers",
    ],
    "withdraw": [
        "withdrawal is pending for many days",
        "money not credited to my bank account",
        "redeem request is stuck for a week",
    ],
    "praise": [
        "best app and very easy to use",
        "great app with a simple friendly interface",
        "best investing app for every beginner",
    ],
}
KEYWORDS: dict[str, tuple[str, ...]] = {
    "trading": ("chart", "stop loss", "option chain"),
    "performance": ("lags", "slow", "loading"),
    "support": ("support", "ticket", "customer care"),
    "charges": ("brokerage", "fees", "charges"),
    "withdraw": ("withdrawal", "credited", "redeem"),
    "praise": ("best", "great"),
}
THEME_NAMES = {
    "trading": "Trading tools & orders",
    "performance": "App performance",
    "support": "Customer support",
    "charges": "Charges & brokerage",
    "withdraw": "Withdrawals & money movement",
}
TOPIC_ORDER = ["trading", "performance", "support", "charges", "withdraw"]
FILLERS = [
    "and I have used this app for a long time now",
    "please look into this problem as soon as possible",
    "this needs attention from the team before next month",
    "my experience this month has been exactly like this",
]
REVIEW_RE = re.compile(r'<review idx="(\d+)" rating="(\d)">(.*?)</review>', re.DOTALL)
CLUSTER_RE = re.compile(r'<cluster id="(\d+)"[^>]*>\s*topic: ([^\n]*)')
LABEL_RE = re.compile(r"- `(T\d)` \*\*(.+?)\*\*")
HINT_RE = re.compile(r"^- (T\d) ([^:\n]+?)(?::|$)", re.MULTILINE)
MAP_RE = re.compile(r"Map every one of these clusters exactly once: ([\d, ]+)\.")


def topic_of(text: str) -> str | None:
    low = html.unescape(text).casefold()
    for topic, words in KEYWORDS.items():
        if any(w in low for w in words):
            return topic
    return None


def make_reviews(
    per_topic: dict[str, int] | int = 30,
    *,
    run_week: str = WEEK,
    long_words: int = 0,
    start: int = 0,
) -> list[CleanReview]:
    """Synthetic clean reviews. ``long_words`` pads every review to about that many words."""
    counts = per_topic if isinstance(per_topic, dict) else dict.fromkeys(PHRASES, per_topic)
    out: list[CleanReview] = []
    i = start
    for topic, n in counts.items():
        for j in range(n):
            phrase = PHRASES[topic][j % len(PHRASES[topic])]
            text = f"{phrase} {FILLERS[j % len(FILLERS)]} note{i}"
            if long_words:
                pad = " ".join(f"word{k}" for k in range(max(0, long_words - len(text.split()))))
                text = f"{text} {pad}".strip()
            rating = 5 if topic == "praise" else 1 + (j % 3)
            out.append(
                CleanReview(
                    source="play_store",
                    review_id=hashlib.sha256(f"r{i}".encode()).hexdigest(),
                    rating=rating,
                    text=text,
                    date=datetime(2026, 11, 1 + (i % 20), tzinfo=UTC),
                    run_week=run_week,
                    word_count=len(text.split()),
                )
            )
            i += 1
    return out


def fake_embedder(texts: list[str]) -> np.ndarray:
    """Topic one-hot plus small deterministic noise, so topics separate but split into
    sub-clusters when k is larger than the number of topics."""
    topics = list(PHRASES)
    out = np.zeros((len(texts), len(topics) + 4), dtype=np.float32)
    for row, text in enumerate(texts):
        t = topic_of(text)
        if t is not None:
            out[row, topics.index(t)] = 1.0
        digest = hashlib.sha256(text.encode()).digest()
        out[row, len(topics) :] = [b / 255 * 0.3 for b in digest[:4]]
    return out


class CountingEmbedder:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, texts: list[str]) -> np.ndarray:
        self.calls += 1
        return fake_embedder(texts)


def completion(payload: Any, *, finish: str = "stop", prompt: int = 100) -> dict:
    return {
        "id": "chatcmpl-fake",
        "model": "openai/gpt-oss-120b",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {
                    "role": "assistant",
                    "content": payload if isinstance(payload, str) else json.dumps(payload),
                },
            }
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": prompt // 2},
        },
    }


def first_user(body: dict) -> str:
    return next(m["content"] for m in body["messages"] if m["role"] == "user")


def system_text(body: dict) -> str:
    return next((m["content"] for m in body["messages"] if m["role"] == "system"), "")


def schema_name(body: dict) -> str:
    return body["response_format"]["json_schema"]["name"]


# ---------------------------------------------------------------------------
# Default answers
# ---------------------------------------------------------------------------


def default_profile(content: str) -> dict:
    counts = Counter(topic_of(m[2]) for m in REVIEW_RE.findall(content))
    counts.pop(None, None)
    topic = counts.most_common(1)[0][0] if counts else "praise"
    if topic == "praise":
        return {
            "topic": "General praise",
            "kind": "generic",
            "issue": "Users praise the app overall.",
            "owner_team": "None",
            "mixed": False,
        }
    return {
        "topic": THEME_NAMES[topic],
        "kind": "specific",
        "issue": f"Users complain about {topic}.",
        "owner_team": "Team",
        "mixed": len(counts) > 1,
    }


def cluster_topics(content: str) -> dict[int, str | None]:
    """Cluster id -> fake topic key, from the profile topics in a merge request."""
    by_name = {v: k for k, v in THEME_NAMES.items()}
    out: dict[int, str | None] = {}
    for cid, topic in CLUSTER_RE.findall(content):
        name = html.unescape(topic).strip()
        out[int(cid)] = "praise" if name == "General praise" else by_name.get(name)
    if not out:  # low-volume weeks: one cluster, reviews listed directly
        counts = Counter(topic_of(m[2]) for m in REVIEW_RE.findall(content))
        majority = counts.most_common(1)[0][0] if counts else None
        ids = MAP_RE.search(content)
        for cid in ids.group(1).split(", ") if ids else []:
            out[int(cid)] = majority
    return out


def default_merge(content: str, *, exclude: tuple[str, ...] = (), extra: int = 0) -> dict:
    """Themes for every specific topic present (minus ``exclude``), clusters mapped to them.

    ``extra`` adds that many unmapped filler themes (to test the 5-theme cap)."""
    topics = cluster_topics(content)
    seen = set(topics.values()) | {topic_of(m[2]) for m in REVIEW_RE.findall(content)}
    present = [t for t in TOPIC_ORDER if t in seen and t not in exclude]
    if not present:
        present = [t for t in TOPIC_ORDER if t not in exclude][:1]
    # Like the real prompt asks: reuse the id of a theme named in the hint block.
    hinted = {html.unescape(name).strip(): tid for tid, name in HINT_RE.findall(content)}
    free = (f"T{n}" for n in range(1, 10) if f"T{n}" not in hinted.values())
    themes = []
    ids: dict[str, str] = {}
    for t in present:
        ids[t] = hinted.get(THEME_NAMES[t]) or next(free)
        themes.append(theme(ids[t], THEME_NAMES[t]))
    for n in range(extra):
        themes.append(theme(next(free), f"Filler topic {chr(65 + n)} ideas"))
    themes.sort(key=lambda x: x["id"])
    cluster_map = []
    for cid, t in sorted(topics.items()):
        if t == "praise":
            label = "GENERIC"
        elif t in ids:
            label = ids[t]
        elif t is None and themes:
            label = themes[0]["id"]
        else:
            label = "OTHER"
        cluster_map.append({"cluster": cid, "label": label})
    return {"themes": themes, "cluster_map": cluster_map}


def theme(tid: str, name: str) -> dict:
    return {
        "id": tid,
        "name": name,
        "description": f"Reviews about {name.lower()}. Includes: {name}. Excludes: other areas.",
        "keywords": [name.split()[0].lower()],
    }


SENT_CODE = {"positive": "pos", "neutral": "neu", "negative": "neg"}


def as_rows(payload: Any) -> Any:
    """Classification answers are written as item dicts in tests; the model returns rows."""
    if isinstance(payload, dict) and "items" in payload:
        return {
            "rows": [
                f"{i['idx']}|{i['theme_id']}|{SENT_CODE.get(i['sentiment'], i['sentiment'])}|"
                f"{i['confidence']}"
                for i in payload["items"]
            ]
        }
    return payload


def default_classify(system: str, content: str) -> dict:
    by_name = {name: tid for tid, name in LABEL_RE.findall(system)}
    items = []
    for idx, _rating, text in REVIEW_RE.findall(content):
        t = topic_of(text)
        if t == "praise":
            label, sentiment = "GENERIC", "positive"
        elif t is not None and THEME_NAMES[t] in by_name:
            label, sentiment = by_name[THEME_NAMES[t]], "negative"
        else:
            label, sentiment = "OTHER", "negative"
        items.append(
            {"idx": int(idx), "theme_id": label, "sentiment": sentiment, "confidence": 0.9}
        )
    return {"items": items}


# ---------------------------------------------------------------------------
# Fake Groq endpoint
# ---------------------------------------------------------------------------

Hook = Callable[[dict, int], "httpx.Response | dict | str | None"]


class FakeGroq:
    """``httpx.MockTransport`` handler. Answers by schema name.

    ``hooks[name]`` is called with ``(body, n)`` where ``n`` counts calls for that schema
    (1-based). It may return an ``httpx.Response`` (e.g. a 429), a payload, or ``None`` for
    the default answer. ``merge`` replaces the default merge answer.
    """

    def __init__(
        self,
        *,
        hooks: dict[str, Hook] | None = None,
        merge: Callable[[str, int], dict] | None = None,
    ) -> None:
        self.hooks = hooks or {}
        self.merge = merge
        self.bodies: list[dict] = []
        self.calls: Counter[str] = Counter()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        name = schema_name(body)
        self.calls[name] += 1
        n = self.calls[name]
        hook = self.hooks.get(name)
        if hook is not None:
            out = hook(body, n)
            if isinstance(out, httpx.Response):
                return out
            if out is not None:
                return httpx.Response(200, json=completion(as_rows(out)))
        content = first_user(body)
        if name == "ClusterProfile":
            payload = default_profile(content)
        elif name == "ThemeSynthesis":
            payload = self.merge(content, n) if self.merge else default_merge(content)
        elif name == "ClassificationRows":
            payload = as_rows(default_classify(system_text(body), content))
        elif name == "QuoteChoice":
            payload = default_quote(content)
        elif name == "NoteDraft":
            payload = default_draft(content)
        else:
            raise AssertionError(f"unexpected schema {name}")
        return httpx.Response(200, json=completion(payload))

    def count(self, name: str) -> int:
        return self.calls[name]

    def requests(self, name: str) -> list[dict]:
        return [b for b in self.bodies if schema_name(b) == name]


def daily_cap() -> httpx.Response:
    return httpx.Response(
        429,
        json={"error": {"message": "Rate limit reached for tokens per day (TPD)"}},
        headers={"retry-after": "3600"},
    )


def make_client(fake: FakeGroq, config: LLMConfig | None = None) -> LLMClient:
    """A Groq-backed client on the fake transport, with the repo's LLM config (efforts)."""
    http = httpx.Client(base_url="https://groq.test/v1", transport=httpx.MockTransport(fake))
    config = config or load_settings(REPO_CONFIG).llm
    return LLMClient(config, client=http, sleep=lambda _s: None)


def settings_for(tmp_path: Path, **analysis: Any):
    base = load_settings(REPO_CONFIG)
    merged = base.analysis.model_dump()
    for key, value in analysis.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return base.model_copy(
        update={
            "analysis": AnalysisConfig.model_validate(merged),
            "storage": StorageConfig(
                data_dir=tmp_path / "data", out_dir=tmp_path / "out", db_path=tmp_path / "p.db"
            ),
        }
    )


def seed_store(store: PulseStore, reviews: list[CleanReview], run_week: str = WEEK) -> None:
    """A store as Phase 2/3 leave it: run row, reviews, ingest + clean markers."""
    store.ensure_run(run_week, 10)
    store.save_reviews(run_week, reviews)
    store.complete_stage(run_week, Stage.INGESTED, {})
    store.complete_stage(run_week, Stage.CLEANED, {})


# ---------------------------------------------------------------------------
# Phase 5-6 answers
# ---------------------------------------------------------------------------

CANDIDATE_RE = re.compile(r'<candidate number="(\d+)"[^>]*>(.*?)</candidate>', re.DOTALL)
SENTENCE_RE = re.compile(r'<sentence index="(\d+)">')
ORDER_RE = re.compile(r"in this order: ([T\d, ]+)\.")


def default_quote(content: str) -> dict:
    """Pick the first sentence of candidate 0."""
    number, block = CANDIDATE_RE.search(content).groups()
    return {"candidate": int(number), "sentence_index": int(SENTENCE_RE.search(block).group(1))}


def default_draft(content: str) -> dict:
    """A short, number-free, valid draft for the themes in the order requested."""
    ids = [t.strip() for t in ORDER_RE.search(content).group(1).split(",")]
    return {
        "summary_line": "Written reviews lean negative, led by the themes below.",
        "insights": [
            {"theme_id": t, "insight": "Users describe repeated, blocking failures."} for t in ids
        ],
        "actions": [
            {
                "theme_id": t,
                "owner_team": "Platform",
                "action": "Ship a fix tracker with expected resolution dates",
                "rationale": "Most negative reviews this week",
            }
            for t in ids
        ],
    }
