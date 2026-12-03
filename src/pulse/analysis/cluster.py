"""Embed and over-cluster the week's clean reviews (architecture.md §4.3 step 1). No LLM.

* Every review is embedded locally with ``BAAI/bge-small-en-v1.5`` through ``fastembed``
  (ONNX, no PyTorch), L2-normalised. Review text never leaves the machine for this step.
  Vectors are cached per week in ``data/embeddings/<week>.npy`` with a sidecar recording the
  model and the review set, so a re-run reuses them and a model change recomputes them
  (EC-CLU-08).
* k-means with a fixed seed over-clusters to ``k`` (default 12). Reviews are sorted by id
  first, so the result doesn't depend on load order, and clusters are renumbered by size
  (cluster 0 is the biggest).
* Per cluster: size, share, 1-2 star share, the top distinctive terms (class-based TF-IDF)
  and the reviews nearest the centre that are long enough and **not PII-redacted**, so
  the examples the LLM sees are unaltered text (EC-CLU-07).

Edge cases: a low-volume week gets fewer clusters (``k <= n // 15``) or, below
``clustering.min_reviews``, a single cluster that discovery reads directly (EC-CLU-01). If the
embedding model can't load, TF-IDF features are used and the result is marked
``degraded: tfidf_clustering`` (EC-CLU-02). A cluster holding more than half the reviews
triggers one re-run with ``k + 4`` (EC-CLU-04).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np

from pulse.config import ClusteringConfig
from pulse.models import CleanReview

log = logging.getLogger(__name__)

Embedder = Callable[[list[str]], np.ndarray]
Method = Literal["embeddings", "tfidf", "single"]

_PLACEHOLDER_RE = re.compile(r"\[[A-Z_]+\]")  # PII tokens such as [EMAIL] carry no topic
_TERM_PATTERN = r"(?u)\b[a-zA-Z&][a-zA-Z&]+\b"
LOPSIDED_EXTRA_K = 4
TINY_CLUSTER = 3


@dataclass(frozen=True)
class ClusterSummary:
    cluster: int
    size: int
    share: float
    neg_share: float
    top_terms: list[str]
    rep_ids: list[str]


@dataclass
class ClusteringResult:
    assignment: dict[str, int]
    clusters: list[ClusterSummary]
    k: int
    method: Method
    embedding_model: str | None
    seed: int
    degraded: str | None = None
    lopsided_rerun: bool = False
    tiny_clusters: list[int] = field(default_factory=list)
    embeddings_cached: bool = False

    @property
    def low_volume(self) -> bool:
        return self.method == "single"

    @property
    def total(self) -> int:
        return len(self.assignment)

    def by_id(self) -> dict[int, ClusterSummary]:
        return {c.cluster: c for c in self.clusters}

    def shares(self) -> dict[int, float]:
        return {c.cluster: c.share for c in self.clusters}

    @property
    def fingerprint(self) -> str:
        """Identifies this exact clustering; cached LLM profiles are reused only on a match."""
        body = json.dumps(
            {
                "method": self.method,
                "model": self.embedding_model,
                "k": self.k,
                "seed": self.seed,
                "assignment": sorted(self.assignment.items()),
            },
            sort_keys=True,
        )
        return hashlib.sha256(body.encode()).hexdigest()[:16]

    def details(self) -> dict[str, Any]:
        """Stage-details summary. Holds review ids (hashes) but never review text."""
        sizes = [c.size for c in self.clusters]
        return {
            "method": self.method,
            "embedding_model": self.embedding_model,
            "k": self.k,
            "seed": self.seed,
            "degraded": self.degraded,
            "lopsided_rerun": self.lopsided_rerun,
            "tiny_clusters": self.tiny_clusters,
            "embeddings_cached": self.embeddings_cached,
            "largest_cluster_share": round(max(sizes) / sum(sizes), 4) if sizes else None,
            "fingerprint": self.fingerprint,
            "clusters": [
                {k: v for k, v in asdict(c).items() if k != "rep_ids"} | {"reps": len(c.rep_ids)}
                for c in self.clusters
            ],
        }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def choose_k(n: int, cfg: ClusteringConfig) -> int:
    """``1`` (no clustering) below ``min_reviews``; otherwise ``k`` capped at
    ``n // reviews_per_cluster`` and at least 2 (EC-CLU-01)."""
    if n < cfg.min_reviews:
        return 1
    return max(2, min(cfg.k, n // cfg.reviews_per_cluster))


def cluster_reviews(
    reviews: Sequence[CleanReview],
    cfg: ClusteringConfig,
    *,
    run_week: str,
    cache_dir: Path | None = None,
    model_dir: Path | None = None,
    embedder: Embedder | None = None,
) -> ClusteringResult:
    """Cluster ``reviews`` deterministically and summarise every cluster."""
    if not reviews:
        raise ValueError("no reviews to cluster")
    rows = sorted(reviews, key=lambda r: r.review_id)
    n = len(rows)
    k = choose_k(n, cfg)

    if k == 1:
        labels = np.zeros(n, dtype=int)
        vectors = None
        result_method: Method = "single"
        model: str | None = None
        degraded = None
        cached = False
    else:
        vectors, result_method, degraded, cached = _features(
            rows,
            cfg,
            run_week=run_week,
            cache_dir=cache_dir,
            model_dir=model_dir,
            embedder=embedder,
        )
        model = cfg.embedding_model if result_method == "embeddings" else None
        labels = kmeans_labels(vectors, k, cfg.seed)

    lopsided = False
    if k > 1:
        biggest = np.bincount(labels).max() / n
        if biggest > cfg.lopsided_share:
            new_k = min(k + LOPSIDED_EXTRA_K, max(2, n // 2))
            log.warning(
                "clustering: one cluster holds %.0f%% of reviews; re-running with k=%d",
                biggest * 100,
                new_k,
            )
            if new_k > k:
                k, lopsided = new_k, True
                labels = kmeans_labels(vectors, k, cfg.seed)

    clusters = summarise(rows, labels, vectors, cfg)
    tiny = [c.cluster for c in clusters if c.size < TINY_CLUSTER]
    if tiny and k > 1:
        log.info("clustering: near-empty clusters %s", tiny)
    return ClusteringResult(
        assignment={r.review_id: int(lab) for r, lab in zip(rows, labels, strict=True)},
        clusters=clusters,
        k=k,
        method=result_method,
        embedding_model=model,
        seed=cfg.seed,
        degraded=degraded,
        lopsided_rerun=lopsided,
        tiny_clusters=tiny,
        embeddings_cached=cached,
    )


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------


def _features(
    rows: Sequence[CleanReview],
    cfg: ClusteringConfig,
    *,
    run_week: str,
    cache_dir: Path | None,
    model_dir: Path | None,
    embedder: Embedder | None,
) -> tuple[np.ndarray, Method, str | None, bool]:
    texts = [r.text for r in rows]
    ids_digest = hashlib.sha256("\n".join(r.review_id for r in rows).encode()).hexdigest()
    meta = {"model": cfg.embedding_model, "reviews": len(rows), "review_ids_sha256": ids_digest}

    cached = _load_cached(cache_dir, run_week, meta)
    if cached is not None:
        return cached, "embeddings", None, True

    try:
        embed = embedder or fastembed_embedder(cfg.embedding_model, model_dir)
        vectors = _l2(np.asarray(embed(texts), dtype=np.float32))
        if vectors.shape[0] != len(texts):
            raise ValueError(f"embedder returned {vectors.shape[0]} vectors for {len(texts)}")
    except Exception as exc:  # noqa: BLE001 - any load/download failure degrades (EC-CLU-02)
        log.warning(
            "clustering: embedding model %s unavailable (%s: %s); using TF-IDF features",
            cfg.embedding_model,
            type(exc).__name__,
            exc,
        )
        return tfidf_features(texts, cfg.seed), "tfidf", "tfidf_clustering", False

    _save_cached(cache_dir, run_week, meta, vectors)
    return vectors, "embeddings", None, False


def fastembed_embedder(model_name: str, model_dir: Path | None = None) -> Embedder:
    """Embed with ``fastembed``. The model (about 130 MB) downloads once into ``model_dir``."""
    # Windows without Developer Mode can't symlink; the HF cache still works, just copies.
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    from fastembed import TextEmbedding

    kwargs: dict[str, Any] = {"model_name": model_name}
    if model_dir is not None:
        model_dir.mkdir(parents=True, exist_ok=True)
        kwargs["cache_dir"] = str(model_dir)
    model = TextEmbedding(**kwargs)

    def embed(texts: list[str]) -> np.ndarray:
        return np.array(list(model.embed(texts, batch_size=64)))

    return embed


def tfidf_features(texts: Sequence[str], seed: int) -> np.ndarray:
    """Fallback features: TF-IDF (1-2 grams) reduced with LSA, L2-normalised."""
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer

    vec = TfidfVectorizer(ngram_range=(1, 2), stop_words="english", sublinear_tf=True)
    x = vec.fit_transform([_PLACEHOLDER_RE.sub(" ", t) for t in texts])
    dims = min(100, x.shape[1] - 1, x.shape[0] - 1)
    if dims < 2:
        return _l2(x.toarray().astype(np.float32))
    return _l2(TruncatedSVD(dims, random_state=seed).fit_transform(x).astype(np.float32))


def _l2(x: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    return x / np.where(norms == 0, 1, norms)


def _cache_paths(cache_dir: Path, run_week: str) -> tuple[Path, Path]:
    return cache_dir / f"{run_week}.npy", cache_dir / f"{run_week}.meta.json"


def _load_cached(cache_dir: Path | None, run_week: str, meta: dict[str, Any]) -> np.ndarray | None:
    if cache_dir is None:
        return None
    vec_path, meta_path = _cache_paths(cache_dir, run_week)
    if not (vec_path.is_file() and meta_path.is_file()):
        return None
    try:
        saved = json.loads(meta_path.read_text(encoding="utf-8"))
        if saved != meta:
            log.info("clustering: embedding cache for %s is stale; recomputing", run_week)
            return None
        vectors = np.load(vec_path)
    except (OSError, ValueError) as exc:
        log.warning("clustering: unreadable embedding cache (%s); recomputing", exc)
        return None
    return vectors if vectors.shape[0] == meta["reviews"] else None


def _save_cached(
    cache_dir: Path | None, run_week: str, meta: dict[str, Any], vectors: np.ndarray
) -> None:
    if cache_dir is None:
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    vec_path, meta_path = _cache_paths(cache_dir, run_week)
    np.save(vec_path, vectors)
    meta_path.write_text(json.dumps(meta, indent=1), encoding="utf-8")


# ---------------------------------------------------------------------------
# k-means and cluster summaries
# ---------------------------------------------------------------------------


def kmeans_labels(vectors: np.ndarray, k: int, seed: int) -> np.ndarray:
    """k-means with a fixed seed; clusters renumbered by size (0 = biggest)."""
    from sklearn.cluster import KMeans

    raw = KMeans(n_clusters=k, n_init=10, random_state=seed).fit_predict(vectors)
    sizes = np.bincount(raw, minlength=k)
    # Biggest first; ties broken by the first row that belongs to the cluster.
    first = {c: int(np.argmax(raw == c)) for c in range(k)}
    order = sorted(range(k), key=lambda c: (-sizes[c], first[c]))
    remap = np.empty(k, dtype=int)
    for new, old in enumerate(order):
        remap[old] = new
    return remap[raw]


def summarise(
    rows: Sequence[CleanReview],
    labels: np.ndarray,
    vectors: np.ndarray | None,
    cfg: ClusteringConfig,
) -> list[ClusterSummary]:
    n = len(rows)
    k = int(labels.max()) + 1 if n else 0
    terms = top_terms([r.text for r in rows], labels, k, cfg.top_terms)
    out: list[ClusterSummary] = []
    for c in range(k):
        members = np.flatnonzero(labels == c)
        if vectors is None:
            reps = _single_cluster_reps(rows, members)
        else:
            reps = _nearest_reps(rows, members, vectors, cfg)
        ratings = [rows[i].rating for i in members]
        out.append(
            ClusterSummary(
                cluster=c,
                size=int(len(members)),
                share=round(len(members) / n, 4),
                neg_share=round(sum(1 for s in ratings if s <= 2) / len(ratings), 4)
                if ratings
                else 0.0,
                top_terms=terms[c],
                rep_ids=reps,
            )
        )
    return out


def _nearest_reps(
    rows: Sequence[CleanReview], members: np.ndarray, vectors: np.ndarray, cfg: ClusteringConfig
) -> list[str]:
    """Reviews nearest the centre that are long enough and were never redacted."""
    if len(members) == 0:
        return []
    centre = vectors[members].mean(axis=0)
    dist = np.linalg.norm(vectors[members] - centre, axis=1)
    order = sorted(range(len(members)), key=lambda j: (float(dist[j]), rows[members[j]].review_id))
    reps: list[str] = []
    for j in order:
        r = rows[members[j]]
        if r.pii_redacted or r.word_count < cfg.rep_min_words:
            continue
        reps.append(r.review_id)
        if len(reps) == cfg.reps_per_cluster:
            break
    return reps


def _single_cluster_reps(rows: Sequence[CleanReview], members: np.ndarray) -> list[str]:
    """Low-volume weeks: discovery reads every review, lowest ratings first."""
    picked = [rows[i] for i in members]
    picked.sort(key=lambda r: (r.rating, r.review_id))
    return [r.review_id for r in picked]


def top_terms(texts: Sequence[str], labels: np.ndarray, k: int, n_terms: int) -> list[list[str]]:
    """Class-based TF-IDF: each cluster's reviews form one document; terms that are frequent
    in a cluster but rare across clusters rank highest."""
    from sklearn.feature_extraction.text import TfidfVectorizer

    docs = [
        " ".join(_PLACEHOLDER_RE.sub(" ", texts[i]) for i in np.flatnonzero(labels == c))
        for c in range(k)
    ]
    vec = TfidfVectorizer(
        stop_words="english", ngram_range=(1, 2), sublinear_tf=True, token_pattern=_TERM_PATTERN
    )
    try:
        matrix = vec.fit_transform(docs).toarray()
    except ValueError:  # empty vocabulary (e.g. only stop words)
        return [[] for _ in range(k)]
    vocab = np.array(vec.get_feature_names_out())
    out = []
    for c in range(k):
        row = matrix[c]
        idx = [i for i in np.argsort(-row, kind="stable")[:n_terms] if row[i] > 0]
        out.append([str(t) for t in vocab[idx]])
    return out
