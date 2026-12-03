"""Pick one real, verbatim, anonymous quote per top theme (architecture.md §4.6).

1. **Candidates** (code): reviews labelled with the theme, never PII-redacted, not profane
   (EC-PII-11), rating consistent with the text's sentiment (EC-CLS-05) and with the theme's
   tone, from a distinct review for every theme (EC-QTE-06). Each candidate's sentences of
   ``quote_min_words``-``quote_max_words`` words are numbered; a review without sentence
   punctuation counts as one sentence (EC-QTE-04).
2. **Pick** (LLM, ``effort: low``): the model returns ``{candidate, sentence_index}``, never
   text (EC-QTE-01). An out-of-range pick gets one repair turn, then the top candidate by a
   code heuristic is used (EC-QTE-02).
3. **Extract and guard** (code): the sentence is cut from the review exactly as written,
   trimmed of edge whitespace only (EC-QTE-05), and must pass the verbatim check and a PII
   scan, otherwise the next candidate is used.

If a theme has no eligible review, the length bounds are relaxed once; if there is still
none, the theme is reported as having no shareable quote this week (EC-QTE-03).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pulse.analysis.budget import ensure_fits, fit_max_tokens, user
from pulse.clean.pii import scan_pii
from pulse.config import Settings
from pulse.llm import LLMClient, LLMOutputError, LLMRefusalError, load_prompt, wrap_untrusted
from pulse.models import CleanReview, Quote, QuoteChoice, ReviewLabel, Theme, ThemeStats

log = logging.getLogger(__name__)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\s*\n+\s*")
_TOKEN_RE = re.compile(r"\[[A-Z_]+\]")
_PROFANITY = re.compile(
    r"\b(?:f+u+c+k\w*|shit\w*|bullshit|bastards?|bitch\w*|assholes?|dick(?:head)?s?|crap|"
    r"chutiy\w*|madarchod\w*|bhenchod\w*|behenchod\w*|gandu|harami\w*|bsdk|mc|bc)\b",
    re.IGNORECASE,
)
_QUOTE_CHARS = str.maketrans({"‘": "'", "’": "'", "‛": "'", "“": '"', "”": '"', "„": '"'})
IDEAL_WORDS = 18
RELAXED = (5, 50)
PICK_FLOOR = 600


def normalize_for_match(text: str) -> str:
    """Shared normalisation for the verbatim check: NFKC, straight quotes, single spaces,
    case-folded. Only used to *compare*; the published quote is the original substring."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS)
    return " ".join(text.split()).casefold()


def is_verbatim(quote: str, source: str) -> bool:
    q = normalize_for_match(quote)
    return bool(q) and q in normalize_for_match(source)


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s and s.strip()]


def is_profane(text: str) -> bool:
    return _PROFANITY.search(text) is not None


def _consistent(label: ReviewLabel, rating: int, negative_theme: bool) -> bool:
    if label.sentiment == "negative" and rating >= 4:
        return False  # rating and text disagree (EC-CLS-05)
    if label.sentiment == "positive" and rating <= 2:
        return False
    if negative_theme:
        return label.sentiment == "negative"
    return label.sentiment != "negative"


@dataclass
class Candidate:
    review: CleanReview
    label: ReviewLabel
    sentences: dict[int, str]  # eligible sentence index (position in the review) -> sentence

    def shown(self) -> list[int]:
        """Eligible sentence positions in display order. The picker sees them numbered
        0..n-1 without gaps, so a model counting the list lands on a valid number."""
        return sorted(self.sentences)

    def best_sentence(self) -> int:
        return min(
            self.sentences, key=lambda i: (abs(len(self.sentences[i].split()) - IDEAL_WORDS), i)
        )


def candidates_for(
    stats: ThemeStats,
    reviews_by_id: Mapping[str, CleanReview],
    labels: Sequence[ReviewLabel],
    *,
    exclude: set[str],
    min_words: int,
    max_words: int,
    limit: int,
) -> list[Candidate]:
    negative_theme = stats.neg_share >= 0.5
    out: list[Candidate] = []
    for label in labels:
        if label.theme_id != stats.theme_id or label.review_id in exclude:
            continue
        review = reviews_by_id[label.review_id]
        if review.pii_redacted or is_profane(review.text):
            continue
        if not _consistent(label, review.rating, negative_theme):
            continue
        eligible = {
            i: s
            for i, s in enumerate(split_sentences(review.text))
            if min_words <= len(s.split()) <= max_words
            and not _TOKEN_RE.search(s)
            and not scan_pii(s)
        }
        if eligible:
            out.append(Candidate(review, label, eligible))

    def heuristic(c: Candidate) -> tuple:
        words = len(c.sentences[c.best_sentence()].split())
        return (
            -(c.label.confidence or 0.0),
            -c.review.thumbs_up,
            abs(words - IDEAL_WORDS),
            c.review.review_id,
        )

    out.sort(key=heuristic)
    return out[:limit]


