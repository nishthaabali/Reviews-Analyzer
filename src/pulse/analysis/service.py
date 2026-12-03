"""Phase 4 stages on top of the run-state store: ``themed`` and ``classified``.

``themed`` (discovery)
    clear stale labels -> embed + k-means (local) -> save ``review.cluster_id`` ->
    profile each cluster (checkpointed per cluster) -> merge into <= 5 themes -> save themes.
    The stage details hold the cluster summaries, profiles and cluster map, so later stages
    and resumed runs never repeat those LLM calls.

``classified`` (labelling)
    label unlabelled reviews (saved per batch) -> refinement round -> diagnostics.
    Resuming after a stop (e.g. Groq's daily cap) labels only what is still unlabelled.
    ``--force`` clears the labels first; a forced re-discovery clears them too, because the
    themes changed.

Refinement (at most ``analysis.refine_rounds``): when the ``OTHER`` share is above
``other_share_target`` or a large specific cluster is still mapped to ``OTHER``, the merge call
is re-run with per-cluster ``OTHER`` feedback and only ``OTHER`` reviews and reviews of replaced
themes are relabelled (EC-CLS-04). Themes under ``min_theme_share`` are then pruned and their
reviews relabelled. Progress is checkpointed so a resumed run doesn't refine twice.
"""

from __future__ import annotations

import csv
import logging
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pulse.analysis.budget import RequestBudgetError, clip_words
from pulse.analysis.classify import Classifier, ClassifyReport
from pulse.analysis.cluster import ClusteringResult, ClusterSummary, Embedder, cluster_reviews
from pulse.analysis.themes import (
    MergeInputs,
    ThemeDiscovery,
    coverage_violations,
    merge_themes,
    profile_clusters,
    profiles_from_json,
    profiles_to_json,
)
from pulse.config import Settings
from pulse.llm import LLMClient, load_prompt, wrap_untrusted
from pulse.models import (
    GENERIC_THEME_ID,
    OTHER_THEME_ID,
    RESERVED_LABELS,
    CleanReview,
    ClusterProfile,
    ReviewLabel,
    Stage,
    ThemeSet,
)
from pulse.store import PulseStore, StageOutcome, run_stage

log = logging.getLogger(__name__)

PROFILES_KEY = "profiles"
REFINE_KEY = "refinement"
LOW_CONFIDENCE = 0.5
AGREEMENT_DROP_ALERT = 0.15
FEEDBACK_EXAMPLES = (10, 5, 0)
FEEDBACK_MIN_OTHER = 0.3  # clusters at least this "OTHER" are named in the feedback

ClientFactory = Callable[[], LLMClient]


class AnalysisError(RuntimeError):
    """Phase 4 cannot proceed (no reviews, themes missing, labels incomplete)."""


def default_client_factory(settings: Settings) -> ClientFactory:
    return lambda: LLMClient(settings.llm, api_key=settings.llm_api_key())


class _LazyClient:
    """Create the LLM client only when a stage actually runs (a skipped stage needs no key)."""

    def __init__(self, factory: ClientFactory) -> None:
        self._factory = factory
        self._client: LLMClient | None = None

    def get(self) -> LLMClient:
        if self._client is None:
            self._client = self._factory()
        return self._client

    def usage_since(self, mark: tuple[int, int, float]) -> dict[str, Any]:
        if self._client is None:
            return {"calls": 0}
        t = self._client.tracker
        records = t.records[mark[0] :]
        totals = t.totals(records)
        return {
            "calls": totals.calls,
            "input_tokens": totals.input_tokens,
            "output_tokens": totals.output_tokens,
            "cache_read_input_tokens": totals.cache_read_input_tokens,
            "cost_usd": totals.cost_usd,
            "cache_read_ratio": t.cache_read_ratio(records),
            "rate_limit_waits": t.rate_limit_waits - mark[1],
            "rate_limit_wait_seconds": round(t.rate_limit_wait_seconds - mark[2], 1),
            "by_stage": {
                s: {"calls": v.calls, "tokens": v.input_tokens + v.output_tokens}
                for s, v in t.by_stage().items()
            },
        }

    def mark(self) -> tuple[int, int, float]:
        if self._client is None:
            return (0, 0, 0.0)
        t = self._client.tracker
        return (len(t.records), t.rate_limit_waits, t.rate_limit_wait_seconds)


