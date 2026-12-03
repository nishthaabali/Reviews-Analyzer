"""Action points with evidence, written when a run is finalised.

Each of the note's actions is stored with ``title`` = the action, ``description`` = its
rationale, and evidence computed in code from the labelled reviews: the theme's count, share,
negative share and average rating (the same numbers as the note), the note's quote for that
theme (text and rating only; its source review stays internal), and up to 3 example review
IDs from the theme, negative first, then most helpful, then newest.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from pulse.analytics.base import RunContext, load_run, mean, share
from pulse.analytics.models import ActionEvidence, ActionPoint
from pulse.models import PulseNote

EXAMPLE_IDS = 3


@dataclass(frozen=True)
class ActionRow:
    position: int
    theme_id: str
    owner_team: str
    title: str
    description: str
    evidence: ActionEvidence


def theme_evidence(
    conn: sqlite3.Connection, run: RunContext, theme_id: str, note: PulseNote
) -> ActionEvidence:
    processed = conn.execute(
        "SELECT COUNT(*) FROM review WHERE run_week = ?", (run.run_week,)
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT review_id, rating, sentiment FROM review WHERE run_week = ? AND theme_id = ?"
        " ORDER BY sentiment = 'negative' DESC, pii_redacted ASC, thumbs_up DESC, date DESC,"
        " review_id",
        (run.run_week, theme_id),
    ).fetchall()
    count = len(rows)
    negative = sum(1 for r in rows if r["sentiment"] == "negative")
    quote = next((q for q in note.quotes if q.theme_id == theme_id), None)
    return ActionEvidence(
        theme_id=theme_id,
        theme_name=run.theme_name(theme_id),
        count=count,
        share=share(count, processed),
        neg_share=share(negative, count),
        avg_rating=mean(sum(r["rating"] for r in rows), count),
        quote=None if quote is None else {"text": quote.text, "rating": quote.rating},
        example_review_ids=[r["review_id"] for r in rows[:EXAMPLE_IDS]],
    )


def build_actions(conn: sqlite3.Connection, run: RunContext, note: PulseNote) -> list[ActionRow]:
    return [
        ActionRow(
            position=i,
            theme_id=a.theme_id,
            owner_team=a.owner_team,
            title=a.action,
            description=a.rationale,
            evidence=theme_evidence(conn, run, a.theme_id, note),
        )
        for i, a in enumerate(note.actions, 1)
    ]


def action_points(conn: sqlite3.Connection, run_week: str) -> list[ActionPoint]:
    """The actions stored when the run was finalised, in the note's order."""
    load_run(conn, run_week)
    rows = conn.execute(
        "SELECT * FROM action_point WHERE run_week = ? ORDER BY position", (run_week,)
    ).fetchall()
    out = []
    for r in rows:
        evidence = json.loads(r["evidence_json"] or "{}")
        out.append(
            ActionPoint(
                position=r["position"],
                theme_id=r["theme_id"],
                owner_team=r["owner_team"],
                title=r["title"],
                description=r["description"],
                evidence=ActionEvidence.model_validate(evidence) if evidence else None,
            )
        )
    return out
