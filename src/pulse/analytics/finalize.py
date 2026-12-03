"""Finalise a run: the step that makes it read-only and visible on the dashboard (D3).

``finalize_run`` runs once the note is validated. It first checks the run's numbers hang
together (the §2.2 invariants), then, in one transaction:

* chooses the featured reviews (:mod:`pulse.analytics.featured`);
* writes the note's actions with their evidence (:mod:`pulse.analytics.evidence`);
* sets ``run.finalized_at``.

From then on the analysis stages of the week refuse to run, ``--force`` included; delivery
is still allowed. Finalising is idempotent: a finalised run is left as it is.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pulse.analytics.base import (
    OTHER_LABELS,
    load_note,
    load_run,
    mean,
    share,
    stage_details,
)
from pulse.analytics.evidence import build_actions
from pulse.analytics.featured import select_featured
from pulse.analytics.metrics import load_week_stats
from pulse.config import AnalyticsConfig
from pulse.models import Stage
from pulse.store import PulseStore
from pulse.weeks import week_id_of

log = logging.getLogger(__name__)


class FinalizeError(RuntimeError):
    """The run can't be finalised: it isn't validated yet, or its numbers don't add up."""


@dataclass
class FinalizeReport:
    run_week: str
    finalized_at: datetime
    already_finalized: bool = False
    featured: dict[str, int] = field(default_factory=dict)
    actions: int = 0
    checks: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "run_week": self.run_week,
            "finalized_at": self.finalized_at.isoformat(),
            "already_finalized": self.already_finalized,
            "featured": self.featured,
            "actions": self.actions,
            "checks": self.checks,
        }


def check_run(store: PulseStore, run_week: str) -> dict[str, Any]:
    """The §2.2 invariants for one run. Returns the checked totals; raises
    :class:`FinalizeError` naming the first that fails."""
    conn = store.connection
    run = load_run(conn, run_week, finalized=False)
    if not store.is_complete(run_week, Stage.VALIDATED):
        raise FinalizeError(f"{run_week} is not validated yet; run `pulse write --week {run_week}`")
    note = load_note(conn, run_week)
    if note is None:
        raise FinalizeError(f"{run_week} has no stored note")

    reviews = conn.execute(
        "SELECT rating, theme_id, sentiment, date FROM review WHERE run_week = ?", (run_week,)
    ).fetchall()
    processed = len(reviews)
    if processed == 0:
        raise FinalizeError(f"{run_week} has no processed reviews (purged?)")
    unlabelled = sum(1 for r in reviews if r["theme_id"] is None or r["sentiment"] is None)
    if unlabelled:
        raise FinalizeError(f"{unlabelled} reviews of {run_week} have no theme or sentiment")

    stats = load_week_stats(conn, run_week)
    missing = [w for w in run.week_ids if w not in stats]
    if missing:
        raise FinalizeError(
            f"{run_week} has no collected counts for {missing}; "
            f"run `pulse backfill-weeks --week {run_week}` first"
        )
    collected = sum(stats[w].collected for w in run.week_ids)
    cleaned = stage_details(conn, run_week, Stage.CLEANED.value) or {}
    if "input" in cleaned and int(cleaned["input"]) != collected:
        raise FinalizeError(
            f"weekly collected counts add up to {collected}, the clean stage saw {cleaned['input']}"
        )
    if "kept" in cleaned and int(cleaned["kept"]) != processed:
        raise FinalizeError(
            f"{processed} processed reviews are stored, the clean stage kept {cleaned['kept']}"
        )
    per_week: dict[str, int] = {}
    for r in reviews:
        w = week_id_of(datetime.fromisoformat(r["date"]))
        per_week[w] = per_week.get(w, 0) + 1
    outside = [w for w in per_week if w not in stats]
    if outside:
        raise FinalizeError(f"processed reviews dated outside the window: {outside}")
    over = [w for w, n in per_week.items() if n > stats[w].collected]
    if over:
        raise FinalizeError(f"more processed than collected reviews in {over}")

    # Theme numbers must equal the ones the note was written from (theme stats).
    by_label: dict[str, list[int]] = {}
    for r in reviews:
        by_label.setdefault(r["theme_id"], []).append(r["rating"])
    stored = conn.execute(
        "SELECT theme_id, count, share, avg_rating FROM theme"
        " WHERE run_week = ? AND count IS NOT NULL",
        (run_week,),
    ).fetchall()
    for s in stored:
        ratings = by_label.get(s["theme_id"], [])
        actual = (
            len(ratings),
            share(len(ratings), processed) or 0.0,
            mean(sum(ratings), len(ratings)),
        )
        expected = (s["count"], s["share"], s["avg_rating"])
        if actual != expected:
            raise FinalizeError(
                f"theme {s['theme_id']}: reviews give count/share/avg {actual}, "
                f"the note's statistics say {expected}"
            )
    shares = {s["theme_id"]: s["share"] for s in stored}
    for t in note.top_themes:
        if shares.get(t.theme_id) != t.share:
            raise FinalizeError(f"note share for {t.theme_id} differs from the theme statistics")
    named = sum(len(v) for k, v in by_label.items() if k not in OTHER_LABELS)
    other = sum(len(by_label.get(k, [])) for k in OTHER_LABELS)
    return {
        "collected": collected,
        "processed": processed,
        "excluded": collected - processed,
        "themes": named,
        "other": other,
    }


def finalize_run(store: PulseStore, run_week: str, cfg: AnalyticsConfig) -> FinalizeReport:
    state = store.get_run(run_week)
    if state is None:
        raise FinalizeError(f"no run for {run_week}")
    if state.finalized_at is not None:
        return FinalizeReport(run_week, state.finalized_at, already_finalized=True)

    checks = check_run(store, run_week)
    conn = store.connection
    run = load_run(conn, run_week, finalized=False)
    note = load_note(conn, run_week)
    assert note is not None  # check_run verified it
    featured = select_featured(conn, run, cfg)
    actions = build_actions(conn, run, note)
    finalized_at = store.finalize(
        run_week,
        featured=[(p.kind, p.position, p.review_id, p.selection_reason) for p in featured],
        actions=[
            (
                a.position,
                a.theme_id,
                a.owner_team,
                a.title,
                a.description,
                a.evidence.model_dump_json(),
            )
            for a in actions
        ],
    )
    report = FinalizeReport(
        run_week,
        finalized_at,
        featured={k: sum(1 for p in featured if p.kind == k) for k in ("best", "worst")},
        actions=len(actions),
        checks=checks,
    )
    log.info(
        "finalize %s: read-only from now on; %d best + %d worst featured reviews, %d actions",
        run_week,
        report.featured["best"],
        report.featured["worst"],
        report.actions,
    )
    return report