# ---------------------------------------------------------------------------
# Stage: themed
# ---------------------------------------------------------------------------


def themes_stage(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force: bool = False,
    client_factory: ClientFactory | None = None,
    embedder: Embedder | None = None,
) -> StageOutcome[dict[str, Any]]:
    lazy = _LazyClient(client_factory or default_client_factory(settings))

    def action() -> dict[str, Any]:
        return discover(settings, store, run_week, lazy, force=force, embedder=embedder)

    return run_stage(
        store,
        run_week,
        Stage.THEMED,
        action,
        force=force,
        outputs_present=lambda: (
            store.load_themes(run_week) is not None
            and bool(store.load_clusters(run_week))
            and "cluster_map" in (store.stage_details(run_week, Stage.THEMED) or {})
        ),
        details=lambda d: d,
    )


def discover(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    lazy: _LazyClient,
    *,
    force: bool = False,
    embedder: Embedder | None = None,
) -> dict[str, Any]:
    a = settings.analysis
    reviews = store.load_reviews(run_week)
    if not reviews:
        raise AnalysisError(f"no clean reviews stored for {run_week}; run `pulse clean` first")
    mark = lazy.mark()

    # New themes make every existing label stale (this is what invalidates classification).
    store.clear_labels(run_week)
    store.delete_checkpoint(run_week, REFINE_KEY)
    if force:
        store.delete_checkpoint(run_week, PROFILES_KEY)

    data_dir = settings.storage.data_dir
    clustering = cluster_reviews(
        reviews,
        a.clustering,
        run_week=run_week,
        cache_dir=data_dir / "embeddings",
        model_dir=data_dir / "models",
        embedder=embedder,
    )
    store.save_clusters(run_week, clustering.assignment)
    by_id = {r.review_id: r for r in reviews}
    log.info(
        "themes %s: %d reviews -> %d clusters (%s)",
        run_week,
        len(reviews),
        clustering.k,
        clustering.method,
    )

    profiles: dict[int, ClusterProfile] = {}
    fallbacks: list[int] = []
    from_checkpoint = 0
    profile_calls = 0
    if not clustering.low_volume:
        fingerprint = _profile_fingerprint(clustering, settings)
        saved = store.load_checkpoint(run_week, PROFILES_KEY) or {}
        if saved.get("fingerprint") == fingerprint:
            profiles = profiles_from_json(saved.get("profiles", {}))
            fallbacks = list(saved.get("fallbacks", []))
            from_checkpoint = len(profiles)
        checkpoint = {
            "fingerprint": fingerprint,
            "profiles": profiles_to_json(profiles),
            "fallbacks": fallbacks,
        }

        def on_profile(cluster: int, profile: ClusterProfile, is_fallback: bool) -> None:
            checkpoint["profiles"][str(cluster)] = profile.model_dump()
            if is_fallback:
                checkpoint["fallbacks"].append(cluster)
            store.save_checkpoint(run_week, PROFILES_KEY, checkpoint)

        run = profile_clusters(
            lazy.get(),
            clustering,
            by_id,
            settings,
            done=profiles,
            done_fallbacks=fallbacks,
            on_profile=on_profile,
        )
        profiles, fallbacks, profile_calls = run.profiles, run.fallbacks, run.calls

    previous_week = store.previous_run_week(run_week)
    previous = store.load_themes(previous_week) if previous_week else None
    discovery = merge_themes(
        lazy.get(),
        MergeInputs(
            clustering=clustering,
            profiles=profiles,
            seeds=a.seed_themes,
            hint_themes=previous,
            reviews_by_id=by_id,
        ),
        settings,
    )
    store.save_themes(run_week, discovery.themes)
    log.info(
        "themes %s: %s", run_week, ", ".join(f"{t.id} {t.name}" for t in discovery.themes.themes)
    )
    return {
        "clustering": clustering.details(),
        "profiles": profiles_to_json(profiles),
        "profile_fallbacks": sorted(set(fallbacks)),
        "profile_calls": profile_calls,
        "profiles_from_checkpoint": from_checkpoint,
        **discovery.details(),
        "theme_definitions": [t.model_dump() for t in discovery.themes.themes],
        "previous_week": previous_week,
        "model": settings.llm.model,
        "prompts": {s: load_prompt(s).id for s in ("profile", "themes")},
        "refinement": [],
        "usage": lazy.usage_since(mark),
    }


