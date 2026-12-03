"""Phase 4 additions to the store (schema v2), retention and the LLM client."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest

from pulse.config import LLMConfig
from pulse.llm import LLMClient, LLMOutputError, estimate_request_tokens, groq_json_schema
from pulse.llm.client import GroqBackend
from pulse.models import ClassificationBatch, ClusterProfile, ReviewLabel, Stage, ThemeSet
from pulse.store import PulseStore, StoreError, purge_expired
from pulse.store.db import SCHEMA_VERSION
from tests.analysis_fakes import (
    WEEK,
    FakeGroq,
    completion,
    make_client,
    make_reviews,
    seed_store,
)

V1_REVIEW = """CREATE TABLE review (
    run_week TEXT NOT NULL, review_id TEXT NOT NULL, source TEXT NOT NULL,
    rating INTEGER NOT NULL, title TEXT, text TEXT NOT NULL, date TEXT NOT NULL,
    app_version TEXT, thumbs_up INTEGER NOT NULL DEFAULT 0, pii_redacted INTEGER NOT NULL,
    word_count INTEGER NOT NULL, theme_id TEXT, sentiment TEXT, confidence REAL,
    PRIMARY KEY (run_week, review_id))"""


def test_v1_database_is_migrated_in_place(tmp_path: Path) -> None:
    db = tmp_path / "pulse.db"
    conn = sqlite3.connect(db)
    conn.execute(V1_REVIEW)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    with PulseStore(db) as store:
        seed_store(store, make_reviews(2))
        store.save_clusters(WEEK, {r.review_id: 1 for r in store.load_reviews(WEEK)})
        assert set(store.load_clusters(WEEK).values()) == {1}
    conn = sqlite3.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 6
    cols = {r[1] for r in conn.execute("PRAGMA table_info(review)")}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert "cluster_id" in cols and "checkpoint" in tables


@pytest.fixture
def store(tmp_path: Path):
    with PulseStore(tmp_path / "pulse.db") as s:
        seed_store(s, make_reviews({"charges": 3, "support": 3}))
        yield s


def test_save_clusters_must_cover_every_review(store: PulseStore) -> None:
    ids = [r.review_id for r in store.load_reviews(WEEK)]
    with pytest.raises(StoreError, match="covers 5 reviews"):
        store.save_clusters(WEEK, dict.fromkeys(ids[:5], 0))
    with pytest.raises(StoreError, match="unknown review"):
        store.save_clusters(WEEK, {**dict.fromkeys(ids[:5], 0), "f" * 64: 0})


def test_clear_labels_for_a_subset(store: PulseStore) -> None:
    ids = [r.review_id for r in store.load_reviews(WEEK)]
    store.save_labels(
        WEEK, [ReviewLabel(review_id=i, theme_id="GENERIC", sentiment="positive") for i in ids]
    )
    assert store.clear_labels(WEEK, ids[:2]) == 2
    assert sorted(store.unlabeled_review_ids(WEEK)) == sorted(ids[:2])
    assert store.clear_labels(WEEK) == 6 and len(store.unlabeled_review_ids(WEEK)) == 6


def test_checkpoints_round_trip_and_cascade(store: PulseStore) -> None:
    assert store.load_checkpoint(WEEK, "profiles") is None
    store.save_checkpoint(WEEK, "profiles", {"fingerprint": "a", "profiles": {"0": {"x": 1}}})
    assert store.load_checkpoint(WEEK, "profiles")["profiles"] == {"0": {"x": 1}}
    store.delete_checkpoint(WEEK, "profiles")
    assert store.load_checkpoint(WEEK, "profiles") is None
    store.save_checkpoint(WEEK, "k", [1])
    store.delete_run(WEEK)
    store.ensure_run(WEEK, 10)
    assert store.load_checkpoint(WEEK, "k") is None


def test_update_stage_details_needs_a_completed_stage(store: PulseStore) -> None:
    with pytest.raises(StoreError):
        store.update_stage_details(WEEK, Stage.THEMED, {"a": 1})
    store.complete_stage(WEEK, Stage.THEMED, {"a": 1})
    store.update_stage_details(WEEK, Stage.THEMED, {"a": 2})
    assert store.stage_details(WEEK, Stage.THEMED) == {"a": 2}
    assert store.is_complete(WEEK, Stage.THEMED)


def test_generic_never_becomes_a_theme_row(store: PulseStore) -> None:
    with pytest.raises(ValueError):
        ThemeSet.model_validate(
            {"themes": [{"id": "T1", "name": "Generic", "description": "Praise only, no topic."}]}
        )


def test_retention_purges_embeddings_and_spotcheck_but_keeps_run_summaries(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    old = "2026-W20"
    for rel in (
        f"embeddings/{old}.npy",
        f"embeddings/{old}.meta.json",
        f"runs/{old}.spotcheck.csv",
        f"runs/{old}.json",
        f"embeddings/{WEEK}.npy",
    ):
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_text("x", encoding="utf-8")
    with PulseStore(tmp_path / "p.db") as store:
        report = purge_expired(store, data, reference_week=WEEK, retention_weeks=12)
    assert report.expired_weeks == [old]
    assert not (data / f"embeddings/{old}.npy").exists()
    assert not (data / f"runs/{old}.spotcheck.csv").exists()
    assert (data / f"runs/{old}.json").exists()  # aggregates are kept
    assert (data / f"embeddings/{WEEK}.npy").exists()


# ---------------------------------------------------------------------------
# LLM client additions
# ---------------------------------------------------------------------------


def test_output_error_carries_the_last_parsed_output() -> None:
    ok = {"topic": "Charts", "kind": "specific", "issue": "Charts break.", "owner_team": "T"}
    fake = FakeGroq(hooks={"ClusterProfile": lambda b, n: ok | {"mixed": False}})
    client = make_client(fake)
    with pytest.raises(LLMOutputError) as info:
        client.structured(
            stage="profile",
            output_model=ClusterProfile,
            messages=[{"role": "user", "content": "x"}],
            checks=[lambda p: ["always wrong"]],
            repair_attempts=0,
        )
    assert info.value.last_output.topic == "Charts" and info.value.errors == ["always wrong"]


def test_rate_limit_waits_are_counted_and_estimates_match_the_backend() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {}}, headers={"retry-after": "2"})
        return httpx.Response(200, json=completion({"items": []}))

    fake_http = httpx.Client(base_url="https://g.test/v1", transport=httpx.MockTransport(handler))
    client = LLMClient(LLMConfig(provider="groq"), client=fake_http, sleep=lambda s: None)
    system = LLMClient.system_blocks("static prompt")
    messages = [{"role": "user", "content": "<reviews>…</reviews>"}]
    client.structured(
        stage="classify",
        output_model=ClassificationBatch,
        system=system,
        messages=messages,
        max_tokens=500,
    )
    summary = client.tracker.summary()
    assert summary["rate_limit_waits"] == 1 and summary["rate_limit_wait_seconds"] == 2.0
    assert summary["cache_read_ratio"] == 0.5

    body = {
        "messages": [{"role": "system", "content": "static prompt"}, *messages],
        "max_completion_tokens": 500,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "ClassificationBatch",
                "strict": True,
                "schema": groq_json_schema(ClassificationBatch),
            },
        },
    }
    ours = estimate_request_tokens(
        system=system, messages=messages, output_model=ClassificationBatch, max_tokens=500
    )
    assert ours >= GroqBackend._estimate_tokens(body)
