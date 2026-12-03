"""``pulse`` command-line interface.

Phase 0 wires up the command surface and ``pulse doctor``. Phase 1 adds ``pulse ingest``,
Phase 2 adds ``pulse clean`` and Phase 3 adds the run-state store behind them, plus
``pulse status`` and ``pulse purge``. Phase 4 adds ``pulse themes`` (clustering + theme
discovery) and ``pulse classify``. Phases 5-6 add ``pulse write`` (stats, quotes, note,
validation) and ``pulse run --dry-run``. Phase 7 adds delivery: ``pulse run`` appends the
week to the master Google Doc and creates a Gmail draft via MCP, and ``pulse deliver``
retries just that stage. Phase 10 adds structured JSON logs (``--log-format json``,
``--log-file``) and a per-run LLM cost line backed by the ``llm_call`` ledger (its
``scheduled-run`` command was removed by D14: GitHub Actions is the only scheduler, through
``POST /api/v1/schedule/trigger``). P11 adds ``pulse backfill-weeks`` (rebuilds a run's
collected-per-week counts from its raw file). P12 adds ``pulse finalize``: once validated, a
week is finalised (read-only; its analysis stages refuse to run again, ``--force`` included).
P13 adds ``pulse serve`` (the dashboard's read API, :mod:`pulse.api`) and ``pulse openapi``.
P14-P15 add the run lease (every week-mutating command holds it), ``--result-json`` job mode
on ``run`` and ``deliver`` (exit 0 ok, 75 paused on the Groq cap, 1 failed, 130 interrupted)
and ``pulse deliver --only doc|draft``. P17 adds ``pulse backup`` / ``pulse restore`` (WAL-safe,
verified copies), ``pulse deliver --confirm-draft`` / ``--retry-draft`` (a draft call that
never confirmed) and the volume guard (``storage.require_mount``) in ``serve`` and
``doctor``.

Every stage command is resumable: a stage already complete for the week is skipped unless
``--force`` is passed (state lives in ``storage.db_path``).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import typer
from pydantic import BaseModel

from pulse import __version__, obs
from pulse.config import ConfigError, Settings, load_settings
from pulse.models import Stage
from pulse.weeks import RUN_WEEK_PATTERN, current_run_week, review_window

if TYPE_CHECKING:
    from pulse.store import PulseStore

log = logging.getLogger("pulse.main")

app = typer.Typer(
    name="pulse",
    help="Groww Weekly Review Pulse: public reviews -> one-page note -> Google Doc + Gmail draft.",
    no_args_is_help=True,
    add_completion=False,
)


def _validate_week(value: str | None) -> str | None:
    if value is not None and not re.match(RUN_WEEK_PATTERN, value):
        raise typer.BadParameter("use an ISO week such as 2026-W48")
    return value


WeekOption = Annotated[
    str | None,
    typer.Option(
        "--week",
        help="ISO week to run, e.g. 2026-W48 (default: current week).",
        callback=_validate_week,
    ),
]


LogFormat = Literal["text", "json"]


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", envvar="PULSE_CONFIG", help="Path to config.yaml."),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging.")] = False,
    log_format: Annotated[
        LogFormat,
        typer.Option(
            "--log-format", envvar="PULSE_LOG_FORMAT", help="Console log format: text or json."
        ),
    ] = "text",
    log_file: Annotated[
        Path | None,
        typer.Option(
            "--log-file",
            envvar="PULSE_LOG_FILE",
            dir_okay=False,
            help="Also append structured JSON log lines to this file.",
        ),
    ] = None,
) -> None:
    obs.configure_logging(
        level=logging.DEBUG if verbose else logging.INFO, fmt=log_format, log_file=log_file
    )
    ctx.call_on_close(obs.remove_handlers)
    ctx.obj = {"config_path": config}


def _settings(ctx: typer.Context) -> Settings:
    try:
        return load_settings(ctx.obj.get("config_path"))
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


@contextmanager
def _store(
    settings: Settings, run_week: str | None = None, *, lease: bool = False
) -> Iterator[PulseStore]:
    """Open the run-state store and close it afterwards.

    With ``run_week`` it also makes sure the run row exists, puts the week in the log
    context, and records every LLM call made meanwhile in the ``llm_call`` ledger.

    A stage refused because the week is finalised (D3) ends any command with its message
    and exit code 1, not a traceback.

    With ``lease`` the command holds the week's run lease while it works (P14), so it can't
    race a background job (or another CLI) on the same week; a held lease exits with 1.
    """
    from contextlib import nullcontext

    from pulse.store import RunFinalizedError, open_store
    from pulse.store.lease import LeaseConflict, hold

    store = open_store(settings.storage.db_path)
    try:
        if run_week is None:
            yield store
            return
        try:
            held = hold(settings.storage.db_path, run_week) if lease else nullcontext()
            held.__enter__()
        except LeaseConflict as exc:
            raise _fail(exc) from exc
        try:
            store.ensure_run(run_week, settings.window.weeks, settings.product.info())
            with (
                obs.log_context(run_week=run_week),
                obs.usage_sink(lambda call: store.record_llm_call(run_week, call)),
            ):
                yield store
        finally:
            held.__exit__(None, None, None)
    except RunFinalizedError as exc:
        raise _fail(exc, "Delivery is still allowed: `pulse deliver`.") from exc
    finally:
        store.close()


def _cost_line(store: PulseStore, run_week: str, since_id: int) -> dict[str, Any]:
    """Log and return this command's LLM usage and the week's running total.

    The week total comes from the ``llm_call`` ledger; weeks run before it existed fall back
    to the stage summaries, and the line says so (they undercount paused runs).
    """
    from pulse.summary import llm_usage_summary

    session = store.llm_usage(run_week, after_id=since_id)
    week = llm_usage_summary(store, run_week)
    cost = {
        "this_run": {k: session[k] for k in ("calls", "input_tokens", "output_tokens", "cost_usd")},
        "week_total": {
            "calls": week["calls"],
            "cost_usd": week["cost_usd_estimate"],
            "source": week["source"],
        },
        "note": "estimate at configured list prices (llm.pricing)",
    }
    tokens = session["input_tokens"] + session["output_tokens"]
    caveat = "" if week["source"] == "ledger" else " (from stage summaries; may undercount)"
    log.info(
        "LLM cost %s: $%.4f this run (%d calls, %s tokens); $%.4f for the week so far (%d calls)%s",
        run_week,
        session["cost_usd"],
        session["calls"],
        f"{tokens:,}",
        week["cost_usd_estimate"],
        week["calls"],
        caveat,
        extra=obs.fields(event="run.cost", **cost),
    )
    return cost


def _echo_stage(outcome: Any) -> None:
    body = {**outcome.details, "stage": outcome.stage.value, "skipped": outcome.skipped}
    typer.echo(json.dumps(body, indent=2, default=str))


def _ingest_stage(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force: bool = False,
    csv: Path | None = None,
) -> Any:
    from pulse.ingest import IngestError, RawCache, identity_field_leaks, ingest_reviews
    from pulse.store import run_stage

    cache = RawCache(settings.storage.data_dir / "raw")

    def action() -> Any:
        report = ingest_reviews(settings, run_week, force=force, csv_path=csv)
        leaks = identity_field_leaks(report.raw_path)
        if leaks:  # privacy gate: never leave identity fields on disk
            report.raw_path.unlink(missing_ok=True)
            raise IngestError(f"Identity fields found and file removed: {leaks[:5]}")
        return report

    return run_stage(
        store,
        run_week,
        Stage.INGESTED,
        action,
        force=force or csv is not None,  # an explicit CSV import always replaces the fetch
        outputs_present=lambda: cache.exists(run_week),
        details=lambda report: report.summary(),
    )


def _clean_stage(
    settings: Settings, store: PulseStore, run_week: str, *, force: bool = False
) -> Any:
    from pulse.clean import run_clean
    from pulse.clean.service import clean_cache
    from pulse.store import run_stage

    cache = clean_cache(settings)

    def action() -> Any:
        report = run_clean(settings, run_week, force=force)
        store.save_reviews(run_week, report.reviews)
        if report.weekly is not None:
            store.save_week_stats(run_week, report.weekly.weeks)
        return report

    return run_stage(
        store,
        run_week,
        Stage.CLEANED,
        action,
        force=force,
        outputs_present=lambda: cache.exists(run_week) and store.count_reviews(run_week) > 0,
        details=lambda report: report.summary(),
    )


EXIT_PAUSED = 75
"""``--result-json`` mode: paused on the LLM provider's cap; ``retry_after`` is in the JSON."""
EXIT_INTERRUPTED = 130
"""``--result-json`` mode: stopped by an interrupt (Ctrl+C / SIGINT); the run is resumable."""