def _profile_fingerprint(clustering: ClusteringResult, settings: Settings) -> str:
    return f"{clustering.fingerprint}:{settings.llm.model}:{load_prompt('profile').id}"


# ---------------------------------------------------------------------------
# Stage: classified
# ---------------------------------------------------------------------------


def classify_stage(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force: bool = False,
    client_factory: ClientFactory | None = None,
) -> StageOutcome[dict[str, Any]]:
    lazy = _LazyClient(client_factory or default_client_factory(settings))

    def action() -> dict[str, Any]:
        return classify(settings, store, run_week, lazy, force=force)

    return run_stage(
        store,
        run_week,
        Stage.CLASSIFIED,
        action,
        force=force,
        outputs_present=lambda: (
            store.count_reviews(run_week) > 0 and not store.unlabeled_review_ids(run_week)
        ),
        details=lambda d: d,
    )


class _Context:
    """Everything the classify stage reads and updates, kept in one place."""

    def __init__(self, settings: Settings, store: PulseStore, run_week: str) -> None:
        self.settings = settings
        self.store = store
        self.run_week = run_week
        themed = store.stage_details(run_week, Stage.THEMED)
        themes = store.load_themes(run_week)
        if themed is None or themes is None or "cluster_map" not in themed:
            raise AnalysisError(f"themes are not discovered for {run_week}; run `pulse themes`")
        self.themed = themed
        self.themes = themes
        self.cluster_map = {int(c): lab for c, lab in themed["cluster_map"].items()}
        self.profiles = profiles_from_json(themed.get("profiles", {}))
        self.reviews = store.load_reviews(run_week)
        self.by_id = {r.review_id: r for r in self.reviews}
        self.cluster_of = store.load_clusters(run_week)
        self.clusters = [
            ClusterSummary(
                cluster=c["cluster"],
                size=c["size"],
                share=c["share"],
                neg_share=c["neg_share"],
                top_terms=c["top_terms"],
                rep_ids=[],
            )
            for c in themed["clustering"]["clusters"]
        ]

    def clustering_view(self) -> ClusteringResult:
        """Enough of the clustering for merge calls and the coverage guard. Examples are only
        needed for a low-volume week, where the merge reads the reviews directly."""
        c = self.themed["clustering"]
        clusters = self.clusters
        if c["method"] == "single":
            every = sorted(self.reviews, key=lambda r: (r.rating, r.review_id))
            clusters = [
                ClusterSummary(**{**vars(s), "rep_ids": [r.review_id for r in every]})
                for s in clusters
            ]
        return ClusteringResult(
            assignment=self.cluster_of,
            clusters=clusters,
            k=c["k"],
            method=c["method"],
            embedding_model=c["embedding_model"],
            seed=c["seed"],
        )

    def labels(self) -> list[ReviewLabel]:
        return self.store.load_labels(self.run_week)

    def unlabeled(self) -> list[CleanReview]:
        ids = set(self.store.unlabeled_review_ids(self.run_week))
        return sorted((r for r in self.reviews if r.review_id in ids), key=lambda r: r.review_id)

    def set_themes(self, themes: ThemeSet, cluster_map: dict[int, str], event: dict) -> None:
        self.themes, self.cluster_map = themes, cluster_map
        self.store.save_themes(self.run_week, themes)
        self.themed["cluster_map"] = {str(c): lab for c, lab in sorted(cluster_map.items())}
        self.themed["themes"] = [{"id": t.id, "name": t.name} for t in themes.themes]
        self.themed["theme_definitions"] = [t.model_dump() for t in themes.themes]
        self.themed.setdefault("refinement", []).append(event)
        self.store.update_stage_details(self.run_week, Stage.THEMED, self.themed)


