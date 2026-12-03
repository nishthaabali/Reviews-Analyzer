"""The processed reviews behind any chart segment or theme: filtered, sorted, paginated."""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime

from pulse.analytics.base import FilterError, RunContext, load_run
from pulse.analytics.filters import EMPTY_FILTER, ReviewFilter, compile_filter
from pulse.analytics.models import ReviewOut, ReviewPage
from pulse.weeks import week_id_of

SORTS: dict[str, str] = {
    "newest": "date DESC, review_id",
    "oldest": "date ASC, review_id",
    "rating_asc": "rating ASC, date DESC, review_id",
    "rating_desc": "rating DESC, date DESC, review_id",
    "helpful": "thumbs_up DESC, date DESC, review_id",
}
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
REVIEW_COLUMNS = (
    "review_id, source, rating, title, text, date, app_version, thumbs_up, theme_id,"
    " sentiment, pii_redacted"
)


def review_out(row: sqlite3.Row, run: RunContext) -> ReviewOut:
    when = datetime.fromisoformat(row["date"])
    return ReviewOut(
        review_id=row["review_id"],
        source=row["source"],
        rating=row["rating"],
        title=row["title"],
        text=row["text"],
        date=when,
        week_id=week_id_of(when),
        app_version=row["app_version"],
        thumbs_up=row["thumbs_up"],
        theme_id=row["theme_id"],
        theme_name=run.theme_name(row["theme_id"]),
        sentiment=row["sentiment"],
        pii_redacted=bool(row["pii_redacted"]),
    )


def list_reviews(
    conn: sqlite3.Connection,
    run_week: str,
    f: ReviewFilter = EMPTY_FILTER,
    *,
    sort: str = "newest",
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> ReviewPage:
    if sort not in SORTS:
        raise FilterError(f"sort must be one of {sorted(SORTS)}, got {sort!r}")
    if page < 1:
        raise FilterError("page must be 1 or more")
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise FilterError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
    run = load_run(conn, run_week)
    c = compile_filter(f, run)
    total = conn.execute(f"SELECT COUNT(*) FROM review WHERE {c.where}", c.params).fetchone()[0]
    rows = conn.execute(
        f"SELECT {REVIEW_COLUMNS} FROM review WHERE {c.where} ORDER BY {SORTS[sort]}"
        " LIMIT ? OFFSET ?",
        (*c.params, page_size, (page - 1) * page_size),
    ).fetchall()
    return ReviewPage(
        items=[review_out(r, run) for r in rows],
        page=page,
        page_size=page_size,
        total=total,
        total_pages=math.ceil(total / page_size),
        sort=sort,
    )
