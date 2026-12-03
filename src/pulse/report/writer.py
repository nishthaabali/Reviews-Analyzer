"""Write the note (architecture.md §4.7) with a validator-driven repair loop (§4.8).

The model writes only the summary line, one insight per theme and the action ideas
(:class:`NoteDraft`). Code assembles the :class:`PulseNote` around them: title, period, theme
names and shares come from the aggregation, and the quotes are the verified strings from
quote selection. So the model can't alter a quote (EC-NOTE-03) or a statistic it wasn't given
(EC-NOTE-06), and the validator double-checks both.

The writer is told how many words it may use: ``max_words`` minus the words that code fills
in (headings, quotes, names), so long quotes leave less room for prose.

A draft that fails validation goes back with the **full** list of errors (EC-NOTE-10), at
most ``REPAIRS`` times. A truncated or refused reply is retried once (EC-NOTE-08). After
that the note is rejected and nothing is published.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pulse.analysis.aggregate import Aggregation
from pulse.analysis.budget import RequestBudgetError, ensure_fits, fit_max_tokens, user
from pulse.analysis.quotes import QuoteResult
from pulse.config import Settings
from pulse.llm import (
    LLMClient,
    LLMOutputError,
    LLMRefusalError,
    LLMTruncatedError,
    load_prompt,
    wrap_untrusted,
)
from pulse.models import ActionIdea, NoteDraft, PulseNote, Theme, ThemeSummary
from pulse.report.render import render_markdown
from pulse.report.validator import NoteContext, count_words, validate

log = logging.getLogger(__name__)

REPAIRS = 2
WRITER_FLOOR = 1500
BUDGET_MARGIN = 6  # words kept spare, so a draft at the stated budget still passes


class NoteRejected(RuntimeError):
    """The note failed validation after every repair. The run is aborted, nothing published."""

    def __init__(self, errors: Sequence[str]) -> None:
        super().__init__("note failed validation: " + "; ".join(errors[:5]))
        self.errors = list(errors)


def build_note(
    draft: NoteDraft,
    agg: Aggregation,
    quotes: QuoteResult,
    *,
    title: str,
    period: str,
) -> PulseNote:
    insights = {}
    for item in draft.insights:
        insights.setdefault(item.theme_id, item.insight.strip())
    top_ids = [s.theme_id for s in agg.top]
    actions = [a for a in draft.actions if a.theme_id in top_ids][: len(top_ids)]
    # Keep the note well-formed so the validator (not pydantic) reports what is wrong.
    while len(actions) < len(top_ids):
        missing = [t for t in top_ids if t not in {a.theme_id for a in actions}]
        actions.append(ActionIdea(theme_id=missing[0], owner_team="", action="", rationale=""))
    return PulseNote(
        title=title,
        period=period,
        summary_line=draft.summary_line.strip() or "-",
        top_themes=[
            ThemeSummary(
                theme_id=s.theme_id,
                name=s.name,
                share=s.share,
                insight=insights.get(s.theme_id, ""),
            )
            for s in agg.top
        ],
        quotes=quotes.quotes,
        actions=[
            a.model_copy(
                update={
                    "owner_team": a.owner_team.strip(),
                    "action": a.action.strip(),
                    "rationale": a.rationale.strip(),
                }
            )
            for a in actions
        ],
        missing_quote_themes=quotes.missing,
    )


def prose_budget(
    agg: Aggregation, quotes: QuoteResult, *, title: str, period: str, max_words: int
) -> int:
    """Words left for the writer once code-filled parts are rendered."""
    top_ids = [s.theme_id for s in agg.top]
    skeleton = NoteDraft(
        summary_line="x",
        insights=[{"theme_id": t, "insight": "x"} for t in top_ids],
        actions=[
            ActionIdea(theme_id=t, owner_team="x", action="x", rationale="x") for t in top_ids
        ],
    )
    note = build_note(skeleton, agg, quotes, title=title, period=period)
    placeholders = 1 + len(top_ids) * 4
    return max_words - (count_words(render_markdown(note)) - placeholders) - BUDGET_MARGIN


def writer_input(
    agg: Aggregation,
    quotes: QuoteResult,
    themes: Mapping[str, Theme],
    *,
    previous_top: Sequence[str],
    budget: int,
) -> str:
    p = agg.period
    header = [
        f"Reviews analysed: {p.analysed}",
        f"average rating {p.avg_rating}" if p.avg_rating is not None else "",
        f"all ratings in the window: {p.all_ratings} (average {p.all_avg_rating})"
        if p.all_ratings
        else "",
        f"reviews with no specific topic: {p.generic_share:.1%}",
        f"specific issues outside the themes: {p.other_share:.1%}",
        "low sample size" if p.low_sample else "",
    ]
    lines = []
    for n, s in enumerate(agg.top, start=1):
        t = themes[s.theme_id]
        trend = agg.trend.get(s.theme_id, "—")
        lines.append(
            f"{n}. {s.theme_id} {s.name}: {t.description} | {s.count} reviews "
            f"({s.share:.1%} of reviews) | average rating {s.avg_rating} | "
            f"{s.neg_share:.0%} negative | change vs last week: {trend}"
        )
    quote_text = "\n".join(
        wrap_untrusted("quote", q.text, theme_id=q.theme_id, rating=q.rating) for q in quotes.quotes
    )
    order = ", ".join(s.theme_id for s in agg.top)
    return (
        f"<period>{'; '.join(h for h in header if h)}</period>\n"
        f"<top_themes>\n" + "\n".join(lines) + "\n</top_themes>\n"
        f'<verified_quotes note="shown in the note already; context only">\n{quote_text}\n'
        f"</verified_quotes>\n"
        f"<last_week_top_themes>{', '.join(previous_top) or 'none'}</last_week_top_themes>\n"
        f"Write insights and actions for these themes, in this order: {order}.\n"
        f"Word budget: summary_line, insights and actions together at most {budget} words."
    )


@dataclass
class WriterResult:
    note: PulseNote
    attempts: int
    budget: int
    history: list[list[str]] = field(default_factory=list)  # errors of each failed draft


def write_note(
    client: LLMClient,
    agg: Aggregation,
    quotes: QuoteResult,
    themes: Mapping[str, Theme],
    ctx: NoteContext,
    settings: Settings,
    *,
    title: str,
    period: str,
    previous_top: Sequence[str] = (),
) -> WriterResult:
    a = settings.analysis
    system = LLMClient.system_blocks(load_prompt("writer").text)
    budget = prose_budget(agg, quotes, title=title, period=period, max_words=ctx.max_words)
    if budget < 30:
        log.warning("writer: only %d words left for prose after quotes and headings", budget)
    base = writer_input(agg, quotes, themes, previous_top=previous_top, budget=max(budget, 20))
    history: list[list[str]] = []
    content = base
    glitches = 0  # truncated or refused replies (EC-NOTE-08)
    attempt = 0
    while attempt < 1 + REPAIRS:
        attempt += 1
        messages = user(content)
        max_tokens = fit_max_tokens(
            system,
            messages,
            NoteDraft,
            wanted=a.max_tokens.writer,
            budget=a.request_token_budget,
            floor=WRITER_FLOOR,
        )
        if max_tokens is None:
            raise RequestBudgetError("writer request does not fit the token budget")
        ensure_fits(
            system, messages, NoteDraft, max_tokens=max_tokens, budget=a.request_token_budget
        )
        try:
            draft = client.structured(
                stage="writer",
                output_model=NoteDraft,
                system=system,
                messages=messages,
                max_tokens=max_tokens,
                repair_attempts=0,
            ).output
        except (LLMTruncatedError, LLMRefusalError) as exc:
            glitches += 1
            if glitches > 1:
                raise NoteRejected([f"writer reply unusable twice: {exc}"]) from exc
            attempt -= 1  # one free retry, not a repair
            continue
        except LLMOutputError as exc:
            errors = [f"reply did not match the schema: {e}" for e in exc.errors[:5]]
            history.append(errors)
            content = _repair(base, None, errors)
            continue

        note = build_note(draft, agg, quotes, title=title, period=period)
        errors = validate(note, ctx)
        if not errors:
            return WriterResult(note=note, attempts=attempt, budget=budget, history=history)
        log.warning("writer: draft %d failed validation: %s", attempt, errors)
        history.append(errors)
        content = _repair(base, draft, errors)
    raise NoteRejected(history[-1] if history else ["no valid draft"])


def _repair(base: str, draft: NoteDraft | None, errors: Sequence[str]) -> str:
    previous = draft.model_dump_json() if draft is not None else "(unusable)"
    bullets = "\n".join(f"- {e}" for e in errors)
    return (
        f"{base}\n<previous_draft>{previous}"
        f"</previous_draft>\n<validator_errors>\n{bullets}\n</validator_errors>\n"
        "Return a corrected complete draft. Fix every error above and keep everything else."
    )


def previous_top_names(details: dict[str, Any] | None) -> list[str]:
    if not details:
        return []
    note = details.get("note") or {}
    return [t["name"] for t in note.get("top_themes", [])]
