"""Crash-safe archival of processed raw Collector Bus rows.

Only raw Bus tables are archived. Evaluations, events, Core state and failure
ledgers are intentionally outside this component.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collector.config_loader import resolve_bus_path
from src.utils import ROOT_DIR

logger = logging.getLogger("collector.raw_archive")

ARCHIVE_DB_RELATIVE = Path("data/history/collector/collector_history.sqlite")
RUN_INTERVAL_SECONDS = 12 * 60 * 60
KEEP_HOURS = 6
BATCH_SIZE = 2_000
SQLITE_TIMEOUT_SECONDS = 60


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe_identifier(value: str) -> str:
    name = str(value)
    if not name or not (name[0].isalpha() or name[0] == "_") or not all(
        ch.isalnum() or ch == "_" for ch in name
    ):
        raise ValueError(f"Unsafe SQLite table identifier: {value!r}")
    return '"' + name.replace('"', '""') + '"'


def archive_path() -> Path:
    return (ROOT_DIR / ARCHIVE_DB_RELATIVE).resolve()


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=SQLITE_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def _managed(path: Path):
    conn = _connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _initialize_archive(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _managed(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS raw_archive_state (
                state_key TEXT PRIMARY KEY,
                state_value TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            ) WITHOUT ROWID
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS raw_archive_runs (
                run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at_utc TEXT NOT NULL,
                finished_at_utc TEXT,
                cutoff_utc TEXT NOT NULL,
                status TEXT NOT NULL,
                rows_copied INTEGER NOT NULL DEFAULT 0,
                rows_deleted INTEGER NOT NULL DEFAULT 0,
                tables_processed INTEGER NOT NULL DEFAULT 0,
                error TEXT
            )
            """
        )


