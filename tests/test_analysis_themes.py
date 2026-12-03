"""Phase 4 discovery: cluster profiles, merge into <= 5 themes, code checks (offline)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulse.analysis.cluster import cluster_reviews
from pulse.analysis.themes import (
    MergeInputs,
    coverage_violations,
    merge_themes,
    near_duplicate,
    profile_clusters,
    salvage,
    synthesis_errors,
)
from pulse.llm import LLMOutputError
from pulse.models import ClusterProfile, Theme, ThemeSet, ThemeSynthesis
from tests.analysis_fakes import (
    WEEK,
    FakeGroq,
    default_merge,
    fake_embedder,
    first_user,
    make_client,
    make_reviews,
    settings_for,
    theme,
)


@pytest.fixture
def world(tmp_path: Path):
    settings = settings_for(tmp_path)
    reviews = make_reviews(30)
    clustering = cluster_reviews(
        reviews, settings.analysis.clustering, run_week=WEEK, embedder=fake_embedder
    )
    return settings, reviews, clustering


def profiles_for(clustering, reviews, settings, fake=None):
    fake = fake or FakeGroq()
    by_id = {r.review_id: r for r in reviews}
    run = profile_clusters(make_client(fake), clustering, by_id, settings)
    return run, fake


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------


def test_one_small_profile_call_per_cluster_with_examples_and_terms(world) -> None:
    settings, reviews, clustering = world
    run, fake = profiles_for(clustering, reviews, settings)
    assert fake.count("ClusterProfile") == clustering.k == len(run.profiles)
    assert run.fallbacks == []
    body = fake.requests("ClusterProfile")[0]
    content = first_user(body)
    assert content.count("<review idx=") == 8 and "<top_terms>" in content
    assert body["reasoning_effort"] == "low"
    kinds = {p.kind for p in run.profiles.values()}
    assert kinds == {"specific", "generic"}


def test_invalid_profile_kind_gets_a_repair_turn(world) -> None:
    settings, reviews, clustering = world
    bad = {"topic": "x y", "kind": "angry", "issue": "Users rant.", "owner_team": "-", "mixed": 0}
    fake = FakeGroq(hooks={"ClusterProfile": lambda body, n: bad if n == 1 else None})
    run, fake = profiles_for(clustering, reviews, settings, fake)
    assert fake.count("ClusterProfile") == clustering.k + 1  # one repair turn
    repair = fake.requests("ClusterProfile")[1]["messages"][-1]["content"]
    assert "kind" in repair and run.fallbacks == []


def test_profile_that_stays_invalid_falls_back_to_terms_as_specific(world) -> None:
    settings, reviews, clustering = world
    bad = {"topic": "x", "kind": "angry", "issue": "?", "owner_team": "-", "mixed": False}
    fake = FakeGroq(hooks={"ClusterProfile": lambda body, n: bad if n <= 2 else None})
    run, _ = profiles_for(clustering, reviews, settings, fake)
    assert run.fallbacks == [0]
    assert run.profiles[0].kind == "specific"  # the coverage guard still protects it


def test_profiles_resume_from_done_and_report_each_one(world) -> None:
    settings, reviews, clustering = world
    first, _ = profiles_for(clustering, reviews, settings)
    done = {c: p for c, p in first.profiles.items() if c < 5}
    seen = []
    fake = FakeGroq()
    run = profile_clusters(
        make_client(fake),
        clustering,
        {r.review_id: r for r in reviews},
        settings,
        done=done,
        on_profile=lambda c, p, fb: seen.append(c),
    )
    assert fake.count("ClusterProfile") == clustering.k - 5
    assert seen == list(range(5, clustering.k)) and len(run.profiles) == clustering.k


# ---------------------------------------------------------------------------
# Merge
# ---------------------------------------------------------------------------


def merge(world, fake, **inputs):
    settings, reviews, clustering = world
    run, _ = profiles_for(clustering, reviews, settings)
    args = {"clustering": clustering, "profiles": run.profiles, "seeds": ["IPO", "KYC"]}
    return merge_themes(make_client(fake), MergeInputs(**(args | inputs)), settings), run


def test_valid_merge_maps_every_cluster_and_praise_to_generic(world) -> None:
    fake = FakeGroq()
    discovery, profiles = merge(world, fake)
    _, _, clustering = world
    assert fake.count("ThemeSynthesis") == 1 and discovery.attempts == 1
    assert len(discovery.themes.themes) == 5 and not discovery.errors
    assert set(discovery.cluster_map) == {c.cluster for c in clustering.clusters}
    for c, profile in profiles.profiles.items():
        if profile.kind == "generic":
            assert discovery.cluster_map[c] == "GENERIC"
    body = fake.requests("ThemeSynthesis")[0]
    assert body["reasoning_effort"] == "medium"
    content = first_user(body)
    assert "<seed_taxonomy>" in content and "- IPO" in content
    assert "<previous_week_themes>none</previous_week_themes>" in content


def test_previous_week_themes_are_passed_as_hints(world) -> None:
    previous = ThemeSet(themes=[Theme(**theme("T1", "Charges & brokerage"))])
    fake = FakeGroq()
    merge(world, fake, hint_themes=previous)
    content = first_user(fake.requests("ThemeSynthesis")[0])
    assert "<previous_week_themes>" in content and "T1 Charges &amp; brokerage" in content


def test_more_than_five_themes_is_repaired_then_salvaged_to_the_biggest_five(world) -> None:
    fake = FakeGroq(merge=lambda content, n: default_merge(content, extra=2))
    discovery, _ = merge(world, fake)
    assert fake.count("ThemeSynthesis") == 2  # original + one repair turn
    repair = fake.requests("ThemeSynthesis")[1]["messages"][-1]["content"]
    assert "at most 5 themes, got 7" in repair
    assert len(discovery.themes.themes) == 5
    assert all("Filler" not in t.name for t in discovery.themes.themes)  # unmapped -> dropped
    assert any("kept the 5 themes" in note for note in discovery.salvaged)


def test_coverage_guard_triggers_a_repair_turn_naming_the_cluster(world) -> None:
    def merge_reply(content: str, n: int) -> dict:
        # First answer leaves trading tools out (sends its clusters to OTHER), as seen live.
        return default_merge(content, exclude=("trading",) if n == 1 else ())

    fake = FakeGroq(merge=merge_reply)
    discovery, _ = merge(world, fake)
    repair = fake.requests("ThemeSynthesis")[1]["messages"][-1]["content"]
    assert "is a large specific cluster and must not map to OTHER" in repair
    assert "Trading tools" in repair
    assert discovery.coverage_violations == [] and "OTHER" not in discovery.cluster_map.values()


def test_coverage_violation_that_survives_repair_is_reported(world) -> None:
    fake = FakeGroq(merge=lambda content, n: default_merge(content, exclude=("trading",)))
    discovery, _ = merge(world, fake)
    assert discovery.coverage_violations  # the refinement round picks this up
    assert any("must not map to OTHER" in e for e in discovery.errors)


def test_merge_with_no_usable_json_raises(world) -> None:
    fake = FakeGroq(hooks={"ThemeSynthesis": lambda body, n: "not json"})
    with pytest.raises(LLMOutputError):
        merge(world, fake)


# ---------------------------------------------------------------------------
# Code checks and salvage (pure)
# ---------------------------------------------------------------------------


def _syn(themes, mapping) -> ThemeSynthesis:
    return ThemeSynthesis.model_validate(
        {"themes": themes, "cluster_map": [{"cluster": c, "label": lab} for c, lab in mapping]}
    )


def _checks(world, syn, profiles=None):
    settings, _, clustering = world
    return synthesis_errors(
        syn,
        clustering=clustering,
        profiles=profiles or {},
        max_themes=5,
        big_share=settings.analysis.big_cluster_share,
    )


def test_checks_flag_missing_duplicate_unknown_clusters_and_labels(world) -> None:
    _, _, clustering = world
    ids = [c.cluster for c in clustering.clusters]
    mapping = [(c, "T1") for c in ids[2:]] + [(ids[2], "T1"), (99, "T1"), (ids[0], "T7")]
    errors = _checks(world, _syn([theme("T1", "Charges")], mapping))
    text = "\n".join(errors)
    assert f"missing clusters [{ids[1]}]" in text
    assert f"lists clusters [{ids[2]}] more than once" in text
    assert "unknown clusters [99]" in text
    assert "unknown labels" in text and "T7" in text


def test_checks_flag_near_duplicate_names_reserved_names_and_missing_boundaries(world) -> None:
    _, _, clustering = world
    mapping = [(c.cluster, "T1") for c in clustering.clusters]
    no_boundary = {**theme("T3", "Customer support"), "description": "Support is slow to reply."}
    themes = [
        theme("T1", "Withdrawal delays"),
        theme("T2", "Withdrawal delay issues"),
        no_boundary,
        theme("T4", "Generic"),
    ]
    text = "\n".join(_checks(world, _syn(themes, mapping)))
    assert "look like the same issue" in text
    assert "T3 description must end with 'Includes" in text
    assert "'Other' or 'Generic' theme" in text


def test_near_duplicate_detection() -> None:
    assert near_duplicate("Withdrawal delays", "Withdrawal delay issues")
    assert near_duplicate("App crashes", "App crashes!")
    assert not near_duplicate("Withdrawal delays", "Brokerage charges")
    assert not near_duplicate("Trading tools & orders", "App performance")


def test_coverage_guard_only_applies_to_large_specific_clusters(world) -> None:
    settings, _, clustering = world
    big = clustering.clusters[0]
    specific = ClusterProfile(
        topic="Charts", kind="specific", issue="Charts break.", owner_team="T", mixed=False
    )
    generic = specific.model_copy(update={"kind": "generic"})
    mapping = {c.cluster: "OTHER" for c in clustering.clusters}
    share = settings.analysis.big_cluster_share
    assert coverage_violations(mapping, clustering, {big.cluster: specific}, share) == [big.cluster]
    assert coverage_violations(mapping, clustering, {big.cluster: generic}, share) == []
    assert coverage_violations(mapping, clustering, {big.cluster: specific}, 0.9) == []


def test_salvage_maps_unmapped_and_unknown_to_other_and_merges_duplicate_names(world) -> None:
    _, _, clustering = world
    ids = [c.cluster for c in clustering.clusters]
    syn = _syn(
        [theme("T1", "Charges"), theme("T2", "charges"), theme("T3", "Other")],
        [(ids[0], "T2"), (ids[1], "T9"), (ids[2], "T3"), (ids[3], "T1")],
    )
    themes, mapping, notes = salvage(syn, clustering, 5)
    assert [t.id for t in themes.themes] == ["T1"]
    assert mapping[ids[0]] == "T1"  # duplicate name merged into the first
    assert mapping[ids[1]] == "OTHER" and mapping[ids[2]] == "OTHER"
    assert all(mapping[c] == "OTHER" for c in ids[4:])
    assert set(mapping) == set(ids) and notes


def test_theme_set_rejects_reserved_names() -> None:
    for name in ("Other", "generic"):
        with pytest.raises(ValueError):
            ThemeSet(themes=[Theme(**theme("T1", name))])