ResultJson = Annotated[
    Path | None,
    typer.Option(
        "--result-json",
        dir_okay=False,
        help="Job mode: write the outcome here and exit 0 ok, 75 paused (Groq cap), "
        "1 failed, 130 interrupted.",
    ),
]


def _job_outcome(exc: BaseException) -> tuple[str, int, float | None]:
    """(status, job-mode exit code, retry_after) for a failed command."""
    from pulse.llm import LLMTransientError

    if isinstance(exc, LLMTransientError) and exc.retry_after is not None:
        return "paused", EXIT_PAUSED, float(exc.retry_after)
    return "failed", 1, None


def _write_result(path: Path | None, run_week: str, status: str, **extra: Any) -> None:
    if path is None:
        return
    import os

    body = {"run_week": run_week, "status": status, **extra}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _fail_job(
    exc: BaseException, run_week: str, result_json: Path | None, hint: str | None = None
) -> typer.Exit:
    """Report a failure; in job mode also write the result JSON and use the exit contract."""
    status, code, retry_after = _job_outcome(exc)
    _write_result(
        result_json,
        run_week,
        status,
        exit_code=code,
        retry_after=retry_after,
        error=f"{type(exc).__name__}: {exc}"[:1000],
    )
    exit_ = _fail(exc, hint)
    if result_json is not None:
        exit_.exit_code = code
    return exit_


