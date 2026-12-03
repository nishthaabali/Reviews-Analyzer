from __future__ import annotations

from pathlib import Path

import pytest

from pulse.models import RunStatus, Stage
from pulse.store import STAGE_ORDER, PulseStore, run_stage, should_run

WEEK = "2026-W48"


@pytest.fixture
def store(tmp_path: Path):
    with PulseStore(tmp_path / "pulse.db") as s:
        s.ensure_run(WEEK, 10)
        yield s


class Counter:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> int:
        self.calls += 1
        return self.calls


def test_completed_stage_is_a_no_op_and_force_reruns(store: PulseStore) -> None:
    action = Counter()
    first = run_stage(store, WEEK, Stage.INGESTED, action, details=lambda n: {"n": n})
    assert not first.skipped and first.value == 1 and action.calls == 1

    again = run_stage(store, WEEK, Stage.INGESTED, action, details=lambda n: {"n": n})
    assert again.skipped and again.value is None and action.calls == 1
    assert again.details == {"n": 1}  # summary from the completed run

    forced = run_stage(store, WEEK, Stage.INGESTED, action, force=True, details=lambda n: {"n": n})
    assert not forced.skipped and action.calls == 2 and forced.details == {"n": 2}


def test_missing_outputs_rerun_a_completed_stage(store: PulseStore) -> None:
    action = Counter()
    run_stage(store, WEEK, Stage.INGESTED, action)
    outcome = run_stage(store, WEEK, Stage.INGESTED, action, outputs_present=lambda: False)
    assert not outcome.skipped and action.calls == 2


def test_rerunning_a_stage_invalidates_downstream_stages(store: PulseStore) -> None:
    for stage in STAGE_ORDER[:4]:
        run_stage(store, WEEK, stage, Counter())
    assert store.next_stage(WEEK) is Stage.WRITTEN

    run_stage(store, WEEK, Stage.CLEANED, Counter(), force=True)
    assert store.completed_stages(WEEK) == [Stage.INGESTED, Stage.CLEANED]
    assert store.next_stage(WEEK) is Stage.THEMED


def test_failure_mid_stage_leaves_it_incomplete_and_records_error(store: PulseStore) -> None:
    run_stage(store, WEEK, Stage.INGESTED, Counter())
    run_stage(store, WEEK, Stage.CLEANED, Counter())

    def boom() -> None:
        raise RuntimeError("network down")

    with pytest.raises(RuntimeError):
        run_stage(store, WEEK, Stage.CLEANED, boom, force=True)
    state = store.get_run(WEEK)
    assert state.completed_stages == [Stage.INGESTED]
    assert state.status is RunStatus.CLEANING
    assert state.error == "cleaned: RuntimeError: network down"
    assert should_run(store, WEEK, Stage.CLEANED)

    # The next attempt succeeds and clears the error.
    run_stage(store, WEEK, Stage.CLEANED, Counter())
    assert store.get_run(WEEK).error is None


@pytest.mark.parametrize("killed_during", list(STAGE_ORDER))
def test_resume_after_kill_skips_completed_stages(tmp_path: Path, killed_during: Stage) -> None:
    """eval.md P3 'Resume correctness': kill during each stage, re-run, compare results."""
    db = tmp_path / "pulse.db"
    calls: list[Stage] = []

    def pipeline(store: PulseStore, kill: Stage | None) -> dict[Stage, str]:
        results = {}
        for stage in STAGE_ORDER:

            def action(stage: Stage = stage) -> str:
                if stage is kill:
                    raise KeyboardInterrupt  # simulated kill mid-stage
                calls.append(stage)
                return f"{stage.value}-output"

            outcome = run_stage(store, WEEK, stage, action, details=lambda v: {"out": v})
            results[stage] = outcome.details["out"]
        return results

    with PulseStore(db) as store:
        store.ensure_run(WEEK, 10)
        with pytest.raises(KeyboardInterrupt):
            pipeline(store, killed_during)
    before = list(calls)
    assert before == list(STAGE_ORDER[: STAGE_ORDER.index(killed_during)])

    with PulseStore(db) as store:  # a fresh process
        final = pipeline(store, None)
        assert store.get_run(WEEK).status is RunStatus.DONE
    assert calls[len(before) :] == list(STAGE_ORDER[STAGE_ORDER.index(killed_during) :])
    assert final == {s: f"{s.value}-output" for s in STAGE_ORDER}


def test_status_follows_the_stage_being_run(store: PulseStore) -> None:
    seen: list[RunStatus] = []
    run_stage(store, WEEK, Stage.THEMED, lambda: seen.append(store.get_run(WEEK).status))
    assert seen == [RunStatus.THEMING]
    run_stage(store, WEEK, Stage.DELIVERED, lambda: None)
    assert store.get_run(WEEK).status is RunStatus.DONE