def classify(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    lazy: _LazyClient,
    *,
    force: bool = False,
) -> dict[str, Any]:
    a = settings.analysis
    ctx = _Context(settings, store, run_week)
    if not ctx.reviews:
        raise AnalysisError(f"no clean reviews stored for {run_week}")
    if len(ctx.cluster_of) != len(ctx.reviews):
        raise AnalysisError(f"cluster ids are missing for {run_week}; re-run `pulse themes`")
    mark = lazy.mark()
    if force:
        store.clear_labels(run_week)
        store.delete_checkpoint(run_week, REFINE_KEY)
    _clear_stale_labels(ctx)

    report = ClassifyReport()
    resumed = len(ctx.reviews) - len(ctx.unlabeled())
    carried = (
        carry_over_labels(ctx)
        if a.reuse_previous_labels and not force
        else {"previous_week": None, "carried": 0}
    )
    _label_unlabeled(ctx, lazy, report)

    refine = store.load_checkpoint(run_week, REFINE_KEY) or {"merge_rounds": 0, "pruned": False}
    if a.refine_rounds > 0:
        while refine["merge_rounds"] < a.refine_rounds:
            if not _merge_round(ctx, lazy, refine):
                break
            store.save_checkpoint(run_week, REFINE_KEY, refine)
            _label_unlabeled(ctx, lazy, report)
        if not refine["pruned"]:
            _prune_round(ctx, refine)
            store.save_checkpoint(run_week, REFINE_KEY, refine)
            _label_unlabeled(ctx, lazy, report)

    missing = store.unlabeled_review_ids(run_week)
    if missing:
        raise AnalysisError(f"{len(missing)} reviews are still unlabelled for {run_week}")

    labels = ctx.labels()
    stats = label_stats(labels, ctx.themes, ctx.cluster_of, ctx.cluster_map)
    warnings: list[str] = []
    if stats["other_share"] > a.other_share_warn:
        warnings.append(
            f"OTHER share {stats['other_share']:.1%} is above other_share_warn "
            f"{a.other_share_warn:.0%} after refinement"
        )
    violations = coverage_violations(
        ctx.cluster_map, ctx.clustering_view(), ctx.profiles, a.big_cluster_share
    )
    if violations:
        warnings.append(f"coverage guard: large specific clusters {violations} map to OTHER")
    drift = _agreement_drift(store, run_week, stats["cluster_agreement"])
    if drift.get("alert"):
        warnings.append(
            f"cluster agreement dropped {drift['drop']:.0%} vs {drift['previous_week']}"
        )
    for w in warnings:
        log.warning("classify %s: %s", run_week, w)

    spotcheck = None
    if a.spotcheck_size:
        path = settings.storage.data_dir / "runs" / f"{run_week}.spotcheck.csv"
        written = write_spotcheck(
            path, ctx.reviews, labels, ctx.themes, ctx.cluster_of, a.spotcheck_size, run_week
        )
        spotcheck = {"path": str(path), "rows": written}

    return {
        "diagnostics": stats | {"agreement_drift": drift},
        "themes": [{"id": t.id, "name": t.name} for t in ctx.themes.themes],
        "classify": report.summary() | {"resumed_with_labels": resumed},
        "carried_over": carried,
        "refinement": refine,
        "warnings": warnings,
        "spotcheck": spotcheck,
        "prompt": load_prompt("classify").id,
        "model": settings.llm.model,
        "usage": lazy.usage_since(mark),
    }


def carry_over_labels(ctx: _Context) -> dict[str, Any]:
    """Reuse last week's label for reviews already labelled then, so a weekly run only sends
    new reviews to the LLM. The 10-week window means about 90% of reviews repeat each week.

    A label is carried only when it would come out the same:

    * the review's text is unchanged (Play Store reviews can be edited under the same id);
    * ``GENERIC`` is always carried, because "no specific topic" doesn't depend on themes;
    * a theme label is carried when this week has a theme with the same id **and** name;
    * ``OTHER`` is carried only when the theme set is unchanged, because a new theme may now
      cover the review.

    Everything else (new reviews, edited reviews, reviews of renamed or retired themes) is
    labelled by the LLM as usual.
    """
    store, week = ctx.store, ctx.run_week
    previous = store.previous_run_week(week)
    result: dict[str, Any] = {"previous_week": previous, "carried": 0}
    if previous is None:
        return result
    prev_themes = store.load_themes(previous)
    prev_labels = {lab.review_id: lab for lab in store.load_labels(previous)}
    if prev_themes is None or not prev_labels:
        return result

    def key(t: Any) -> tuple[str, str]:
        return t.id, t.name.strip().casefold()

    current = {key(t) for t in ctx.themes.themes}
    same = {tid for tid, name in current if (tid, name) in {key(t) for t in prev_themes.themes}}
    unchanged_set = current == {key(t) for t in prev_themes.themes}
    prev_text = {r.review_id: r.text for r in store.load_reviews(previous)}

    carried: list[ReviewLabel] = []
    skipped: Counter[str] = Counter()
    for review in ctx.unlabeled():
        old = prev_labels.get(review.review_id)
        if old is None:
            continue
        if prev_text.get(review.review_id) != review.text:
            skipped["text_edited"] += 1
        elif _carries(old.theme_id, same, unchanged_set):
            carried.append(old)
        else:
            skipped["theme_changed"] += 1
    if carried:
        store.save_labels(week, carried)
    log.info(
        "classify %s: carried %d labels over from %s (%s)",
        week,
        len(carried),
        previous,
        dict(skipped) or "nothing skipped",
    )
    return result | {"carried": len(carried), "not_carried": dict(skipped)}


