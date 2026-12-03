"""CSV fallback import with a configurable column mapping (§4.1, EC-ING-12).

* The header is validated against the mapping. Unmapped columns, such as a reviewer name
  column in an export, are never read.
* A BOM is stripped (``utf-8-sig``) and the delimiter is sniffed unless it is configured.
* Bad rows are rejected with their line numbers in the log. If more than
  ``max_invalid_share`` of the rows are bad, the whole import is refused.
* ``review_id`` is hashed. Without an ID column it is derived from the date and text.
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from pulse.config import CSV_REQUIRED_FIELDS, CSVImportConfig
from pulse.ingest.base import (
    IngestError,
    SourceFormatError,
    SourceResult,
    dedupe_latest,
    hash_source_id,
    in_window,
    sort_newest_first,
)
from pulse.models import RawReview
from pulse.weeks import IST

log = logging.getLogger(__name__)

SOURCE = "csv"
FALLBACK_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
    "%d-%m-%Y",
)
SNIFF_DELIMITERS = ",;\t|"


@dataclass
class RowError:
    line: int
    reason: str


@dataclass
class CSVImportResult:
    reviews: list[RawReview] = field(default_factory=list)
    rows: int = 0
    errors: list[RowError] = field(default_factory=list)

    @property
    def invalid_share(self) -> float:
        return len(self.errors) / self.rows if self.rows else 0.0


def parse_date(value: str, cfg: CSVImportConfig) -> datetime:
    value = value.strip()
    if not value:
        raise ValueError("empty date")
    parsed: datetime | None = None
    if cfg.date_format:
        parsed = datetime.strptime(value, cfg.date_format)
    else:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            for fmt in FALLBACK_DATE_FORMATS:
                try:
                    parsed = datetime.strptime(value, fmt)
                    break
                except ValueError:
                    continue
    if parsed is None:
        raise ValueError(f"unrecognised date {value!r}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST if cfg.naive_timezone == "IST" else UTC)
    return parsed.astimezone(UTC)


def _parse_int(value: str | None, *, default: int | None = None) -> int | None:
    if value is None or not value.strip():
        return default
    text = value.strip()
    as_float = float(text)  # accepts "4" and "4.0"; raises ValueError otherwise
    if not as_float.is_integer():
        raise ValueError(f"not a whole number: {text!r}")
    return int(as_float)


def _detect_dialect(sample: str, cfg: CSVImportConfig) -> type[csv.Dialect] | csv.Dialect:
    if cfg.delimiter:

        class Configured(csv.excel):
            delimiter = cfg.delimiter

        return Configured
    try:
        return csv.Sniffer().sniff(sample, delimiters=SNIFF_DELIMITERS)
    except csv.Error:
        return csv.excel


def read_csv(path: Path, cfg: CSVImportConfig) -> CSVImportResult:
    """Parse and validate every row. Raises ``SourceFormatError`` on a bad header or file."""
    if not path.is_file():
        raise IngestError(f"CSV file not found: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SourceFormatError(f"{path} is not UTF-8 text: {exc}") from exc

    reader = csv.DictReader(io.StringIO(text), dialect=_detect_dialect(text[:8192], cfg))
    header = [h.strip() for h in (reader.fieldnames or [])]
    reader.fieldnames = header
    columns = {k: v for k, v in cfg.columns.items() if v}
    missing = sorted(columns[f] for f in CSV_REQUIRED_FIELDS if columns[f] not in header)
    if missing:
        raise SourceFormatError(
            f"{path.name}: missing column(s) {missing}. Found {header}. "
            "Fix the file or ingest.csv.columns in config.yaml."
        )
    for name, col in list(columns.items()):
        if col not in header:  # optional field: treat as absent
            log.warning("csv %s: optional column %r (%s) not found; ignoring", path.name, col, name)
            del columns[name]

    result = CSVImportResult()
    for row in reader:
        line = reader.line_num
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue  # skip blank lines silently
        result.rows += 1
        try:
            result.reviews.append(_map_row(row, columns, cfg))
        except (ValueError, ValidationError) as exc:
            reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
            result.errors.append(RowError(line=line, reason=reason))
    return result


def _map_row(
    row: dict[str, str | None], columns: dict[str, str], cfg: CSVImportConfig
) -> RawReview:
    def get(name: str) -> str | None:
        col = columns.get(name)
        value = row.get(col) if col else None
        return value if isinstance(value, str) else None

    for name in CSV_REQUIRED_FIELDS:
        if name != "text" and not (get(name) or "").strip():
            raise ValueError(f"empty {name}")
    try:
        rating = _parse_int(get("rating"))
    except ValueError:
        rating = None
    if rating is None or not 1 <= rating <= 5:
        raise ValueError(f"rating must be 1-5, got {get('rating')!r}")
    when = parse_date(get("date") or "", cfg)
    body = (get("text") or "").strip()
    raw_id = (get("review_id") or "").strip() or f"{when.isoformat()}|{body}"
    return RawReview(
        source=SOURCE,
        review_id=hash_source_id(SOURCE, raw_id),
        rating=rating,
        title=(get("title") or "").strip() or None,
        text=body,
        date=when,
        app_version=(get("app_version") or "").strip() or None,
        thumbs_up=max(0, _parse_int(get("thumbs_up"), default=0) or 0),
    )


def import_csv(path: Path, cfg: CSVImportConfig, start: datetime, end: datetime) -> SourceResult:
    """Import ``path`` and keep the reviews inside ``[start, end)``."""
    parsed = read_csv(path, cfg)
    for err in parsed.errors[:50]:
        log.warning("csv %s line %d rejected: %s", path.name, err.line, err.reason)
    if len(parsed.errors) > 50:
        log.warning("csv %s: %d more rejected rows not shown", path.name, len(parsed.errors) - 50)
    if parsed.rows and parsed.invalid_share > cfg.max_invalid_share:
        raise SourceFormatError(
            f"{path.name}: {len(parsed.errors)}/{parsed.rows} rows invalid "
            f"({parsed.invalid_share:.0%} > {cfg.max_invalid_share:.0%} allowed); import refused"
        )

    result = SourceResult(source=SOURCE, fetched=parsed.rows, malformed=len(parsed.errors))
    kept = []
    for review in parsed.reviews:
        if in_window(review.date, start, end):
            kept.append(review)
        else:
            result.out_of_window += 1
    deduped = dedupe_latest(kept)
    result.duplicate_ids = len(kept) - len(deduped)
    result.reviews = sort_newest_first(deduped)
    result.pages = 1
    result.stop_reason = "file_read"
    log.info(
        "csv %s: %d rows, %d rejected, %d kept in window",
        path.name,
        parsed.rows,
        len(parsed.errors),
        result.kept,
    )
    return result