def _fail(exc: BaseException, hint: str | None = None) -> typer.Exit:
    typer.secho(str(exc), fg=typer.colors.RED, err=True)
    if hint:
        typer.secho(hint, fg=typer.colors.YELLOW, err=True)
    return typer.Exit(code=1)


def _themes_summary(details: dict[str, Any]) -> dict[str, Any]:
    clustering = details.get("clustering", {})
    profiles = details.get("profiles", {})
    return {
        "clustering": {
            k: clustering.get(k)
            for k in ("method", "embedding_model", "k", "degraded", "lopsided_rerun")
        },
        "clusters": [
            {
                "cluster": c["cluster"],
                "size": c["size"],
                "topic": profiles.get(str(c["cluster"]), {}).get("topic"),
                "kind": profiles.get(str(c["cluster"]), {}).get("kind"),
                "label": details.get("cluster_map", {}).get(str(c["cluster"])),
            }
            for c in clustering.get("clusters", [])
        ],
        "themes": [
            {"id": t["id"], "name": t["name"], "description": t["description"]}
            for t in details.get("theme_definitions", [])
        ],
        **{
            k: details.get(k)
            for k in (
                "previous_week",
                "merge_attempts",
                "unresolved_check_errors",
                "salvaged",
                "coverage_violations",
                "profile_fallbacks",
                "profiles_from_checkpoint",
                "refinement",
                "usage",
            )
        },
    }


def _classify_summary(details: dict[str, Any]) -> dict[str, Any]:
    diag = details.get("diagnostics", {})
    return {
        "themes": details.get("themes"),
        "distribution": diag.get("distribution"),
        **{
            k: diag.get(k)
            for k in (
                "other_share",
                "generic_share",
                "mean_confidence",
                "low_confidence_share",
                "fallback_labels",
                "cluster_agreement",
            )
        },
        **{
            k: details.get(k)
            for k in ("classify", "carried_over", "refinement", "warnings", "spotcheck", "usage")
        },
    }


def _analysis_stages(
    settings: Settings,
    store: PulseStore,
    run_week: str,
    *,
    force_themes: bool = False,
    force_classify: bool = False,
    classify: bool = True,
) -> tuple[Any, Any | None]:
    """Run ingest -> clean -> themes (-> classify), skipping stages already complete."""
    from pulse.analysis.service import classify_stage, themes_stage

    _ingest_stage(settings, store, run_week)
    _clean_stage(settings, store, run_week)
    themed = themes_stage(settings, store, run_week, force=force_themes)
    if not classify:
        return themed, None
    return themed, classify_stage(settings, store, run_week, force=force_classify)


def _analysis_errors() -> tuple[type[BaseException], ...]:
    from pulse.analysis.budget import RequestBudgetError
    from pulse.analysis.service import AnalysisError
    from pulse.clean import PIILeakError
    from pulse.delivery.service import DELIVERY_ERRORS
    from pulse.ingest import IngestError
    from pulse.llm import LLMError
    from pulse.report.service import ReportError
    from pulse.report.writer import NoteRejected
    from pulse.store import StoreError

    return (
        AnalysisError,
        RequestBudgetError,
        IngestError,
        PIILeakError,
        LLMError,
        StoreError,
        ReportError,
        NoteRejected,
        *DELIVERY_ERRORS,
    )


def _report_stages(
    settings: Settings, store: PulseStore, run_week: str, *, force: bool = False
) -> tuple[Any, Any]:
    """written -> validated (the dry-run pulse, Milestone M2)."""
    from pulse.report.service import validate_stage, write_stage

    written = write_stage(settings, store, run_week, force=force)
    return written, validate_stage(settings, store, run_week, force=force or not written.skipped)


def _write_summary(settings: Settings, store: PulseStore, run_week: str) -> Path:
    from pulse.summary import write_run_summary

    return write_run_summary(store, run_week, settings.storage.data_dir / "runs")


def _note_summary(written: Any, validated: Any) -> dict[str, Any]:
    w, v = written.details, validated.details
    return {
        "out_path": v.get("out_path"),
        "word_count": v.get("word_count"),
        "themes": v.get("themes"),
        "quotes": v.get("quotes"),
        "missing_quote_themes": v.get("missing_quote_themes"),
        "writer_attempts": w.get("writer_attempts"),
        "repair_history": w.get("repair_history"),
        "usage": w.get("usage"),
    }


def _resume_hint(exc: BaseException, run_week: str | None = None) -> str | None:
    from pulse.delivery.service import DELIVERY_ERRORS
    from pulse.llm import LLMTransientError

    if isinstance(exc, LLMTransientError):
        return "Progress is saved. Re-run the same command later to resume where it stopped."
    if isinstance(exc, DELIVERY_ERRORS):
        week = f" --week {run_week}" if run_week else ""
        return (
            "The note is saved in out/. Fix the problem above, then retry delivery only with "
            f"`pulse deliver{week}`."
        )
    return None


