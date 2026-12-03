"""Text normalisation, emoji removal, word counting and duplicate keys (§4.2).

``normalize_text`` is also what the P5 verbatim guard applies to *both* sides, so a quote is
compared against exactly the text that was stored (EC-PII-10, EC-PII-14).
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass

# Emoji code points: pictographs, emoticons, transport, flags (regional indicators),
# supplemental symbols, misc symbols and dingbats (★ ✅ ❤), misc technical (⌚ ⏰), and a few
# stand-alone emoji. Combining parts are removed with them: variation selectors, ZWJ inside
# an emoji sequence, skin tones, keycaps, and tag characters.
_EMOJI_CHARS = (
    "\U0001f000-\U0001faff"  # pictographs, emoticons, transport, flags, symbols
    "\u2600-\u27bf"  # misc symbols + dingbats
    "\u2b00-\u2bff"  # misc symbols and arrows
    "\u2300-\u23ff"  # misc technical
    "\u2139\u24c2\u3030\u303d\u3297\u3299"
)
_MODIFIERS = "\ufe0e\ufe0f\U0001f3fb-\U0001f3ff\u20e3\U000e0020-\U000e007f"
_EMOJI_SEQ_RE = re.compile(
    rf"(?:[0-9#*]\ufe0f?\u20e3|[{_EMOJI_CHARS}][{_MODIFIERS}]*"
    rf"(?:\u200d[{_EMOJI_CHARS}][{_MODIFIERS}]*)*)"
)
_STRAY_MODIFIER_RE = re.compile(rf"[{_MODIFIERS}]")
# Invisible characters that only get in the way: zero-width space, word joiner, BOM, soft hyphen.
_INVISIBLE_RE = re.compile("[\u200b\u2060\ufeff\u00ad]")
_ESCAPED_WS_RE = re.compile(r"\\[nrt]")
_HTML_BREAK_RE = re.compile(r"(?i)<br\s*/?>")
_WS_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,!?;:)])")
_DEDUPE_STRIP_RE = re.compile(r"[\W_]+", re.UNICODE)


@dataclass(frozen=True)
class Normalized:
    text: str
    had_emoji: bool


def strip_emoji(text: str) -> tuple[str, bool]:
    stripped = _EMOJI_SEQ_RE.sub(" ", text)
    stripped = _STRAY_MODIFIER_RE.sub("", stripped)
    return stripped, stripped != text


def normalize_text(text: str, *, remove_emoji: bool = True) -> Normalized:
    """Unescape HTML and escaped whitespace, NFC, drop invisibles and emoji, collapse spaces."""
    text = html.unescape(text or "")
    text = _HTML_BREAK_RE.sub(" ", text)
    text = _ESCAPED_WS_RE.sub(" ", text)
    text = unicodedata.normalize("NFC", text)
    text = _INVISIBLE_RE.sub("", text)
    had_emoji = False
    if remove_emoji:
        text, had_emoji = strip_emoji(text)
    text = _WS_RE.sub(" ", text).strip()
    if had_emoji:  # "Great app 👍 ." -> "Great app."
        text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    return Normalized(text=text, had_emoji=had_emoji)


def word_count(text: str) -> int:
    """Whitespace-separated tokens that contain at least one letter or digit."""
    return sum(1 for tok in text.split() if any(ch.isalnum() for ch in tok))


def has_content(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def dedupe_key(text: str) -> str:
    """Near-duplicate key: lowercase, punctuation and spacing removed, then hashed."""
    folded = _DEDUPE_STRIP_RE.sub(" ", text.casefold()).split()
    return hashlib.sha256(" ".join(folded).encode()).hexdigest()
