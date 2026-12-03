"""Run summary JSON at ``data/runs/<run_week>.json`` (implementation-plan P8 task 4).

Counts, theme distribution, validator outcome, token usage and cost, artifact links: what an
operator needs to see what a weekly run did. Built only from stage details and the store's
aggregates, and limited to named keys, so it never contains review text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pulse.models import Stage
from pulse.store import PulseStore

_USAGE_STAGES = (Stage.THEMED, Stage.CLASSIFIED, Stage.WRITTEN, Stage.DELIVERED)


def _pick(d: dict[str, Any] | None, *keys: str) -> dict[str, Any]:
    return {k: (d or {}).get(k) for k in keys}


PRICING_NOTE = "estimate at configured list prices (llm.pricing)"


def llm_usage_summary(
    store: PulseStore, run_week: str, details: dict[Stage, dict[str, Any] | None] | None = None
) -> dict[str, Any]:
    """The week's LLM calls, tokens and cost estimate.

    From the ``llm_call`` ledger (every call, across every resumed session) when it has rows.
    Weeks run before the ledger existed fall back to the stage summaries, which only hold the
    session that completed each stage, and say so in ``source``.
    """
    ledger = store.llm_usage(run_week)
    if ledger["calls"]:
        return {
            "source": "ledger",
            "calls": ledger["calls"],
            "input_tokens": ledger["input_tokens"],
            "output_tokens": ledger["output_tokens"],
            "cache_read_input_tokens": ledger["cache_read_input_tokens"],
            "cost_usd_estimate": ledger["cost_usd"],
            "by_stage": ledger["by_pipeline_stage"],
            "by_call_stage": ledger["by_call_stage"],
            "note": PRICING_NOTE,
        }
    d = details if details is not None else {s: store.stage_details(run_week, s) for s in Stage}
    usage = {s.value: (d[s] or {}).get("usage") for s in _USAGE_STAGES if d.get(s)}
    return {
        "source": "stage_details_last_session_only",
        "calls": sum((u or {}).get("calls") or 0 for u in usage.values()),
        "cost_usd_estimate": round(sum((u or {}).get("cost_usd") or 0 for u in usage.values()), 6),
        "by_stage": usage,
        "note": PRICING_NOTE + "; undercounts runs that were paused and resumed",
    }


def build_run_summary(store: PulseStore, run_week: str) -> dict[str, Any]:
    state = store.get_run(run_week)
    if state is None:
        return {"run_week": run_week, "status": "not_started"}
    d = {s: store.stage_details(run_week, s) for s in Stage}
    classified = d[Stage.CLASSIFIED] or {}
    diag = classified.get("diagnostics", {})
    artifact = store.load_artifact(run_week)
    master = store.load_master_doc()
    delivered = d[Stage.DELIVERED] or {}
    return {
        "run_week": run_week,
        "window": f"{state.window_start} .. {state.window_end}",
        "status": state.status.value,
        "error": state.error,
        "stages": {r["stage"]: r["completed_at"] for r in store.stage_rows(run_week)},
        "ingest": _pick(
            d[Stage.INGESTED],
            "reviews",
            "by_source",
            "covers_window",
            "fallbacks_used",
            "fetched_at",
        ),
        "clean": _pick(d[Stage.CLEANED], "input", "kept", "dropped_total", "pii_redacted"),
        "themes": (d[Stage.THEMED] or {}).get("themes"),
        "classification": _pick(
            diag,
            "distribution",
            "other_share",
            "generic_share",
            "mean_confidence",
            "low_confidence_share",
            "fallback_labels",
            "cluster_agreement",
        )
        | {
            "carried_over": classified.get("carried_over"),
            "refinement": classified.get("refinement"),
            "warnings": classified.get("warnings"),
        },
        "note": _pick(d[Stage.VALIDATED], "out_path", "word_count", "themes", "quotes")
        | _pick(d[Stage.WRITTEN], "writer_attempts", "repair_history"),
        "llm": llm_usage_summary(store, run_week, d),
        "delivery": {
            "master_doc": master.doc_url if master else None,
            **_pick(
                delivered,
                "draft_to",
                "subject",
                "created_master_doc",
                "appended",
                "revised_section",
                "note_changed",
                "driver",
                "agent_fallback",
            ),
        },
        "artifact": artifact.model_dump(mode="json") if artifact else None,
    }


def write_run_summary(store: PulseStore, run_week: str, runs_dir: Path) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    path = runs_dir / f"{run_week}.json"
    body = build_run_summary(store, run_week)
    path.write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")
    return path