def _delivery_summary(outcome: Any) -> dict[str, Any]:
    d = outcome.details
    keys = (
        "doc_url",
        "draft_id",
        "draft_to",
        "subject",
        "created_master_doc",
        "appended",
        "revised_section",
        "note_changed",
        "reused_draft",
        "draft_confirmed",
        "driver",
        "agent_fallback",
    )
    return {"delivered": {"skipped": outcome.skipped, **{k: d.get(k) for k in keys}}}


@app.command()
def run(
    ctx: typer.Context,
    week: WeekOption = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Skip MCP delivery; write out/<week>.md.")
    ] = False,
    force: Annotated[bool, typer.Option("--force", help="Re-run stages already complete.")] = False,
    no_agent: Annotated[
        bool, typer.Option("--no-agent", help="Deliver via direct MCP calls (no LLM agent).")
    ] = False,
    result_json: ResultJson = None,
) -> None:
    """Run the full pipeline for a week (resumable and idempotent).

    Ends by appending the week to the master Google Doc and creating a Gmail draft, via MCP.
    With --dry-run it stops after validation and writes out/<week>.md. Every stage already
    complete for the week is skipped, so a run stopped by a rate limit resumes where it left
    off. --force re-runs every stage, including the Play Store fetch; on a week already in
    the Doc it appends a section marked "revised".
    """
    settings = _settings(ctx)
    from pulse.analysis.service import classify_stage, themes_stage
    from pulse.delivery.service import deliver_stage

    run_week = week or current_run_week()
    try:
        with _store(settings, run_week, lease=True) as store:
            mark = store.last_llm_call_id()
            try:
                _ingest_stage(settings, store, run_week, force=force)
                _clean_stage(settings, store, run_week, force=force)
                themes_stage(settings, store, run_week, force=force)
                classify_stage(settings, store, run_week, force=force)
                written, validated = _report_stages(settings, store, run_week, force=force)
                delivered = None
                if not dry_run:
                    delivered = deliver_stage(
                        settings, store, run_week, force=force, no_agent=no_agent
                    )
            except _analysis_errors() as exc:
                _cost_line(store, run_week, mark)
                _write_summary(settings, store, run_week)
                raise _fail_job(exc, run_week, result_json, _resume_hint(exc, run_week)) from exc
            cost = _cost_line(store, run_week, mark)
            stages = store.stage_rows(run_week)
            summary_path = _write_summary(settings, store, run_week)
            finalized = store.is_finalized(run_week)
    except KeyboardInterrupt:
        _write_result(result_json, run_week, "interrupted", exit_code=EXIT_INTERRUPTED)
        if result_json is None:
            raise
        raise typer.Exit(code=EXIT_INTERRUPTED) from None
    _write_result(result_json, run_week, "ok", exit_code=0, finalized=finalized)
    body = {"run_week": run_week, "dry_run": dry_run} | _note_summary(written, validated)
    if delivered is not None:
        body |= _delivery_summary(delivered)
    body["stages"] = {r["stage"]: r["complete"] for r in stages}
    body["llm_cost"] = cost
    body["run_summary"] = str(summary_path)
    typer.echo(json.dumps(body, indent=2, default=str))


@app.command()
def write(
    ctx: typer.Context,
    week: WeekOption = None,
    force: Annotated[
        bool, typer.Option("--force", help="Rewrite the note (new quotes and writer call).")
    ] = False,
) -> None:
    """Rank themes, pick verified quotes, write and validate the note (stages 5-6).

    Writes out/<week>.md. Runs earlier stages first if needed. A note that still fails
    validation after two repairs aborts the run; nothing is written.
    """
    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings, run_week, lease=True) as store:
        try:
            _analysis_stages(settings, store, run_week)
            written, validated = _report_stages(settings, store, run_week, force=force)
        except _analysis_errors() as exc:
            raise _fail(exc, _resume_hint(exc)) from exc
    body = {"stage": "validated", "skipped": written.skipped and validated.skipped}
    typer.echo(json.dumps(body | _note_summary(written, validated), indent=2, default=str))


@app.command()
def ingest(
    ctx: typer.Context,
    week: WeekOption = None,
    force: Annotated[
        bool, typer.Option("--force", help="Re-fetch even if data/raw/<week>.jsonl exists.")
    ] = False,
    csv: Annotated[
        Path | None,
        typer.Option("--csv", help="Import this CSV instead of the live sources.", dir_okay=False),
    ] = None,
) -> None:
    """Fetch public reviews for the week's window into data/raw/<week>.jsonl (stage 1)."""
    from pulse.ingest import IngestError

    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings, run_week, lease=True) as store:
        try:
            outcome = _ingest_stage(settings, store, run_week, force=force, csv=csv)
        except IngestError as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
    _echo_stage(outcome)