def _carries(label: str, same_themes: set[str], theme_set_unchanged: bool) -> bool:
    if label == GENERIC_THEME_ID or label in same_themes:
        return True
    return label == OTHER_THEME_ID and theme_set_unchanged


def _clear_stale_labels(ctx: _Context) -> None:
    """Labels pointing at a theme that no longer exists (e.g. a refinement interrupted between
    saving new themes and relabelling) are cleared so they get relabelled."""
    allowed = ctx.themes.ids() | set(RESERVED_LABELS)
    stale = [lab.review_id for lab in ctx.labels() if lab.theme_id not in allowed]
    if stale:
        log.info("classify %s: clearing %d stale labels", ctx.run_week, len(stale))
        ctx.store.clear_labels(ctx.run_week, stale)


def _label_unlabeled(ctx: _Context, lazy: _LazyClient, report: ClassifyReport) -> None:
    todo = ctx.unlabeled()
    if not todo:
        return
    log.info("classify %s: labelling %d reviews", ctx.run_week, len(todo))
    classifier = Classifier(
        lazy.get(),
        ctx.themes,
        ctx.settings,
        cluster_of=ctx.cluster_of,
        cluster_map=ctx.cluster_map,
    )
    report.add(classifier.run(todo, lambda labels: ctx.store.save_labels(ctx.run_week, labels)))


# ---------------------------------------------------------------------------
# Refinement
# ---------------------------------------------------------------------------


def _merge_round(ctx: _Context, lazy: _LazyClient, refine: dict[str, Any]) -> bool:
    """Re-run the merge with OTHER feedback if needed. Returns False when no round is needed."""
    a = ctx.settings.analysis
    labels = ctx.labels()
    stats = label_stats(labels, ctx.themes, ctx.cluster_of, ctx.cluster_map)
    clustering = ctx.clustering_view()
    violations = coverage_violations(ctx.cluster_map, clustering, ctx.profiles, a.big_cluster_share)
    if stats["other_share"] <= a.other_share_target and not violations:
        return False

    log.info(
        "classify %s: refinement (OTHER %.1f%%, coverage violations %s)",
        ctx.run_week,
        stats["other_share"] * 100,
        violations,
    )
    discovery: ThemeDiscovery | None = None
    for n_examples in FEEDBACK_EXAMPLES:
        feedback = other_feedback(ctx, labels, stats, violations, n_examples)
        try:
            discovery = merge_themes(
                lazy.get(),
                MergeInputs(
                    clustering=clustering,
                    profiles=ctx.profiles,
                    seeds=a.seed_themes,
                    hint_themes=ctx.themes,
                    hint_kind="current_themes",
                    feedback=feedback,
                    reviews_by_id=ctx.by_id,
                ),
                ctx.settings,
            )
            break
        except RequestBudgetError:
            continue
    if discovery is None:
        raise RequestBudgetError("refinement merge does not fit the request budget")

    old = ctx.themes.by_id()
    new = discovery.themes.by_id()
    changed = {
        tid
        for tid, t in old.items()
        if tid not in new or new[tid].name.casefold() != t.name.casefold()
    }
    affected = [
        lab.review_id for lab in labels if lab.theme_id == OTHER_THEME_ID or lab.theme_id in changed
    ]
    event = {
        "kind": "merge",
        "other_share_before": stats["other_share"],
        "coverage_violations_before": violations,
        "themes_before": [f"{t.id} {t.name}" for t in ctx.themes.themes],
        "themes_after": [f"{t.id} {t.name}" for t in discovery.themes.themes],
        "replaced_or_renamed": sorted(changed),
        "relabelled": len(affected),
    } | {k: v for k, v in discovery.details().items() if k not in ("themes", "cluster_map")}
    ctx.set_themes(discovery.themes, discovery.cluster_map, event)
    refine["merge_rounds"] += 1
    refine.setdefault("events", []).append(event)
    ctx.store.save_checkpoint(ctx.run_week, REFINE_KEY, refine)
    ctx.store.clear_labels(ctx.run_week, affected)
    return True


