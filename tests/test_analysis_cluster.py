"""Phase 4 clustering: deterministic, topic-separating, PII-safe examples (no network)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from pulse.analysis.cluster import choose_k, cluster_reviews, top_terms
from pulse.config import ClusteringConfig
from tests.analysis_fakes import WEEK, CountingEmbedder, fake_embedder, make_reviews, topic_of

CFG = ClusteringConfig()


def run(reviews, cfg: ClusteringConfig = CFG, **kw):
    kw.setdefault("embedder", fake_embedder)
    return cluster_reviews(reviews, cfg, run_week=WEEK, **kw)


def test_choose_k_caps_low_volume_weeks() -> None:
    assert choose_k(1147, CFG) == 12
    assert choose_k(90, CFG) == 6  # 90 // 15
    assert choose_k(30, CFG) == 2  # at least 2
    assert choose_k(29, CFG) == 1  # below min_reviews: no clustering


def test_same_input_and_seed_give_identical_clusters_regardless_of_order() -> None:
    reviews = make_reviews(30)
    first = run(reviews)
    again = run(list(reversed(reviews)))
    assert first.assignment == again.assignment
    assert first.fingerprint == again.fingerprint
    assert [c.rep_ids for c in first.clusters] == [c.rep_ids for c in again.clusters]


def test_every_topic_is_the_majority_of_some_cluster() -> None:
    reviews = make_reviews(30)
    result = run(reviews)
    assert result.k == 12 and result.method == "embeddings" and result.degraded is None
    topic = {r.review_id: topic_of(r.text) for r in reviews}
    majority = set()
    for c in range(result.k):
        members = [rid for rid, cl in result.assignment.items() if cl == c]
        majority.add(Counter(topic[rid] for rid in members).most_common(1)[0][0])
    assert majority == set(topic.values())


def test_clusters_are_numbered_by_size_and_shares_add_up() -> None:
    result = run(make_reviews({"trading": 60, "charges": 30, "praise": 30}))
    sizes = [c.size for c in result.clusters]
    assert sizes == sorted(sizes, reverse=True)
    assert sum(sizes) == 120
    assert sum(c.share for c in result.clusters) == pytest.approx(1.0, abs=0.01)


def test_reps_are_nearest_the_centre_long_enough_and_never_redacted() -> None:
    reviews = make_reviews({"charges": 40})
    # Make the reviews closest to the centre either redacted or short; they must be skipped.
    redacted = {reviews[0].review_id, reviews[1].review_id}
    short = reviews[2].review_id
    reviews = [
        r.model_copy(update={"pii_redacted": True})
        if r.review_id in redacted
        else r.model_copy(update={"word_count": 5})
        if r.review_id == short
        else r
        for r in reviews
    ]
    cfg = ClusteringConfig(k=2, reps_per_cluster=8, min_reviews=10)
    result = run(reviews, cfg)
    by_id = {r.review_id: r for r in reviews}
    vectors = fake_embedder([r.text for r in sorted(reviews, key=lambda r: r.review_id)])
    vectors = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)  # as the code does
    ids = sorted(by_id)
    for c in result.clusters:
        assert 0 < len(c.rep_ids) <= 8
        for rid in c.rep_ids:
            assert not by_id[rid].pii_redacted and by_id[rid].word_count >= cfg.rep_min_words
        members = [ids.index(rid) for rid, cl in result.assignment.items() if cl == c.cluster]
        centre = vectors[members].mean(axis=0)
        dist = {ids[i]: float(np.linalg.norm(vectors[i] - centre)) for i in members}
        eligible = sorted(
            (rid for rid in dist if rid not in redacted and rid != short),
            key=lambda rid: (dist[rid], rid),
        )
        assert c.rep_ids == eligible[: len(c.rep_ids)]


def test_top_terms_are_computed_per_cluster_and_skip_pii_tokens() -> None:
    texts = [
        "brokerage charges high [PHONE] brokerage",
        "brokerage fees high [EMAIL]",
        "withdrawal pending bank withdrawal",
        "withdrawal money stuck bank",
    ]
    terms = top_terms(texts, np.array([0, 0, 1, 1]), 2, 5)
    assert "brokerage" in terms[0] and "withdrawal" in terms[1]
    assert not any(t in ("phone", "email") for ts in terms for t in ts)


def test_embeddings_are_cached_per_week_and_recomputed_on_model_change(tmp_path: Path) -> None:
    reviews = make_reviews(30)
    embed = CountingEmbedder()
    first = run(reviews, cache_dir=tmp_path, embedder=embed)
    second = run(reviews, cache_dir=tmp_path, embedder=embed)
    assert embed.calls == 1 and second.embeddings_cached and not first.embeddings_cached
    assert (tmp_path / f"{WEEK}.npy").is_file() and second.assignment == first.assignment

    other_model = ClusteringConfig(embedding_model="BAAI/bge-base-en-v1.5")
    run(reviews, other_model, cache_dir=tmp_path, embedder=embed)
    assert embed.calls == 2  # EC-CLU-08: a model change never reuses old vectors

    run(reviews[:-1], cache_dir=tmp_path, embedder=embed)
    assert embed.calls == 3  # a different review set is recomputed too


def test_embedding_failure_falls_back_to_tfidf_and_marks_degraded() -> None:
    def broken(_texts):
        raise OSError("model download blocked")

    result = run(make_reviews(30), embedder=broken)
    assert result.method == "tfidf" and result.degraded == "tfidf_clustering"
    assert result.embedding_model is None and len(result.assignment) == 180
    assert result.details()["degraded"] == "tfidf_clustering"


def test_low_volume_week_is_a_single_cluster_with_every_review_as_example() -> None:
    reviews = make_reviews({"charges": 10, "withdraw": 10})
    result = run(reviews, embedder=None)  # no embedding is needed (or attempted)
    assert result.low_volume and result.k == 1 and set(result.assignment.values()) == {0}
    assert len(result.clusters[0].rep_ids) == 20


def test_lopsided_clustering_reruns_once_with_more_clusters() -> None:
    reviews = make_reviews({"charges": 150, "withdraw": 15, "support": 15})

    def lumpy(texts):
        v = fake_embedder(texts)
        v[:, 6:] *= 0.01  # charges reviews nearly identical -> one cluster takes most
        return v

    cfg = ClusteringConfig(k=3, min_reviews=10, lopsided_share=0.5)
    result = run(reviews, cfg, embedder=lumpy)
    assert result.lopsided_rerun and result.k == 7


def test_details_hold_no_review_text() -> None:
    reviews = make_reviews(30)
    details = run(reviews).details()
    blob = str(details)
    assert all(r.text not in blob for r in reviews)
    assert all("rep_ids" not in c for c in details["clusters"])
