from __future__ import annotations

import pytest

from pulse.clean.normalize import dedupe_key, has_content, normalize_text, strip_emoji, word_count


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Great app 👍", "Great app"),
        ("Great app 👍.", "Great app."),
        ("Love it ❤️❤️ really", "Love it really"),
        ("Thumbs 👍🏽 up", "Thumbs up"),  # skin tone modifier
        ("Family 👨‍👩‍👧 plan", "Family plan"),  # ZWJ sequence
        ("India 🇮🇳 first", "India first"),  # flag (regional indicators)
        ("Rated 5️⃣ stars ★★★★★", "Rated stars"),  # keycap + stars
        ("Done ✅ fast ⏰ ok 🫆", "Done fast ok"),
        ("₹500 lost in 2024 😡🤬", "₹500 lost in 2024"),  # rupee sign is not an emoji
    ],
)
def test_emoji_removed(raw: str, expected: str) -> None:
    norm = normalize_text(raw)
    assert norm.text == expected and norm.had_emoji


def test_emoji_only_becomes_empty() -> None:
    norm = normalize_text("👍👍🔥🔥 🙏")
    assert norm.text == "" and norm.had_emoji and not has_content(norm.text)


def test_emoji_kept_when_disabled() -> None:
    assert normalize_text("good 👍", remove_emoji=False).text == "good 👍"


def test_text_without_emoji_unchanged() -> None:
    text = "goooood!!!! APP, works fine ... T+1 settlement"
    norm = normalize_text(text)
    assert norm.text == text and not norm.had_emoji
    assert strip_emoji(text) == (text, False)


def test_html_escapes_invisibles_and_whitespace() -> None:
    raw = "Charges &amp; fees\\nare   high<br>really\u200b \t now\u00ad"
    assert normalize_text(raw).text == "Charges & fees are high really now"


def test_nfc() -> None:
    assert normalize_text("cafe\u0301 app").text == "caf\u00e9 app"


@pytest.mark.parametrize(
    "text, n",
    [
        ("one two three four five six seven eight", 8),
        ("one two three four five six seven eight nine", 9),
        ("good , app !! 5 stars", 4),  # punctuation-only tokens don't count
        ("[PHONE] call me", 3),
        ("", 0),
    ],
)
def test_word_count(text: str, n: int) -> None:
    assert word_count(text) == n


def test_dedupe_key_ignores_case_punctuation_and_spacing() -> None:
    a = dedupe_key("Worst app ever!!! Withdrawals stuck.")
    b = dedupe_key("worst  APP ever, withdrawals stuck")
    c = dedupe_key("Worst app ever. Withdrawals are fine.")
    assert a == b != c and len(a) == 64