@dataclass
class QuoteResult:
    quotes: list[Quote] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # theme ids with no shareable quote
    log: list[dict[str, Any]] = field(default_factory=list)

    def details(self) -> dict[str, Any]:
        return {"missing": self.missing, "picks": self.log}


def pick_message(theme: Theme, stats: ThemeStats, candidates: Sequence[Candidate]) -> str:
    blocks = []
    for n, c in enumerate(candidates):
        sentences = "\n".join(
            wrap_untrusted("sentence", c.sentences[pos], index=k) for k, pos in enumerate(c.shown())
        )
        blocks.append(
            f'<candidate number="{n}" rating="{c.review.rating}">\n{sentences}\n</candidate>'
        )
    head = wrap_untrusted("theme", f"{theme.name}: {theme.description}", id=theme.id)
    return (
        f"{head}\nShare of reviews: {stats.share:.0%}\n"
        f"<candidates>\n" + "\n".join(blocks) + "\n</candidates>"
    )


def _ask(
    client: LLMClient,
    theme: Theme,
    stats: ThemeStats,
    candidates: list[Candidate],
    settings: Settings,
) -> tuple[int, int] | None:
    a = settings.analysis
    system = LLMClient.system_blocks(load_prompt("quotes").text)
    while candidates:
        messages = user(pick_message(theme, stats, candidates))
        max_tokens = fit_max_tokens(
            system,
            messages,
            QuoteChoice,
            wanted=a.max_tokens.quotes,
            budget=a.request_token_budget,
            floor=PICK_FLOOR,
            headroom=200,
        )
        if max_tokens is not None:
            break
        candidates = candidates[:-1]
    else:
        return None
    ensure_fits(system, messages, QuoteChoice, max_tokens=max_tokens, budget=a.request_token_budget)

    def check(choice: QuoteChoice) -> list[str]:
        if not 0 <= choice.candidate < len(candidates):
            return [f"candidate must be one of 0..{len(candidates) - 1}"]
        n = len(candidates[choice.candidate].sentences)
        if not 0 <= choice.sentence_index < n:
            return [f"candidate {choice.candidate} has sentences 0..{n - 1}; pick one of those"]
        return []

    try:
        choice = client.structured(
            stage="quotes",
            output_model=QuoteChoice,
            system=system,
            messages=messages,
            max_tokens=max_tokens,
            checks=[check],
        ).output
    except (LLMOutputError, LLMRefusalError) as exc:
        log.warning("quotes: pick for %s failed (%s); using the top candidate", theme.id, exc)
        return None
    # map the displayed number back to the sentence's position in the review
    return choice.candidate, candidates[choice.candidate].shown()[choice.sentence_index]


def select_quotes(
    client: LLMClient,
    top: Sequence[ThemeStats],
    themes: Mapping[str, Theme],
    reviews: Sequence[CleanReview],
    labels: Sequence[ReviewLabel],
    settings: Settings,
) -> QuoteResult:
    a = settings.analysis
    by_id = {r.review_id: r for r in reviews}
    ordered = sorted(labels, key=lambda x: x.review_id)
    result = QuoteResult()
    used: set[str] = set()

    for stats in top:
        bounds = [(a.quote_min_words, a.quote_max_words), RELAXED]
        candidates: list[Candidate] = []
        relaxed = False
        for n, (lo, hi) in enumerate(bounds):
            candidates = candidates_for(
                stats,
                by_id,
                ordered,
                exclude=used,
                min_words=lo,
                max_words=hi,
                limit=a.quote_candidates,
            )
            if candidates:
                relaxed = n > 0
                break
        if not candidates:
            log.warning("quotes: no shareable quote for %s this week", stats.theme_id)
            result.missing.append(stats.theme_id)
            result.log.append({"theme_id": stats.theme_id, "method": "none"})
            continue

        picked = _ask(client, themes[stats.theme_id], stats, candidates, settings)
        order = list(range(len(candidates)))
        method = "llm"
        if picked is None:
            picked = (0, candidates[0].best_sentence())
            method = "heuristic"
        else:  # try the model's pick first, then the rest in heuristic order
            order.remove(picked[0])
            order.insert(0, picked[0])

        quote = None
        for pos, cand_no in enumerate(order):
            c = candidates[cand_no]
            idx = picked[1] if pos == 0 else c.best_sentence()
            text = c.sentences[idx].strip()
            if not is_verbatim(text, c.review.text) or scan_pii(text):
                method = "fallback"
                continue
            quote = Quote(
                theme_id=stats.theme_id,
                text=text,
                rating=c.review.rating,
                review_id=c.review.review_id,
            )
            if pos > 0:
                method = "fallback"
            break
        if quote is None:
            result.missing.append(stats.theme_id)
            result.log.append({"theme_id": stats.theme_id, "method": "none"})
            continue
        used.add(quote.review_id)
        result.quotes.append(quote)
        result.log.append(
            {
                "theme_id": stats.theme_id,
                "method": method,
                "relaxed_bounds": relaxed,
                "candidates": len(candidates),
                "words": len(quote.text.split()),
                "review": quote.review_id[:12],
            }
        )
    return result
