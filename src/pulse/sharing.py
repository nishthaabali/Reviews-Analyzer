"""Read-only stakeholder share links (implementation-plan P16).

* The token is ``secrets.token_urlsafe(32)``; only its sha256 is stored, so the database
  can't give a link away. The raw token is shown once, when the link is created.
* A link is pinned to one finalised analysis (its ``run_week``) and never follows later runs.
* Expiry: ``share.default_days`` (30) unless asked otherwise, at most ``share.max_days`` (90),
  and never after the run's review text is purged (D8: the Monday ``retention_weeks + 1``
  weeks after the run week, IST).
* Revocation takes effect on the next request.
* Every successful use updates ``last_accessed_at`` and ``access_count``.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Literal

from pulse.weeks import IST, week_monday

LinkState = Literal["active", "expired", "revoked"]


class ShareError(RuntimeError):
    """A link can't be created (e.g. the run's reviews are already purged)."""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def purge_at(run_week: str, retention_weeks: int) -> datetime:
    """When the run's review text becomes purgeable (see :func:`pulse.store.is_expired`):
    IST midnight of the Monday ``retention_weeks + 1`` weeks after the run week starts."""
    monday = week_monday(run_week) + timedelta(weeks=retention_weeks + 1)
    return datetime.combine(monday, time.min, tzinfo=IST).astimezone(UTC)


@dataclass(frozen=True)
class ShareLink:
    link_id: str
    run_week: str
    label: str | None
    include_report_link: bool
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    last_accessed_at: datetime | None
    access_count: int

    def state(self, now: datetime) -> LinkState:
        if self.revoked_at is not None:
            return "revoked"
        if now >= self.expires_at:
            return "expired"
        return "active"

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> ShareLink:
        def dt(v: str | None) -> datetime | None:
            return None if v is None else datetime.fromisoformat(v)

        return cls(
            link_id=r["link_id"],
            run_week=r["run_week"],
            label=r["label"],
            include_report_link=bool(r["include_report_link"]),
            created_at=datetime.fromisoformat(r["created_at"]),
            expires_at=datetime.fromisoformat(r["expires_at"]),
            revoked_at=dt(r["revoked_at"]),
            last_accessed_at=dt(r["last_accessed_at"]),
            access_count=r["access_count"],
        )


def create_link(
    conn: sqlite3.Connection,
    run_week: str,
    *,
    now: datetime,
    days: int,
    max_days: int,
    retention_weeks: int,
    label: str | None = None,
    include_report_link: bool = False,
) -> tuple[ShareLink, str]:
    """Create a link; returns it and the raw token (never stored)."""
    if not 1 <= days <= max_days:
        raise ValueError(f"a link lasts 1 to {max_days} days")
    purge = purge_at(run_week, retention_weeks)
    if purge <= now:
        raise ShareError(f"the reviews of {run_week} are past retention; it can't be shared")
    expires = min(now + timedelta(days=days), purge)
    token = secrets.token_urlsafe(32)
    link_id = secrets.token_hex(8)
    conn.execute(
        "INSERT INTO share_link (link_id, run_week, token_sha256, label, include_report_link,"
        " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            link_id,
            run_week,
            hash_token(token),
            label,
            int(include_report_link),
            now.isoformat(),
            expires.isoformat(),
        ),
    )
    link = get_link(conn, link_id)
    assert link is not None
    return link, token


def get_link(conn: sqlite3.Connection, link_id: str) -> ShareLink | None:
    row = conn.execute("SELECT * FROM share_link WHERE link_id = ?", (link_id,)).fetchone()
    return None if row is None else ShareLink.from_row(row)


def find_by_token(conn: sqlite3.Connection, token: str) -> ShareLink | None:
    row = conn.execute(
        "SELECT * FROM share_link WHERE token_sha256 = ?", (hash_token(token),)
    ).fetchone()
    return None if row is None else ShareLink.from_row(row)


def list_links(conn: sqlite3.Connection, run_week: str) -> list[ShareLink]:
    rows = conn.execute(
        "SELECT * FROM share_link WHERE run_week = ? ORDER BY created_at DESC, link_id",
        (run_week,),
    ).fetchall()
    return [ShareLink.from_row(r) for r in rows]


def revoke(conn: sqlite3.Connection, link_id: str, *, now: datetime) -> ShareLink | None:
    """Revoke a link (idempotent). ``None`` for an unknown link."""
    conn.execute(
        "UPDATE share_link SET revoked_at = COALESCE(revoked_at, ?) WHERE link_id = ?",
        (now.isoformat(), link_id),
    )
    return get_link(conn, link_id)


def record_access(conn: sqlite3.Connection, link_id: str, *, now: datetime) -> None:
    conn.execute(
        "UPDATE share_link SET last_accessed_at = ?, access_count = access_count + 1"
        " WHERE link_id = ?",
        (now.isoformat(), link_id),
    )
