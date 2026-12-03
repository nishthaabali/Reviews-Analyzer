"""SQLite store for run state and stage outputs, keyed by ``run_week`` (architecture.md §5).

Tables (all rows belong to one ``run_week``; deleting a run cascades to its rows):

* ``run``      - one row per week: window, lifecycle status, last error.
* ``stage``    - completed-stage markers with a timestamp and a JSON summary of the stage.
* ``review``   - the cleaned, PII-scrubbed reviews of the week, plus their k-means cluster
                 and theme label (``OTHER`` / ``GENERIC`` included).
* ``theme``    - theme definitions (P4) and per-theme stats (P5), ``OTHER`` included for stats.
* ``pulse``    - the validated note as JSON, its word count and rendered Markdown.
* ``quote``    - the note's quotes with their source ``review_id`` (internal audit only).
* ``artifact`` - per week: the master Doc it was appended to, the append state
  (``none`` / ``pending`` / ``appended``) and the draft IDs, so a re-run never duplicates.
* ``delivery_target`` - the single master Google Doc, saved once when it is created.
* ``checkpoint`` - partial results of a stage that is still running (e.g. cluster profiles
                 already paid for), so a run stopped by a rate-limit cap resumes without
                 repeating LLM calls.
* ``llm_call`` - one row per LLM API call (tokens, cost estimate, stage), written as the call
                 completes, so a run paused and resumed across sessions still reports its
                 full usage. Counts only, no prompt or review text.
* ``week_stats`` - collected reviews per week of the window, and per rating within each week.
                 Aggregates only; written by the clean stage so they outlive the raw file.

Dashboard tables, created in v6 and filled by later phases: ``featured_review`` and
``action_point`` (written when a run is finalised), ``job`` and ``run_lease`` (background
runs), ``delivery_event`` (report history) and ``share_link`` (stakeholder links; only the
token's sha256 is stored).

Schema history: v1 (Phase 3); v2 adds ``review.cluster_id`` and ``checkpoint`` (Phase 4);
v3/v4 delivery state (Phase 7); v5 adds ``llm_call`` (Phase 10); v6 adds the run's product
and ``finalized_at``, ``week_stats``, the dashboard tables above and two ``review`` indexes
(P11). Every migration is additive: existing rows are kept.

The file runs in WAL mode with a 5 s busy timeout, so dashboard reads and a pipeline run can
use it at the same time without "database is locked" errors.

Raw reviewer identifiers are never stored: ``review_id`` is already a sha256 by the time a
review reaches this module, and ``CleanReview`` forbids undeclared fields.

If the database file is unreadable it is moved aside and a fresh schema is created
(EC-RUN-08): resumability for in-flight weeks is lost, nothing else is.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pulse.models import (
    OTHER_THEME_ID,
    Artifact,
    CleanReview,
    MasterDoc,
    ProductInfo,
    PulseNote,
    ReviewLabel,
    RunState,
    RunStatus,
    Stage,
    Theme,
    ThemeSet,
    ThemeStats,
    WeekStats,
    utcnow,
)
from pulse.weeks import review_window, week_monday

log = logging.getLogger(__name__)

SCHEMA_VERSION = 6
STAGE_ORDER: tuple[Stage, ...] = tuple(Stage)

# Status shown while a stage is executing (architecture.md §8 state machine).
STAGE_STATUS: dict[Stage, RunStatus] = {
    Stage.INGESTED: RunStatus.INGESTING,
    Stage.CLEANED: RunStatus.CLEANING,
    Stage.THEMED: RunStatus.THEMING,
    Stage.CLASSIFIED: RunStatus.CLASSIFYING,
    Stage.WRITTEN: RunStatus.WRITING,
    Stage.VALIDATED: RunStatus.VALIDATING,
    Stage.DELIVERED: RunStatus.DELIVERING,
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS run (
    run_week      TEXT PRIMARY KEY,
    window_start  TEXT NOT NULL,
    window_end    TEXT NOT NULL,
    status        TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    error         TEXT,
    product_name     TEXT,
    product_package  TEXT,
    product_country  TEXT,
    finalized_at     TEXT
);

CREATE TABLE IF NOT EXISTS stage (
    run_week      TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    stage         TEXT NOT NULL,
    completed_at  TEXT NOT NULL,
    details       TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_week, stage)
);

CREATE TABLE IF NOT EXISTS review (
    run_week      TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    review_id     TEXT NOT NULL,
    source        TEXT NOT NULL,
    rating        INTEGER NOT NULL,
    title         TEXT,
    text          TEXT NOT NULL,
    date          TEXT NOT NULL,
    app_version   TEXT,
    thumbs_up     INTEGER NOT NULL DEFAULT 0,
    pii_redacted  INTEGER NOT NULL,
    word_count    INTEGER NOT NULL,
    theme_id      TEXT,
    sentiment     TEXT,
    confidence    REAL,
    cluster_id    INTEGER,
    PRIMARY KEY (run_week, review_id)
);

CREATE TABLE IF NOT EXISTS theme (
    run_week      TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    theme_id      TEXT NOT NULL,
    name          TEXT NOT NULL,
    description   TEXT,
    keywords      TEXT NOT NULL DEFAULT '[]',
    count         INTEGER,
    share         REAL,
    avg_rating    REAL,
    neg_share     REAL,
    wow_delta     REAL,
    rank_score    REAL,
    PRIMARY KEY (run_week, theme_id)
);

CREATE TABLE IF NOT EXISTS pulse (
    run_week      TEXT PRIMARY KEY REFERENCES run(run_week) ON DELETE CASCADE,
    note          TEXT NOT NULL,
    word_count    INTEGER NOT NULL,
    markdown      TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quote (
    run_week      TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    position      INTEGER NOT NULL,
    theme_id      TEXT NOT NULL,
    text          TEXT NOT NULL,
    rating        INTEGER NOT NULL,
    review_id     TEXT NOT NULL,
    PRIMARY KEY (run_week, position)
);

CREATE TABLE IF NOT EXISTS artifact (
    run_week              TEXT PRIMARY KEY REFERENCES run(run_week) ON DELETE CASCADE,
    doc_id                TEXT,
    doc_url               TEXT,
    draft_id              TEXT,
    superseded_draft_ids  TEXT NOT NULL DEFAULT '[]',
    updated_at            TEXT NOT NULL,
    doc_append_state      TEXT NOT NULL DEFAULT 'none',
    appended_at           TEXT,
    note_hash             TEXT
);

CREATE TABLE IF NOT EXISTS delivery_target (
    key           TEXT PRIMARY KEY,
    doc_id        TEXT NOT NULL,
    doc_url       TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoint (
    run_week      TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    key           TEXT NOT NULL,
    value         TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (run_week, key)
);

CREATE TABLE IF NOT EXISTS llm_call (
    id                           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_week                     TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    pipeline_stage               TEXT,
    call_stage                   TEXT NOT NULL,
    model                        TEXT,
    input_tokens                 INTEGER NOT NULL DEFAULT 0,
    output_tokens                INTEGER NOT NULL DEFAULT 0,
    cache_read_input_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_creation_input_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd                     REAL NOT NULL DEFAULT 0,
    duration_s                   REAL,
    request_id                   TEXT,
    at                           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_call_week ON llm_call (run_week, id);

CREATE TABLE IF NOT EXISTS week_stats (
    run_week             TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    week_id              TEXT NOT NULL,
    start_date           TEXT NOT NULL,
    end_date             TEXT NOT NULL,
    collected            INTEGER NOT NULL,
    collected_by_rating  TEXT NOT NULL,
    PRIMARY KEY (run_week, week_id)
);

CREATE TABLE IF NOT EXISTS featured_review (
    run_week          TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    kind              TEXT NOT NULL CHECK (kind IN ('best', 'worst')),
    position          INTEGER NOT NULL,
    review_id         TEXT NOT NULL,
    selection_reason  TEXT,
    PRIMARY KEY (run_week, kind, position)
);

CREATE TABLE IF NOT EXISTS action_point (
    run_week       TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    position       INTEGER NOT NULL,
    theme_id       TEXT,
    owner_team     TEXT,
    title          TEXT NOT NULL,
    description    TEXT,
    evidence_json  TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_week, position)
);

CREATE TABLE IF NOT EXISTS job (
    job_id           TEXT PRIMARY KEY,
    kind             TEXT NOT NULL CHECK (kind IN ('analysis', 'report_doc', 'report_draft')),
    run_week         TEXT NOT NULL,
    status           TEXT NOT NULL,
    stage            TEXT,
    progress_json    TEXT NOT NULL DEFAULT '{}',
    attempt          INTEGER NOT NULL DEFAULT 0,
    next_attempt_at  TEXT,
    pid              INTEGER,
    heartbeat_at     TEXT,
    requested_at     TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,
    error            TEXT,
    log_path         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS job_one_active ON job (run_week, kind)
    WHERE status IN ('queued', 'running', 'paused');
CREATE INDEX IF NOT EXISTS job_requested ON job (requested_at);

CREATE TABLE IF NOT EXISTS run_lease (
    run_week    TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_event (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_week      TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    channel       TEXT NOT NULL CHECK (channel IN ('doc', 'email')),
    action        TEXT NOT NULL CHECK (action IN ('create_doc', 'append', 'draft')),
    status        TEXT NOT NULL CHECK (status IN ('pending', 'succeeded', 'failed', 'unknown')),
    target        TEXT,
    external_id   TEXT,
    error         TEXT,
    requested_at  TEXT NOT NULL,
    completed_at  TEXT
);
CREATE INDEX IF NOT EXISTS delivery_event_week ON delivery_event (run_week, event_id);

CREATE TABLE IF NOT EXISTS share_link (
    link_id              TEXT PRIMARY KEY,
    run_week             TEXT NOT NULL REFERENCES run(run_week) ON DELETE CASCADE,
    token_sha256         TEXT NOT NULL UNIQUE,
    label                TEXT,
    include_report_link  INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT NOT NULL,
    expires_at           TEXT NOT NULL,
    revoked_at           TEXT,
    last_accessed_at     TEXT,
    access_count         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS share_link_week ON share_link (run_week);

CREATE INDEX IF NOT EXISTS review_week_theme ON review (run_week, theme_id);
CREATE INDEX IF NOT EXISTS review_week_date ON review (run_week, date);
"""

