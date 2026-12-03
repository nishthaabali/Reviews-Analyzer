"""The hard gate before a note leaves the machine (architecture.md §4.8, eval.md P6).

Every check returns plain-language errors that are sent back to the writer verbatim.

| Check       | Rule |
|-------------|------|
| Structure   | Top themes are exactly the ranked themes, in order (3, or fewer only when the
|             | week has fewer, EC-THM-02); one action per theme, in the same order; one quote
|             | per theme or an explicit missing-quote reason (EC-QTE-03); <= 5 themes overall |
| Length      | Rendered Markdown <= ``max_words`` whitespace-separated tokens, headings included
|             | (EC-NOTE-02) |
| Verbatim    | Each quote is a substring of its source review (shared normalisation), from
|             | distinct reviews (EC-NOTE-03, EC-QTE-06) |
| No invented | No quoted spans in writer text (EC-NOTE-04); every number in writer text equals
| content     | a computed statistic (EC-NOTE-06) |
| PII         | ``scan_pii`` finds nothing in the rendered note, and no ``[TOKEN]`` is left
|             | (EC-NOTE-07) |
| Grounding   | Every action's ``theme_id`` is a top theme; owner, action and reason are filled |
| Scannable   | An insight doesn't repeat its theme's share, which the note already shows |
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from pulse.analysis.aggregate import Aggregation
from pulse.analysis.quotes import is_verbatim
from pulse.clean.pii import scan_pii
from pulse.models import PulseNote, Theme
from pulse.report.render import render_markdown

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_QUOTED_RE = re.compile(r"[\"“”]([^\"“”]{4,})[\"“”]")
_TOKEN_RE = re.compile(r"\[[A-Z_]+\]")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
MIN_ACTION_WORDS = 4


def count_words(markdown: str) -> int:
    """The single word-count rule: whitespace-separated tokens of the rendered Markdown,
    headings, list markers and stars included (EC-NOTE-02)."""
    return len(markdown.split())


def canon(number: str) -> str | None:
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None
    text = format(value.normalize(), "f")
    return text


@dataclass
class NoteContext:
    """What the validator checks a note against. Saved with the written note so the
    ``validated`` stage can re-check it independently."""

    expected_theme_ids: list[str]
    theme_count: int
    max_themes: int
    max_words: int
    allowed_numbers: list[str]
    missing_quote_themes: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict, repr=False)  # review_id -> text

    def to_json(self) -> dict[str, Any]:
        body = asdict(self)
        body.pop("sources")  # review text is not stored in stage details
        return body

    @classmethod
    def from_json(cls, data: dict[str, Any], sources: dict[str, str]) -> NoteContext:
        return cls(**data, sources=sources)


def _numbers_of(value: float | int | None, *, pct: bool = False) -> set[str]:
    if value is None:
        return set()
    v = float(value) * (100 if pct else 1)
    forms = {f"{v:.0f}", f"{v:.1f}", f"{v:.2f}", f"{abs(v):.0f}", f"{abs(v):.1f}"}
    return {c for c in (canon(f) for f in forms) if c is not None}


def allowed_numbers(agg: Aggregation, themes: Iterable[Theme]) -> list[str]:
    """Every number the writer may use: the computed statistics in their usual roundings,
    small ordinals (1-5: ranks and stars), the period's dates and numbers that appear in
    theme names or definitions."""
    allowed: set[str] = {str(n) for n in range(0, 6)}
    p = agg.period
    for v in (p.analysed, p.all_ratings, p.avg_rating, p.all_avg_rating):
        allowed |= _numbers_of(v)
    for v in (p.other_share, p.generic_share):
        allowed |= _numbers_of(v, pct=True)
    for k, count in p.rating_distribution.items():
        allowed |= _numbers_of(count) | _numbers_of(
            count / p.analysed if p.analysed else 0, pct=True
        )
        allowed.add(k)
    for d in (p.window_start, p.window_end):
        allowed |= {str(d.day), str(d.year), str(d.month)}
    allowed.add(str(int(p.run_week[6:])))
    for s in agg.stats:
        allowed |= _numbers_of(s.count) | _numbers_of(s.avg_rating)
        allowed |= _numbers_of(s.share, pct=True) | _numbers_of(s.neg_share, pct=True)
        allowed |= _numbers_of(s.wow_delta, pct=True)
    for t in themes:
        allowed |= {c for c in map(canon, _NUMBER_RE.findall(f"{t.name} {t.description}")) if c}
    return sorted(allowed)


def _writer_fields(note: PulseNote) -> list[tuple[str, str]]:
    fields = [("summary_line", note.summary_line)]
    fields += [(f"insight for {t.theme_id}", t.insight) for t in note.top_themes]
    for a in note.actions:
        fields += [
            (f"owner_team for {a.theme_id}", a.owner_team),
            (f"action for {a.theme_id}", a.action),
            (f"rationale for {a.theme_id}", a.rationale),
        ]
    return fields


def validate(note: PulseNote, ctx: NoteContext) -> list[str]:
    errors: list[str] = []
    expected = ctx.expected_theme_ids

    # -- structure
    if ctx.theme_count > ctx.max_themes:
        errors.append(f"{ctx.theme_count} themes overall; at most {ctx.max_themes} allowed")
    got = [t.theme_id for t in note.top_themes]
    if got != expected:
        errors.append(f"top themes must be exactly {expected} in that order, got {got}")
    actions = [a.theme_id for a in note.actions]
    if actions != expected:
        errors.append(f"actions must target {expected}, one each in that order, got {actions}")
    quote_themes = [q.theme_id for q in note.quotes]
    want_quotes = [t for t in expected if t not in ctx.missing_quote_themes]
    if quote_themes != want_quotes:
        errors.append(f"quotes must cover {want_quotes} in order, got {quote_themes}")
    if sorted(note.missing_quote_themes) != sorted(ctx.missing_quote_themes):
        errors.append("missing-quote reasons don't match the quote selection")

    # -- quotes: verbatim, distinct, PII-free
    seen: set[str] = set()
    for q in note.quotes:
        source = ctx.sources.get(q.review_id)
        if source is None or not is_verbatim(q.text, source):
            errors.append(f"quote for {q.theme_id} is not verbatim from its source review")
        if q.review_id in seen:
            errors.append(f"quote for {q.theme_id} reuses a review already quoted")
        seen.add(q.review_id)
        if scan_pii(q.text) or _TOKEN_RE.search(q.text):
            errors.append(f"quote for {q.theme_id} contains personal data")

    # -- writer text: filled in, no quotations, no invented numbers
    allowed = set(ctx.allowed_numbers)
    for name, text in _writer_fields(note):
        if not text.strip():
            errors.append(f"{name} is empty")
            continue
        if _QUOTED_RE.search(text):
            errors.append(
                f"{name} contains quoted text; don't use quotation marks outside the "
                "'What Users Said' section"
            )
        invented = sorted({n for n in _NUMBER_RE.findall(text) if (canon(n) or n) not in allowed})
        if invented:
            errors.append(
                f"{name} uses numbers not in the statistics: {invented}; use only the given "
                "figures or no number"
            )
    for t in note.top_themes:
        own_share = _numbers_of(t.share, pct=True)
        if any(canon(n) in own_share for n in _PERCENT_RE.findall(t.insight)):
            errors.append(
                f"insight for {t.theme_id} repeats its share, which is already shown next to "
                "the theme name; drop it and say what users report instead"
            )
    for a in note.actions:
        if len(a.action.split()) < MIN_ACTION_WORDS:
            errors.append(
                f"action for {a.theme_id} is too vague; say concretely what to build or change"
            )

    # -- rendered note: length and PII
    markdown = render_markdown(note)
    words = count_words(markdown)
    if words > ctx.max_words:
        errors.append(
            f"note is {words} words; the limit is {ctx.max_words}. Cut at least "
            f"{words - ctx.max_words} words from the summary, insights and actions"
        )
    if _TOKEN_RE.search(markdown):
        errors.append("the note contains a redaction token such as [PHONE]; remove it")
    hits = scan_pii(markdown)
    if hits:
        kinds = sorted({h.kind for h in hits})
        errors.append(f"the note contains personal data ({', '.join(kinds)}); remove it")
    return errors
