"""Score every ``labels_*.json`` in data/evals/clustering/ on the same proxy metrics.

Needs numpy + scikit-learn. Prints a comparison table and writes report.md with a profile of
every cluster (size, tone, dominant keyword topic, generic share, top terms, examples).

Labels treated as "unassigned": ``-1`` (HDBSCAN noise) and ``OTHER`` (LLM).
``GENERIC`` (LLM) is a deliberate bucket for topic-less reviews and is reported separately.
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics import adjusted_rand_score, normalized_mutual_info_score

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import OUT, load_reviews, reference  # noqa: E402

UNASSIGNED = {"-1", "OTHER"}
MIN_CLUSTER_SHARE = 0.03


def stability(full: dict[str, str], reruns: list[dict[str, str]]) -> float | None:
    """Mean ARI between the full run and each rerun, on the reviews they share."""
    if not reruns:
        return None
    scores = []
    for rerun in reruns:
        ids = [i for i in rerun if i in full]
        scores.append(adjusted_rand_score([full[i] for i in ids], [rerun[i] for i in ids]))
    if len(reruns) > 1 and not any(len(r) < len(full) for r in reruns):
        # Full re-runs on the same input (LLM): also compare reruns pairwise.
        for a, b in combinations(reruns, 2):
            ids = [i for i in a if i in b]
            scores.append(adjusted_rand_score([a[i] for i in ids], [b[i] for i in ids]))
    return float(np.mean(scores))


def top_terms(texts_by_cluster: dict[str, list[str]], n: int = 8) -> dict[str, list[str]]:
    keys = list(texts_by_cluster)
    docs = [" ".join(texts_by_cluster[k]) for k in keys]
    vec = TfidfVectorizer(
        stop_words="english",
        ngram_range=(1, 2),
        min_df=1,
        sublinear_tf=True,
        token_pattern=r"(?u)\b[a-zA-Z&][a-zA-Z&]+\b",
    )
    x = vec.fit_transform(docs).toarray()
    vocab = np.array(vec.get_feature_names_out())
    return {k: list(vocab[np.argsort(-x[i])[:n]]) for i, k in enumerate(keys)}


def score(path: Path, rows: list[dict], ref: list[dict]) -> tuple[dict, list[dict]]:
    body = json.loads(path.read_text(encoding="utf-8"))
    full: dict[str, str] = body["labels"]
    labels = [full[r["review_id"]] for r in rows]
    n = len(rows)
    sizes = Counter(labels)

    topical = [i for i, rf in enumerate(ref) if rf["topic"]]
    polar = [i for i, rf in enumerate(ref) if rf["polarity"]]
    generic = [i for i, rf in enumerate(ref) if rf["generic"]]

    # Topic agreement (unambiguous subset, unassigned excluded from purity numerator).
    t_lab = [labels[i] for i in topical]
    t_ref = [ref[i]["topic"] for i in topical]
    topic_nmi = normalized_mutual_info_score(t_ref, t_lab)
    by_cluster = defaultdict(Counter)
    for lab, top in zip(t_lab, t_ref, strict=True):
        by_cluster[lab][top] += 1
    purity = sum(c.most_common(1)[0][1] for k, c in by_cluster.items() if k not in UNASSIGNED)
    purity /= len(topical)

    polarity_nmi = normalized_mutual_info_score(
        [ref[i]["polarity"] for i in polar], [labels[i] for i in polar]
    )

    # Where generic praise goes.
    g_counts = Counter(labels[i] for i in generic)
    g_top_cluster, g_top = g_counts.most_common(1)[0]

    profiles = []
    texts = defaultdict(list)
    for r, lab in zip(rows, labels, strict=True):
        texts[lab].append(r["text"])
    terms = top_terms(texts)
    distinct = set()
    for lab, size in sorted(sizes.items(), key=lambda kv: -kv[1]):
        members = [i for i, x in enumerate(labels) if x == lab]
        neg = sum(rows[i]["rating"] <= 2 for i in members) / size
        gen = sum(ref[i]["generic"] for i in members) / size
        tc = by_cluster.get(lab, Counter())
        maj, maj_n = tc.most_common(1)[0] if tc else ("-", 0)
        maj_share = maj_n / max(1, sum(tc.values()))
        if lab in UNASSIGNED:
            kind = "unassigned"
        elif lab == "GENERIC" or gen >= 0.5:
            kind = "generic praise"
        elif size / n >= MIN_CLUSTER_SHARE and maj_share >= 0.4:
            kind = maj
            distinct.add(maj)
        else:
            kind = "mixed"
        examples = sorted((rows[i]["text"] for i in members), key=len)
        examples = [e for e in examples if len(e.split()) >= 10][:2]
        profiles.append(
            {
                "label": lab,
                "size": size,
                "share": size / n,
                "neg": neg,
                "generic": gen,
                "majority_topic": maj,
                "majority_share": maj_share,
                "kind": kind,
                "terms": terms[lab],
                "examples": [e[:140] for e in examples],
            }
        )

    real = [k for k in sizes if k not in UNASSIGNED]
    metrics = {
        "method": body["method"],
        "clusters": len(real),
        "largest_share": max(sizes[k] for k in real) / n,
        "unassigned_share": sum(sizes[k] for k in UNASSIGNED if k in sizes) / n,
        "topic_nmi": topic_nmi,
        "topic_purity": purity,
        "polarity_nmi": polarity_nmi,
        "generic_in_one_bucket": g_top / len(generic),
        "generic_bucket": g_top_cluster,
        "distinct_topics": len(distinct),
        "distinct_topic_names": sorted(distinct),
        "stability_ari": stability(full, body["reruns"]),
        "n_topical": len(topical),
        "n_generic": len(generic),
        **{k: v for k, v in body["meta"].items() if not isinstance(v, (dict, list))},
    }
    return metrics, profiles


def fmt(x, pct=False):
    if x is None:
        return "n/a"
    return f"{x:.0%}" if pct else f"{x:.2f}"


def main() -> None:
    rows = load_reviews()
    ref = reference(rows)
    results = []
    for path in sorted(OUT.glob("labels_*.json")):
        results.append(score(path, rows, ref))

    head = (
        "| Method | Clusters | Largest | Unassigned | Topic NMI ↑ | Topic purity ↑ | "
        "Tone NMI ↓ | Generic in one bucket ↑ | Distinct topics ↑ | Stability ARI ↑ |"
    )
    lines = [head, "|" + "---|" * 10]
    for m, _ in results:
        lines.append(
            f"| {m['method']} | {m['clusters']} | {fmt(m['largest_share'], 1)} | "
            f"{fmt(m['unassigned_share'], 1)} | {fmt(m['topic_nmi'])} | "
            f"{fmt(m['topic_purity'], 1)} | {fmt(m['polarity_nmi'])} | "
            f"{fmt(m['generic_in_one_bucket'], 1)} | {m['distinct_topics']} | "
            f"{fmt(m['stability_ari'])} |"
        )
    table = "\n".join(lines)
    print(table)
    m0 = results[0][0]
    print(f"\nreference: {m0['n_topical']} single-topic reviews, {m0['n_generic']} generic praise")

    md = ["# W48 clustering bake-off", "", table, ""]
    for m, profiles in results:
        md += [
            f"## {m['method']}",
            "",
            f"Distinct topics: {', '.join(m['distinct_topic_names']) or 'none'}",
            "",
            "| Cluster | Size | 1-2★ | Generic | Main keyword topic | Reads as | Top terms |",
            "|---|---|---|---|---|---|---|",
        ]
        for p in profiles:
            md.append(
                f"| {p['label']} | {p['size']} ({p['share']:.0%}) | {p['neg']:.0%} | "
                f"{p['generic']:.0%} | {p['majority_topic']} ({p['majority_share']:.0%}) | "
                f"{p['kind']} | {', '.join(p['terms'])} |"
            )
        md.append("")
        for p in profiles:
            for e in p["examples"]:
                md.append(f"- `{p['label']}` {e}")
        md.append("")
    (OUT / "report.md").write_text("\n".join(md), encoding="utf-8")
    (OUT / "metrics.json").write_text(
        json.dumps([m for m, _ in results], indent=1, default=str), encoding="utf-8"
    )
    print(f"wrote {OUT / 'report.md'}")


if __name__ == "__main__":
    main()