def _prune_round(ctx: _Context, refine: dict[str, Any]) -> None:
    """Drop themes under ``min_theme_share`` and relabel their reviews (keeps >= 1 theme)."""
    a = ctx.settings.analysis
    refine["pruned"] = True
    labels = ctx.labels()
    total = len(labels) or 1
    counts = Counter(lab.theme_id for lab in labels)
    tiny = [t for t in ctx.themes.themes if counts[t.id] / total < a.min_theme_share]
    if not tiny:
        return
    if len(tiny) == len(ctx.themes.themes):
        tiny = sorted(tiny, key=lambda t: (-counts[t.id], t.id))[1:]
        if not tiny:
            return
    gone = {t.id for t in tiny}
    themes = ThemeSet(themes=[t for t in ctx.themes.themes if t.id not in gone])
    cluster_map = {
        c: (OTHER_THEME_ID if lab in gone else lab) for c, lab in ctx.cluster_map.items()
    }
    affected = [lab.review_id for lab in labels if lab.theme_id in gone]
    event = {
        "kind": "prune",
        "pruned": [f"{t.id} {t.name} ({counts[t.id] / total:.1%})" for t in tiny],
        "relabelled": len(affected),
    }
    log.info("classify %s: pruning %s", ctx.run_week, event["pruned"])
    ctx.set_themes(themes, cluster_map, event)
    refine.setdefault("events", []).append(event)
    ctx.store.save_checkpoint(ctx.run_week, REFINE_KEY, refine)
    ctx.store.clear_labels(ctx.run_week, affected)