# Additive migrations, keyed by the version that introduced them. ``CREATE TABLE IF NOT
# EXISTS`` covers new tables; columns added to existing tables are listed here.
_ADDED_COLUMNS: dict[int, list[tuple[str, str, str]]] = {
    2: [("review", "cluster_id", "INTEGER")],
    3: [
        ("artifact", "doc_append_state", "TEXT NOT NULL DEFAULT 'none'"),
        ("artifact", "appended_at", "TEXT"),
    ],
    4: [("artifact", "note_hash", "TEXT")],
    6: [
        ("run", "product_name", "TEXT"),
        ("run", "product_package", "TEXT"),
        ("run", "product_country", "TEXT"),
        ("run", "finalized_at", "TEXT"),
    ],
}
BUSY_TIMEOUT_MS = 5000
MASTER_DOC_KEY = "master_doc"
DELIVERY_CHANNELS = {"create_doc": "doc", "append": "doc", "draft": "email"}
UNCONFIRMED_EVENT_STATUSES = ("unknown", "pending")
"""A delivery event in one of these states may or may not have reached Google."""
_INSERT_LLM_CALL = (
    "INSERT INTO llm_call (run_week, pipeline_stage, call_stage, model, input_tokens,"
    " output_tokens, cache_read_input_tokens, cache_creation_input_tokens, cost_usd,"
    " duration_s, request_id, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class StoreError(RuntimeError):
    """The store was asked for something inconsistent (unknown run, unknown review, ...)."""


ANALYSIS_STAGES: tuple[Stage, ...] = STAGE_ORDER[: STAGE_ORDER.index(Stage.VALIDATED) + 1]
"""``ingested`` .. ``validated``: the stages a finalised run never runs again (D3)."""


class RunFinalizedError(StoreError):
    """An analysis stage was asked to run on a finalised week. Each week is analysed once."""

    def __init__(self, run_week: str) -> None:
        super().__init__(f"run {run_week} is finalised; it is analysed once")
        self.run_week = run_week


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _now() -> str:
    return _iso(utcnow())


class PulseStore:
    """Thin, typed access to ``data/pulse.db``. Use as a context manager to close the file."""

    def __init__(self, db_path: Path | str) -> None:
        self.path = Path(db_path)
        self.recovered_from: Path | None = None
        self._owner_thread = threading.get_ident()
        self._pending_calls: list[tuple[Any, ...]] = []
        self._pending_lock = threading.Lock()
        self._conn = self._open()

    # ------------------------------------------------------------------ lifecycle

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=BUSY_TIMEOUT_MS / 1000)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        return conn

    @staticmethod
    def _enable_wal(conn: sqlite3.Connection) -> None:
        """Write-ahead logging: API readers never block the pipeline's writer, and the
        writer never blocks them. Persistent in the file; a no-op for ``:memory:``."""
        conn.execute("PRAGMA journal_mode = WAL")

    def _open(self) -> sqlite3.Connection:
        in_memory = str(self.path) == ":memory:"
        if not in_memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            self._init_schema(conn)
            self._enable_wal(conn)
            return conn
        except sqlite3.DatabaseError as exc:
            conn.close()
            if in_memory:
                raise
            self.recovered_from = self._move_aside(exc)
            conn = self._connect()
            self._init_schema(conn)
            self._enable_wal(conn)
            return conn

    def _move_aside(self, exc: Exception) -> Path:
        """EC-RUN-08: keep the broken file (and its journals) for inspection."""
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        aside = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        self.path.replace(aside)
        for suffix in ("-journal", "-wal", "-shm"):
            side = self.path.with_name(self.path.name + suffix)
            if side.exists():
                side.replace(aside.with_name(aside.name + suffix))
        log.warning(
            "store: %s is unreadable (%s); moved to %s and recreated. "
            "In-flight weeks will re-run their stages.",
            self.path,
            exc,
            aside.name,
        )
        return aside

    @staticmethod
    def _init_schema(conn: sqlite3.Connection) -> None:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("integrity check failed")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise StoreError(
                f"database schema v{version} is newer than this code (v{SCHEMA_VERSION})"
            )
        with conn:
            conn.executescript(_SCHEMA)
            for introduced, columns in sorted(_ADDED_COLUMNS.items()):
                if version >= introduced:
                    continue
                for table, column, decl in columns:
                    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                    if column not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @property
    def connection(self) -> sqlite3.Connection:
        """The open connection, for read-only queries (:mod:`pulse.analytics`)."""
        return self._conn

    def close(self) -> None:
        if threading.get_ident() == self._owner_thread:
            self._flush_pending_calls()
        self._conn.close()

    def __enter__(self) -> PulseStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._conn:
            yield self._conn

    # ------------------------------------------------------------------ runs

    def ensure_run(
        self, run_week: str, window_weeks: int, product: ProductInfo | None = None
    ) -> RunState:
        """Create the run row for ``run_week`` if needed and return its state.

        If the configured window changed since the run was created, every stage marker is
        cleared: data computed for a different window must not be reused.

        ``product`` is copied onto the run (D9) wherever the run has none yet; once set it
        never changes, so a later config edit cannot relabel a past run.
        """
        start, end = review_window(run_week, window_weeks)
        row = self._conn.execute("SELECT * FROM run WHERE run_week = ?", (run_week,)).fetchone()
        with self._tx() as conn:
            if row is None:
                now = _now()
                conn.execute(
                    "INSERT INTO run (run_week, window_start, window_end, status, started_at,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (run_week, start.isoformat(), end.isoformat(), RunStatus.PENDING, now, now),
                )
            elif row["finalized_at"] and (row["window_start"], row["window_end"]) != (
                start.isoformat(),
                end.isoformat(),
            ):
                # D3: a finalised week keeps the window it was analysed with.
                log.warning(
                    "store %s: finalised with window %s..%s; the configured window (%s..%s)"
                    " applies to new runs only",
                    run_week,
                    row["window_start"],
                    row["window_end"],
                    start,
                    end,
                )
            elif (row["window_start"], row["window_end"]) != (start.isoformat(), end.isoformat()):
                log.warning(
                    "store %s: review window changed (%s..%s -> %s..%s); clearing stage markers",
                    run_week,
                    row["window_start"],
                    row["window_end"],
                    start,
                    end,
                )
                conn.execute("DELETE FROM stage WHERE run_week = ?", (run_week,))
                conn.execute(
                    "UPDATE run SET window_start = ?, window_end = ?, status = ?, error = NULL,"
                    " updated_at = ? WHERE run_week = ?",
                    (start.isoformat(), end.isoformat(), RunStatus.PENDING, _now(), run_week),
                )
            if product is not None:
                self._fill_product(conn, run_week, product)
        state = self.get_run(run_week)
        assert state is not None
        return state

    def set_product(self, run_week: str, product: ProductInfo) -> RunState:
        """Copy ``product`` onto an existing run where it has none yet (backfill of older
        runs). Columns already set are kept."""
        self._require_run(run_week)
        with self._tx() as conn:
            self._fill_product(conn, run_week, product)
        state = self.get_run(run_week)
        assert state is not None
        return state

    @staticmethod
    def _fill_product(conn: sqlite3.Connection, run_week: str, product: ProductInfo) -> None:
        conn.execute(
            "UPDATE run SET product_name = COALESCE(product_name, ?),"
            " product_package = COALESCE(product_package, ?),"
            " product_country = COALESCE(product_country, ?) WHERE run_week = ?",
            (product.name, product.package, product.country, run_week),
        )

    def get_run(self, run_week: str) -> RunState | None:
        row = self._conn.execute("SELECT * FROM run WHERE run_week = ?", (run_week,)).fetchone()
        if row is None:
            return None
        return RunState(
            run_week=row["run_week"],
            window_start=date.fromisoformat(row["window_start"]),
            window_end=date.fromisoformat(row["window_end"]),
            status=RunStatus(row["status"]),
            completed_stages=self.completed_stages(run_week),
            started_at=datetime.fromisoformat(row["started_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            error=row["error"],
            product_name=row["product_name"],
            product_package=row["product_package"],
            product_country=row["product_country"],
            finalized_at=(
                datetime.fromisoformat(row["finalized_at"]) if row["finalized_at"] else None
            ),
        )

    def is_finalized(self, run_week: str) -> bool:
        row = self._conn.execute(
            "SELECT finalized_at FROM run WHERE run_week = ?", (run_week,)
        ).fetchone()
        return bool(row and row["finalized_at"])

    def finalize(
        self,
        run_week: str,
        *,
        featured: Iterable[tuple[str, int, str, str | None]],
        actions: Iterable[tuple[int, str | None, str | None, str, str | None, str]],
    ) -> datetime:
        """Make the run read-only, in one transaction: replace its featured reviews
        ``(kind, position, review_id, reason)`` and action points ``(position, theme_id,
        owner_team, title, description, evidence_json)``, then set ``finalized_at``."""
        self._require_run(run_week)
        if self.is_finalized(run_week):
            raise RunFinalizedError(run_week)
        now = utcnow()
        with self._tx() as conn:
            conn.execute("DELETE FROM featured_review WHERE run_week = ?", (run_week,))
            conn.executemany(
                "INSERT INTO featured_review (run_week, kind, position, review_id,"
                " selection_reason) VALUES (?, ?, ?, ?, ?)",
                [(run_week, *f) for f in featured],
            )
            conn.execute("DELETE FROM action_point WHERE run_week = ?", (run_week,))
            conn.executemany(
                "INSERT INTO action_point (run_week, position, theme_id, owner_team, title,"
                " description, evidence_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(run_week, *a) for a in actions],
            )
            conn.execute(
                "UPDATE run SET finalized_at = ? WHERE run_week = ?", (_iso(now), run_week)
            )
        return now

    def _require_run(self, run_week: str) -> None:
        if self._conn.execute("SELECT 1 FROM run WHERE run_week = ?", (run_week,)).fetchone():
            return
        raise StoreError(f"no run for {run_week}; call ensure_run() first")

    def list_runs(self) -> list[str]:
        rows = self._conn.execute("SELECT run_week FROM run ORDER BY run_week").fetchall()
        return [r["run_week"] for r in rows]

    def set_status(self, run_week: str, status: RunStatus, error: str | None = None) -> None:
        self._require_run(run_week)
        with self._tx() as conn:
            conn.execute(
                "UPDATE run SET status = ?, error = ?, updated_at = ? WHERE run_week = ?",
                (status, error, _now(), run_week),
            )

    def record_error(self, run_week: str, error: str) -> None:
        """Attach ``error`` to the run without changing its status."""
        self._require_run(run_week)
        with self._tx() as conn:
            conn.execute(
                "UPDATE run SET error = ?, updated_at = ? WHERE run_week = ?",
                (error, _now(), run_week),
            )

    def delete_run(self, run_week: str) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM run WHERE run_week = ?", (run_week,))

    # ------------------------------------------------------------------ stages

    def completed_stages(self, run_week: str) -> list[Stage]:
        rows = self._conn.execute(
            "SELECT stage FROM stage WHERE run_week = ?", (run_week,)
        ).fetchall()
        done = {Stage(r["stage"]) for r in rows}
        return [s for s in STAGE_ORDER if s in done]

    def is_complete(self, run_week: str, stage: Stage) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM stage WHERE run_week = ? AND stage = ?", (run_week, stage)
        ).fetchone()
        return row is not None

    def next_stage(self, run_week: str) -> Stage | None:
        """The first stage, in pipeline order, that is not complete (``None`` when all are)."""
        done = set(self.completed_stages(run_week))
        return next((s for s in STAGE_ORDER if s not in done), None)

    def stage_details(self, run_week: str, stage: Stage) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT details FROM stage WHERE run_week = ? AND stage = ?", (run_week, stage)
        ).fetchone()
        return None if row is None else json.loads(row["details"])

    def update_stage_details(self, run_week: str, stage: Stage, details: dict[str, Any]) -> None:
        """Replace the saved summary of a completed stage without touching any marker.

        Used when a later stage refines an earlier stage's output (the refinement round
        updates the theme stage's cluster map).
        """
        body = json.dumps(details, default=str, sort_keys=True)
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE stage SET details = ? WHERE run_week = ? AND stage = ?",
                (body, run_week, stage),
            )
        if cur.rowcount != 1:
            raise StoreError(f"stage {stage.value} is not complete for {run_week}")

    def stage_rows(self, run_week: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT stage, completed_at FROM stage WHERE run_week = ?", (run_week,)
        ).fetchall()
        by_stage = {Stage(r["stage"]): r["completed_at"] for r in rows}
        return [
            {"stage": s.value, "complete": s in by_stage, "completed_at": by_stage.get(s)}
            for s in STAGE_ORDER
        ]

    def begin_stage(self, run_week: str, stage: Stage) -> None:
        """Mark ``stage`` as executing. Its marker and every downstream marker are cleared
        first, so a run killed mid-stage re-runs it, and later stages never reuse stale data.
        """
        self._require_run(run_week)
        if stage in ANALYSIS_STAGES and self.is_finalized(run_week):
            raise RunFinalizedError(run_week)
        downstream = [s.value for s in STAGE_ORDER[STAGE_ORDER.index(stage) :]]
        marks = ",".join("?" * len(downstream))
        with self._tx() as conn:
            conn.execute(
                f"DELETE FROM stage WHERE run_week = ? AND stage IN ({marks})",
                (run_week, *downstream),
            )
            conn.execute(
                "UPDATE run SET status = ?, error = NULL, updated_at = ? WHERE run_week = ?",
                (STAGE_STATUS[stage], _now(), run_week),
            )

    def clear_stages(self, run_week: str, stages: Iterable[Stage] | None = None) -> None:
        """Remove stage markers (all of them when ``stages`` is ``None``)."""
        with self._tx() as conn:
            if stages is None:
                conn.execute("DELETE FROM stage WHERE run_week = ?", (run_week,))
                return
            for stage in stages:
                conn.execute(
                    "DELETE FROM stage WHERE run_week = ? AND stage = ?", (run_week, stage)
                )

    def complete_stage(
        self, run_week: str, stage: Stage, details: dict[str, Any] | None = None
    ) -> None:
        """Write the stage marker. The run goes back to ``pending`` (idle, more stages to go),
        or to ``done`` once delivery completes. A killed run keeps the in-progress status
        that ``begin_stage`` set, which is how ``pulse status`` shows where it stopped."""
        self._require_run(run_week)
        body = json.dumps(details or {}, default=str, sort_keys=True)
        status = RunStatus.DONE if stage is Stage.DELIVERED else RunStatus.PENDING
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO stage (run_week, stage, completed_at, details)"
                " VALUES (?, ?, ?, ?)",
                (run_week, stage, _now(), body),
            )
            conn.execute(
                "UPDATE run SET status = ?, error = NULL, updated_at = ? WHERE run_week = ?",
                (status, _now(), run_week),
            )

    # ------------------------------------------------------------------ reviews

    def save_reviews(self, run_week: str, reviews: Iterable[CleanReview]) -> int:
        """Replace the week's review set (labels included) with ``reviews``."""
        self._require_run(run_week)
        rows = []
        for r in reviews:
            if r.run_week != run_week:
                raise StoreError(f"review {r.review_id[:12]} belongs to {r.run_week}")
            rows.append(
                (
                    run_week,
                    r.review_id,
                    r.source,
                    r.rating,
                    r.title,
                    r.text,
                    _iso(r.date),
                    r.app_version,
                    r.thumbs_up,
                    int(r.pii_redacted),
                    r.word_count,
                )
            )
        with self._tx() as conn:
            conn.execute("DELETE FROM review WHERE run_week = ?", (run_week,))
            conn.executemany(
                "INSERT INTO review (run_week, review_id, source, rating, title, text, date,"
                " app_version, thumbs_up, pii_redacted, word_count)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def load_reviews(self, run_week: str) -> list[CleanReview]:
        """The week's reviews, newest first."""
        rows = self._conn.execute(
            "SELECT * FROM review WHERE run_week = ? ORDER BY date DESC, review_id",
            (run_week,),
        ).fetchall()
        return [
            CleanReview(
                source=r["source"],
                review_id=r["review_id"],
                rating=r["rating"],
                title=r["title"],
                text=r["text"],
                date=datetime.fromisoformat(r["date"]),
                app_version=r["app_version"],
                thumbs_up=r["thumbs_up"],
                run_week=r["run_week"],
                pii_redacted=bool(r["pii_redacted"]),
                word_count=r["word_count"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------ weekly collected

    def save_week_stats(self, run_week: str, stats: Iterable[WeekStats]) -> int:
        """Replace the week's collected-per-week aggregates (written by the clean stage)."""
        self._require_run(run_week)
        rows = []
        for s in stats:
            if s.run_week != run_week:
                raise StoreError(f"week stats for {s.week_id} belong to {s.run_week}")
            rows.append(
                (
                    run_week,
                    s.week_id,
                    s.start_date.isoformat(),
                    s.end_date.isoformat(),
                    s.collected,
                    json.dumps(s.collected_by_rating, sort_keys=True),
                )
            )
        with self._tx() as conn:
            conn.execute("DELETE FROM week_stats WHERE run_week = ?", (run_week,))
            conn.executemany(
                "INSERT INTO week_stats (run_week, week_id, start_date, end_date, collected,"
                " collected_by_rating) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def load_week_stats(self, run_week: str) -> list[WeekStats]:
        """The run's weeks, oldest first (empty if never recorded)."""
        rows = self._conn.execute(
            "SELECT * FROM week_stats WHERE run_week = ? ORDER BY week_id", (run_week,)
        ).fetchall()
        return [
            WeekStats(
                run_week=r["run_week"],
                week_id=r["week_id"],
                start_date=date.fromisoformat(r["start_date"]),
                end_date=date.fromisoformat(r["end_date"]),
                collected=r["collected"],
                collected_by_rating=json.loads(r["collected_by_rating"]),
            )
            for r in rows
        ]

    def count_reviews(self, run_week: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM review WHERE run_week = ?", (run_week,)
        ).fetchone()
        return int(row[0])

    def save_labels(self, run_week: str, labels: Iterable[ReviewLabel]) -> int:
        """Set theme/sentiment on existing reviews. Unknown review IDs are an error."""
        items = list(labels)
        with self._tx() as conn:
            for label in items:
                cur = conn.execute(
                    "UPDATE review SET theme_id = ?, sentiment = ?, confidence = ?"
                    " WHERE run_week = ? AND review_id = ?",
                    (label.theme_id, label.sentiment, label.confidence, run_week, label.review_id),
                )
                if cur.rowcount != 1:
                    raise StoreError(f"unknown review {label.review_id[:12]} for {run_week}")
        return len(items)

    def clear_labels(self, run_week: str, review_ids: Iterable[str] | None = None) -> int:
        """Unset theme/sentiment for the week (or only for ``review_ids``). Returns the count."""
        sql = (
            "UPDATE review SET theme_id = NULL, sentiment = NULL, confidence = NULL"
            " WHERE run_week = ?"
        )
        with self._tx() as conn:
            if review_ids is None:
                return conn.execute(sql, (run_week,)).rowcount
            ids = list(review_ids)
            conn.executemany(sql + " AND review_id = ?", [(run_week, rid) for rid in ids])
        return len(ids)

    def save_clusters(self, run_week: str, assignment: dict[str, int]) -> int:
        """Store each review's k-means cluster. Every review of the week must be covered."""
        self._require_run(run_week)
        known = self.count_reviews(run_week)
        if len(assignment) != known:
            raise StoreError(
                f"cluster assignment covers {len(assignment)} reviews, the week has {known}"
            )
        with self._tx() as conn:
            for review_id, cluster in assignment.items():
                cur = conn.execute(
                    "UPDATE review SET cluster_id = ? WHERE run_week = ? AND review_id = ?",
                    (int(cluster), run_week, review_id),
                )
                if cur.rowcount != 1:
                    raise StoreError(f"unknown review {review_id[:12]} for {run_week}")
        return len(assignment)

    def load_clusters(self, run_week: str) -> dict[str, int]:
        """``review_id -> cluster_id`` for reviews that have a cluster."""
        rows = self._conn.execute(
            "SELECT review_id, cluster_id FROM review"
            " WHERE run_week = ? AND cluster_id IS NOT NULL",
            (run_week,),
        ).fetchall()
        return {r["review_id"]: int(r["cluster_id"]) for r in rows}

    def load_labels(self, run_week: str) -> list[ReviewLabel]:
        rows = self._conn.execute(
            "SELECT review_id, theme_id, sentiment, confidence FROM review"
            " WHERE run_week = ? AND theme_id IS NOT NULL ORDER BY review_id",
            (run_week,),
        ).fetchall()
        return [ReviewLabel(**dict(r)) for r in rows]

    def unlabeled_review_ids(self, run_week: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT review_id FROM review WHERE run_week = ? AND theme_id IS NULL"
            " ORDER BY review_id",
            (run_week,),
        ).fetchall()
        return [r["review_id"] for r in rows]

    # ------------------------------------------------------------------ themes

    def save_themes(self, run_week: str, theme_set: ThemeSet) -> None:
        """Replace the week's theme definitions. Any stats saved earlier are dropped."""
        self._require_run(run_week)
        with self._tx() as conn:
            conn.execute("DELETE FROM theme WHERE run_week = ?", (run_week,))
            conn.executemany(
                "INSERT INTO theme (run_week, theme_id, name, description, keywords)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (run_week, t.id, t.name, t.description, json.dumps(t.keywords))
                    for t in theme_set.themes
                ],
            )

    def load_themes(self, run_week: str) -> ThemeSet | None:
        rows = self._conn.execute(
            "SELECT * FROM theme WHERE run_week = ? AND theme_id != ? ORDER BY theme_id",
            (run_week, OTHER_THEME_ID),
        ).fetchall()
        if not rows:
            return None
        return ThemeSet(
            themes=[
                Theme(
                    id=r["theme_id"],
                    name=r["name"],
                    description=r["description"],
                    keywords=json.loads(r["keywords"]),
                )
                for r in rows
            ]
        )

    def save_theme_stats(self, run_week: str, stats: Iterable[ThemeStats]) -> None:
        """Upsert per-theme stats. ``OTHER`` gets a stats-only row."""
        self._require_run(run_week)
        with self._tx() as conn:
            for s in stats:
                conn.execute(
                    "INSERT INTO theme (run_week, theme_id, name, count, share, avg_rating,"
                    " neg_share, wow_delta, rank_score) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (run_week, theme_id) DO UPDATE SET count = excluded.count,"
                    " share = excluded.share, avg_rating = excluded.avg_rating,"
                    " neg_share = excluded.neg_share, wow_delta = excluded.wow_delta,"
                    " rank_score = excluded.rank_score",
                    (
                        run_week,
                        s.theme_id,
                        s.name,
                        s.count,
                        s.share,
                        s.avg_rating,
                        s.neg_share,
                        s.wow_delta,
                        s.rank_score,
                    ),
                )

    def load_theme_stats(self, run_week: str) -> list[ThemeStats]:
        """Stats rows, highest ``rank_score`` first."""
        rows = self._conn.execute(
            "SELECT * FROM theme WHERE run_week = ? AND count IS NOT NULL"
            " ORDER BY rank_score DESC, theme_id",
            (run_week,),
        ).fetchall()
        return [
            ThemeStats(
                theme_id=r["theme_id"],
                name=r["name"],
                count=r["count"],
                share=r["share"],
                avg_rating=r["avg_rating"],
                neg_share=r["neg_share"],
                wow_delta=r["wow_delta"],
                rank_score=r["rank_score"],
            )
            for r in rows
        ]

    def previous_run_week(self, run_week: str, *, with_themes: bool = True) -> str | None:
        """The latest earlier week (optionally one that has themes), for stable labels and
        week-over-week deltas. ISO week strings sort chronologically, year boundaries included.
        """
        week_monday(run_week)  # validates the format
        sql = "SELECT MAX(run_week) FROM run WHERE run_week < ?"
        if with_themes:
            sql = "SELECT MAX(run_week) FROM theme WHERE run_week < ? AND theme_id != ?"
            row = self._conn.execute(sql, (run_week, OTHER_THEME_ID)).fetchone()
        else:
            row = self._conn.execute(sql, (run_week,)).fetchone()
        return row[0]

    # ------------------------------------------------------------------ pulse & quotes

    def save_pulse(
        self, run_week: str, note: PulseNote, word_count: int, markdown: str | None = None
    ) -> None:
        self._require_run(run_week)
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO pulse (run_week, note, word_count, markdown, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (run_week, note.model_dump_json(), word_count, markdown, _now()),
            )
            conn.execute("DELETE FROM quote WHERE run_week = ?", (run_week,))
            conn.executemany(
                "INSERT INTO quote (run_week, position, theme_id, text, rating, review_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (run_week, i, q.theme_id, q.text, q.rating, q.review_id)
                    for i, q in enumerate(note.quotes)
                ],
            )

    def load_pulse(self, run_week: str) -> PulseNote | None:
        row = self._conn.execute(
            "SELECT note FROM pulse WHERE run_week = ?", (run_week,)
        ).fetchone()
        return None if row is None else PulseNote.model_validate_json(row["note"])

    def load_pulse_markdown(self, run_week: str) -> str | None:
        row = self._conn.execute(
            "SELECT markdown FROM pulse WHERE run_week = ?", (run_week,)
        ).fetchone()
        return None if row is None else row["markdown"]

    # ------------------------------------------------------------------ artifacts

    def save_artifact(self, artifact: Artifact) -> None:
        self._require_run(artifact.run_week)
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO artifact (run_week, doc_id, doc_url, draft_id,"
                " superseded_draft_ids, updated_at, doc_append_state, appended_at, note_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    artifact.run_week,
                    artifact.doc_id,
                    artifact.doc_url,
                    artifact.draft_id,
                    json.dumps(artifact.superseded_draft_ids),
                    _iso(artifact.updated_at),
                    artifact.doc_append_state,
                    _iso(artifact.appended_at) if artifact.appended_at else None,
                    artifact.note_hash,
                ),
            )

    def load_artifact(self, run_week: str) -> Artifact | None:
        row = self._conn.execute(
            "SELECT * FROM artifact WHERE run_week = ?", (run_week,)
        ).fetchone()
        if row is None:
            return None
        return Artifact(
            run_week=row["run_week"],
            doc_id=row["doc_id"],
            doc_url=row["doc_url"],
            doc_append_state=row["doc_append_state"],
            appended_at=datetime.fromisoformat(row["appended_at"]) if row["appended_at"] else None,
            note_hash=row["note_hash"],
            draft_id=row["draft_id"],
            superseded_draft_ids=json.loads(row["superseded_draft_ids"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def _update_artifact(self, run_week: str, **changes: Any) -> Artifact:
        current = self.load_artifact(run_week) or Artifact(run_week=run_week)
        updated = current.model_copy(update={**changes, "updated_at": utcnow()})
        self.save_artifact(updated)
        return updated

    def record_doc(self, run_week: str, doc_id: str, doc_url: str | None) -> Artifact:
        return self._update_artifact(run_week, doc_id=doc_id, doc_url=doc_url)

    def set_append_state(
        self,
        run_week: str,
        state: str,
        *,
        doc_id: str | None = None,
        doc_url: str | None = None,
        note_hash: str | None = None,
    ) -> Artifact:
        """Record the week's append to the master Doc: ``pending`` right before the MCP call,
        ``appended`` after it succeeded (with the fingerprint of the note it wrote), back to
        ``none`` if the server reported an error."""
        changes: dict[str, Any] = {"doc_append_state": state}
        if doc_id is not None:
            changes |= {"doc_id": doc_id, "doc_url": doc_url}
        if state == "appended":
            changes["appended_at"] = utcnow()
            if note_hash is not None:
                changes["note_hash"] = note_hash
        return self._update_artifact(run_week, **changes)

    def record_draft(self, run_week: str, draft_id: str) -> Artifact:
        """Store the week's new draft ID; a different previous one is kept as superseded."""
        current = self.load_artifact(run_week) or Artifact(run_week=run_week)
        superseded = list(current.superseded_draft_ids)
        if current.draft_id and current.draft_id != draft_id:
            superseded.append(current.draft_id)
        return self._update_artifact(run_week, draft_id=draft_id, superseded_draft_ids=superseded)

    # ------------------------------------------------------------------ delivery events

    def add_delivery_event(self, run_week: str, action: str, *, target: str | None = None) -> int:
        """Record a delivery MCP call about to be made (``pending``). ``action`` is
        ``create_doc`` / ``append`` (channel ``doc``) or ``draft`` (channel ``email``).
        Returns the event ID to finish with :meth:`finish_delivery_event`."""
        self._require_run(run_week)
        channel = DELIVERY_CHANNELS[action]
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT INTO delivery_event (run_week, channel, action, status, target,"
                " requested_at) VALUES (?, ?, ?, 'pending', ?, ?)",
                (run_week, channel, action, target, _now()),
            )
        return int(cur.lastrowid)

    def finish_delivery_event(
        self,
        event_id: int,
        status: str,
        *,
        external_id: str | None = None,
        error: str | None = None,
    ) -> None:
        """``succeeded`` (with the Doc or Draft ID), ``failed`` (the server's error) or
        ``unknown`` (transport failure: the call may or may not have landed)."""
        if status not in ("succeeded", "failed", "unknown"):
            raise StoreError(f"bad delivery event status {status!r}")
        with self._tx() as conn:
            conn.execute(
                "UPDATE delivery_event SET status = ?, external_id = ?, error = ?,"
                " completed_at = ? WHERE event_id = ? AND status = 'pending'",
                (status, external_id, (error or None) and error[:500], _now(), event_id),
            )

    def delivery_events(self, run_week: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM delivery_event WHERE run_week = ? ORDER BY event_id", (run_week,)
        ).fetchall()
        return [dict(r) for r in rows]

    def last_delivery_event(self, run_week: str, channel: str) -> dict[str, Any] | None:
        """The newest event of ``channel`` (``doc`` or ``email``) for the week, if any."""
        row = self._conn.execute(
            "SELECT * FROM delivery_event WHERE run_week = ? AND channel = ?"
            " ORDER BY event_id DESC LIMIT 1",
            (run_week, channel),
        ).fetchone()
        return None if row is None else dict(row)

    def draft_unconfirmed(self, run_week: str) -> bool:
        """The week's last draft call never confirmed: its event is ``unknown`` (transport
        failure, unreadable reply) or still ``pending`` (the process died mid-call). The draft
        may or may not be in Gmail, so nothing drafts again until a person has checked
        (``pulse deliver --confirm-draft`` or ``--retry-draft``)."""
        last = self.last_delivery_event(run_week, "email")
        return last is not None and last["status"] in UNCONFIRMED_EVENT_STATUSES

    # ------------------------------------------------------------------ master Doc

    def load_master_doc(self) -> MasterDoc | None:
        row = self._conn.execute(
            "SELECT * FROM delivery_target WHERE key = ?", (MASTER_DOC_KEY,)
        ).fetchone()
        if row is None:
            return None
        return MasterDoc(
            doc_id=row["doc_id"],
            doc_url=row["doc_url"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def save_master_doc(self, doc: MasterDoc) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO delivery_target (key, doc_id, doc_url, created_at)"
                " VALUES (?, ?, ?, ?)",
                (MASTER_DOC_KEY, doc.doc_id, doc.doc_url, _iso(doc.created_at)),
            )

    def clear_master_doc(self) -> MasterDoc | None:
        """Forget the master Doc (``pulse deliver --reset-master-doc``). The Doc itself is
        untouched; the next delivery creates a new one."""
        previous = self.load_master_doc()
        with self._tx() as conn:
            conn.execute("DELETE FROM delivery_target WHERE key = ?", (MASTER_DOC_KEY,))
        return previous

    # ------------------------------------------------------------------ checkpoints

    def save_checkpoint(self, run_week: str, key: str, value: Any) -> None:
        self._require_run(run_week)
        body = json.dumps(value, default=str, sort_keys=True)
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO checkpoint (run_week, key, value, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (run_week, key, body, _now()),
            )

    def load_checkpoint(self, run_week: str, key: str) -> Any | None:
        row = self._conn.execute(
            "SELECT value FROM checkpoint WHERE run_week = ? AND key = ?", (run_week, key)
        ).fetchone()
        return None if row is None else json.loads(row["value"])

    def delete_checkpoint(self, run_week: str, key: str) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM checkpoint WHERE run_week = ? AND key = ?", (run_week, key))

    # ------------------------------------------------------------------ LLM usage ledger

    def record_llm_call(self, run_week: str, call: dict[str, Any]) -> None:
        """Append one LLM call's usage (from :func:`pulse.obs.emit_usage`).

        SQLite connections belong to the thread that opened them, and the delivery agent makes
        its LLM calls on a worker thread. A call from another thread is written through its own
        short-lived connection (file databases) or queued until the owning thread next touches
        the ledger (in-memory databases).
        """
        row = (
            run_week,
            call.get("pipeline_stage"),
            call.get("call_stage") or "unknown",
            call.get("model"),
            int(call.get("input_tokens") or 0),
            int(call.get("output_tokens") or 0),
            int(call.get("cache_read_input_tokens") or 0),
            int(call.get("cache_creation_input_tokens") or 0),
            float(call.get("cost_usd") or 0.0),
            call.get("duration_s"),
            call.get("request_id"),
            _now(),
        )
        if threading.get_ident() == self._owner_thread:
            self._require_run(run_week)
            self._flush_pending_calls()
            with self._tx() as conn:
                conn.execute(_INSERT_LLM_CALL, row)
        elif str(self.path) == ":memory:":
            with self._pending_lock:
                self._pending_calls.append(row)
        else:
            conn = sqlite3.connect(str(self.path), timeout=30)
            try:
                with conn:
                    conn.execute(_INSERT_LLM_CALL, row)
            finally:
                conn.close()

    def _flush_pending_calls(self) -> None:
        with self._pending_lock:
            rows, self._pending_calls = self._pending_calls, []
        if rows:
            with self._tx() as conn:
                conn.executemany(_INSERT_LLM_CALL, rows)

    def last_llm_call_id(self) -> int:
        self._flush_pending_calls()
        row = self._conn.execute("SELECT MAX(id) FROM llm_call").fetchone()
        return int(row[0] or 0)

    def llm_usage(self, run_week: str, *, after_id: int = 0) -> dict[str, Any]:
        """Totals of the week's recorded LLM calls (optionally only those after ``after_id``),
        overall and by pipeline stage and by call stage."""
        self._flush_pending_calls()
        sql = (
            "SELECT {group} AS k, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens,"
            " SUM(output_tokens) AS output_tokens,"
            " SUM(cache_read_input_tokens) AS cache_read_input_tokens,"
            " SUM(cost_usd) AS cost_usd FROM llm_call WHERE run_week = ? AND id > ?"
            " {group_by}"
        )

        def rows(group: str) -> list[sqlite3.Row]:
            group_by = "" if group == "NULL" else f"GROUP BY {group} ORDER BY MIN(id)"
            return self._conn.execute(
                sql.format(group=group, group_by=group_by), (run_week, after_id)
            ).fetchall()

        def totals(r: sqlite3.Row) -> dict[str, Any]:
            return {
                "calls": int(r["calls"] or 0),
                "input_tokens": int(r["input_tokens"] or 0),
                "output_tokens": int(r["output_tokens"] or 0),
                "cache_read_input_tokens": int(r["cache_read_input_tokens"] or 0),
                "cost_usd": round(float(r["cost_usd"] or 0.0), 6),
            }

        return totals(rows("NULL")[0]) | {
            "by_pipeline_stage": {r["k"] or "none": totals(r) for r in rows("pipeline_stage")},
            "by_call_stage": {r["k"]: totals(r) for r in rows("call_stage")},
        }

    # ------------------------------------------------------------------ retention

    def review_weeks(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT run_week FROM review ORDER BY run_week"
        ).fetchall()
        return [r["run_week"] for r in rows]

    def delete_reviews(self, run_week: str) -> int:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM review WHERE run_week = ?", (run_week,))
        return cur.rowcount


def open_store(db_path: Path | str) -> PulseStore:
    return PulseStore(db_path)