@app.command()
def clean(
    ctx: typer.Context,
    week: WeekOption = None,
    force: Annotated[
        bool, typer.Option("--force", help="Re-clean even if data/clean/<week>.jsonl exists.")
    ] = False,
) -> None:
    """Clean, filter (English, > 8 words) and PII-scrub the week's reviews (stage 2).

    Runs ingestion first if it is not complete for the week yet. The cleaned set is saved to
    data/clean/<week>.jsonl and to the run-state store.
    """
    from pulse.clean import PIILeakError
    from pulse.ingest import IngestError

    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings, run_week, lease=True) as store:
        try:
            _ingest_stage(settings, store, run_week)
            outcome = _clean_stage(settings, store, run_week, force=force)
        except (IngestError, PIILeakError) as exc:
            raise _fail(exc) from exc
    _echo_stage(outcome)


@app.command()
def themes(
    ctx: typer.Context,
    week: WeekOption = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force", help="Re-discover themes (also clears labels, so classify re-runs)."
        ),
    ] = False,
) -> None:
    """Cluster the week's reviews and discover <= 5 themes (stage 3).

    Embeds and k-means clusters locally, profiles each cluster with the LLM, then merges the
    profiles into themes and a cluster map. Runs ingest and clean first if needed.
    """
    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings, run_week, lease=True) as store:
        try:
            outcome, _ = _analysis_stages(
                settings, store, run_week, force_themes=force, classify=False
            )
        except _analysis_errors() as exc:
            raise _fail(exc, _resume_hint(exc)) from exc
    summary = {"stage": outcome.stage.value, "skipped": outcome.skipped}
    typer.echo(json.dumps(summary | _themes_summary(outcome.details), indent=2, default=str))


@app.command()
def classify(
    ctx: typer.Context,
    week: WeekOption = None,
    force: Annotated[
        bool, typer.Option("--force", help="Clear the week's labels and classify again.")
    ] = False,
) -> None:
    """Label every review with a theme (or OTHER / GENERIC) and a sentiment (stage 4).

    Labels are saved after every batch: if the LLM's rate limit or daily cap stops the run,
    re-running the command labels only what is left. Runs earlier stages first if needed.
    """
    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings, run_week, lease=True) as store:
        try:
            _, outcome = _analysis_stages(settings, store, run_week, force_classify=force)
        except _analysis_errors() as exc:
            raise _fail(exc, _resume_hint(exc)) from exc
    assert outcome is not None
    summary = {"stage": outcome.stage.value, "skipped": outcome.skipped}
    typer.echo(json.dumps(summary | _classify_summary(outcome.details), indent=2, default=str))


@app.command()
def deliver(
    ctx: typer.Context,
    week: WeekOption = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Deliver again. A week already in the Doc gets a new section marked 'revised'.",
        ),
    ] = False,
    no_agent: Annotated[
        bool, typer.Option("--no-agent", help="Direct MCP calls instead of the LLM agent.")
    ] = False,
    confirm_append: Annotated[
        bool,
        typer.Option(
            "--confirm-append",
            help="After a failed append: you checked, the week's section IS in the Doc.",
        ),
    ] = False,
    reset_master_doc: Annotated[
        bool,
        typer.Option(
            "--reset-master-doc",
            help="Forget the stored master Doc; this delivery creates a new one.",
        ),
    ] = False,
    confirm_draft: Annotated[
        bool,
        typer.Option(
            "--confirm-draft",
            help="After a draft call that didn't confirm: you checked, the draft IS in Gmail "
            "Drafts.",
        ),
    ] = False,
    retry_draft: Annotated[
        bool,
        typer.Option(
            "--retry-draft",
            help="After a draft call that didn't confirm: you checked, the draft is NOT in "
            "Gmail Drafts; create one new draft.",
        ),
    ] = False,
    only: Annotated[
        Literal["doc", "draft"] | None,
        typer.Option(
            "--only",
            help="Only append the week to the Doc, or only create the draft (direct calls).",
        ),
    ] = None,
    to: Annotated[
        str | None,
        typer.Option(
            "--to",
            help="With --only draft: address the draft to these emails (comma-separated) "
            "instead of delivery.draft_to.",
        ),
    ] = None,
    result_json: ResultJson = None,
) -> None:
    """Deliver a validated week: append it to the master Google Doc and create a Gmail draft.

    Only the delivery stage runs. A week already delivered is skipped unless a flag says
    otherwise. Nothing is ever sent: the email is saved as a draft to delivery.draft_to (or
    to --to). A recorded draft is never created twice; a draft call that didn't confirm
    blocks drafting until you check Gmail Drafts (--confirm-draft or --retry-draft).
    """
    from pulse.delivery.content import parse_recipients
    from pulse.delivery.service import deliver_stage, deliver_steps

    settings = _settings(ctx)
    run_week = week or current_run_week()
    if only is not None and (
        force or confirm_append or reset_master_doc or confirm_draft or retry_draft
    ):
        typer.secho("--only can't be combined with other delivery flags", fg="red", err=True)
        raise typer.Exit(code=2)
    if (confirm_draft or retry_draft) and (
        (confirm_draft and retry_draft) or force or confirm_append or reset_master_doc
    ):
        typer.secho(
            "--confirm-draft and --retry-draft can't be combined with each other, --force, "
            "--confirm-append or --reset-master-doc",
            fg="red",
            err=True,
        )
        raise typer.Exit(code=2)
    if to is not None:
        if only != "draft":
            typer.secho("--to needs --only draft", fg="red", err=True)
            raise typer.Exit(code=2)
        try:
            to = parse_recipients(to)
        except ValueError as exc:
            typer.secho(f"--to: {exc}", fg="red", err=True)
            raise typer.Exit(code=2) from None
    try:
        with _store(settings, run_week, lease=True) as store:
            mark = store.last_llm_call_id()
            try:
                if only is not None:
                    result = deliver_steps(
                        settings, store, run_week, frozenset({only}), draft_to=to
                    )
                    outcome = None
                else:
                    outcome = deliver_stage(
                        settings,
                        store,
                        run_week,
                        force=force,
                        no_agent=no_agent,
                        confirm_append=confirm_append,
                        reset_master_doc=reset_master_doc,
                        confirm_draft=confirm_draft,
                        retry_draft=retry_draft,
                    )
            except _analysis_errors() as exc:
                _cost_line(store, run_week, mark)
                _write_summary(settings, store, run_week)
                raise _fail_job(exc, run_week, result_json, _resume_hint(exc, run_week)) from exc
            cost = _cost_line(store, run_week, mark)
            _write_summary(settings, store, run_week)
    except KeyboardInterrupt:
        _write_result(result_json, run_week, "interrupted", exit_code=EXIT_INTERRUPTED)
        if result_json is None:
            raise
        raise typer.Exit(code=EXIT_INTERRUPTED) from None
    if outcome is None:
        _write_result(result_json, run_week, "ok", exit_code=0, step=only)
        keys = ("doc_url", "draft_id", "appended", "created_master_doc", "steps", "tool_calls")
        body = {"run_week": run_week, "stage": "delivered", "only": only}
        body |= {k: result.get(k) for k in keys} | {"llm_cost": cost}
        typer.echo(json.dumps(body, indent=2, default=str))
        return
    _write_result(result_json, run_week, "ok", exit_code=0)
    body = {"run_week": run_week, "stage": "delivered"} | _delivery_summary(outcome)
    body["tool_calls"] = outcome.details.get("tool_calls")
    body["usage"] = outcome.details.get("usage")
    body["llm_cost"] = cost
    typer.echo(json.dumps(body, indent=2, default=str))


