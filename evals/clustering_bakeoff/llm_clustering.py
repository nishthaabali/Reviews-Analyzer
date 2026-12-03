"""LLM theme discovery + classification on the W48 clean set, through the project's LLMClient
(Groq gpt-oss-120b by default; see config.yaml ``llm``).

Two variants, given the **same discovery token budget** so the comparison is fair:

* ``hybrid``   - discovery reads summaries of the 12 embedding clusters (top terms + reviews
                 nearest each centre, from ``ml_clustering.py --hybrid-only``) and maps every
                 cluster to a theme, GENERIC or OTHER. That map is the fallback label.
* ``llm_only`` - discovery reads a rating-stratified sample of reviews (1-3 stars oversampled).

Both then classify every review in batches. Progress is saved after every batch to
``data/evals/clustering/groq/<variant>/run<N>.json``, so a run stopped by Groq's daily token
cap resumes where it left off when re-invoked with the same arguments.

    python evals/clustering_bakeoff/llm_clustering.py --variant hybrid            # run 1
    python evals/clustering_bakeoff/llm_clustering.py --variant llm_only          # run 1
    python evals/clustering_bakeoff/llm_clustering.py --variant hybrid --run 2    # stability

Finished runs are exported as ``labels_groq_<variant>.json`` (run 1 = labels, later runs =
reruns) for score.py. Free-tier defaults: requests are sized to fit ~8K tokens per minute.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference import OUT, load_reviews, save_labels  # noqa: E402

from pulse.config import load_settings  # noqa: E402
from pulse.llm import LLMClient, LLMError, LLMOutputError  # noqa: E402
from pulse.llm.prompts import load_prompt  # noqa: E402

RESERVED = ("OTHER", "GENERIC")
CHARS_PER_TOKEN = 3.5
REP_WORDS = 40  # words kept per review in discovery input
CKPT = OUT / "groq"

DISCOVERY_RULES = """## Rules for this run
- Do not create a theme for general praise or general anger with no specific topic ("best app",
  "worst app"). Those reviews are labelled GENERIC later.
- End every description with "Includes: …. Excludes: …." naming what belongs to the closest
  neighbouring theme instead, so the themes stay mutually exclusive.
- The seed taxonomy is vocabulary, not a target list. Merge seeds the data does not separate;
  drop seeds the data barely mentions.
- Keep descriptions under 400 characters."""

HYBRID_RULES = """## Input format: clusters
The reviews were grouped automatically into clusters by text similarity. You see every cluster
with its size, its share of 1-2 star reviews, its most distinctive terms and a few reviews
closest to its centre. Clusters can mix topics, and several clusters can share one topic.

Return the themes, and map **every** cluster to exactly one label: the theme id that best
describes most of its reviews, `GENERIC` for praise/anger clusters with no specific topic, or
`OTHER` if it has a specific topic that no theme covers."""

CLASSIFY_RULES = """## Reserved labels and tie-break
Besides the theme ids there are two reserved labels:
- `GENERIC`: the review names no specific feature, process or problem - only overall praise or
  anger ("best app for beginners", "worst app, don't install").
- `OTHER`: the review is about something specific that no theme covers.

