"""Cheaper classification: label reuse across weeks, compact rows and bigger batches."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulse.analysis.classify import classify_system, pack_batches, parse_row
from pulse.analysis.service import classify_stage, themes_stage
from pulse.models import Theme, ThemeSet
from pulse.store import PulseStore
from tests.analysis_fakes import (
    REVIEW_RE,
    THEME_NAMES,
    FakeGroq,
    default_merge,
    fake_embedder,
    first_user,
    make_client,
    make_reviews,
    seed_store,
    settings_for,
    theme,
)

W47, W48 = "2026-W47", "2026-W48"


@pytest.fixture
def store(tmp_path: Path):
    with PulseStore(tmp_path / "p.db") as s:
        yield s


def run(settings, store, week, reviews, fake, *, force_classify=False):
    seed_store(store, reviews, week)
    factory = lambda: make_client(fake)  # noqa: E731
    themes_stage(settings, store, week, client_factory=factory, embedder=fake_embedder)
    return classify_stage(settings, store, week, client_factory=factory, force=force_classify)


def sent(fake: FakeGroq) -> list[tuple[str, str, str]]:
    return [
        m for b in fake.requests("ClassificationRows") for m in REVIEW_RE.findall(first_user(b))
    ]


def two_weeks(prev_week_reviews=None):
    """Last week: 180 reviews. This week: the same 180 (same ids) plus 30 new ones."""
    old = prev_week_reviews or make_reviews(30, run_week=W47)
    this = make_reviews(30, run_week=W48) + make_reviews({"support": 30}, run_week=W48, start=500)
    return old, this


# ---------------------------------------------------------------------------
# Label reuse
# ---------------------------------------------------------------------------


def test_only_new_reviews_go_to_the_llm_when_themes_are_unchanged(tmp_path, store) -> None:
    settings = settings_for(tmp_path)
    old, this = two_weeks()
    run(settings, store, W47, old, FakeGroq())
    fake = FakeGroq()
    out = run(settings, store, W48, this, fake)

    assert out.details["carried_over"] == {
        "previous_week": W47,
        "carried": 180,
        "not_carried": {},
    }
    assert len(sent(fake)) == 30  # only the new reviews
    assert not store.unlabeled_review_ids(W48)
    prev = {lab.review_id: lab for lab in store.load_labels(W47)}
    for lab in store.load_labels(W48):
        if lab.review_id in prev:
            assert lab == prev[lab.review_id]


def test_edited_review_text_is_relabelled(tmp_path, store) -> None:
    settings = settings_for(tmp_path)
    old, this = two_weeks()
    run(settings, store, W47, old, FakeGroq())
    this[0] = this[0].model_copy(update={"text": this[0].text + " edited later"})
    fake = FakeGroq()
    out = run(settings, store, W48, this, fake)
    assert out.details["carried_over"]["not_carried"] == {"text_edited": 1}
    assert len(sent(fake)) == 31


def test_renamed_theme_and_other_are_relabelled_when_themes_change(tmp_path, store) -> None:
    # Last week had no charges theme (its reviews were OTHER, refinement off).
    settings = settings_for(tmp_path, big_cluster_share=0.5, refine_rounds=0)
    old, this = two_weeks()
    run(
        settings,
        store,
        W47,
        old,
        FakeGroq(merge=lambda c, n: default_merge(c, exclude=("charges",))),
    )
    assert {lab.theme_id for lab in store.load_labels(W47)} >= {"OTHER"}

    renamed = THEME_NAMES["support"]

    def merge(content: str, n: int) -> dict:
        out = default_merge(content)  # adds a charges theme this week
        for t in out["themes"]:
            if t["name"] == renamed:
                t["name"] = "Support responsiveness"
        return out

    fake = FakeGroq(merge=merge)
    out = run(settings, store, W48, this, fake)
    relabelled = {m[2].split()[0] for m in sent(fake)}
    # charges (was OTHER) and support (renamed) go back to the LLM; the rest is carried.
    assert {"brokerage", "hidden", "charges", "customer", "support", "no"} >= relabelled
    assert len(sent(fake)) == 30 + 30 + 30  # charges + old support + new support
    assert out.details["carried_over"]["carried"] == 120  # trading, performance, withdraw, praise
    assert out.details["carried_over"]["not_carried"] == {"theme_changed": 60}


def test_other_is_carried_when_the_theme_set_is_unchanged(tmp_path, store) -> None:
    settings = settings_for(tmp_path, big_cluster_share=0.5, refine_rounds=0)
    old, this = two_weeks()
    merge = lambda c, n: default_merge(c, exclude=("charges",))  # noqa: E731
    run(settings, store, W47, old, FakeGroq(merge=merge))
    fake = FakeGroq(merge=merge)
    out = run(settings, store, W48, this, fake)
    assert out.details["carried_over"]["carried"] == 180 and len(sent(fake)) == 30


def test_force_and_the_config_flag_turn_reuse_off(tmp_path, store) -> None:
    settings = settings_for(tmp_path)
    old, this = two_weeks()
    run(settings, store, W47, old, FakeGroq())
    run(settings, store, W48, this, FakeGroq())

    forced = FakeGroq()
    factory = lambda: make_client(forced)  # noqa: E731
    out = classify_stage(settings, store, W48, client_factory=factory, force=True)
    assert out.details["carried_over"]["carried"] == 0 and len(sent(forced)) == 210

    off = settings_for(tmp_path, reuse_previous_labels=False)
    store.clear_labels(W48)
    fake = FakeGroq()
    out = classify_stage(off, store, W48, client_factory=lambda: make_client(fake), force=True)
    assert len(sent(fake)) == 210


def test_first_week_has_nothing_to_carry(tmp_path, store) -> None:
    out = run(settings_for(tmp_path), store, W48, make_reviews(30, run_week=W48), FakeGroq())
    assert out.details["carried_over"] == {"previous_week": None, "carried": 0}


# ---------------------------------------------------------------------------
# Compact rows and batch size
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "row, expected",
    [
        ("12|T3|neg|0.9", (12, "T3", "negative", 0.9)),
        (" 0 | generic | Positive | 1 ", (0, "GENERIC", "positive", 1.0)),
        ("5|OTHER|neu|.75", (5, "OTHER", "neutral", 0.75)),
        ("3|T2|neg|1.5", None),  # confidence out of range
        ("x|T1|neg|0.5", None),
        ("4|T1|bad|0.5", None),
        ("4|Payments|neg|0.5", None),  # not a label id
        ("4|T1|neg", None),
        ('{"idx": 1}', None),
    ],
)
def test_parse_row(row: str, expected) -> None:
    item = parse_row(row)
    got = None if item is None else (item.idx, item.theme_id, item.sentiment, item.confidence)
    assert got == expected


def test_malformed_rows_only_re_request_those_reviews(tmp_path) -> None:
    from pulse.analysis.classify import Classifier

    settings = settings_for(tmp_path)
    reviews = make_reviews({"charges": 10})
    themes = ThemeSet(themes=[Theme(**theme("T1", THEME_NAMES["charges"]))])

    def mangle(body, n):
        if n == 1:
            return {
                "rows": ["0|T1|neg|0.9", "1 T1 neg 0.9", *[f"{i}|T1|neg|0.8" for i in range(2, 10)]]
            }
        return None

    fake = FakeGroq(hooks={"ClassificationRows": mangle})
    saved: list = []
    report = Classifier(make_client(fake), themes, settings, cluster_of={}, cluster_map={}).run(
        reviews, saved.extend
    )
    assert report.retried == 1 and report.fallback == 0 and len(saved) == 10
    assert len(REVIEW_RE.findall(first_user(fake.requests("ClassificationRows")[1]))) == 1


def test_default_config_packs_50_typical_reviews_per_request(tmp_path) -> None:
    settings = settings_for(tmp_path)
    a = settings.analysis
    themes = ThemeSet(
        themes=[Theme(**theme(f"T{i}", n)) for i, n in enumerate(THEME_NAMES.values(), 1)]
    )
    batches = pack_batches(
        make_reviews({"support": 120}),  # about 20 words each, like W48's median review
        classify_system(themes),
        max_size=a.classify_batch_size,
        max_tokens=a.max_tokens.classify,
        budget=a.request_token_budget,
    )
    assert [len(b) for b in batches] == [50, 50, 20]