@app.command()
def status(ctx: typer.Context, week: WeekOption = None) -> None:
    """Show stage states and artifact URLs for a week."""
    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings) as store:
        state = store.get_run(run_week)
        if state is None:
            typer.echo(json.dumps({"run_week": run_week, "status": "not_started"}, indent=2))
            return
        artifact = store.load_artifact(run_week)
        master = store.load_master_doc()
        themes = store.load_themes(run_week)
        next_stage = store.next_stage(run_week)
        classified = store.stage_details(run_week, Stage.CLASSIFIED) or {}
        validated = store.stage_details(run_week, Stage.VALIDATED) or {}
        diag = classified.get("diagnostics", {})
        report = {
            "run_week": run_week,
            "window": f"{state.window_start} .. {state.window_end}",
            "status": state.status.value,
            "finalized_at": state.finalized_at.isoformat() if state.finalized_at else None,
            "error": state.error,
            "next_stage": next_stage.value if next_stage else None,
            "stages": store.stage_rows(run_week),
            "reviews_stored": store.count_reviews(run_week),
            "reviews_labeled": len(store.load_labels(run_week)),
            "themes": [f"{t.id} {t.name}" for t in themes.themes] if themes else [],
            "classification": (
                {
                    k: diag.get(k)
                    for k in (
                        "other_share",
                        "generic_share",
                        "mean_confidence",
                        "low_confidence_share",
                        "cluster_agreement",
                        "fallback_labels",
                    )
                }
                | {
                    "warnings": classified.get("warnings", []),
                    "cache_read_ratio": classified.get("usage", {}).get("cache_read_ratio"),
                    "rate_limit_waits": classified.get("usage", {}).get("rate_limit_waits"),
                }
                if diag
                else None
            ),
            "note": (
                {k: validated.get(k) for k in ("out_path", "word_count", "themes")}
                if validated
                else None
            ),
            "master_doc": master.doc_url if master else None,
            "delivery": (
                {
                    "doc_url": artifact.doc_url,
                    "doc_append_state": artifact.doc_append_state,
                    "appended_at": (
                        artifact.appended_at.isoformat() if artifact.appended_at else None
                    ),
                    "draft_id": artifact.draft_id,
                    "superseded_draft_ids": artifact.superseded_draft_ids,
                }
                if artifact
                else None
            ),
            "updated_at": state.updated_at.isoformat(),
        }
    typer.echo(json.dumps(report, indent=2))


