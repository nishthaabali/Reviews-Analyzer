"""Render a :class:`PulseNote` for each target (architecture.md §10, problemStatement.md §8).

* :func:`render_markdown` - ``out/<week>.md`` and the email body. The validator counts its
  words (EC-NOTE-02), so it is the canonical rendering.
* :func:`render_plain_text` - plain-text fallback for email clients (EC-NOTE-09).
* :func:`render_docs_content` - a neutral list of headings, paragraphs and lists that the
  Phase 7 delivery code maps onto the Docs MCP tool's input.

Quotes are rendered exactly as stored; the source review id is never rendered.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pulse.analysis.aggregate import PeriodMetrics
from pulse.models import PulseNote
from pulse.weeks import week_monday

NO_QUOTE = "(no shareable quote this week)"


def fmt_day(d: date, *, year: bool = True) -> str:
    return f"{d.day} {d:%b}" + (f" {d.year}" if year else "")


def note_title(product: str, run_week: str) -> str:
    return f"{product} — Weekly Review Pulse (Week of {fmt_day(week_monday(run_week))})"


def note_period(p: PeriodMetrics) -> str:
    same_year = p.window_start.year == p.window_end.year
    span = f"{fmt_day(p.window_start, year=not same_year)} – {fmt_day(p.window_end)}"
    parts = [f"Period: {span}", f"{p.analysed:,} reviews analysed"]
    if p.avg_rating is not None:
        parts.append(f"Avg ★{p.avg_rating:.1f}")
    if p.all_ratings and p.all_avg_rating is not None and p.all_ratings != p.analysed:
        parts.append(f"All {p.all_ratings:,} ratings: ★{p.all_avg_rating:.1f}")
    if p.low_sample:
        parts.append("low sample")
    return " · ".join(parts)


def fmt_share(share: float) -> str:
    return f"{share * 100:.0f}%"


def _theme_no(note: PulseNote, theme_id: str) -> int:
    ids = [t.theme_id for t in note.top_themes]
    return ids.index(theme_id) + 1 if theme_id in ids else 0


def _quote_lines(note: PulseNote) -> list[str]:
    lines = [f"“{q.text}” — ★{q.rating}" for q in note.quotes]
    names = {t.theme_id: t.name for t in note.top_themes}
    lines += [f"{NO_QUOTE}: {names.get(tid, tid)}" for tid in note.missing_quote_themes]
    return lines


def _sentence(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?" else f"{text}."


def _action_line(note: PulseNote, i: int) -> tuple[str, str]:
    a = note.actions[i]
    why = _sentence(a.rationale)[:-1] if a.rationale.strip() else ""
    return a.owner_team, f"{_sentence(a.action)} Why: {why} (theme {_theme_no(note, a.theme_id)})"


def render_markdown(note: PulseNote) -> str:
    out = [f"# {note.title}", "", note.period, "", note.summary_line, "", "## Top Themes"]
    for n, t in enumerate(note.top_themes, start=1):
        out.append(f"{n}. **{t.name}** ({fmt_share(t.share)}) — {t.insight}")
    out += ["", "## What Users Said"]
    out += [f"- {line}" for line in _quote_lines(note)]
    out += ["", "## Action Ideas"]
    for n in range(len(note.actions)):
        owner, text = _action_line(note, n)
        out.append(f"{n + 1}. **{owner}:** {text}")
    return "\n".join(out) + "\n"


def render_plain_text(note: PulseNote) -> str:
    out = [note.title, note.period, "", note.summary_line, "", "Top Themes"]
    for n, t in enumerate(note.top_themes, start=1):
        out.append(f"{n}. {t.name} ({fmt_share(t.share)}) — {t.insight}")
    out += ["", "What Users Said"]
    out += [f"• {line}" for line in _quote_lines(note)]
    out += ["", "Action Ideas"]
    for n in range(len(note.actions)):
        owner, text = _action_line(note, n)
        out.append(f"{n + 1}. {owner}: {text}")
    return "\n".join(out) + "\n"


def render_docs_content(note: PulseNote) -> list[dict[str, Any]]:
    """Structured blocks: ``heading`` (level, text), ``paragraph`` (text), ``numbered`` and
    ``bulleted`` (items). Phase 7 maps these onto the Docs MCP server's tool schema."""
    actions = []
    for n in range(len(note.actions)):
        owner, text = _action_line(note, n)
        actions.append(f"{owner}: {text}")
    return [
        {"type": "heading", "level": 1, "text": note.title},
        {"type": "paragraph", "text": note.period},
        {"type": "paragraph", "text": note.summary_line},
        {"type": "heading", "level": 2, "text": "Top Themes"},
        {
            "type": "numbered",
            "items": [f"{t.name} ({fmt_share(t.share)}) — {t.insight}" for t in note.top_themes],
        },
        {"type": "heading", "level": 2, "text": "What Users Said"},
        {"type": "bulleted", "items": _quote_lines(note)},
        {"type": "heading", "level": 2, "text": "Action Ideas"},
        {"type": "numbered", "items": actions},
    ]
