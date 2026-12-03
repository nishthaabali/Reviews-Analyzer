"""Theme discovery: per-cluster profiles, then one merge into <= 5 themes (architecture.md §4.3).

Two LLM steps, both checked in code:

1. **Profile** each k-means cluster in its own small call (``effort: low``): top terms, size,
   1-2 star share and up to 8 example reviews in, a :class:`ClusterProfile` out. One call per
   cluster gives the model enough evidence per cluster while every request stays small.
2. **Merge** the compact profiles into 1-5 themes plus a cluster map (``effort: medium``):
   :class:`ThemeSynthesis`. Inputs also carry the seed vocabulary and last week's themes so
   labels stay stable (EC-THM-05).

Code checks on the merge (:func:`synthesis_errors`): theme count, unique and non-near-duplicate
names (EC-THM-03), Includes/Excludes boundaries, a complete cluster map (EC-CLU-06) and the
**coverage guard**: a ``specific`` cluster holding at least ``big_cluster_share`` of reviews may
not map to ``OTHER`` (EC-CLU-03). A failing reply gets one repair turn with the exact errors;
if that fails too, :func:`salvage` keeps what is usable (EC-THM-01) and the refinement round
in :mod:`pulse.analysis.service` handles a coverage violation that survives.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from pulse.analysis.budget import (
    RequestBudgetError,
    clip_words,
    ensure_fits,
    fit_max_tokens,
    input_tokens,
    user,
)
from pulse.analysis.cluster import ClusteringResult, ClusterSummary
from pulse.config import Settings
from pulse.llm import (
    LLMClient,
    LLMOutputError,
    LLMRefusalError,
    LLMTruncatedError,
    load_prompt,
    wrap_untrusted,
)
from pulse.models import (
    GENERIC_THEME_ID,
    OTHER_THEME_ID,
    RESERVED_LABELS,
    CleanReview,
    ClusterProfile,
    Theme,
    ThemeSet,
    ThemeSynthesis,
    theme_set_errors,
)

log = logging.getLogger(__name__)

PROFILE_FLOOR = 800
PROFILE_HEADROOM = 400  # room for one repair turn (the reply is ~150 tokens)
MERGE_FLOOR = 1500
_BOUNDARY_RE = re.compile(r"includes?\s*:.*excludes?\s*:", re.IGNORECASE | re.DOTALL)
_NAME_FILLER = frozenset("and the of a an app issues issue problems problem related".split())


# ---------------------------------------------------------------------------
# Step 1: cluster profiles
# ---------------------------------------------------------------------------


def fallback_profile(summary: ClusterSummary) -> ClusterProfile:
    """Used when a profile call fails for good. Treated as ``specific`` so the coverage guard
    still protects a large cluster."""
    terms = ", ".join(summary.top_terms[:4]) or "unknown"
    return ClusterProfile(
        topic=clip_words(terms, 5)[:60] or "Unknown topic",
        kind="specific",
        issue=f"Profile unavailable; most distinctive terms: {terms}."[:300],
        owner_team="Unknown",
        mixed=True,
    )


def profile_message(
    summary: ClusterSummary,
    reviews_by_id: Mapping[str, CleanReview],
    *,
    reps: int,
    max_words: int,
) -> str:
    examples = "\n".join(
        wrap_untrusted(
            "review",
            clip_words(reviews_by_id[rid].text, max_words),
            idx=i,
            rating=reviews_by_id[rid].rating,
        )
        for i, rid in enumerate(summary.rep_ids[:reps])
    )
    terms = wrap_untrusted("top_terms", ", ".join(summary.top_terms))
    return (
        f'<cluster id="{summary.cluster}" size="{summary.size}" '
        f'share_of_reviews="{summary.share:.1%}" one_two_star_share="{summary.neg_share:.0%}">\n'
        f"{terms}\n<reviews>\n{examples}\n</reviews>\n</cluster>"
    )


@dataclass
class ProfileRun:
    profiles: dict[int, ClusterProfile]
    fallbacks: list[int] = field(default_factory=list)
    calls: int = 0


def profile_clusters(
    client: LLMClient,
    clustering: ClusteringResult,
    reviews_by_id: Mapping[str, CleanReview],
    settings: Settings,
    *,
    done: Mapping[int, ClusterProfile] | None = None,
    done_fallbacks: list[int] | None = None,
    on_profile: Callable[[int, ClusterProfile, bool], None] | None = None,
) -> ProfileRun:
    """Profile every cluster not in ``done``. ``on_profile`` is called after each one, so the
    caller can checkpoint it; a stage stopped by the daily cap resumes here (EC-CLU-09)."""
    a = settings.analysis
    run = ProfileRun(profiles=dict(done or {}), fallbacks=list(done_fallbacks or []))
    system = LLMClient.system_blocks(load_prompt("profile").text)

    for summary in clustering.clusters:
        if summary.cluster in run.profiles:
            continue
        messages, max_tokens = _fit_profile(system, summary, reviews_by_id, settings)
        is_fallback = False
        try:
            profile = _ask_profile(client, system, messages, max_tokens, a.request_token_budget)
            run.calls += 1
        except (LLMOutputError, LLMRefusalError) as exc:
            log.warning("profile: cluster %d failed (%s); using its terms", summary.cluster, exc)
            profile, is_fallback = fallback_profile(summary), True
            run.fallbacks.append(summary.cluster)
        run.profiles[summary.cluster] = profile
        if on_profile is not None:
            on_profile(summary.cluster, profile, is_fallback)
    return run


def _fit_profile(
    system: Any,
    summary: ClusterSummary,
    reviews_by_id: Mapping[str, CleanReview],
    settings: Settings,
) -> tuple[list[dict[str, Any]], int]:
    a = settings.analysis
    for reps in range(len(summary.rep_ids), -1, -1):
        messages = user(
            profile_message(summary, reviews_by_id, reps=reps, max_words=a.clustering.rep_max_words)
        )
        max_tokens = fit_max_tokens(
            system,
            messages,
            ClusterProfile,
            wanted=a.max_tokens.profile,
            budget=a.request_token_budget,
            floor=PROFILE_FLOOR,
            headroom=PROFILE_HEADROOM,
        )
        if max_tokens is not None:
            return messages, max_tokens
    raise RequestBudgetError(f"cluster {summary.cluster} profile does not fit the budget")


def _ask_profile(
    client: LLMClient, system: Any, messages: list[dict[str, Any]], max_tokens: int, budget: int
) -> ClusterProfile:
    ensure_fits(system, messages, ClusterProfile, max_tokens=max_tokens, budget=budget)
    try:
        return client.structured(
            stage="profile",
            output_model=ClusterProfile,
            system=system,
            messages=messages,
            max_tokens=max_tokens,
        ).output
    except LLMTruncatedError:
        # Reasoning used up the allowance: retry once with everything the budget leaves.
        room = budget - PROFILE_HEADROOM - input_tokens(system, messages, ClusterProfile)
        if room <= max_tokens:
            raise
        return client.structured(
            stage="profile",
            output_model=ClusterProfile,
            system=system,
            messages=messages,
            max_tokens=room,
        ).output


# ---------------------------------------------------------------------------
# Step 2: merge into themes
# ---------------------------------------------------------------------------


@dataclass
class MergeInputs:
    clustering: ClusteringResult
    profiles: Mapping[int, ClusterProfile]
    seeds: list[str]
    hint_themes: ThemeSet | None = None
    hint_kind: str = "previous_week_themes"  # or "current_themes" in the refinement round
    feedback: str | None = None
    reviews_by_id: Mapping[str, CleanReview] | None = None  # low-volume weeks only


@dataclass
class ThemeDiscovery:
    themes: ThemeSet
    cluster_map: dict[int, str]
    attempts: int
    errors: list[str] = field(default_factory=list)  # checks still failing after repair
    salvaged: list[str] = field(default_factory=list)  # what salvage() changed
    coverage_violations: list[int] = field(default_factory=list)

    def details(self) -> dict[str, Any]:
        return {
            "themes": [{"id": t.id, "name": t.name} for t in self.themes.themes],
            "cluster_map": {str(c): lab for c, lab in sorted(self.cluster_map.items())},
            "merge_attempts": self.attempts,
            "unresolved_check_errors": self.errors,
            "salvaged": self.salvaged,
            "coverage_violations": self.coverage_violations,
        }


def _hint_block(themes: ThemeSet | None, tag: str, detail: str) -> str:
    if themes is None:
        return f"<{tag}>none</{tag}>"
    lines = []
    for t in themes.themes:
        if detail == "names":
            lines.append(f"- {t.id} {t.name}")
        elif detail == "short":
            lines.append(f"- {t.id} {t.name}: {clip_words(t.description, 30)}")
        else:
            kw = f" (keywords: {', '.join(t.keywords)})" if t.keywords else ""
            lines.append(f"- {t.id} {t.name}: {t.description}{kw}")
    return wrap_untrusted(tag, "\n" + "\n".join(lines) + "\n")


def _cluster_block(summary: ClusterSummary, profile: ClusterProfile | None, *, terms: bool) -> str:
    lines = []
    if profile is not None:
        lines += [
            f"topic: {profile.topic}",
            f"issue: {profile.issue}",
            f"owner_team: {profile.owner_team}",
        ]
    if terms and summary.top_terms:
        lines.append(f"terms: {', '.join(summary.top_terms[:8])}")
    attrs: dict[str, str | int] = {
        "id": summary.cluster,
        "size": summary.size,
        "share": f"{summary.share:.1%}",
        "one_two_star": f"{summary.neg_share:.0%}",
    }
    if profile is not None:
        attrs |= {"kind": profile.kind, "mixed": str(profile.mixed).lower()}
    return wrap_untrusted("cluster", "\n" + "\n".join(lines) + "\n", **attrs)


def merge_message(inputs: MergeInputs, *, hint_detail: str, terms: bool, max_reviews: int) -> str:
    c = inputs.clustering
    seeds = "\n".join(f"- {s}" for s in inputs.seeds) or "none"
    parts = [
        f"<seed_taxonomy>\n{seeds}\n</seed_taxonomy>",
        _hint_block(inputs.hint_themes, inputs.hint_kind, hint_detail),
    ]
    if c.low_volume:
        # EC-CLU-01: too few reviews to cluster. Discovery reads them directly.
        assert inputs.reviews_by_id is not None
        summary = c.clusters[0]
        reviews = "\n".join(
            wrap_untrusted(
                "review",
                clip_words(inputs.reviews_by_id[rid].text, 60),
                idx=i,
                rating=inputs.reviews_by_id[rid].rating,
            )
            for i, rid in enumerate(summary.rep_ids[:max_reviews])
        )
        parts.append(
            f'<clusters total_reviews="{c.total}">\n'
            f"This week has only {c.total} reviews, so they were not clustered: there is one "
            f"cluster, id 0, holding all of them. Its reviews are listed below. Map cluster 0 "
            f"to the label that fits most of them.\n<reviews>\n{reviews}\n</reviews>\n</clusters>"
        )
    else:
        blocks = "\n".join(
            _cluster_block(s, inputs.profiles.get(s.cluster), terms=terms) for s in c.clusters
        )
        parts.append(f'<clusters total_reviews="{c.total}">\n{blocks}\n</clusters>')
    if inputs.feedback:
        parts.append(f"<refinement_feedback>\n{inputs.feedback}\n</refinement_feedback>")
    ids = ", ".join(str(s.cluster) for s in c.clusters)
    parts.append(f"Map every one of these clusters exactly once: {ids}.")
    return "\n".join(parts)


def _fit_merge(system: Any, inputs: MergeInputs, settings: Settings) -> tuple[str, int]:
    a = settings.analysis
    n_reviews = len(inputs.clustering.clusters[0].rep_ids) if inputs.clustering.low_volume else 0
    ladder = [("full", True), ("short", True), ("names", True), ("names", False)]
    for hint_detail, terms in ladder:
        for max_reviews in range(n_reviews, -1, -5) if n_reviews else [0]:
            content = merge_message(
                inputs, hint_detail=hint_detail, terms=terms, max_reviews=max_reviews
            )
            max_tokens = fit_max_tokens(
                system,
                user(content),
                ThemeSynthesis,
                wanted=a.max_tokens.merge,
                budget=a.request_token_budget,
                floor=MERGE_FLOOR,
            )
            if max_tokens is not None:
                return content, max_tokens
    raise RequestBudgetError("merge request does not fit the budget even at minimum detail")


def merge_themes(client: LLMClient, inputs: MergeInputs, settings: Settings) -> ThemeDiscovery:
    """One merge call plus at most one repair turn, then salvage if checks still fail."""
    a = settings.analysis
    system = LLMClient.system_blocks(load_prompt("themes").text)
    content, max_tokens = _fit_merge(system, inputs, settings)

    def check(syn: ThemeSynthesis) -> list[str]:
        return synthesis_errors(
            syn,
            clustering=inputs.clustering,
            profiles=inputs.profiles,
            max_themes=a.max_themes,
            big_share=a.big_cluster_share,
        )

    messages = user(content)
    synthesis: ThemeSynthesis | None = None
    errors: list[str] = []
    attempts = 0
    for attempt in (1, 2):
        attempts = attempt
        ensure_fits(
            system, messages, ThemeSynthesis, max_tokens=max_tokens, budget=a.request_token_budget
        )
        try:
            result = client.structured(
                stage="themes",
                output_model=ThemeSynthesis,
                system=system,
                messages=messages,
                max_tokens=max_tokens,
                checks=[check],
                repair_attempts=0,  # the repair turn is built here, so it can be re-fitted
            )
            synthesis, errors = result.output, []
            break
        except LLMTruncatedError:
            if attempt == 2:
                raise
            room = a.request_token_budget - input_tokens(system, messages, ThemeSynthesis)
            if room <= max_tokens:
                raise
            max_tokens = room
            continue
        except LLMOutputError as exc:
            errors = exc.errors
            if exc.last_output is not None:
                synthesis = exc.last_output
            if attempt == 2:
                break
            previous = (
                exc.last_output.model_dump_json() if exc.last_output is not None else "(invalid)"
            )
            messages = [
                *user(content),
                {"role": "assistant", "content": previous},
                *user(_repair_text(errors)),
            ]
            refit = fit_max_tokens(
                system,
                messages,
                ThemeSynthesis,
                wanted=a.max_tokens.merge,
                budget=a.request_token_budget,
                floor=MERGE_FLOOR // 2,
            )
            if refit is None:
                log.warning("themes: repair turn does not fit the budget; salvaging instead")
                break
            max_tokens = refit

    if synthesis is None:
        raise LLMOutputError("merge call returned no usable themes", stage="themes", errors=errors)
    if errors:
        log.warning("themes: merge checks still failing after repair: %s", errors)
    themes, mapping, notes = salvage(synthesis, inputs.clustering, a.max_themes)
    violations = coverage_violations(
        mapping, inputs.clustering, inputs.profiles, a.big_cluster_share
    )
    if violations:
        log.warning("themes: coverage guard still violated for clusters %s", violations)
    return ThemeDiscovery(
        themes=themes,
        cluster_map=mapping,
        attempts=attempts,
        errors=errors,
        salvaged=notes,
        coverage_violations=violations,
    )


def _repair_text(errors: list[str]) -> str:
    bullets = "\n".join(f"- {e}" for e in errors)
    return (
        "Your previous reply did not pass validation:\n"
        f"{bullets}\n\n"
        "Reply again with the complete corrected JSON: all themes and the full cluster map. "
        "Fix every error above and change nothing else."
    )


# ---------------------------------------------------------------------------
# Code checks
# ---------------------------------------------------------------------------


def _name_tokens(name: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", name.casefold())) - _NAME_FILLER


def near_duplicate(a: str, b: str) -> bool:
    """Same issue under two names ("Withdrawal delays" vs "Withdrawal delay issues")."""
    ta, tb = _name_tokens(a), _name_tokens(b)
    if ta and tb and len(ta & tb) / len(ta | tb) >= 0.6:
        return True
    return SequenceMatcher(None, a.casefold().strip(), b.casefold().strip()).ratio() >= 0.85


def coverage_violations(
    mapping: Mapping[int, str],
    clustering: ClusteringResult,
    profiles: Mapping[int, ClusterProfile],
    big_share: float,
) -> list[int]:
    """Large ``specific`` clusters mapped to ``OTHER`` (EC-CLU-03)."""
    out = []
    for s in clustering.clusters:
        profile = profiles.get(s.cluster)
        if profile is None or profile.kind != "specific" or s.share < big_share:
            continue
        if mapping.get(s.cluster) == OTHER_THEME_ID:
            out.append(s.cluster)
    return out


def synthesis_errors(
    syn: ThemeSynthesis,
    *,
    clustering: ClusteringResult,
    profiles: Mapping[int, ClusterProfile],
    max_themes: int,
    big_share: float,
) -> list[str]:
    errors: list[str] = []
    if len(syn.themes) > max_themes:
        errors.append(
            f"return at most {max_themes} themes, got {len(syn.themes)}: merge the closest "
            "ones or drop the smallest"
        )
    errors += theme_set_errors(syn.themes)
    for i, t in enumerate(syn.themes):
        for other in syn.themes[i + 1 :]:
            if t.name.casefold() != other.name.casefold() and near_duplicate(t.name, other.name):
                errors.append(
                    f"themes {t.id} '{t.name}' and {other.id} '{other.name}' look like the same "
                    "issue: merge them or make them clearly distinct"
                )
        if not _BOUNDARY_RE.search(t.description):
            errors.append(f"theme {t.id} description must end with 'Includes: ... Excludes: ...'")

    expected = [s.cluster for s in clustering.clusters]
    seen = [item.cluster for item in syn.cluster_map]
    missing = sorted(set(expected) - set(seen))
    extra = sorted(set(seen) - set(expected))
    dupes = sorted({c for c in seen if seen.count(c) > 1})
    if missing:
        errors.append(f"cluster_map is missing clusters {missing}; map every cluster once")
    if dupes:
        errors.append(f"cluster_map lists clusters {dupes} more than once; map each exactly once")
    if extra:
        errors.append(f"cluster_map has unknown clusters {extra}; valid clusters are {expected}")
    allowed = {t.id for t in syn.themes} | set(RESERVED_LABELS)
    bad = sorted({f"{i.cluster}->{i.label}" for i in syn.cluster_map if i.label not in allowed})
    if bad:
        errors.append(f"cluster_map uses unknown labels {bad}; use {sorted(allowed)}")

    shares = clustering.shares()
    for c in coverage_violations(syn.mapping(), clustering, profiles, big_share):
        profile = profiles[c]
        errors.append(
            f"cluster {c} ('{profile.topic}', {shares[c]:.1%} of reviews) is a large specific "
            f"cluster and must not map to OTHER: map it to the theme that covers it, or add a "
            f"theme for it (replace the weakest theme if you already have {max_themes})"
        )
    return errors


def salvage(
    syn: ThemeSynthesis, clustering: ClusteringResult, max_themes: int
) -> tuple[ThemeSet, dict[int, str], list[str]]:
    """Make a usable theme set and cluster map from a reply that still fails checks.

    Duplicate or reserved themes are dropped, unknown map entries ignored, unmapped clusters
    and unknown labels go to ``OTHER`` (EC-CLU-06), and above ``max_themes`` only the themes
    covering the most reviews are kept (EC-THM-01). Per-review classification then corrects
    individual reviews.
    """
    notes: list[str] = []
    kept: list[Theme] = []
    alias: dict[str, str] = {}
    for t in syn.themes:
        name = t.name.strip().casefold()
        same_name = next((k for k in kept if k.name.strip().casefold() == name), None)
        if name in {"other", "generic"}:
            notes.append(f"dropped reserved theme name '{t.name}'")
            alias[t.id] = OTHER_THEME_ID if name == "other" else GENERIC_THEME_ID
        elif any(k.id == t.id for k in kept):
            notes.append(f"dropped duplicate theme id {t.id} ('{t.name}')")
        elif same_name is not None:
            notes.append(f"merged duplicate theme name '{t.name}' into {same_name.id}")
            alias[t.id] = same_name.id
        else:
            kept.append(t)

    valid_ids = {s.cluster for s in clustering.clusters}
    mapping: dict[int, str] = {}
    for item in syn.cluster_map:
        if item.cluster not in valid_ids or item.cluster in mapping:
            continue
        mapping[item.cluster] = alias.get(item.label, item.label)
    allowed = {t.id for t in kept} | set(RESERVED_LABELS)
    for c in sorted(valid_ids):
        if c not in mapping:
            notes.append(f"cluster {c} was unmapped; mapped to OTHER")
            mapping[c] = OTHER_THEME_ID
        elif mapping[c] not in allowed:
            notes.append(f"cluster {c} had unknown label {mapping[c]}; mapped to OTHER")
            mapping[c] = OTHER_THEME_ID

    if len(kept) > max_themes:
        shares = clustering.shares()
        weight = {t.id: sum(shares[c] for c, lab in mapping.items() if lab == t.id) for t in kept}
        ranked = sorted(kept, key=lambda t: (-weight[t.id], t.id))
        dropped = ranked[max_themes:]
        kept = [t for t in kept if t not in dropped]
        gone = {t.id for t in dropped}
        for c, lab in mapping.items():
            if lab in gone:
                mapping[c] = OTHER_THEME_ID
        notes.append(
            f"kept the {max_themes} themes covering most reviews; dropped "
            f"{[t.id for t in dropped]} and remapped their clusters to OTHER"
        )

    if not kept:
        raise LLMOutputError("merge call returned no usable themes", stage="themes")
    return ThemeSet(themes=kept), mapping, notes


def profiles_to_json(profiles: Mapping[int, ClusterProfile]) -> dict[str, Any]:
    return {str(c): p.model_dump() for c, p in sorted(profiles.items())}


def profiles_from_json(data: Mapping[str, Any]) -> dict[int, ClusterProfile]:
    return {int(c): ClusterProfile.model_validate(p) for c, p in data.items()}


def dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=str)
