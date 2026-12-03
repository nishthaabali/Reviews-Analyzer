from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pulse.clean import service as clean_service
from pulse.clean.service import PIILeakError, clean_reviews, run_clean
from pulse.config import CleanConfig
from pulse.ingest import RawCache, hash_source_id, identity_field_leaks
from pulse.main import app
from pulse.models import RawReview
from tests.conftest import REPO_CONFIG, make_settings

WEEK = "2026-W48"
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
NINE = "the withdrawal to my bank account took five whole days"  # 10 words


def raw(n: int, text: str, rating: int = 3, days_ago: float = 0, title: str | None = None):
    return RawReview(
        source="play_store",
        review_id=hash_source_id("play_store", f"id-{n}"),
        rating=rating,
        title=title,
        text=text,
        date=NOW - timedelta(days=days_ago),
    )


def run(reviews: list[RawReview], **cfg) -> clean_service.CleanResult:
    return clean_reviews(reviews, WEEK, CleanConfig(**cfg))


def test_keeps_only_reviews_with_more_than_eight_words() -> None:
    eight = "the app is good but charges are high"
    nine = "the app is good but charges are very high"
    result = run([raw(1, eight), raw(2, nine)])
    assert [r.text for r in result.reviews] == [nine]
    assert result.dropped["too_short"] == 1
    assert result.reviews[0].word_count == 9


def test_emojis_are_removed_and_do_not_count_as_words() -> None:
    result = run(
        [
            raw(1, "Great app 👍 for SIP and mutual funds, very smooth 😊 experience overall"),
            raw(2, "good app 👍 👍 👍 👍 👍 👍 👍 👍 👍"),  # 2 words once emojis go
            raw(3, "🔥🔥🔥 🚀🚀"),
        ]
    )
    assert [r.text for r in result.reviews] == [
        "Great app for SIP and mutual funds, very smooth experience overall"
    ]
    assert result.dropped["too_short"] == 1 and result.dropped["emoji_only"] == 1
    assert result.emoji_stripped == 1


def test_non_english_reviews_are_dropped() -> None:
    result = run(
        [
            raw(1, NINE),
            raw(2, "बहुत अच्छी सर्विस है और बहुत ही सरल है ऐप बढ़िया"),
            raw(3, "bahut achha app hai treding karne wala so very easy and beautiful"),
            raw(4, "ami ajke theke proti din akbar kore chart dekte asbo"),
        ]
    )
    assert [r.text for r in result.reviews] == [NINE]
    assert result.dropped["non_latin_script"] == 1
    assert result.dropped["hinglish"] == 1
    assert result.dropped["not_english"] == 1


def test_english_filter_can_be_disabled() -> None:
    text = "bahut achha app hai treding karne wala so very easy and beautiful"
    assert len(run([raw(1, text)], english_only=False).reviews) == 1


def test_pii_redacted_and_never_quote_eligible() -> None:
    result = run(
        [
            raw(1, "Withdrawal stuck for ten days, call me on 9876543210 to resolve this"),
            raw(2, NINE, title="Contact rahul@gmail.com"),
            raw(3, "Smooth onboarding and the KYC was approved within one single day"),
        ]
    )
    by_text = {r.text: r for r in result.reviews}
    phone = by_text["Withdrawal stuck for ten days, call me on [PHONE] to resolve this"]
    assert phone.pii_redacted and not phone.quote_eligible
    titled = by_text[NINE]
    assert titled.title == "Contact [EMAIL]" and titled.pii_redacted
    clean = by_text["Smooth onboarding and the KYC was approved within one single day"]
    assert not clean.pii_redacted and clean.quote_eligible
    assert result.redacted == 2 and result.redacted_kinds == {"PHONE": 1, "EMAIL": 1}


def test_near_duplicates_collapse_keep_newest_and_flag_spam() -> None:
    spam = "Best app for beginners to invest in stocks and mutual funds"
    reviews = [
        raw(1, spam + "!!!", rating=5, days_ago=0),
        *[raw(n, spam.upper(), rating=5, days_ago=n) for n in range(2, 7)],
        raw(9, "Worst app for beginners to invest in stocks and mutual funds", rating=1),
    ]
    result = run(reviews, spam_duplicate_threshold=5)
    texts = [r.text for r in result.reviews]
    assert texts == [spam + "!!!", "Worst app for beginners to invest in stocks and mutual funds"]
    assert result.dropped["duplicate"] == 5
    (group,) = result.spam_groups
    assert group["copies"] == 6 and group["ratings"] == {"5": 6}
    assert spam not in json.dumps(result.spam_groups)  # spam report carries no review text


def test_raw_rating_distribution_includes_dropped_reviews() -> None:
    result = run([raw(1, "good", rating=5), raw(2, "", rating=1), raw(3, NINE, rating=2)])
    assert result.raw_by_rating == {"1": 1, "2": 1, "3": 0, "4": 0, "5": 1}
    assert result.summary()["by_rating"] == {"1": 0, "2": 1, "3": 0, "4": 0, "5": 0}


def test_leftover_pii_stops_the_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clean_service, "scan_pii", lambda text: ["fake hit"])
    with pytest.raises(PIILeakError):
        run([raw(1, NINE)])


# --- stage I/O -------------------------------------------------------------------------


def _seed_raw(tmp_path: Path, reviews: list[RawReview], fetched_at: str = "t1") -> None:
    RawCache(tmp_path / "data" / "raw").save(WEEK, reviews, {"fetched_at": fetched_at})


def test_run_clean_saves_reuses_and_recleans_when_raw_changes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    _seed_raw(tmp_path, [raw(1, NINE), raw(2, "too short")])
    first = run_clean(settings, WEEK)
    assert not first.from_cache and len(first.reviews) == 1
    assert first.path == tmp_path / "data" / "clean" / f"{WEEK}.jsonl"
    assert identity_field_leaks(first.path, clean_service.CLEAN_KEYS) == []
    meta = json.loads(first.path.with_suffix("").with_suffix(".meta.json").read_text())
    assert meta["kept"] == 1 and meta["dropped"]["too_short"] == 1 and meta["pii_scan_hits"] == 0

    assert run_clean(settings, WEEK).from_cache
    assert not run_clean(settings, WEEK, force=True).from_cache

    _seed_raw(tmp_path, [raw(1, NINE), raw(3, NINE.replace("five", "six"))], fetched_at="t2")
    again = run_clean(settings, WEEK)
    assert not again.from_cache and len(again.reviews) == 2


def test_run_clean_without_raw_fetch_explains(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="pulse ingest"):
        run_clean(make_settings(tmp_path), WEEK)


def test_cli_clean(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(REPO_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    _seed_raw(tmp_path, [raw(1, NINE), raw(2, "call me 9876543210 " + NINE)])
    result = CliRunner().invoke(app, ["--config", str(cfg), "clean", "--week", WEEK])
    assert result.exit_code == 0, result.output
    summary = json.loads(result.output[result.output.index("{") :])
    assert summary["kept"] == 2 and summary["pii_redacted"] == 1 and summary["quote_eligible"] == 1
