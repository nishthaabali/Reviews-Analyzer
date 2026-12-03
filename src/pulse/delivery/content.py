"""Everything delivery writes, built by code from the validated note (architecture.md §4.9).

The agent never writes or edits this text. It passes placeholders in its tool calls and
the executor swaps in these exact strings, so the Doc and the draft carry the validated note
word for word.

* **Doc intro** - the first lines of the master Doc, written once when it is created.
* **Week section** - appended to the master Doc every week: a heading line with the week,
  then the plain-text note. A forced re-delivery appends a section marked "revised".
* **Draft** - subject and plain-text body (the note plus a link to the master Doc),
  addressed to ``delivery.draft_to`` or, from the dashboard's Reports page, to the addresses
  the operator typed (:func:`parse_recipients`). A draft is never sent.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date

from pulse.clean.pii import scan_pii
from pulse.config import Settings
from pulse.models import PulseNote
from pulse.report.render import fmt_day, render_plain_text
from pulse.weeks import week_monday

INTRO = (
    "Weekly pulse of public Google Play reviews of the Groww app: top themes, real user "
    "quotes and action ideas. One section per week, newest at the bottom. Generated "
    "automatically; reviewer identities are never included."
)


#: Most addresses one draft may be addressed to.
MAX_RECIPIENTS = 10
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


class ContentError(RuntimeError):
    """The delivery text failed its last privacy check."""


def parse_recipients(value: str) -> str:
    """Addresses separated by commas, semicolons or spaces, as one ``"a@x.com, b@y.com"``
    string for the draft's To line. Duplicates are dropped. Raises ``ValueError`` for an
    empty list, a malformed address or more than :data:`MAX_RECIPIENTS`."""
    seen: dict[str, str] = {}
    for part in re.split(r"[,;\s]+", value.strip()):
        if not part:
            continue
        if not _EMAIL_RE.fullmatch(part):
            raise ValueError(f"not an email address: {part!r}")
        seen.setdefault(part.casefold(), part)
    if not seen:
        raise ValueError("give at least one email address")
    if len(seen) > MAX_RECIPIENTS:
        raise ValueError(f"at most {MAX_RECIPIENTS} addresses per draft")
    return ", ".join(seen.values())


@dataclass(frozen=True)
class DeliveryContent:
    run_week: str
    doc_title: str
    doc_intro: str
    section: str
    subject: str
    draft_to: str
    note_text: str  # the plain-text note, shared by the section and the email body
    revised: bool = False

    @property
    def note_hash(self) -> str:
        return hashlib.sha256(self.note_text.encode("utf-8")).hexdigest()[:16]

    def email_body(self, doc_url: str) -> str:
        return f"{self.note_text.rstrip()}\n\nFull history, all weeks: {doc_url}\n"


def section_heading(settings: Settings, run_week: str, *, revised_on: date | None = None) -> str:
    monday = week_monday(run_week)
    week_tag = run_week if revised_on is None else f"{run_week}, revised {fmt_day(revised_on)}"
    return settings.delivery.section_heading_format.format(
        week_of=fmt_day(monday), run_week=week_tag
    )


def build_content(
    settings: Settings,
    run_week: str,
    note: PulseNote,
    *,
    revised_on: date | None = None,
    draft_to: str | None = None,
) -> DeliveryContent:
    """``draft_to`` (already checked by :func:`parse_recipients`) replaces
    ``delivery.draft_to`` for this delivery."""
    d = settings.delivery
    note_text = render_plain_text(note).strip() + "\n"
    heading = section_heading(settings, run_week, revised_on=revised_on)
    section = f"\n{heading}\n\n{note_text}"
    for name, text in (("week section", section), ("doc intro", INTRO)):
        hits = scan_pii(text)
        if hits:  # the validator already passed the note; this is the last gate before Google
            raise ContentError(f"{name} contains personal data ({sorted({h.kind for h in hits})})")
    return DeliveryContent(
        run_week=run_week,
        doc_title=d.master_doc_title,
        doc_intro=INTRO,
        section=section,
        subject=d.subject_format.format(week_of=fmt_day(week_monday(run_week), year=False)),
        draft_to=draft_to or d.draft_to,
        note_text=note_text,
        revised=revised_on is not None,
    )
