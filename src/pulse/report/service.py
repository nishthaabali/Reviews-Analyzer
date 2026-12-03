"""Phase 5-6 stages on the run-state store: ``written`` and ``validated``.

``written``
    aggregate (pure code, saves per-theme stats incl. the ``OTHER`` row) -> pick one verified
    quote per top theme -> write the note with the validator-driven repair loop. The note
    (with quote -> review audit ids) and the validation context go in the stage details.

``validated``
    an independent re-check of the stored note (the hard gate), then render
    ``out/<week>.md`` and save the note to the ``pulse`` / ``quote`` tables. This is
    Milestone M2: a dry-run pulse. Then the run is **finalised** (P12): its featured reviews
    and action evidence are stored and it becomes read-only (see
    :mod:`pulse.analytics.finalize`).

A note that fails validation after every repair aborts the run (status ``aborted``) and
nothing is written to ``out/`` or published.
"""

from __future__ import annotations

import logging
from typing import Any

from pulse.analysis import service as analysis_service
from pulse.analysis.aggregate import aggregate
from pulse.analysis.quotes import select_quotes
from pulse.analysis.service import ClientFactory, _LazyClient
from pulse.config import Settings
from pulse.llm import load_prompt
from pulse.models import PulseNote, RunStatus, Stage
from pulse.report.render import note_period, note_title, render_markdown
from pulse.report.validator import NoteContext, allowed_numbers, count_words, validate
from pulse.report.writer import NoteRejected, previous_top_names, write_note
from pulse.store import PulseStore, StageOutcome, run_stage

log = logging.getLogger(__name__)


class ReportError(RuntimeError):
    """The note can't be produced (classification missing, nothing to rank)."""


def write_stage(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force: bool = False,
    client_factory: ClientFactory | None = None,
) -> StageOutcome[dict[str, Any]]:
    lazy = _LazyClient(client_factory or analysis_service.default_client_factory(settings))

    def action() -> dict[str, Any]:
        try:
            return write(settings, store, run_week, lazy)
        except NoteRejected as exc:
            store.set_status(run_week, RunStatus.ABORTED, f"written: {exc}")
            raise

    return run_stage(
        store,
        run_week,
        Stage.WRITTEN,
        action,
        force=force,
        outputs_present=lambda: "note" in (store.stage_details(run_week, Stage.WRITTEN) or {}),
        details=lambda d: d,
    )


def write(settings: Settings, store: PulseStore, run_week: str, lazy: _LazyClient) -> dict:
    a = settings.analysis
    if not store.is_complete(run_week, Stage.CLASSIFIED):
        raise ReportError(f"{run_week} is not classified yet; run `pulse classify`")
    themes = store.load_themes(run_week)
    run = store.get_run(run_week)
    if themes is None or run is None:
        raise ReportError(f"no themes for {run_week}")
    reviews = store.load_reviews(run_week)
    labels = store.load_labels(run_week)
    cleaned = store.stage_details(run_week, Stage.CLEANED) or {}
    previous_week = store.previous_run_week(run_week)
    previous_stats = store.load_theme_stats(previous_week) if previous_week else None
    mark = lazy.mark()

    agg = aggregate(
        reviews,
        labels,
        themes,
        run_week=run_week,
        window=(run.window_start, run.window_end),
        raw_by_rating=cleaned.get("raw_by_rating"),
        previous=previous_stats or None,
        previous_week=previous_week if previous_stats else None,
        top_n=a.top_themes,
        low_sample_reviews=settings.ingest.low_sample_reviews,
    )
    if not agg.top:
        raise ReportError(f"no theme has any reviews in {run_week}; nothing to report")
    store.save_theme_stats(run_week, agg.stats)

    by_id = themes.by_id()
    quotes = select_quotes(lazy.get(), agg.top, by_id, reviews, labels, settings)
    ctx = NoteContext(
        expected_theme_ids=[s.theme_id for s in agg.top],
        theme_count=len(themes.themes),
        max_themes=a.max_themes,
        max_words=a.max_words,
        allowed_numbers=allowed_numbers(agg, themes.themes),
        missing_quote_themes=quotes.missing,
        sources={r.review_id: r.text for r in reviews},
    )
    previous_details = (
        store.stage_details(previous_week, Stage.VALIDATED) if previous_week else None
    )
    result = write_note(
        lazy.get(),
        agg,
        quotes,
        by_id,
        ctx,
        settings,
        title=note_title(settings.product.name, run_week),
        period=note_period(agg.period),
        previous_top=previous_top_names(previous_details),
    )
    log.info(
        "write %s: note ready after %d attempt(s), %d words",
        run_week,
        result.attempts,
        count_words(render_markdown(result.note)),
    )
    return {
        "aggregation": agg.details(),
        "quotes": quotes.details(),
        "note": result.note.model_dump(),
        "context": ctx.to_json(),
        "writer_attempts": result.attempts,
        "prose_budget_words": result.budget,
        "repair_history": result.history,
        "other_share": agg.period.other_share,
        "generic_share": agg.period.generic_share,
        "prompts": {s: load_prompt(s).id for s in ("quotes", "writer")},
        "model": settings.llm.model,
        "usage": lazy.usage_since(mark),
    }


def validate_stage(
    settings: Settings, store: PulseStore, run_week: str, *, force: bool = False
) -> StageOutcome[dict[str, Any]]:
    out_path = settings.storage.out_dir / f"{run_week}.md"

    def action() -> dict[str, Any]:
        written = store.stage_details(run_week, Stage.WRITTEN)
        if not written or "note" not in written:
            raise ReportError(f"no written note for {run_week}; run `pulse write`")
        note = PulseNote.model_validate(written["note"])
        sources = {r.review_id: r.text for r in store.load_reviews(run_week)}
        ctx = NoteContext.from_json(written["context"], sources)
        errors = validate(note, ctx)
        if errors:
            store.set_status(run_week, RunStatus.ABORTED, f"validated: {errors[0]}")
            raise NoteRejected(errors)
        markdown = render_markdown(note)
        words = count_words(markdown)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(markdown, encoding="utf-8")
        store.save_pulse(run_week, note, words, markdown)
        return {
            "word_count": words,
            "max_words": ctx.max_words,
            "out_path": str(out_path),
            "themes": [t.name for t in note.top_themes],
            "quotes": len(note.quotes),
            "missing_quote_themes": note.missing_quote_themes,
            "checks": "structure, length, verbatim, numbers, quoted text, PII, grounding",
        }

    outcome = run_stage(
        store,
        run_week,
        Stage.VALIDATED,
        action,
        force=force,
        outputs_present=lambda: out_path.is_file() and store.load_pulse(run_week) is not None,
        details=lambda d: d,
    )
    finalize_validated(settings, store, run_week)
    return outcome


def finalize_validated(settings: Settings, store: PulseStore, run_week: str) -> bool:
    """Finalise the run once its note is validated (D3), unless it already is.

    A run whose numbers don't add up is left unfinalised (and off the dashboard) with a
    warning; the note and its delivery are unaffected. Returns whether the run is finalised.
    """
    from pulse.analytics.finalize import FinalizeError, finalize_run

    if store.is_finalized(run_week):
        return True
    try:
        finalize_run(store, run_week, settings.analytics)
    except FinalizeError as exc:
        log.warning(
            "finalize %s: not finalised, so the dashboard won't show it: %s. "
            "Fix it, then run `pulse finalize --week %s`.",
            run_week,
            exc,
            run_week,
        )
        return False
    return True