@app.command()
def purge(
    ctx: typer.Context,
    week: WeekOption = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report what would be deleted; delete nothing.")
    ] = False,
) -> None:
    """Delete reviews and raw/clean caches older than storage.retention_weeks.

    --week sets the reference week for the cut-off (default: current week).
    """
    from pulse.store import purge_expired

    settings = _settings(ctx)
    with _store(settings) as store:
        report = purge_expired(
            store,
            settings.storage.data_dir,
            reference_week=week or current_run_week(),
            retention_weeks=settings.storage.retention_weeks,
            dry_run=dry_run,
        )
    typer.echo(json.dumps(report.summary(), indent=2))


@app.command()
def backup(
    ctx: typer.Context,
    label: Annotated[
        str,
        typer.Option(
            "--label", help="Name for this backup, e.g. manual, offsite or seed (default manual)."
        ),
    ] = "manual",
) -> None:
    """Make a consistent, verified copy of the database in <data_dir>/backups.

    Safe while `pulse serve` or a run uses the database (SQLite's online backup API; the
    live file is never copied directly). The copy is checked with integrity_check and its
    row counts are printed. Keeps the newest 4 weekly pre-<week> backups and the newest 3 of
    every other label. Backups contain review text: keep them private.
    """
    from pulse.store.backup import BackupError, backup_database

    settings = _settings(ctx)
    try:
        report = backup_database(
            settings.storage.db_path, settings.storage.data_dir / "backups", label
        )
    except BackupError as exc:
        raise _fail(exc) from exc
    typer.echo(json.dumps(report.summary(), indent=2))


@app.command()
def restore(
    ctx: typer.Context,
    source: Annotated[
        Path,
        typer.Option(
            "--from", exists=True, dir_okay=False, help="The backup file to restore (a .db)."
        ),
    ],
) -> None:
    """Replace the database's content with a backup, then restart `pulse serve`.

    Refuses while a job is running or a week's lease is held. Checks the file's integrity,
    takes a pre-restore backup of the current database first, and copies with SQLite's
    backup API so open connections stay valid. Prints the row counts before and after.
    """
    from pulse.store.backup import BackupError, restore_database

    settings = _settings(ctx)
    try:
        report = restore_database(
            settings.storage.db_path, source, settings.storage.data_dir / "backups"
        )
    except BackupError as exc:
        raise _fail(exc) from exc
    typer.echo(json.dumps(report.summary(), indent=2))


@app.command()
def serve(
    ctx: typer.Context,
    host: Annotated[
        str | None, typer.Option("--host", help="Interface to bind (default: api.host).")
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", envvar="PORT", help="Port (default: api.port; Railway sets PORT)."),
    ] = None,
) -> None:
    """Run the dashboard API and its job worker until stopped.

    One process, one worker thread: scheduled analyses and report deliveries run one at a
    time as `pulse` subprocesses. Needs PULSE_ADMIN_TOKEN (at least 32 characters) in .env.
    With storage.require_mount set, refuses to start unless that path is a mounted volume
    holding every storage path.
    """
    import uvicorn

    from pulse.api import create_app
    from pulse.store.volume import mount_problems

    settings = _settings(ctx)
    problems = mount_problems(settings.storage)
    if problems:
        for problem in problems:
            typer.secho(f"volume guard: {problem}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)
    try:
        import os

        from pulse.config import CONFIG_ENV_VAR, DEFAULT_CONFIG_PATH

        config_path = Path(
            ctx.obj.get("config_path") or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH
        ).resolve()
        api = create_app(settings, config_path=config_path, start_worker=True)
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    host = host or settings.api.host
    port = port or settings.api.port
    log.info("serve: http://%s:%d/api/v1 (docs at /api/v1/docs)", host, port)
    uvicorn.run(api, host=host, port=port, workers=1, log_config=None, access_log=False)


@app.command("schedule")
def schedule_info(ctx: typer.Context) -> None:
    """Print the weekly schedule from config.yaml (schedule:) as JSON.

    The schedule is the only way an analysis starts. GitHub Actions
    (.github/workflows/weekly-analysis.yml) fires it, the trigger route
    (POST /api/v1/schedule/trigger) enforces it, and the dashboard shows it (GET /status).
    Starts nothing.
    """
    from datetime import UTC, datetime

    from pulse import schedule
    from pulse.weeks import IST

    cfg = _settings(ctx).schedule
    now = datetime.now(UTC)
    week = schedule.run_week_at(now)
    start = schedule.first_trigger(week, cfg)
    if start <= now:
        week = schedule.following_week(week)
        start = schedule.first_trigger(week, cfg)
    body = cfg.model_dump() | {
        "timezone": "Asia/Kolkata",
        "next_weekly_start": start.astimezone(IST).isoformat(timespec="minutes"),
        "next_weekly_run_week": week,
    }
    typer.echo(json.dumps(body, indent=2))


@app.command()
def openapi(
    ctx: typer.Context,
    out: Annotated[
        Path | None, typer.Option("--out", help="Write here instead of printing.")
    ] = None,
) -> None:
    """Print (or write) the API's OpenAPI document, e.g. --out docs/openapi.json."""
    from pulse.api import create_app

    body = json.dumps(create_app(_settings(ctx), require_token=False).openapi(), indent=2)
    if out is None:
        typer.echo(body)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body + "\n", encoding="utf-8", newline="\n")
    typer.echo(f"wrote {out}")


