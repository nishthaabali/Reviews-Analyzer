"""Classical ML clustering on the W48 clean set.

Needs an environment with ``numpy scikit-learn fastembed`` (deliberately not a project
dependency). Run:  python evals/clustering_bakeoff/ml_clustering.py

Methods
* tfidf_kmeans5   - TF-IDF (1-2 grams) -> LSA(100) -> k-means, k=5
* bge_kmeans5     - BAAI/bge-small-en-v1.5 embeddings -> k-means, k=5
* mminilm_kmeans5 - paraphrase-multilingual-MiniLM-L12-v2 (handles some Hinglish) -> k-means
* bge_hdbscan     - bge embeddings -> PCA(20) -> HDBSCAN (picks its own cluster count)
* bge_kmeans12    - bge over-clustered to 12 (the "BERTopic-style" first step)

Stability: each method is re-run 5x on random 90% subsamples with new seeds.

``--hybrid-only`` skips the comparison and only writes ``hybrid_clusters.json``: the bge k=12
clusters with their top terms and the reviews nearest each centre. The Groq hybrid variant
(llm_clustering.py --variant hybrid) reads it. Embeddings are cached in data/evals/clustering.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
from sklearn.cluster import HDBSCAN, KMeans
from sklearn.decomposition import PCA, TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import OUT, load_reviews, save_labels  # noqa: E402

RERUNS = 5
SUBSAMPLE = 0.9


def tfidf_lsa(texts: list[str], seed: int) -> np.ndarray:
    vec = TfidfVectorizer(ngram_range=(1, 2), min_df=2, stop_words="english", sublinear_tf=True)
    x = vec.fit_transform(texts)
    return normalize(TruncatedSVD(100, random_state=seed).fit_transform(x))


def embed(model: str, texts: list[str]) -> np.ndarray:
    cache = OUT / f"emb_{model.split('/')[-1]}_{len(texts)}.npy"
    if cache.is_file():
        return np.load(cache)
    from fastembed import TextEmbedding

    m = TextEmbedding(model_name=model)
    vectors = normalize(np.array(list(m.embed(texts, batch_size=64))))
    OUT.mkdir(parents=True, exist_ok=True)
    np.save(cache, vectors)
    return vectors


def export_hybrid(rows, vectors: np.ndarray, k: int = 12, reps: int = 5) -> None:
    """Cluster summaries for LLM discovery: size, tone, top terms, reviews nearest the centre."""
    km = KMeans(k, n_init=10, random_state=0).fit(vectors)
    labels = km.labels_
    docs = [" ".join(rows[i]["text"] for i in np.where(labels == c)[0]) for c in range(k)]
    vec = TfidfVectorizer(
        stop_words="english",
        ngram_range=(1, 2),
        sublinear_tf=True,
        token_pattern=r"(?u)\b[a-zA-Z&][a-zA-Z&]+\b",
    )
    tfidf = vec.fit_transform(docs).toarray()
    vocab = np.array(vec.get_feature_names_out())
    clusters = []
    for c in range(k):
        members = np.where(labels == c)[0]
        dist = np.linalg.norm(vectors[members] - km.cluster_centers_[c], axis=1)
        nearest = [
            int(members[j]) for j in np.argsort(dist) if len(rows[members[j]]["text"].split()) >= 8
        ][:reps]
        clusters.append(
            {
                "cluster": c,
                "size": int(len(members)),
                "neg_share": round(float(np.mean([rows[i]["rating"] <= 2 for i in members])), 2),
                "top_terms": list(vocab[np.argsort(-tfidf[c])[:10]]),
                "representatives": [
                    {
                        "review_id": rows[i]["review_id"],
                        "rating": rows[i]["rating"],
                        "text": rows[i]["text"],
                    }
                    for i in nearest
                ],
            }
        )
    body = {
        "k": k,
        "clusters": clusters,
        "assignment": {r["review_id"]: int(lab) for r, lab in zip(rows, labels, strict=True)},
    }
    (OUT / "hybrid_clusters.json").write_text(json.dumps(body, indent=1), encoding="utf-8")
    print(f"wrote {OUT / 'hybrid_clusters.json'} ({k} clusters)")


def kmeans(k: int):
    return lambda x, seed: KMeans(k, n_init=10, random_state=seed).fit_predict(x)


def hdbscan(x: np.ndarray, seed: int) -> np.ndarray:
    z = PCA(20, random_state=seed).fit_transform(x)
    return HDBSCAN(min_cluster_size=15, min_samples=5).fit_predict(z)  # -1 = noise


def run(method: str, rows, features, cluster, *, refit_features=None) -> None:
    t0 = time.perf_counter()
    labels = cluster(features, 0)
    elapsed = time.perf_counter() - t0
    rng = np.random.default_rng(42)
    reruns = []
    for i in range(RERUNS):
        idx = np.sort(rng.choice(len(rows), int(SUBSAMPLE * len(rows)), replace=False))
        feats = (
            refit_features([rows[j]["text"] for j in idx], i + 1)
            if refit_features
            else features[idx]
        )
        lab = cluster(feats, i + 1)
        reruns.append({rows[j]["review_id"]: str(lab[n]) for n, j in enumerate(idx)})
    save_labels(method, rows, labels, {"cluster_seconds": round(elapsed, 2)}, reruns)
    sizes = np.bincount(labels - labels.min())
    print(f"{method:18s} clusters={len(set(labels)):3d} sizes={sorted(sizes, reverse=True)[:12]}")


def main() -> None:
    rows = load_reviews()
    texts = [r["text"] for r in rows]
    print(f"{len(rows)} reviews")
    if "--hybrid-only" in sys.argv:
        export_hybrid(rows, embed("BAAI/bge-small-en-v1.5", texts))
        return

    run("tfidf_kmeans5", rows, tfidf_lsa(texts, 0), kmeans(5), refit_features=tfidf_lsa)

    t0 = time.perf_counter()
    bge = embed("BAAI/bge-small-en-v1.5", texts)
    print(f"bge embeddings {bge.shape} in {time.perf_counter() - t0:.1f}s")
    run("bge_kmeans5", rows, bge, kmeans(5))
    run("bge_hdbscan", rows, bge, hdbscan)
    run("bge_kmeans12", rows, bge, kmeans(12))
    export_hybrid(rows, bge)

    t0 = time.perf_counter()
    mm = embed("sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", texts)
    print(f"multilingual embeddings {mm.shape} in {time.perf_counter() - t0:.1f}s")
    run("mminilm_kmeans5", rows, mm, kmeans(5))


if __name__ == "__main__":
    main()
