"""Phases 5-6: aggregation, quote selection, writer, validator, rendering and stages."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from pulse.analysis.aggregate import aggregate
from pulse.analysis.quotes import (
    QuoteResult,
    candidates_for,
    is_profane,
    is_verbatim,
    select_quotes,
    split_sentences,
)
from pulse.analysis.service import classify_stage, themes_stage
from pulse.ingest import RawCache
from pulse.main import app
from pulse.models import (
    ActionIdea,
    CleanReview,
    NoteDraft,
    PulseNote,
    Quote,
    RawReview,
    ReviewLabel,
    RunStatus,
    Stage,
    Theme,
    ThemeSet,
    ThemeStats,
    ThemeSummary,
)
from pulse.report.render import note_period, note_title, render_docs_content, render_markdown
from pulse.report.service import validate_stage, write_stage
from pulse.report.validator import NoteContext, allowed_numbers, count_words, validate
from pulse.report.writer import NoteRejected, build_note, write_note
from pulse.store import PulseStore
from tests.analysis_fakes import (
    WEEK,
    FakeGroq,
    default_draft,
    fake_embedder,
    first_user,
    make_client,
    make_reviews,
    seed_store,
    settings_for,
    theme,
)
from tests.conftest import REPO_CONFIG

WINDOW = (date(2026, 9, 14), date(2026, 11, 22))


def rid(n: int) -> str:
    return hashlib.sha256(f"x{n}".encode()).hexdigest()


def review(n: int, text: str, rating: int = 1, **kw) -> CleanReview:
    return CleanReview(
        source="play_store",
        review_id=rid(n),
        rating=rating,
        text=text,
        date=datetime(2026, 11, 1, tzinfo=UTC),
        run_week=WEEK,
        word_count=len(text.split()),
        **kw,
    )


def label(n: int, theme_id: str, sentiment: str = "negative", conf: float = 0.9) -> ReviewLabel:
    return ReviewLabel(review_id=rid(n), theme_id=theme_id, sentiment=sentiment, confidence=conf)


THEMES = ThemeSet(
    themes=[
        Theme(**theme("T1", "Withdrawal delays")),
        Theme(**theme("T2", "App performance")),
        Theme(**theme("T3", "Charges")),
        Theme(**theme("T4", "Support")),
    ]
)


def small_world():
    """10 reviews: T1 x3 (all negative), T2 x3 (1 negative), T3 x1, OTHER x2, GENERIC x1."""
    plan = [
        ("T1", 1, "negative"),
        ("T1", 2, "negative"),
        ("T1", 1, "negative"),
        ("T2", 2, "negative"),
        ("T2", 4, "positive"),
        ("T2", 5, "positive"),
        ("T3", 1, "negative"),
        ("OTHER", 3, "neutral"),
        ("OTHER", 2, "negative"),
        ("GENERIC", 5, "positive"),
    ]
    reviews = [
        review(i, f"review number {i} with enough words in it", r)
        for i, (_, r, _) in enumerate(plan)
    ]
    labels = [label(i, t, s) for i, (t, _, s) in enumerate(plan)]
    return reviews, labels


# ---------------------------------------------------------------------------
# Aggregation (P5)
# ---------------------------------------------------------------------------


def test_aggregation_math_is_exact_and_reserved_labels_never_rank() -> None:
    reviews, labels = small_world()
    agg = aggregate(
        reviews,
        labels,
        THEMES,
        run_week=WEEK,
        window=WINDOW,
        raw_by_rating={"1": 10, "5": 30},
    )
    by = {s.theme_id: s for s in agg.stats}
    assert by["T1"].count == 3 and by["T1"].share == 0.3 and by["T1"].neg_share == 1.0
    assert by["T1"].avg_rating == pytest.approx(4 / 3, abs=0.01)
    assert by["T1"].rank_score == 6.0  # 3 * (1 + 1.0)
    assert by["T2"].neg_share == pytest.approx(1 / 3, abs=1e-4)
    assert by["T2"].rank_score == pytest.approx(4.0, abs=1e-3)
    assert by["T4"].count == 0
    assert [s.theme_id for s in agg.top] == ["T1", "T2", "T3"]  # OTHER (2) never ranks
    assert "GENERIC" not in by and by["OTHER"].count == 2
    p = agg.period
    assert p.analysed == 10 and p.other_share == 0.2 and p.generic_share == 0.1
    assert p.rating_distribution == {"1": 3, "2": 3, "3": 1, "4": 1, "5": 2}
    assert p.avg_rating == 2.6 and p.all_ratings == 40 and p.all_avg_rating == 4.0
    assert agg.trend == {"T1": "—", "T2": "—", "T3": "—", "T4": "—"}  # first week


def test_ties_break_on_negative_share_then_count_then_name() -> None:
    reviews = [review(i, "text " * 9) for i in range(4)]
    themes = ThemeSet(themes=[Theme(**theme("T1", "Zeta")), Theme(**theme("T2", "Alpha"))])
    labels = [label(0, "T1"), label(1, "T1"), label(2, "T2"), label(3, "T2")]
    agg = aggregate(reviews, labels, themes, run_week=WEEK, window=WINDOW)
    assert [s.name for s in agg.top] == ["Alpha", "Zeta"]


def test_week_over_week_delta_new_themes_and_trend_boost() -> None:
    reviews, labels = small_world()
    previous = [
        ThemeStats(
            theme_id="T1", name="Withdrawal delays", count=1, share=0.1, neg_share=1, rank_score=2
        ),
        ThemeStats(
            theme_id="T9", name="App performance", count=3, share=0.3, neg_share=0, rank_score=3
        ),
    ]
    agg = aggregate(reviews, labels, THEMES, run_week=WEEK, window=WINDOW, previous=previous)
    by = {s.theme_id: s for s in agg.stats}
    assert by["T1"].wow_delta == pytest.approx(0.2) and agg.trend["T1"] == "+20.0 pts"
    assert by["T1"].rank_score == pytest.approx(6.0 * 1.25)  # boost capped at +25%
    assert by["T2"].wow_delta == pytest.approx(0.0)  # matched by name across ids
    assert agg.trend["T3"] == "new" and by["T3"].wow_delta is None


def test_all_positive_week_ranks_by_count() -> None:
    reviews = [review(i, "great " * 9, 5) for i in range(5)]
    labels = [label(0, "T1", "positive")] + [label(i, "T2", "positive") for i in range(1, 5)]
    agg = aggregate(reviews, labels, THEMES, run_week=WEEK, window=WINDOW)
    assert [s.theme_id for s in agg.top] == ["T2", "T1"]


# ---------------------------------------------------------------------------
# Quotes (P5)
# ---------------------------------------------------------------------------


def test_sentence_split_and_verbatim_normalisation() -> None:
    assert split_sentences("First one here. Second one!  Third?\nFourth") == [
        "First one here.",
        "Second one!",
        "Third?",
        "Fourth",
    ]
    assert split_sentences("no punctuation at all just text") == ["no punctuation at all just text"]
    src = "My  withdrawal isn’t   credited. Please FIX it."
    assert is_verbatim("my withdrawal isn't credited.", src)
    assert is_verbatim("please fix it.", src)
    assert not is_verbatim("My withdrawal is not credited.", src)  # tampered wording
    assert not is_verbatim("", src)


def test_candidates_filter_redacted_profane_inconsistent_used_and_bad_lengths() -> None:
    good = "My withdrawal has been pending for five days now. Please help."
    reviews = {
        rid(0): review(0, good),
        rid(1): review(1, good + " Call [PHONE].", pii_redacted=True),
        rid(2): review(2, "This shit app has been stuck for five days now and counting."),
        rid(3): review(3, good, rating=5),  # negative text, 5 stars: mismatch
        rid(4): review(4, "Too short. Nope."),
        rid(5): review(5, good),
    }
    labels = [label(i, "T1") for i in range(6)]
    stats = ThemeStats(theme_id="T1", name="W", count=6, share=0.5, neg_share=1, rank_score=1)
    got = candidates_for(
        stats, reviews, labels, exclude={rid(5)}, min_words=8, max_words=40, limit=8
    )
    assert [c.review.review_id for c in got] == [rid(0)]
    assert got[0].sentences == {0: "My withdrawal has been pending for five days now."}
    assert is_profane("total bullshit") and not is_profane("shiitake mushrooms")


def _quote_world(tmp_path: Path):
    settings = settings_for(tmp_path)
    reviews = [
        review(0, "Withdrawals take a full week to reach my bank account. Terrible."),
        review(1, "My money was not credited even after seven long days of waiting."),
        review(2, "The app freezes every single morning when the market opens up."),
    ]
    labels = [label(0, "T1"), label(1, "T1"), label(2, "T2")]
    top = [
        ThemeStats(
            theme_id="T1", name="Withdrawal delays", count=2, share=0.6, neg_share=1, rank_score=4
        ),
        ThemeStats(
            theme_id="T2", name="App performance", count=1, share=0.3, neg_share=1, rank_score=2
        ),
        ThemeStats(theme_id="T3", name="Charges", count=0, share=0.0, neg_share=0, rank_score=0),
    ]
    return settings, reviews, labels, top


def test_quotes_are_extracted_by_code_from_distinct_reviews(tmp_path: Path) -> None:
    settings, reviews, labels, top = _quote_world(tmp_path)
    fake = FakeGroq()
    result = select_quotes(make_client(fake), top, THEMES.by_id(), reviews, labels, settings)
    assert [q.theme_id for q in result.quotes] == ["T1", "T2"]
    assert result.missing == ["T3"]  # EC-QTE-03: no candidate even with relaxed bounds
    assert len({q.review_id for q in result.quotes}) == 2
    by_id = {r.review_id: r.text for r in reviews}
    assert all(is_verbatim(q.text, by_id[q.review_id]) for q in result.quotes)
    body = fake.requests("QuoteChoice")[0]
    assert body["reasoning_effort"] == "low" and "<candidates>" in first_user(body)


def test_out_of_range_pick_is_repaired_then_falls_back_to_heuristic(tmp_path: Path) -> None:
    settings, reviews, labels, top = _quote_world(tmp_path)
    fake = FakeGroq(hooks={"QuoteChoice": lambda b, n: {"candidate": 7, "sentence_index": 0}})
    result = select_quotes(make_client(fake), top[:1], THEMES.by_id(), reviews, labels, settings)
    assert fake.count("QuoteChoice") == 2  # one repair turn
    assert result.log[0]["method"] == "heuristic" and len(result.quotes) == 1


def test_shown_sentences_are_numbered_without_gaps_and_mapped_back(tmp_path: Path) -> None:
    settings = settings_for(tmp_path)
    text = "Bad. My withdrawal has been pending for five days now and nobody helps. Ok."
    reviews, labels = [review(0, text)], [label(0, "T1")]
    top = [ThemeStats(theme_id="T1", name="W", count=1, share=1, neg_share=1, rank_score=2)]
    fake = FakeGroq()
    result = select_quotes(make_client(fake), top, THEMES.by_id(), reviews, labels, settings)
    shown = first_user(fake.requests("QuoteChoice")[0])
    # only sentence 1 of the review is eligible, and the model sees it as number 0
    assert '<sentence index="0">My withdrawal' in shown and 'index="1"' not in shown
    assert result.quotes[0].text == text.split(". ")[1] + "."
    assert result.log[0]["method"] == "llm" and fake.count("QuoteChoice") == 1


def test_model_cannot_supply_quote_text(tmp_path: Path) -> None:
    """A reply that smuggles in its own wording breaks the contract (extra fields are
    forbidden), and the published quote is still cut from a real review by code."""
    settings, reviews, labels, top = _quote_world(tmp_path)
    injected = "Groww is the best app I have ever used in my whole life honestly."
    fake = FakeGroq(
        hooks={"QuoteChoice": lambda b, n: {"candidate": 0, "sentence_index": 0, "text": injected}}
    )
    result = select_quotes(make_client(fake), top[:1], THEMES.by_id(), reviews, labels, settings)
    assert fake.count("QuoteChoice") == 2 and result.log[0]["method"] == "heuristic"
    (q,) = result.quotes
    assert q.text != injected
    assert q.text in {r.review_id: r.text for r in reviews}[q.review_id]  # exact substring


def test_pick_failing_the_extraction_guard_moves_to_the_next_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pulse.analysis.quotes as quotes_mod

    settings, reviews, labels, top = _quote_world(tmp_path)
    bad_source = reviews[1].text  # the candidate the heuristic ranks first
    real = quotes_mod.is_verbatim
    monkeypatch.setattr(quotes_mod, "is_verbatim", lambda q, s: s != bad_source and real(q, s))
    result = select_quotes(
        make_client(FakeGroq()), top[:1], THEMES.by_id(), reviews, labels, settings
    )
    (q,) = result.quotes
    assert q.review_id == rid(0) and result.log[0]["method"] == "fallback"
    assert q.text == "Withdrawals take a full week to reach my bank account."


# ---------------------------------------------------------------------------
# Validator, rendering, writer (P6)
# ---------------------------------------------------------------------------


def _note_world():
    reviews, labels = small_world()
    reviews[0] = review(0, "Withdrawals take a full week to reach my bank account.", 1)
    reviews[3] = review(3, "The app freezes every morning when the market opens.", 2)
    reviews[6] = review(6, "Brokerage charges are much higher than other apps I use.", 1)
    agg = aggregate(reviews, labels, THEMES, run_week=WEEK, window=WINDOW)
    quotes = QuoteResult(
        quotes=[
            Quote(theme_id="T1", text=reviews[0].text, rating=1, review_id=rid(0)),
            Quote(theme_id="T2", text=reviews[3].text, rating=2, review_id=rid(3)),
            Quote(theme_id="T3", text=reviews[6].text, rating=1, review_id=rid(6)),
        ]
    )
    ctx = NoteContext(
        expected_theme_ids=["T1", "T2", "T3"],
        theme_count=4,
        max_themes=5,
        max_words=250,
        allowed_numbers=allowed_numbers(agg, THEMES.themes),
        sources={r.review_id: r.text for r in reviews},
    )
    title, period = note_title("Groww", WEEK), note_period(agg.period)
    return agg, quotes, ctx, title, period


def _draft(**changes) -> NoteDraft:
    body = default_draft("in this order: T1, T2, T3.")
    body.update(changes)
    return NoteDraft.model_validate(body)


def _note(**changes) -> tuple[PulseNote, NoteContext]:
    agg, quotes, ctx, title, period = _note_world()
    return build_note(_draft(**changes), agg, quotes, title=title, period=period), ctx


def test_valid_note_passes_and_renders_to_the_golden_layout() -> None:
    note, ctx = _note()
    assert validate(note, ctx) == []
    assert render_markdown(note) == (
        "# Groww — Weekly Review Pulse (Week of 23 Nov 2026)\n"
        "\n"
        "Period: 14 Sep – 22 Nov 2026 · 10 reviews analysed · Avg ★2.6 · low sample\n"
        "\n"
        "Written reviews lean negative, led by the themes below.\n"
        "\n"
        "## Top Themes\n"
        "1. **Withdrawal delays** (30%) — Users describe repeated, blocking failures.\n"
        "2. **App performance** (30%) — Users describe repeated, blocking failures.\n"
        "3. **Charges** (10%) — Users describe repeated, blocking failures.\n"
        "\n"
        "## What Users Said\n"
        "- “Withdrawals take a full week to reach my bank account.” — ★1\n"
        "- “The app freezes every morning when the market opens.” — ★2\n"
        "- “Brokerage charges are much higher than other apps I use.” — ★1\n"
        "\n"
        "## Action Ideas\n"
        "1. **Platform:** Ship a fix tracker with expected resolution dates. "
        "Why: Most negative reviews this week (theme 1)\n"
        "2. **Platform:** Ship a fix tracker with expected resolution dates. "
        "Why: Most negative reviews this week (theme 2)\n"
        "3. **Platform:** Ship a fix tracker with expected resolution dates. "
        "Why: Most negative reviews this week (theme 3)\n"
    )
    blocks = render_docs_content(note)
    assert [b["type"] for b in blocks][:4] == ["heading", "paragraph", "paragraph", "heading"]
    assert all(rid(0) not in json.dumps(b) for b in blocks)  # audit ids never rendered


def test_validator_rejects_a_long_note_with_the_word_overrun() -> None:
    note, ctx = _note(summary_line="word " * 200)
    errors = validate(note, ctx)
    assert any("Cut at least" in e for e in errors)
    words = count_words(render_markdown(note))
    assert words > 250 and f"note is {words} words" in " ".join(errors)


def test_word_limit_boundary_is_exactly_250_rendered_words() -> None:
    base = count_words(render_markdown(_note(summary_line="x")[0])) - 1
    at_limit, ctx = _note(summary_line=" ".join(["word"] * (250 - base)))
    assert count_words(render_markdown(at_limit)) == 250 and validate(at_limit, ctx) == []
    over, ctx = _note(summary_line=" ".join(["word"] * (251 - base)))
    assert validate(over, ctx) == [
        "note is 251 words; the limit is 250. Cut at least 1 words "
        "from the summary, insights and actions"
    ]


def test_validator_rejects_an_insight_that_repeats_its_own_share() -> None:
    # T1's share is 30%, already printed as "(30%)" next to the theme name
    insights = [
        {"theme_id": "T1", "insight": "Payouts stuck for days, 30% of reviews."},
        {"theme_id": "T2", "insight": "Freezes at market open; 10% of all reviews."},  # T3's
        {"theme_id": "T3", "insight": "Fees feel hidden and higher than rivals."},
    ]
    errors = validate(*_note(insights=insights))
    assert errors == [
        "insight for T1 repeats its share, which is already shown next to the theme name; "
        "drop it and say what users report instead"
    ]


def test_validator_rejects_a_missing_or_misordered_action() -> None:
    note, ctx = _note()
    swapped = note.model_copy(
        update={"actions": [note.actions[1], note.actions[0], note.actions[2]]}
    )
    assert any("actions must target" in e for e in validate(swapped, ctx))
    with pytest.raises(ValueError, match="actions"):
        PulseNote.model_validate(note.model_dump() | {"actions": note.model_dump()["actions"][:2]})


def test_validator_rejects_an_altered_quote_and_a_reused_review() -> None:
    note, ctx = _note()
    altered = note.quotes[0].model_copy(update={"text": "Withdrawals take a week to arrive."})
    errors = validate(note.model_copy(update={"quotes": [altered, *note.quotes[1:]]}), ctx)
    assert any("not verbatim" in e for e in errors)
    reused = note.quotes[1].model_copy(update={"review_id": rid(0), "text": note.quotes[0].text})
    errors = validate(
        note.model_copy(update={"quotes": [note.quotes[0], reused, note.quotes[2]]}), ctx
    )
    assert any("reuses a review" in e for e in errors)


def test_validator_rejects_pii_tokens_quotes_and_invented_numbers_in_writer_text() -> None:
    errors = validate(*_note(summary_line="Call 9876543210 or mail a.b@x.com for help today."))
    assert any("personal data" in e for e in errors)
    errors = validate(*_note(summary_line="Several reviews mention [PHONE] being shared."))
    assert any("redaction token" in e for e in errors)
    errors = validate(*_note(summary_line='Users keep saying "worst app ever" this week.'))
    assert any("quoted text" in e for e in errors)
    errors = validate(*_note(summary_line="About 47% of users are unhappy, up 12 points."))
    assert any("['12', '47']" in e for e in errors)
    errors = validate(*_note(summary_line="Withdrawal delays hold 30% of the 10 reviews."))
    assert errors == []  # numbers that are real statistics are fine


def test_validator_rejects_wrong_theme_set_and_vague_actions() -> None:
    note, ctx = _note()
    four = ctx.__class__(**{**ctx.__dict__, "expected_theme_ids": ["T1", "T2", "T3", "T4"]})
    assert any("top themes must be exactly" in e for e in validate(note, four))
    too_many = ctx.__class__(**{**ctx.__dict__, "theme_count": 6})
    assert any("at most 5 allowed" in e for e in validate(note, too_many))
    vague = note.model_copy(
        update={
            "actions": [
                note.actions[0].model_copy(update={"action": "Improve it"}),
                *note.actions[1:],
            ]
        }
    )
    assert any("too vague" in e for e in validate(vague, ctx))


def test_writer_cannot_change_quotes_and_repairs_with_the_full_error_list(tmp_path: Path) -> None:
    agg, quotes, ctx, title, period = _note_world()
    settings = settings_for(tmp_path)

    def draft(body, n):
        bad = default_draft(first_user(body))
        if n == 1:
            bad["summary_line"] = "Exactly 99 people complained."
            bad["actions"] = bad["actions"][:2]
        return bad

    fake = FakeGroq(hooks={"NoteDraft": draft})
    result = write_note(
        make_client(fake), agg, quotes, THEMES.by_id(), ctx, settings, title=title, period=period
    )
    assert result.attempts == 2 and len(result.history) == 1
    repair = first_user(fake.requests("NoteDraft")[1])
    assert (
        "<validator_errors>" in repair and "['99']" in repair and "action for T3 is empty" in repair
    )
    assert result.note.quotes == quotes.quotes  # verified strings, untouched
    assert f"at most {result.budget} words" in first_user(fake.requests("NoteDraft")[0])


def test_writer_gives_up_after_two_repairs(tmp_path: Path) -> None:
    agg, quotes, ctx, title, period = _note_world()
    bad = default_draft("in this order: T1, T2, T3.") | {"summary_line": "Up 99 points."}
    fake = FakeGroq(hooks={"NoteDraft": lambda b, n: bad})
    with pytest.raises(NoteRejected, match="99"):
        write_note(
            make_client(fake),
            agg,
            quotes,
            THEMES.by_id(),
            ctx,
            settings_for(tmp_path),
            title=title,
            period=period,
        )
    assert fake.count("NoteDraft") == 3


def test_truncated_writer_reply_is_retried_once(tmp_path: Path) -> None:
    from tests.analysis_fakes import completion

    agg, quotes, ctx, title, period = _note_world()
    cut = httpx.Response(200, json=completion('{"summary', finish="length"))
    fake = FakeGroq(hooks={"NoteDraft": lambda b, n: cut if n == 1 else None})
    result = write_note(
        make_client(fake),
        agg,
        quotes,
        THEMES.by_id(),
        ctx,
        settings_for(tmp_path),
        title=title,
        period=period,
    )
    assert result.attempts == 1 and fake.count("NoteDraft") == 2


def test_note_period_shows_all_ratings_when_they_differ() -> None:
    reviews, labels = small_world()
    agg = aggregate(
        reviews, labels, THEMES, run_week=WEEK, window=WINDOW, raw_by_rating={"5": 9283}
    )
    assert note_period(agg.period).endswith("All 9,283 ratings: ★5.0 · low sample")


# ---------------------------------------------------------------------------
# Stages and CLI
# ---------------------------------------------------------------------------


def _full(tmp_path: Path, fake: FakeGroq):
    settings = settings_for(tmp_path)
    store = PulseStore(settings.storage.db_path)
    seed_store(store, make_reviews(30))
    factory = lambda: make_client(fake)  # noqa: E731
    themes_stage(settings, store, WEEK, client_factory=factory, embedder=fake_embedder)
    classify_stage(settings, store, WEEK, client_factory=factory)
    return settings, store, factory


def test_write_and_validate_stages_produce_the_dry_run_pulse(tmp_path: Path) -> None:
    fake = FakeGroq()
    settings, store, factory = _full(tmp_path, fake)
    with store:
        written = write_stage(settings, store, WEEK, client_factory=factory)
        validated = validate_stage(settings, store, WEEK)
        out = Path(validated.details["out_path"])
        assert out.is_file() and validated.details["word_count"] <= 250
        assert store.load_pulse(WEEK) is not None and store.load_pulse_markdown(
            WEEK
        ) == out.read_text(encoding="utf-8")
        assert len(store.load_theme_stats(WEEK)) == 6  # 5 themes + OTHER, no GENERIC row
        assert written.details["writer_attempts"] == 1 and fake.count("QuoteChoice") == 3
        assert all(
            rid_ not in out.read_text(encoding="utf-8")
            for rid_ in (q["review"] for q in written.details["quotes"]["picks"])
        )
        again = write_stage(settings, store, WEEK, client_factory=lambda: pytest.fail("no LLM"))
        assert again.skipped and validate_stage(settings, store, WEEK).skipped


def test_rejected_note_aborts_the_run_and_writes_nothing(tmp_path: Path) -> None:
    bad = lambda b, n: default_draft(first_user(b)) | {"summary_line": "Up 99 points."}  # noqa: E731
    settings, store, factory = _full(tmp_path, FakeGroq(hooks={"NoteDraft": bad}))
    with store:
        with pytest.raises(NoteRejected):
            write_stage(settings, store, WEEK, client_factory=factory)
        state = store.get_run(WEEK)
        assert state.status is RunStatus.ABORTED and "99" in state.error
        assert not store.is_complete(WEEK, Stage.WRITTEN)
        assert not (settings.storage.out_dir / f"{WEEK}.md").exists()


def test_cli_run_dry_run_end_to_end(tmp_path, monkeypatch) -> None:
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

    result = CliRunner().invoke(app, ["--config", str(cfg), "run", "--dry-run", "--week", WEEK])
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["word_count"] <= 250 and Path(body["out_path"]).is_file()
    assert body["stages"]["validated"] and not body["stages"]["delivered"]

    summary = Path(body["run_summary"]).read_text(encoding="utf-8")
    assert json.loads(summary)["note"]["word_count"] == body["word_count"]
    assert all(r.text not in summary for r in raw)  # no review text in the run summary

    status = CliRunner().invoke(app, ["--config", str(cfg), "status", "--week", WEEK])
    assert json.loads(status.stdout)["note"]["word_count"] == body["word_count"]
    # the full run with delivery is covered in tests/test_orchestration.py


def test_summary_and_actions_are_typed() -> None:
    ThemeSummary(theme_id="T1", name="x", share=0.1, insight="y")
    ActionIdea(theme_id="T1", owner_team="Payments", action="Add a tracker now", rationale="r")
