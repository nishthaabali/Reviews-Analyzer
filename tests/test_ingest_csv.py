from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pulse.config import CSVImportConfig
from pulse.ingest.base import IngestError, SourceFormatError
from pulse.ingest.csv_import import import_csv, parse_date, read_csv
from pulse.weeks import window_bounds_utc
from tests.conftest import FIXTURES

START, END = window_bounds_utc("2026-W48", 10)
EXPORT = FIXTURES / "reviews_export.csv"
MAPPING = {"review_id": "ID", "rating": "Stars", "text": "Review Text", "date": "Posted"}


def cfg(**overrides) -> CSVImportConfig:
    return CSVImportConfig(**{"columns": MAPPING, **overrides})


def test_bom_semicolon_and_mapping_with_bad_rows_reported_by_line() -> None:
    parsed = read_csv(EXPORT, cfg())
    assert parsed.rows == 6  # the blank line is ignored
    reasons = [(e.line, e.reason.split(" ")[0]) for e in parsed.errors]
    assert reasons == [(4, "rating"), (5, "unrecognised")]
    assert len(parsed.reviews) == 4


def test_import_refused_when_too_many_rows_invalid() -> None:
    with pytest.raises(SourceFormatError, match="2/6 rows invalid"):
        import_csv(EXPORT, cfg(), START, END)  # default max_invalid_share 10%


def test_import_keeps_window_and_never_reads_unmapped_columns() -> None:
    result = import_csv(EXPORT, cfg(max_invalid_share=0.5), START, END)
    assert result.kept == 3 and result.out_of_window == 1 and result.malformed == 2
    assert [r.rating for r in result.reviews] == [5, 1, 2]  # newest first
    assert result.reviews[0].review_id == hashlib.sha256(b"csv:r-1").hexdigest()
    dumped = str([r.model_dump() for r in result.reviews])
    assert "Fixture Name" not in dumped and "r-1" not in dumped


def test_missing_mapped_column_rejects_file(tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text("rating,text\n5,hello there\n", encoding="utf-8")
    with pytest.raises(SourceFormatError, match=r"missing column\(s\) \['date'\]"):
        read_csv(path, CSVImportConfig())


def test_missing_file_is_an_ingest_error(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="not found"):
        read_csv(tmp_path / "nope.csv", CSVImportConfig())


def test_without_id_column_the_id_is_derived_and_stable(tmp_path: Path) -> None:
    path = tmp_path / "noid.csv"
    path.write_text("rating,text,date\n4,Nice and simple app,2026-11-10T08:00:00Z\n", "utf-8")
    columns = {"rating": "rating", "text": "text", "date": "date"}
    a = read_csv(path, CSVImportConfig(columns=columns)).reviews[0]
    b = read_csv(path, CSVImportConfig(columns=columns)).reviews[0]
    assert a.review_id == b.review_id and len(a.review_id) == 64


@pytest.mark.parametrize(
    "value, tz, expected",
    [
        ("2026-11-20 10:00:00", "IST", datetime(2026, 11, 20, 4, 30, tzinfo=UTC)),
        ("2026-11-20 10:00:00", "UTC", datetime(2026, 11, 20, 10, 0, tzinfo=UTC)),
        ("2026-11-20T10:00:00Z", "IST", datetime(2026, 11, 20, 10, 0, tzinfo=UTC)),
        ("19/11/2026 14:30", "IST", datetime(2026, 11, 19, 9, 0, tzinfo=UTC)),
    ],
)
def test_parse_date(value: str, tz: str, expected: datetime) -> None:
    assert parse_date(value, CSVImportConfig(naive_timezone=tz)) == expected


def test_mapping_must_cover_required_fields() -> None:
    with pytest.raises(ValueError, match="date"):
        CSVImportConfig(columns={"rating": "r", "text": "t"})
