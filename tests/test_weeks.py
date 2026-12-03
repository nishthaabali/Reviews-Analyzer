from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from pulse.weeks import review_window, run_week_for, week_monday, window_bounds_utc


@pytest.mark.parametrize(
    "day, expected",
    [
        (date(2026, 11, 23), "2026-W48"),
        (date(2026, 11, 29), "2026-W48"),
        (date(2026, 1, 1), "2026-W01"),
        (date(2027, 1, 1), "2026-W53"),  # ISO year differs from calendar year
    ],
)
def test_run_week_for(day: date, expected: str) -> None:
    assert run_week_for(day) == expected


def test_review_window_matches_architecture_example() -> None:
    # architecture.md §10: week of 23 Nov 2026, period 14 Sep - 22 Nov 2026
    assert review_window("2026-W48", 10) == (date(2026, 9, 14), date(2026, 11, 22))


@pytest.mark.parametrize("bad", ["2026-48", "2026-W00", "2026-W54", "26-W10"])
def test_malformed_week_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        week_monday(bad)


def test_week_53_only_in_long_years() -> None:
    assert week_monday("2026-W53") == date(2026, 12, 28)
    with pytest.raises(ValueError):
        week_monday("2025-W53")


def test_window_bounds_utc_uses_ist_midnights() -> None:
    start, end = window_bounds_utc("2026-W48", 10)
    assert start == datetime(2026, 9, 13, 18, 30, tzinfo=UTC)  # 2026-09-14 00:00 IST
    assert end == datetime(2026, 11, 22, 18, 30, tzinfo=UTC)  # 2026-11-23 00:00 IST (exclusive)
    assert end - start == timedelta(weeks=10)
