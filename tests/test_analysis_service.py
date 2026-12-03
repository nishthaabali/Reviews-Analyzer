"""Phase 4 stages end to end on the store: discovery, labelling, refinement, resume, budget."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pulse.analysis.service import (
    PROFILES_KEY,
    classify_stage,
    label_stats,
    themes_stage,
)
from pulse.ingest import RawCache
from pulse.llm import LLMTransientError
from pulse.llm.client import GroqBackend
from pulse.main import app
from pulse.models import RawReview, ReviewLabel, Stage, Theme, ThemeSet
from pulse.store import PulseStore
from tests.analysis_fakes import (
    REVIEW_RE,
    THEME_NAMES,
    WEEK,
    FakeGroq,
    daily_cap,
    default_classify,
    default_merge,
    fake_embedder,
    first_user,
    make_client,
    make_reviews,
    seed_store,
    settings_for,
    system_text,
    theme,
    topic_of,
)
from tests.conftest import REPO_CONFIG


@pytest.fixture
def env(tmp_path: Path):
    """``env(reviews=None, **analysis_overrides) -> (settings, seeded store)``."""
    stores: list[PulseStore] = []

    def build(reviews=None, **analysis):
        settings = settings_for(tmp_path, **analysis)
        store = PulseStore(settings.storage.db_path)
        stores.append(store)
        seed_store(store, reviews if reviews is not None else make_reviews(30))
        return settings, store

    yield build
    for s in stores:
        s.close()


def discover(settings, store, fake, **kw):
    return themes_stage(
        settings,
        store,
        WEEK,
        client_factory=lambda: make_client(fake),
        embedder=fake_embedder,
        **kw,
    )


def label(settings, store, fake, **kw):
    return classify_stage(settings, store, WEEK, client_factory=lambda: make_client(fake), **kw)


def both(settings, store, fake):
    return discover(settings, store, fake), label(settings, store, fake)


def no_llm():
    raise AssertionError("a skipped stage must not create an LLM client")


# ---------------------------------------------------------------------------
# Happy path, skip and force
# ---------------------------------------------------------------------------


def test_discovery_and_labelling_end_to_end(env) -> None:
    settings, store = env()
    fake = FakeGroq()
    themed, classified = both(settings, store, fake)

    themes = store.load_themes(WEEK)
    assert themes is not None and len(themes.themes) == 5
    assert all("Includes:" in t.description and "Excludes:" in t.description for t in themes.themes)
    assert len(store.load_clusters(WEEK)) == 180 and not store.unlabeled_review_ids(WEEK)
    assert set(themed.details["cluster_map"].values()) <= themes.ids() | {"GENERIC"}
    assert fake.count("ClusterProfile") == 12 and fake.count("ThemeSynthesis") == 1

    diag = classified.details["diagnostics"]
    assert diag["other_share"] == 0 and diag["generic_share"] == pytest.approx(30 / 180, abs=1e-3)
    assert diag["cluster_agreement"] == 1.0 and diag["fallback_labels"] == 0
    assert classified.details["refinement"] == {"merge_rounds": 0, "pruned": True}
    assert (
        classified.details["usage"]["calls"] == fake.count("ClassificationRows") == 4
    )  # 180 reviews, batches of 50
    assert classified.details["usage"]["cache_read_ratio"] > 0

    with Path(classified.details["spotcheck"]["path"]).open(encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 30 and {r["label"] for r in rows} == themes.ids() | {"GENERIC"}
    assert Path(classified.details["spotcheck"]["path"]).parent.name == "runs"


def test_rerun_skips_both_stages_and_force_rediscovery_invalidates_labels(env) -> None:
    settings, store = env()
    fake = FakeGroq()
    both(settings, store, fake)

    again_t = themes_stage(settings, store, WEEK, client_factory=no_llm, embedder=fake_embedder)
    again_c = classify_stage(settings, store, WEEK, client_factory=no_llm)
    assert again_t.skipped and again_c.skipped

    forced = FakeGroq()
    discover(settings, store, forced, force=True)
    assert forced.count("ClusterProfile") == 12  # --force re-profiles
    assert not store.is_complete(WEEK, Stage.CLASSIFIED)
    assert len(store.unlabeled_review_ids(WEEK)) == 180  # labels were invalidated
    assert not label(settings, store, forced).skipped


def test_forced_classification_relabels_everything(env) -> None:
    settings, store = env()
    both(settings, store, FakeGroq())
    fake = FakeGroq()
    out = label(settings, store, fake, force=True)
    assert not out.skipped and fake.count("ClassificationRows") == 4
    assert fake.count("ThemeSynthesis") == 0 and fake.count("ClusterProfile") == 0


# ---------------------------------------------------------------------------
# Resume after Groq's daily cap
# ---------------------------------------------------------------------------


def test_daily_cap_mid_classification_resumes_without_repeating_work(env) -> None:
    settings, store = env()
    capped = FakeGroq(hooks={"ClassificationRows": lambda b, n: daily_cap() if n == 3 else None})
    discover(settings, store, capped)
    with pytest.raises(LLMTransientError, match="Resume later"):
        label(settings, store, capped)
    assert len(store.load_labels(WEEK)) == 100  # two batches of 50 were saved
    assert store.is_complete(WEEK, Stage.THEMED) and not store.is_complete(WEEK, Stage.CLASSIFIED)
    assert "Resume later" in store.get_run(WEEK).error

    resumed = FakeGroq()
    out = label(settings, store, resumed)
    assert resumed.count("ClusterProfile") == 0 and resumed.count("ThemeSynthesis") == 0
    sent = sum(
        len(REVIEW_RE.findall(first_user(b))) for b in resumed.requests("ClassificationRows")
    )
    assert sent == 80 and not store.unlabeled_review_ids(WEEK)
    assert out.details["classify"]["resumed_with_labels"] == 100


def test_daily_cap_during_profiling_resumes_with_only_missing_profiles(env) -> None:
    settings, store = env()
    capped = FakeGroq(hooks={"ClusterProfile": lambda b, n: daily_cap() if n == 4 else None})
    with pytest.raises(LLMTransientError):
        discover(settings, store, capped)
    assert len(store.load_checkpoint(WEEK, PROFILES_KEY)["profiles"]) == 3

    resumed = FakeGroq()
    out = discover(settings, store, resumed)
    assert resumed.count("ClusterProfile") == 9 and out.details["profiles_from_checkpoint"] == 3


# ---------------------------------------------------------------------------
# Refinement
# ---------------------------------------------------------------------------


def test_high_other_share_triggers_exactly_one_merge_round(env) -> None:
    # big_cluster_share=0.5 switches the coverage guard off, so OTHER alone drives this.
    settings, store = env(big_cluster_share=0.5)
    merge = lambda content, n: default_merge(  # noqa: E731
        content, exclude=("trading", "charges") if n == 1 else ()
    )
    fake = FakeGroq(merge=merge)
    discover(settings, store, fake)
    before = fake.count("ClassificationRows")
    out = label(settings, store, fake)

    assert fake.count("ThemeSynthesis") == 2  # discovery + exactly one refinement merge
    refine_req = fake.requests("ThemeSynthesis")[1]
    content = first_user(refine_req)
    assert "<refinement_feedback>" in content and "<current_themes>" in content
    assert "ended up in OTHER" in content
    relabelled = [
        m
        for b in fake.requests("ClassificationRows")[before + 4 :]
        for m in REVIEW_RE.findall(first_user(b))
    ]
    assert len(relabelled) == 60  # only the reviews that were OTHER
    assert {topic_of(m[2]) for m in relabelled} == {"trading", "charges"}
    assert out.details["diagnostics"]["other_share"] == 0
    assert out.details["refinement"]["merge_rounds"] == 1
    themed = store.stage_details(WEEK, Stage.THEMED)
    assert "OTHER" not in themed["cluster_map"].values() and themed["refinement"]


def test_refinement_stops_after_one_round_and_warns(env) -> None:
    settings, store = env(big_cluster_share=0.5)
    fake = FakeGroq(merge=lambda c, n: default_merge(c, exclude=("trading", "charges")))
    discover(settings, store, fake)
    out = label(settings, store, fake)
    assert fake.count("ThemeSynthesis") == 2
    assert out.details["diagnostics"]["other_share"] == pytest.approx(60 / 180, abs=1e-3)
    assert any("above other_share_warn" in w for w in out.details["warnings"])


def test_coverage_violation_alone_triggers_refinement(env) -> None:
    settings, store = env()
    fake = FakeGroq(merge=lambda c, n: default_merge(c, exclude=("trading",) if n <= 2 else ()))
    discover(settings, store, fake)
    assert store.stage_details(WEEK, Stage.THEMED)["coverage_violations"]
    out = label(settings, store, fake)
    assert fake.count("ThemeSynthesis") == 3  # merge + repair, then one refinement merge
    assert out.details["refinement"]["merge_rounds"] == 1
    assert not out.details["warnings"]


def test_tiny_theme_is_pruned_and_its_reviews_relabelled(env) -> None:
    reviews = make_reviews(
        {"trading": 30, "performance": 30, "support": 30, "charges": 30, "praise": 30}
    )
    settings, store = env(reviews)
    tagged: list[str] = []

    def classify_hook(body, n):
        if n != 1:
            return None
        out = default_classify(system_text(body), first_user(body))
        for item in out["items"][:2]:  # two reviews land in the filler theme T5
            item["theme_id"] = "T5"
            tagged.append(REVIEW_RE.findall(first_user(body))[item["idx"]][2])
        return out

    fake = FakeGroq(
        merge=lambda c, n: default_merge(c, extra=1), hooks={"ClassificationRows": classify_hook}
    )
    discover(settings, store, fake)
    assert "T5" in store.load_themes(WEEK).ids()
    out = label(settings, store, fake)
    assert "T5" not in store.load_themes(WEEK).ids()
    events = out.details["refinement"]["events"]
    assert events[-1]["kind"] == "prune" and events[-1]["relabelled"] == 2
    labels = {lab.theme_id for lab in store.load_labels(WEEK)}
    assert "T5" not in labels and not store.unlabeled_review_ids(WEEK)
    assert "T5" not in store.stage_details(WEEK, Stage.THEMED)["cluster_map"].values()


# ---------------------------------------------------------------------------
# Labels, GENERIC and stale-label safety
# ---------------------------------------------------------------------------


def test_generic_is_not_part_of_the_other_share_or_the_theme_rows(env) -> None:
    settings, store = env()
    both(settings, store, FakeGroq())
    themes = store.load_themes(WEEK)
    assert "GENERIC" not in themes.ids()
    rid = [lab.review_id for lab in store.load_labels(WEEK)]
    labels = [ReviewLabel(review_id=r, theme_id="GENERIC", sentiment="positive") for r in rid[:9]]
    labels += [ReviewLabel(review_id=r, theme_id="OTHER", sentiment="negative") for r in rid[9:10]]
    stats = label_stats(labels, themes, {}, {})
    assert stats["other_share"] == 0.1 and stats["generic_share"] == 0.9
    assert stats["other_share_of_topical"] == 1.0


def test_labels_for_a_theme_that_no_longer_exists_are_relabelled(env) -> None:
    settings, store = env()
    discover(settings, store, FakeGroq())
    one = store.load_reviews(WEEK)[0].review_id
    store.save_labels(WEEK, [ReviewLabel(review_id=one, theme_id="T9", sentiment="neutral")])
    label(settings, store, FakeGroq())
    assert next(lab for lab in store.load_labels(WEEK) if lab.review_id == one).theme_id != "T9"


def test_previous_week_themes_feed_the_next_week(env) -> None:
    settings, store = env()
    previous = ThemeSet(themes=[Theme(**theme("T1", THEME_NAMES["support"]))])
    store.ensure_run("2026-W47", 10)
    store.save_themes("2026-W47", previous)
    fake = FakeGroq()
    out = discover(settings, store, fake)
    assert out.details["previous_week"] == "2026-W47"
    assert "<previous_week_themes>" in first_user(fake.requests("ThemeSynthesis")[0])


# ---------------------------------------------------------------------------
# Budget and low-volume weeks
# ---------------------------------------------------------------------------


def test_every_request_for_w48_sized_input_fits_the_budget(env) -> None:
    """1,146 reviews at the W48 maximum length (107 words): the worst case for sizing."""
    reviews = make_reviews(191, long_words=107)
    settings, store = env(reviews)
    fake = FakeGroq()
    both(settings, store, fake)
    budget = settings.analysis.request_token_budget
    assert fake.bodies and not store.unlabeled_review_ids(WEEK)
    worst = max(GroqBackend._estimate_tokens(b) for b in fake.bodies)
    assert worst <= budget, worst


def test_low_volume_week_skips_clustering_and_reads_reviews_directly(env) -> None:
    reviews = make_reviews({"charges": 10, "withdraw": 10}, long_words=107)
    settings, store = env(reviews)
    fake = FakeGroq()
    themed, classified = both(settings, store, fake)
    assert themed.details["clustering"]["method"] == "single"
    assert fake.count("ClusterProfile") == 0 and fake.count("ThemeSynthesis") == 1
    assert first_user(fake.requests("ThemeSynthesis")[0]).count("<review idx=") == 20
    assert not store.unlabeled_review_ids(WEEK)
    assert max(GroqBackend._estimate_tokens(b) for b in fake.bodies) <= 7500


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_themes_classify_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    raw = [
        RawReview(**r.model_dump(exclude={"run_week", "pii_redacted", "word_count"}))
        for r in make_reviews(30)
    ]
    RawCache(tmp_path / "data" / "raw").save(WEEK, raw, {"fetched_at": "t"})
    fake = FakeGroq()
    monkeypatch.setattr(
        "pulse.analysis.service.default_client_factory", lambda s: lambda: make_client(fake)
    )
    monkeypatch.setattr("pulse.analysis.cluster.fastembed_embedder", lambda *a: fake_embedder)

    def invoke(*args: str) -> dict:
        result = CliRunner().invoke(app, ["--config", str(cfg), *args])
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    themed = invoke("themes", "--week", WEEK)
    assert themed["stage"] == "themed" and not themed["skipped"]
    assert 1 <= len(themed["themes"]) <= 5 and themed["clustering"]["method"] == "embeddings"
    labelled = invoke("classify", "--week", WEEK)
    assert labelled["stage"] == "classified" and labelled["other_share"] == 0
    assert invoke("classify", "--week", WEEK)["skipped"]
    status = invoke("status", "--week", WEEK)
    assert (
        status["next_stage"] == "written" and status["reviews_labeled"] == status["reviews_stored"]
    )
    assert status["classification"]["cluster_agreement"] == 1.0


def test_cli_reports_a_daily_cap_stop_with_a_resume_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    raw = [
        RawReview(**r.model_dump(exclude={"run_week", "pii_redacted", "word_count"}))
        for r in make_reviews(30)
    ]
    RawCache(tmp_path / "data" / "raw").save(WEEK, raw, {"fetched_at": "t"})
    fake = FakeGroq(hooks={"ClusterProfile": lambda b, n: daily_cap()})
    monkeypatch.setattr(
        "pulse.analysis.service.default_client_factory", lambda s: lambda: make_client(fake)
    )
    monkeypatch.setattr("pulse.analysis.cluster.fastembed_embedder", lambda *a: fake_embedder)
    result = CliRunner().invoke(app, ["--config", str(cfg), "themes", "--week", WEEK])
    assert result.exit_code == 1
    assert "Re-run the same command later to resume" in result.stderr
