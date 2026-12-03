from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime

import pytest
from anthropic import transform_schema
from pydantic import ValidationError

from pulse.models import (
    ActionIdea,
    Artifact,
    Classification,
    ClassificationBatch,
    CleanReview,
    PulseNote,
    Quote,
    QuoteChoice,
    RawReview,
    RunState,
    Stage,
    Theme,
    ThemeSet,
    ThemeSummary,
)

RID = hashlib.sha256(b"gp:abc").hexdigest()


def _raw(**kw) -> dict:
    return {
        "source": "play_store",
        "review_id": RID,
        "rating": 2,
        "text": "Withdrawal pending for five days now",
        "date": datetime(2026, 11, 20, tzinfo=UTC),
        **kw,
    }


def _theme(i: int, name: str | None = None) -> Theme:
    return Theme(id=f"T{i}", name=name or f"Theme {i}", description="Reviews about topic number x.")


# -- PII boundary ----------------------------------------------------------


@pytest.mark.parametrize("field", ["userName", "userImage", "user_name"])
def test_raw_review_rejects_reviewer_identity_fields(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        RawReview(**_raw(**{field: "Some Person"}))


def test_raw_review_requires_hashed_id() -> None:
    with pytest.raises(ValidationError, match="review_id"):
        RawReview(**_raw(review_id="gp:abc"))


def test_raw_review_rating_bounds() -> None:
    with pytest.raises(ValidationError):
        RawReview(**_raw(rating=6))


def test_clean_review_quote_eligibility() -> None:
    clean = CleanReview(**_raw(), run_week="2026-W48", word_count=6)
    assert clean.quote_eligible
    redacted = clean.model_copy(update={"pii_redacted": True})
    assert not redacted.quote_eligible


# -- Themes ----------------------------------------------------------------


def test_theme_set_allows_up_to_five() -> None:
    assert len(ThemeSet(themes=[_theme(i) for i in range(1, 6)]).themes) == 5


def test_theme_set_rejects_six() -> None:
    with pytest.raises(ValidationError):
        ThemeSet(themes=[_theme(i) for i in range(1, 7)])


def test_theme_set_rejects_duplicate_names_case_insensitive() -> None:
    with pytest.raises(ValidationError, match="unique"):
        ThemeSet(themes=[_theme(1, "KYC friction"), _theme(2, "kyc Friction")])


def test_theme_set_rejects_other_theme() -> None:
    with pytest.raises(ValidationError, match="Other"):
        ThemeSet(themes=[_theme(1), _theme(2, "Other")])


@pytest.mark.parametrize(
    "theme_id, ok", [("T1", True), ("OTHER", True), ("T0", False), ("X", False)]
)
def test_classification_theme_id(theme_id: str, ok: bool) -> None:
    data = {"idx": 0, "theme_id": theme_id, "sentiment": "negative", "confidence": 0.9}
    if ok:
        Classification(**data)
    else:
        with pytest.raises(ValidationError):
            Classification(**data)


# -- Note ------------------------------------------------------------------


def _note(n_actions: int = 3) -> dict:
    return {
        "title": "Groww — Weekly Review Pulse (Week of 23 Nov 2026)",
        "period": "14 Sep – 22 Nov 2026",
        "summary_line": "Ratings dipped as withdrawal complaints rose.",
        "top_themes": [
            ThemeSummary(theme_id=f"T{i}", name=f"Theme {i}", share=0.2, insight="x")
            for i in (1, 2, 3)
        ],
        "quotes": [Quote(theme_id=f"T{i}", text="q", rating=1, review_id=RID) for i in (1, 2, 3)],
        "actions": [
            ActionIdea(theme_id="T1", owner_team="Payments", action="a", rationale="r")
            for _ in range(n_actions)
        ],
    }


def test_pulse_note_requires_exactly_three_of_each() -> None:
    PulseNote(**_note())
    with pytest.raises(ValidationError, match="actions"):
        PulseNote(**_note(n_actions=2))
    with pytest.raises(ValidationError, match="actions"):
        PulseNote(**_note(n_actions=4))


def test_quote_review_id_hidden_from_repr() -> None:
    assert RID not in repr(Quote(theme_id="T1", text="q", rating=1, review_id=RID))


# -- Run state -------------------------------------------------------------


def test_run_state_stage_tracking_is_idempotent() -> None:
    state = RunState(
        run_week="2026-W48", window_start=date(2026, 9, 14), window_end=date(2026, 11, 22)
    )
    state = state.with_stage_complete(Stage.INGESTED).with_stage_complete(Stage.INGESTED)
    assert state.completed_stages == [Stage.INGESTED]
    assert state.is_complete(Stage.INGESTED) and not state.is_complete(Stage.CLEANED)


def test_run_state_rejects_bad_week_and_window() -> None:
    with pytest.raises(ValidationError):
        RunState(run_week="2026-48", window_start=date(2026, 9, 14), window_end=date(2026, 11, 22))
    with pytest.raises(ValidationError, match="window_start"):
        RunState(
            run_week="2026-W48", window_start=date(2026, 11, 23), window_end=date(2026, 11, 22)
        )


def test_artifact_defaults() -> None:
    a = Artifact(run_week="2026-W48")
    assert a.doc_id is None and a.superseded_draft_ids == []


# -- Structured-output compatibility ---------------------------------------


@pytest.mark.parametrize("model", [ThemeSet, ClassificationBatch, QuoteChoice, PulseNote])
def test_llm_contracts_convert_to_structured_output_schema(model) -> None:
    schema = transform_schema(model)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