def _state_value(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute(
        "SELECT state_value FROM raw_archive_state WHERE state_key=?", (key,)
    ).fetchone()
    return str(row[0]) if row else None


def _set_state(conn: sqlite3.Connection, key: str, value: str, now: str) -> None:
    conn.execute(
        """
        INSERT INTO raw_archive_state(state_key, state_value, updated_at_utc)
        VALUES (?, ?, ?)
        ON CONFLICT(state_key) DO UPDATE SET
            state_value=excluded.state_value,
            updated_at_utc=excluded.updated_at_utc
        """,
        (key, value, now),
    )


def _ensure_archive_table(
    source: sqlite3.Connection, archive: sqlite3.Connection, table: str
) -> list[str]:
    quoted = _safe_identifier(table)
    source_def = source.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not source_def or not source_def[0]:
        raise RuntimeError(f"Raw Bus table does not exist in source database: {table}")

    existing = archive.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not existing:
        # The original CREATE TABLE statement preserves column definitions,
        # primary key and UNIQUE(series_id, timestamp_ms) semantics.
        archive.execute(str(source_def[0]))
    columns = [
        str(row[1])
        for row in source.execute(f"PRAGMA table_info({quoted})").fetchall()
    ]
    archive_columns = [
        str(row[1])
        for row in archive.execute(f"PRAGMA table_info({quoted})").fetchall()
    ]
    if columns != archive_columns:
        raise RuntimeError(
            f"Archive schema mismatch for {table}: source={columns!r}, archive={archive_columns!r}"
        )
    # History lookups by ingestion time and series stay efficient without
    # copying operational Bus triggers/counters into the archive.
    archive.execute(
        f"CREATE INDEX IF NOT EXISTS {_safe_identifier('idx_archive_' + table + '_created')} "
        f"ON {quoted}(created_at_utc, series_id)"
    )
    source.execute(
        f"CREATE INDEX IF NOT EXISTS {_safe_identifier('idx_' + table + '_archive_eligible')} "
        f"ON {quoted}(created_at_utc, id) WHERE processed=1"
    )
    return columns


def _archive_table(
    source_path: Path,
    archive_path_value: Path,
    table: str,
    cutoff: str,
) -> tuple[int, int]:
    quoted = _safe_identifier(table)
    with _managed(source_path) as source, _managed(archive_path_value) as archive:
        columns = _ensure_archive_table(source, archive, table)
        # Destination schema is committed before any source row is selected.
    # Re-open connections explicitly for bounded batches and crash recovery.
    copied_total = 0
    deleted_total = 0
    column_sql = ", ".join(_safe_identifier(name) for name in columns)
    placeholders = ", ".join("?" for _ in columns)
    id_index = columns.index("id")

    while True:
        with _managed(source_path) as source:
            rows = source.execute(
                f"SELECT {column_sql} FROM {quoted} "
                "WHERE processed=1 AND created_at_utc < ? ORDER BY id LIMIT ?",
                (cutoff, BATCH_SIZE),
            ).fetchall()
        if not rows:
            break

        payload = [tuple(row[name] for name in columns) for row in rows]
        ids = [row["id"] for row in rows]

        # Idempotent copy: if a previous attempt committed the archive but
        # stopped before deletion, the existing rows are verified, not duplicated.
        with _managed(archive_path_value) as archive:
            archive.execute("BEGIN IMMEDIATE")
            archive.executemany(
                f"INSERT OR IGNORE INTO {quoted} ({column_sql}) VALUES ({placeholders})",
                payload,
            )
            # Verify in bounded IN-queries rather than issuing one SELECT
            # per row; keep each query below SQLite's conservative 999-bind limit.
            for offset in range(0, len(payload), 500):
                expected_chunk = payload[offset:offset + 500]
                chunk_ids = [row[id_index] for row in expected_chunk]
                marks = ", ".join("?" for _ in chunk_ids)
                archived_rows = archive.execute(
                    f"SELECT {column_sql} FROM {quoted} WHERE id IN ({marks})",
                    chunk_ids,
                ).fetchall()
                archived_by_id = {row["id"]: row for row in archived_rows}
                for expected in expected_chunk:
                    archived = archived_by_id.get(expected[id_index])
                    if archived is None or tuple(archived[name] for name in columns) != expected:
                        raise RuntimeError(
                            f"Archive verification failed for {table} row id={expected[id_index]}"
                        )
            archive.commit()

        # Delete only after every row in this batch is durable and verified in
        # the archive. Re-check processed/cutoff so pending Core rows are never
        # removed, even if their state changed while the copy was running.
        with _managed(source_path) as source:
            source.execute("BEGIN IMMEDIATE")
            delete_cursor = source.executemany(
                f"DELETE FROM {quoted} WHERE id=? AND processed=1 AND created_at_utc < ?",
                [(row_id, cutoff) for row_id in ids],
            )
            # cursor.rowcount excludes the Bus stats trigger's own UPDATEs.
            deleted = max(0, int(delete_cursor.rowcount))
            source.commit()

        copied_total += len(rows)
        deleted_total += deleted
        if deleted != len(rows):
            logger.warning(
                "Raw archive row count changed during copy for table=%s copied=%d deleted=%d; "
                "remaining rows will be reconciled on the next run",
                table, len(rows), deleted,
            )
            # Do not loop on a row that no longer meets the filter; the next
            # query will naturally skip it. Any already-archived duplicate is safe.
    return copied_total, deleted_total


def run_if_due(cfg: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Create archive storage and run when 12h elapsed since last success."""
    destination = archive_path()
    _initialize_archive(destination)
    now = _utc_now()
    now_text = _stamp(now)
    cutoff_dt = now - timedelta(hours=KEEP_HOURS)
    cutoff = _stamp(cutoff_dt)

    with _managed(destination) as archive:
        last_success = _state_value(archive, "last_success_epoch")
        if not force and last_success is not None:
            try:
                elapsed = now.timestamp() - float(last_success)
            except (TypeError, ValueError):
                elapsed = RUN_INTERVAL_SECONDS
            if elapsed < RUN_INTERVAL_SECONDS:
                return {
                    "status": "not_due",
                    "next_run_in_seconds": max(0, int(RUN_INTERVAL_SECONDS - elapsed)),
                    "archive_path": str(destination),
                }
        cursor = archive.execute(
            """
            INSERT INTO raw_archive_runs(started_at_utc, cutoff_utc, status)
            VALUES (?, ?, 'running')
            """,
            (now_text, cutoff),
        )
        run_id = int(cursor.lastrowid)

    source_path = resolve_bus_path(cfg)
    tables = sorted({
        str(item.get("bus_table")).strip()
        for item in (cfg.get("series") or [])
        if isinstance(item, dict)
        and isinstance(item.get("bus_table"), str) and item.get("bus_table").strip()
    })
    copied_total = 0
    deleted_total = 0
    processed_tables = 0
    try:
        if not source_path.is_file():
            raise FileNotFoundError(f"Collector Bus database not found: {source_path}")
        missing_tables: list[str] = []
        for table in tables:
            # Bus tables are created lazily on first insert. A never-seen Series
            # must not abort archival for all other Series.
            with _managed(source_path) as source:
                exists = source.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone() is not None
            if not exists:
                missing_tables.append(table)
                logger.warning(
                    "Raw archive skipped missing Bus table=%s; no source rows exist to archive",
                    table,
                )
                continue
            copied, deleted = _archive_table(source_path, destination, table, cutoff)
            copied_total += copied
            deleted_total += deleted
            processed_tables += 1
        finished = _stamp(_utc_now())
        with _managed(destination) as archive:
            archive.execute(
                """
                UPDATE raw_archive_runs
                SET finished_at_utc=?, status='success', rows_copied=?,
                    rows_deleted=?, tables_processed=?
                WHERE run_id=?
                """,
                (finished, copied_total, deleted_total, processed_tables, run_id),
            )
            _set_state(archive, "last_success_epoch", str(_utc_now().timestamp()), finished)
        logger.info(
            "Raw archive completed run_id=%s tables=%d missing_tables=%d copied=%d deleted=%d cutoff=%s destination=%s",
            run_id, processed_tables, len(missing_tables), copied_total, deleted_total, cutoff, destination,
        )
        return {
            "status": "success",
            "run_id": run_id,
            "tables_processed": processed_tables,
            "tables_missing": len(missing_tables),
            "missing_table_names": missing_tables,
            "rows_copied": copied_total,
            "rows_deleted": deleted_total,
            "cutoff_utc": cutoff,
            "archive_path": str(destination),
        }
    except Exception as exc:
        finished = _stamp(_utc_now())
        with _managed(destination) as archive:
            archive.execute(
                """
                UPDATE raw_archive_runs
                SET finished_at_utc=?, status='failed', rows_copied=?,
                    rows_deleted=?, tables_processed=?, error=?
                WHERE run_id=?
                """,
                (finished, copied_total, deleted_total, processed_tables, str(exc)[:1000], run_id),
            )
        logger.exception("Raw archive failed; source rows not yet archived remain in the live Bus")
        raise