@app.command()
def finalize(ctx: typer.Context, week: WeekOption = None) -> None:
    """Finalise a validated week: store its featured reviews and action evidence, and make it
    read-only (it then appears on the dashboard).

    Runs automatically after validation; use it for weeks validated before finalisation
    existed (W48), or after fixing what stopped it. Checks the run's numbers add up first.
    Runs no LLM. A week already finalised is left as it is.
    """
    from pulse.analytics.finalize import FinalizeError, finalize_run

    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings) as store:
        try:
            report = finalize_run(store, run_week, settings.analytics)
        except FinalizeError as exc:
            raise _fail(exc) from exc
    typer.echo(json.dumps(report.summary(), indent=2))


@app.command("backfill-weeks")
def backfill_weeks(ctx: typer.Context, week: WeekOption = None) -> None:
    """Rebuild a run's collected-per-week counts from data/raw/<week>.jsonl.

    For runs cleaned before the clean stage saved weekly counts. Nothing is written unless the
    weekly sum equals the collected count the run recorded. Runs no LLM, changes no stage.
    """
    from pulse.clean import BackfillError, backfill_week_stats

    settings = _settings(ctx)
    run_week = week or current_run_week()
    with _store(settings) as store:
        try:
            report = backfill_week_stats(store, settings, run_week)
        except (BackfillError, FileNotFoundError) as exc:
            raise _fail(exc) from exc
    typer.echo(json.dumps(report, indent=2))


def _doctor_mcp(settings: Settings) -> None:
    """Connect, list tools and check the allowlist. Calls no tool, so nothing is written."""
    import asyncio

    from pulse.delivery.mcp_client import MCPError, open_toolbox

    async def probe() -> dict[str, Any]:
        async with open_toolbox(settings) as toolbox:
            return {
                "server_tools": toolbox.server_tools,
                "offered_to_delivery": list(toolbox.tools),
                "hidden": sorted(set(toolbox.server_tools) - set(toolbox.tools)),
            }

    try:
        typer.echo(json.dumps({"mcp": asyncio.run(probe())}, indent=2))
    except MCPError as exc:
        typer.secho(f"MCP check failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc


class SmokeReply(BaseModel):
    status: Literal["ok"]
    echo: str


@app.command()
def doctor(
    ctx: typer.Context,
    llm: Annotated[
        bool, typer.Option("--llm", help="Also send one tiny structured request to the LLM.")
    ] = False,
    mcp_check: Annotated[
        bool,
        typer.Option("--mcp", help="Also connect to the MCP server and list its tools (no calls)."),
    ] = False,
) -> None:
    """Check configuration and (optionally) the LLM and MCP connections."""
    from pulse.store.volume import mount_problems

    settings = _settings(ctx)
    run_week = current_run_week()
    volume_problems = mount_problems(settings.storage)
    start, end = review_window(run_week, settings.window.weeks)
    mcp = settings.mcp
    report = {
        "version": __version__,
        "llm_provider": settings.llm.provider,
        "model": settings.llm.model,
        "current_run_week": run_week,
        "review_window": f"{start} .. {end} ({settings.window.weeks} weeks)",
        "play_store_app_id": settings.product.play_store_app_id,
        "data_dir": str(settings.storage.data_dir),
        "out_dir": str(settings.storage.out_dir),
        "db_path": str(settings.storage.db_path),
        "require_mount": (
            str(settings.storage.require_mount) if settings.storage.require_mount else None
        ),
        "volume_ok": not volume_problems,
        "llm_api_key_in_env_or_dotenv": settings.llm_api_key() is not None,
        "mcp_server_url": None if mcp.server.is_placeholder else mcp.server.url,
        "mcp_token_in_env_or_dotenv": settings.mcp_token is not None,
        "mcp_tool_allowlist": mcp.tool_allowlist,
        "draft_to_configured": not settings.delivery.draft_to_is_placeholder,
        "master_doc_configured": settings.delivery.master_doc is not None,
    }
    typer.echo(json.dumps(report, indent=2))
    if volume_problems:
        for problem in volume_problems:
            typer.secho(f"volume guard: {problem}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    if mcp_check:
        _doctor_mcp(settings)
    if not llm:
        return

    from pulse.llm import LLMClient, LLMError

    try:
        client = LLMClient(settings.llm, api_key=settings.llm_api_key())
        result = client.structured(
            stage="smoke",
            output_model=SmokeReply,
            messages=[
                {
                    "role": "user",
                    "content": 'Health check. Return status "ok" and echo the word "groww".',
                }
            ],
            max_tokens=2000,
        )
    except LLMError as exc:
        typer.secho(f"LLM smoke test failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(
        json.dumps(
            {
                "llm_smoke": result.output.model_dump(),
                "served_by": result.reply.model,
                "attempts": result.attempts,
                "usage": client.tracker.summary()["total"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":  # pragma: no cover
    app()