def other_feedback(
    ctx: _Context,
    labels: Sequence[ReviewLabel],
    stats: Mapping[str, Any],
    violations: Sequence[int],
    n_examples: int,
) -> str:
    a = ctx.settings.analysis
    lines = [
        f"After labelling every review, {stats['other_share']:.0%} ended up in OTHER "
        f"(target: at most {a.other_share_target:.0%})."
    ]
    per_cluster = stats["other_share_by_cluster"]
    sizes = {c.cluster: c.size for c in ctx.clusters}
    noisy = sorted(
        (int(c) for c, share in per_cluster.items() if share >= FEEDBACK_MIN_OTHER),
        key=lambda c: -per_cluster[str(c)] * sizes.get(c, 0),
    )
    if noisy:
        lines.append("These clusters ended up mostly in OTHER:")
        for c in noisy:
            topic = ctx.profiles[c].topic if c in ctx.profiles else "unknown"
            lines.append(
                f"- cluster {c} ('{topic}', {sizes.get(c, 0)} reviews): "
                f"{per_cluster[str(c)]:.0%} labelled OTHER"
            )
    for c in violations:
        topic = ctx.profiles[c].topic if c in ctx.profiles else "unknown"
        lines.append(f"- cluster {c} ('{topic}') is large and specific but is mapped to OTHER.")
    dist = stats["distribution"]
    weakest = min(ctx.themes.themes, key=lambda t: (dist.get(t.id, {}).get("count", 0), t.id))
    lines.append(
        "Revise the themes so these reviews have a home: widen a boundary, add a theme, or "
        f"replace the weakest theme ({weakest.id} '{weakest.name}', "
        f"{dist.get(weakest.id, {}).get('share', 0):.0%} of reviews). Keep at most "
        f"{a.max_themes} themes, keep the id and name of every theme you keep, and map every "
        "cluster again."
    )
    if n_examples:
        others = sorted(
            (
                ctx.by_id[lab.review_id]
                for lab in labels
                if lab.theme_id == OTHER_THEME_ID and not ctx.by_id[lab.review_id].pii_redacted
            ),
            key=lambda r: r.review_id,
        )
        rng = random.Random(ctx.run_week)
        sample = rng.sample(others, min(n_examples, len(others)))
        if sample:
            body = "\n".join(
                wrap_untrusted("review", clip_words(r.text, 30), idx=i, rating=r.rating)
                for i, r in enumerate(sample)
            )
            lines.append(f"Examples of reviews labelled OTHER:\n<reviews>\n{body}\n</reviews>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


def label_stats(
    labels: Sequence[ReviewLabel],
    themes: ThemeSet,
    cluster_of: Mapping[str, int],
    cluster_map: Mapping[int, str],
) -> dict[str, Any]:
    total = len(labels)
    counts = Counter(lab.theme_id for lab in labels)
    names = {t.id: t.name for t in themes.themes} | {
        OTHER_THEME_ID: "Other",
        GENERIC_THEME_ID: "Generic",
    }
    conf = [lab.confidence for lab in labels if lab.confidence is not None]
    per_cluster_total: Counter[int] = Counter()
    per_cluster_other: Counter[int] = Counter()
    agree = 0
    for lab in labels:
        c = cluster_of.get(lab.review_id)
        if c is None:
            continue
        per_cluster_total[c] += 1
        if lab.theme_id == OTHER_THEME_ID:
            per_cluster_other[c] += 1
        if cluster_map.get(c) == lab.theme_id:
            agree += 1

    def share(n: int, d: int) -> float:
        return round(n / d, 4) if d else 0.0

    generic = counts[GENERIC_THEME_ID]
    return {
        "total": total,
        "distribution": {
            tid: {
                "name": names.get(tid, tid),
                "count": counts[tid],
                "share": share(counts[tid], total),
            }
            for tid in [*(t.id for t in themes.themes), OTHER_THEME_ID, GENERIC_THEME_ID]
        },
        "other_share": share(counts[OTHER_THEME_ID], total),
        "generic_share": share(generic, total),
        "other_share_of_topical": share(counts[OTHER_THEME_ID], total - generic),
        "mean_confidence": round(sum(conf) / len(conf), 4) if conf else None,
        "low_confidence_share": share(sum(1 for x in conf if x < LOW_CONFIDENCE), len(conf)),
        "fallback_labels": total - len(conf),
        "cluster_agreement": share(agree, total),
        "other_share_by_cluster": {
            str(c): share(per_cluster_other[c], n) for c, n in sorted(per_cluster_total.items())
        },
    }


def _agreement_drift(store: PulseStore, run_week: str, agreement: float) -> dict[str, Any]:
    previous = store.previous_run_week(run_week)
    details = store.stage_details(previous, Stage.CLASSIFIED) if previous else None
    before = (details or {}).get("diagnostics", {}).get("cluster_agreement")
    if before is None:
        return {"previous_week": previous, "previous": None}
    drop = round(before - agreement, 4)
    return {
        "previous_week": previous,
        "previous": before,
        "drop": drop,
        "alert": drop > AGREEMENT_DROP_ALERT,
    }


def write_spotcheck(
    path: Path,
    reviews: Sequence[CleanReview],
    labels: Sequence[ReviewLabel],
    themes: ThemeSet,
    cluster_of: Mapping[str, int],
    size: int,
    seed: str,
) -> int:
    """A label-stratified sample for a manual check. Lives under ``data/`` (it has review
    text) and is removed by the retention purge."""
    by_id = {r.review_id: r for r in reviews}
    groups: dict[str, list[ReviewLabel]] = defaultdict(list)
    for lab in sorted(labels, key=lambda x: x.review_id):
        groups[lab.theme_id].append(lab)
    if not groups:
        return 0
    size = min(size, len(labels))
    # Every label gets one row if possible, the rest is proportional (largest remainder).
    quota = dict.fromkeys(groups, 1 if size >= len(groups) else 0)
    left = size - sum(quota.values())
    raw = {g: left * len(items) / len(labels) for g, items in groups.items()}
    for g in groups:
        quota[g] += int(raw[g])
    for g in sorted(groups, key=lambda g: -(raw[g] - int(raw[g])))[: size - sum(quota.values())]:
        quota[g] += 1

    rng = random.Random(seed)
    names = {t.id: t.name for t in themes.themes}
    rows = []
    for g in sorted(groups):
        for lab in rng.sample(groups[g], min(quota[g], len(groups[g]))):
            r = by_id[lab.review_id]
            rows.append(
                {
                    "label": lab.theme_id,
                    "theme_name": names.get(lab.theme_id, lab.theme_id.title()),
                    "cluster": cluster_of.get(lab.review_id),
                    "confidence": "" if lab.confidence is None else f"{lab.confidence:.2f}",
                    "rating": r.rating,
                    "sentiment": lab.sentiment,
                    "text": r.text,
                }
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)