If a review mentions several themes, choose the problem a product team would have to fix to
resolve this review. Use a support theme only when the complaint is about support itself."""


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BTheme(_M):
    id: str = Field(pattern=r"^T[1-5]$")
    name: str = Field(min_length=2, max_length=60)
    description: str = Field(min_length=10, max_length=600)
    keywords: list[str] = Field(default_factory=list, max_length=10)


class BThemeSet(_M):
    themes: list[BTheme] = Field(min_length=1, max_length=5)


class ClusterLabel(_M):
    cluster: int
    label: str


class HybridDiscovery(_M):
    themes: list[BTheme] = Field(min_length=1, max_length=5)
    cluster_labels: list[ClusterLabel]


class BItem(_M):
    idx: int
    theme_id: str
    sentiment: Literal["positive", "neutral", "negative"]
    confidence: float = Field(ge=0, le=1)


class BBatch(_M):
    items: list[BItem]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN)


def clip(text: str, words: int = REP_WORDS) -> str:
    parts = text.split()
    return text if len(parts) <= words else " ".join(parts[:words]) + " …"


def review_tag(i: int, rating: int, text: str) -> str:
    return f'<review idx="{i}" rating="{rating}">{text}</review>'


def theme_checks(themes: list[BTheme]) -> list[str]:
    ids = [t.id for t in themes]
    names = [t.name.casefold() for t in themes]
    errs = []
    if len(set(ids)) != len(ids) or len(set(names)) != len(names):
        errs.append("theme ids and names must be unique")
    if any(n in ("other", "generic") for n in names):
        errs.append("do not return Other/Generic themes")
    return errs


def ckpt_path(variant: str, run: int) -> Path:
    return CKPT / variant / f"run{run}.json"


def save_ckpt(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# discovery inputs (same token budget for both variants)
# ---------------------------------------------------------------------------


def hybrid_input(budget_tokens: int) -> tuple[str, int]:
    body = json.loads((OUT / "hybrid_clusters.json").read_text(encoding="utf-8"))
    clusters = body["clusters"]
    for reps in range(5, 0, -1):
        parts = []
        for c in clusters:
            examples = "\n".join(
                review_tag(j, r["rating"], clip(r["text"]))
                for j, r in enumerate(c["representatives"][:reps])
            )
            parts.append(
                f'<cluster id="{c["cluster"]}" size="{c["size"]}" '
                f'neg_share="{c["neg_share"]:.0%}">\n'
                f"top terms: {', '.join(c['top_terms'][:8])}\n{examples}\n</cluster>"
            )
        text = "<clusters>\n" + "\n".join(parts) + "\n</clusters>"
        if tokens(text) <= budget_tokens:
            return text, len(clusters)
    raise SystemExit("cluster summaries do not fit the budget; raise --request-budget")


def sample_input(rows: list[dict], budget_tokens: int, seed: int = 7) -> tuple[str, int]:
    """Rating-stratified sample, 1-3 stars oversampled, filled until the budget is used."""
    weights = {1: 0.30, 2: 0.15, 3: 0.15, 4: 0.15, 5: 0.25}
    rng = random.Random(seed)
    pools = {s: [i for i, r in enumerate(rows) if r["rating"] == s] for s in weights}
    for pool in pools.values():
        rng.shuffle(pool)
    picked: list[int] = []
    used = 0
    while True:
        added = False
        for star, w in weights.items():
            take = max(1, round(w * 10))
            for _ in range(take):
                if not pools[star]:
                    break
                i = pools[star].pop()
                cost = tokens(review_tag(0, 5, clip(rows[i]["text"]))) + 1
                if used + cost > budget_tokens:
                    continue
                picked.append(i)
                used += cost
                added = True
        if not added:
            break
    picked.sort(key=lambda i: rows[i]["rating"])
    text = (
        "<reviews>\n"
        + "\n".join(
            review_tag(n, rows[i]["rating"], clip(rows[i]["text"])) for n, i in enumerate(picked)
        )
        + "\n</reviews>"
    )
    return text, len(picked)


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------


def discover(client: LLMClient, variant: str, rows, seeds, args) -> dict[str, Any]:
    system = client.system_blocks(
        load_prompt("themes").text, DISCOVERY_RULES, HYBRID_RULES if variant == "hybrid" else ""
    )
    fixed = tokens(json.dumps(system)) + 300  # + seeds and wrapper text
    budget = args.request_budget - args.discovery_max_tokens - fixed - 600  # schema headroom
    if variant == "hybrid":
        data, n = hybrid_input(budget)
        clusters = json.loads((OUT / "hybrid_clusters.json").read_text(encoding="utf-8"))
        cluster_ids = {c["cluster"] for c in clusters["clusters"]}
    else:
        data, n = sample_input(rows, budget)
    seed_text = "\n".join(f"- {s}" for s in seeds)
    msg = (
        f"<seed_taxonomy>\n{seed_text}\n</seed_taxonomy>\n"
        "<previous_week_themes>none</previous_week_themes>\n" + data
    )
    print(
        f"discovery input: {n} {'clusters' if variant == 'hybrid' else 'reviews'}, "
        f"~{tokens(msg)} tokens (budget {budget})"
    )

    if variant == "hybrid":

        def check(out: HybridDiscovery) -> list[str]:
            errs = theme_checks(out.themes)
            allowed = {t.id for t in out.themes} | set(RESERVED)
            seen = [c.cluster for c in out.cluster_labels]
            if sorted(seen) != sorted(cluster_ids):
                errs.append(f"map every cluster exactly once: {sorted(cluster_ids)}")
            bad = [c.cluster for c in out.cluster_labels if c.label not in allowed]
            if bad:
                errs.append(f"clusters {bad} have labels outside {sorted(allowed)}")
            return errs

        out = client.structured(
            stage="themes",
            output_model=HybridDiscovery,
            system=system,
            messages=[{"role": "user", "content": msg}],
            max_tokens=args.discovery_max_tokens,
            checks=[check],
        ).output
        return {
            "themes": [t.model_dump() for t in out.themes],
            "cluster_map": {str(c.cluster): c.label for c in out.cluster_labels},
            "discovery_input": n,
        }

    out = client.structured(
        stage="themes",
        output_model=BThemeSet,
        system=system,
        messages=[{"role": "user", "content": msg}],
        max_tokens=args.discovery_max_tokens,
        checks=[lambda ts: theme_checks(ts.themes)],
    ).output
    return {"themes": [t.model_dump() for t in out.themes], "discovery_input": n}


def classify(client: LLMClient, rows, state: dict[str, Any], path: Path, args) -> None:
    themes = state["themes"]
    allowed = {t["id"] for t in themes} | set(RESERVED)
    theme_text = "## Themes\n" + "\n".join(
        f"- `{t['id']}` {t['name']}: {t['description']}" for t in themes
    )
    system = client.system_blocks(load_prompt("classify").text, CLASSIFY_RULES, theme_text)
    labels: dict[str, str] = state.setdefault("labels", {})

    def ask(idxs: list[int]) -> None:
        body = "\n".join(
            review_tag(n, rows[i]["rating"], rows[i]["text"]) for n, i in enumerate(idxs)
        )

        def check(batch: BBatch) -> list[str]:
            bad = [it.idx for it in batch.items if it.theme_id not in allowed]
            return [f"unknown theme_id for idx {bad}; use {sorted(allowed)}"] if bad else []

        try:
            out = client.structured(
                stage="classify",
                output_model=BBatch,
                system=system,
                messages=[{"role": "user", "content": f"<reviews>\n{body}\n</reviews>"}],
                max_tokens=args.classify_max_tokens,
                checks=[check],
            ).output
        except LLMOutputError as exc:  # leave the batch unlabelled; retried below
            print(f"  batch failed validation: {exc.errors[:2]}")
            return
        for it in out.items:
            if 0 <= it.idx < len(idxs) and rows[idxs[it.idx]]["review_id"] not in labels:
                labels[rows[idxs[it.idx]]["review_id"]] = it.theme_id

    todo = [i for i, r in enumerate(rows) if r["review_id"] not in labels]
    for start in range(0, len(todo), args.batch):
        ask(todo[start : start + args.batch])
        save_ckpt(path, state)
        print(f"  labelled {len(labels)}/{len(rows)}", flush=True)

    missing = [i for i, r in enumerate(rows) if r["review_id"] not in labels]
    if missing:  # EC-CLS-01: re-request only what is missing, once, in small batches
        for start in range(0, len(missing), max(5, args.batch // 2)):
            ask(missing[start : start + max(5, args.batch // 2)])
            save_ckpt(path, state)
    fallback = state.get("cluster_map")
    assignment = None
    if fallback:
        assignment = json.loads((OUT / "hybrid_clusters.json").read_text("utf-8"))["assignment"]
    filled = 0
    for r in rows:
        if r["review_id"] not in labels:
            label = fallback.get(str(assignment[r["review_id"]]), "OTHER") if fallback else "OTHER"
            labels[r["review_id"]] = label
            filled += 1
    state["fallback_labels"] = filled
    state["done"] = True
    save_ckpt(path, state)


def export(rows: list[dict]) -> None:
    for vdir in sorted(CKPT.glob("*")):
        runs = []
        for n in range(1, 10):
            p = vdir / f"run{n}.json"
            if p.is_file():
                st = json.loads(p.read_text(encoding="utf-8"))
                if st.get("done"):
                    runs.append(st)
        if not runs:
            continue
        first = runs[0]
        meta = {
            "model": first.get("model"),
            "themes": [f"{t['id']} {t['name']}" for t in first["themes"]],
            "discovery_input": first.get("discovery_input"),
            "fallback_labels": first.get("fallback_labels"),
            "cost_usd_estimate": sum(r.get("cost_usd", 0) for r in runs),
            "runs": len(runs),
        }
        method = f"groq_{vdir.name}"
        save_labels(
            method,
            rows,
            [first["labels"][r["review_id"]] for r in rows],
            meta,
            [r["labels"] for r in runs[1:]],
        )
        print(f"exported {method}: {len(runs)} run(s)")


def main(argv: list[str] | None = None, client: Any | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", choices=["hybrid", "llm_only"], default="hybrid")
    ap.add_argument("--run", type=int, default=1)
    ap.add_argument("--batch", type=int, default=25)
    ap.add_argument(
        "--request-budget",
        type=int,
        default=7500,
        help="Max tokens per request incl. max_tokens (free tier: 8K/min).",
    )
    ap.add_argument("--discovery-max-tokens", type=int, default=3500)
    ap.add_argument("--classify-max-tokens", type=int, default=2500)
    ap.add_argument("--limit", type=int, default=None, help="First N reviews only (smoke).")
    ap.add_argument("--export-only", action="store_true")
    args = ap.parse_args(argv)

    rows = load_reviews()[: args.limit]
    if args.export_only:
        export(rows)
        return

    settings = load_settings(Path(__file__).resolve().parents[2] / "config.yaml")
    llm = LLMClient(settings.llm, api_key=settings.llm_api_key(), client=client)
    path = ckpt_path(args.variant, args.run)
    state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if state.get("done"):
        print(f"{path} is already complete")
        export(rows)
        return
    print(f"{args.variant} run {args.run}: {settings.llm.provider} {settings.llm.model}")
    t0 = time.perf_counter()
    try:
        if "themes" not in state:
            state.update(discover(llm, args.variant, rows, settings.analysis.seed_themes, args))
            state["model"] = settings.llm.model
            save_ckpt(path, state)
        for t in state["themes"]:
            print(f"  {t['id']} {t['name']}: {t['description'][:150]}")
        if state.get("cluster_map"):
            print(f"  cluster map: {state['cluster_map']}")
        classify(llm, rows, state, path, args)
    except LLMError as exc:
        print(f"stopped: {exc}\nprogress saved to {path}; re-run the same command to resume")
        raise SystemExit(3) from exc
    finally:
        spent = llm.tracker.summary()["total"]
        state["cost_usd"] = round(state.get("cost_usd", 0) + spent["cost_usd"], 6)
        state["tokens"] = {
            k: state.get("tokens", {}).get(k, 0) + spent[k]
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens")
        }
        state["seconds"] = round(state.get("seconds", 0) + time.perf_counter() - t0, 1)
        if path.parent.exists():
            save_ckpt(path, state)
        print(f"usage this session: {spent['calls']} calls, ${spent['cost_usd']:.4f} est.")
    export(rows)


if __name__ == "__main__":
    main()
