"""
SQLite message bus between Collector and Core.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
import re
import sqlite3
from pathlib import Path
from typing import Any

from collector.schema import SCHEMA_VERSION, TrafficPoint
from collector.sqlite_support import (
    backup_sqlite_file,
    bus_table_needs_migration,
    migrate_bus_table,
    write_lock_for,
)

log = logging.getLogger("collector.bus")

# One backup per DB file path per process (avoid spam on multi-table open).
_backed_up: set[str] = set()
_ensured_tables: set[tuple[str, str]] = set()


def row_to_raw_point(row: dict[str, Any] | Any) -> dict[str, Any]:
    """Map a Bus SQLite row to canonical RawPoint field names (A4.5.1/A4.5.2)."""
    data = dict(row)
    ts = data.get("source_timestamp_ms")
    if ts is None:
        ts = data.get("timestamp_ms")
    val = data.get("value_raw")
    if val is None:
        val = data.get("value")
    out = {
        "id": data.get("id"),
        "series_id": str(data.get("series_id") or ""),
        # Preserve the SQLite scalar exactly. Core must reject fractional,
        # non-finite, or otherwise malformed timestamps instead of accepting
        # a truncated instant produced by int(float_timestamp).
        "source_timestamp_ms": ts,
        "timestamp_ms": ts,
        "value_raw": val,
        "value": val,
        "source": data.get("source"),
        "collected_at_utc": data.get("collected_at_utc"),
        "source_lag_seconds": data.get("source_lag_seconds"),
        "query_identity": data.get("query_identity") or data.get("source") or "",
        "query_hash": data.get("query_hash") or "",
        "grid_status": data.get("grid_status") or "on_grid",
        "schema_version": data.get("schema_version") if data.get("schema_version") is not None else SCHEMA_VERSION,
        "processed": data.get("processed"),
        "created_at_utc": data.get("created_at_utc"),
    }
    if "_table" in data:
        out["_table"] = data["_table"]
    return out


def _values_equal(a: Any, b: Any) -> bool:
    """Compare stored vs incoming values without silent int coercion bias."""
    if a is None or b is None:
        return a is None and b is None
    try:
        fa = float(a)
        fb = float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    if fa != fa or fb != fb:
        return False
    return fa == fb


class PointBus:
    """Append-only style queue with processed flag. One SQLite file, many tables."""

    _TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    def __init__(self, db_path: Path, table: str):
        self.db_path = Path(db_path)
        self.table = self._safe_table(table)
        self._write_lock = write_lock_for(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @classmethod
    def _safe_table(cls, table: str) -> str:
        name = str(table).strip()
        if not cls._TABLE_RE.match(name):
            raise ValueError(f"Invalid bus table name: {table!r}")
        return name

    def ensure_table(self, table: str | None = None) -> str:
        """Create/migrate table if needed; return validated table name."""
        name = self._safe_table(table or self.table)
        self.ensure_tables([name])
        return name

    def ensure_tables(self, tables: list[str] | tuple[str, ...]) -> list[str]:
        """Atomically initialize a Registry table set with one SQLite connection."""
        names = list(dict.fromkeys(self._safe_table(item) for item in tables))
        if not names:
            return []
        db_key = str(self.db_path.resolve())
        pending = [
            name for name in names
            if (db_key, name.casefold()) not in _ensured_tables
        ]
        if not pending:
            return names
        with self._write_lock:
            pending = [
                name for name in names
                if (db_key, name.casefold()) not in _ensured_tables
            ]
            if not pending:
                return names
            with self._connection() as conn:
                mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                if mode != "wal":
                    conn.execute("PRAGMA journal_mode=WAL;")
                for name in pending:
                    self._create_table(conn, name)
                conn.commit()
            _ensured_tables.update((db_key, name.casefold()) for name in pending)
        return names

    def for_table(self, table: str) -> "PointBus":
        """Return a bus bound to another table in the same SQLite file."""
        other = PointBus.__new__(PointBus)
        other.db_path = self.db_path
        other.table = self._safe_table(table)
        other._write_lock = write_lock_for(other.db_path)
        other.ensure_table(other.table)
        return other

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    @contextmanager
    def _connection(self):
        """Commit/rollback like sqlite's context manager and always close the handle."""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _ensure_table_once(self, table: str) -> None:
        """Compatibility wrapper for callers that initialize one table."""
        self.ensure_tables([table])

    def _maybe_backup(self) -> None:
        key = str(self.db_path.resolve())
        if key in _backed_up:
            return
        if self.db_path.is_file():
            path = backup_sqlite_file(self.db_path, reason="bus_rawpoint_migration")
            if path is not None:
                log.info("Bus SQLite backup created: %s", path)
        _backed_up.add(key)

    def _create_table(self, conn: sqlite3.Connection, table: str) -> None:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                value REAL NOT NULL,
                source TEXT,
                collected_at_utc TEXT,
                processed INTEGER NOT NULL DEFAULT 0,
                created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                source_timestamp_ms INTEGER,
                value_raw REAL,
                query_identity TEXT,
                query_hash TEXT,
                grid_status TEXT,
                schema_version INTEGER,
                UNIQUE(series_id, timestamp_ms)
            )
            """
        )
        # Migration checks are metadata/marker-only for canonical tables. Back up
        # the database only when this table actually needs a schema/data migration.
        if bus_table_needs_migration(conn, table):
            self._maybe_backup()
        report = migrate_bus_table(conn, table)
        if report.get("actions"):
            log.debug("migrated bus table %s actions=%s", table, report.get("actions"))

        conn.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_{table}_pending
            ON {table}(processed, id)
            """
        )
        # The System Status API orders by this exact fallback timestamp
        # expression. An expression index lets SQLite seek the newest point
        # instead of sorting/scanning the full historical table.
        conn.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_{table}_series_source_ts
            ON {table}(series_id, COALESCE(source_timestamp_ms, timestamp_ms) DESC)
            """
        )
        # Retire the earlier non-composite expression index after the
        # series-prefixed index exists; it could not satisfy filtered lookups.
        conn.execute(f"DROP INDEX IF EXISTS idx_{table}_source_ts")

        # Exact counters make dashboard totals independent of historical table
        # size. Triggers update these values in the same transaction as each
        # insert/processed-state change, so the counters cannot lag a commit.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collector_bus_stats (
                table_name TEXT NOT NULL,
                series_id TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0 CHECK(total >= 0),
                pending INTEGER NOT NULL DEFAULT 0 CHECK(pending >= 0 AND pending <= total),
                PRIMARY KEY(table_name, series_id)
            ) WITHOUT ROWID
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collector_bus_stats_state (
                table_name TEXT PRIMARY KEY,
                initialized_at_utc TEXT NOT NULL
                    DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
            ) WITHOUT ROWID
            """
        )
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS trg_{table}_stats_insert
            AFTER INSERT ON {table}
            BEGIN
                INSERT INTO collector_bus_stats(table_name, series_id, total, pending)
                VALUES ('{table}', NEW.series_id, 1,
                        CASE WHEN NEW.processed = 0 THEN 1 ELSE 0 END)
                ON CONFLICT(table_name, series_id) DO UPDATE SET
                    total = total + 1,
                    pending = pending + excluded.pending;
            END
            """
        )
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS trg_{table}_stats_processed
            AFTER UPDATE OF processed ON {table}
            WHEN OLD.processed != NEW.processed
            BEGIN
                UPDATE collector_bus_stats
                SET pending = pending
                    + CASE WHEN NEW.processed = 0 THEN 1 ELSE 0 END
                    - CASE WHEN OLD.processed = 0 THEN 1 ELSE 0 END
                WHERE table_name = '{table}' AND series_id = NEW.series_id;
            END
            """
        )
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS trg_{table}_stats_delete
            AFTER DELETE ON {table}
            BEGIN
                UPDATE collector_bus_stats
                SET total = total - 1,
                    pending = pending - CASE WHEN OLD.processed = 0 THEN 1 ELSE 0 END
                WHERE table_name = '{table}' AND series_id = OLD.series_id;
                DELETE FROM collector_bus_stats
                WHERE table_name = '{table}' AND series_id = OLD.series_id
                  AND total <= 0;
            END
            """
        )
        initialized = conn.execute(
            "SELECT 1 FROM collector_bus_stats_state WHERE table_name = ?",
            (table,),
        ).fetchone()
        if initialized is None:
            # One-time bootstrap for existing databases. The state marker also
            # distinguishes a genuinely empty table from an uninitialized one.
            conn.execute(
                "DELETE FROM collector_bus_stats WHERE table_name = ?",
                (table,),
            )
            conn.execute(
                f"""
                INSERT INTO collector_bus_stats(table_name, series_id, total, pending)
                SELECT ?, series_id, COUNT(*),
                       SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END)
                FROM {table}
                GROUP BY series_id
                """,
                (table,),
            )
            conn.execute(
                "INSERT OR IGNORE INTO collector_bus_stats_state(table_name) VALUES (?)",
                (table,),
            )

    def _init_db(self) -> None:
        self._ensure_table_once(self.table)

    def publish(self, point: TrafficPoint) -> bool:
        """Insert a point and return True only when a new row was written."""
        inserted, _value_conflict, _stored_value = self.publish_detailed(point)
        return inserted

    def latest_timestamp_ms(self, series_id: str) -> int | None:
        """Return the newest source epoch-millisecond timestamp already persisted."""
        sid = str(series_id or "").strip()
        if not sid:
            return None
        with self._connection() as conn:
            row = conn.execute(
                f"SELECT MAX(COALESCE(source_timestamp_ms, timestamp_ms)) "
                f"FROM {self.table} WHERE series_id = ?",
                (sid,),
            ).fetchone()
        value = row[0] if row is not None else None
        return int(value) if value is not None else None

    def publish_detailed(self, point: TrafficPoint) -> tuple[bool, bool, Any]:
        """Insert idempotently; detect conflicting value at same logical key.

        Logical identity: (series_id, source_timestamp_ms)  [A4.3]
        - same value → duplicate, no-op
        - different value → conflict flag, first stored value retained (no overwrite)
        """
        # TrafficPoint is mutable. Revalidate its public fields at the
        # persistence boundary so post-construction mutation cannot bypass
        # timestamp/value/schema invariants.
        point.__post_init__()
        ts = int(point.source_timestamp_ms)
        val = float(point.value_raw)
        with self._write_lock:
            with self._connection() as conn:
                try:
                    conn.execute(
                        f"""
                        INSERT INTO {self.table}
                        (series_id, timestamp_ms, value,
                         source_timestamp_ms, value_raw,
                         source, collected_at_utc, source_lag_seconds,
                         query_identity, query_hash, grid_status, schema_version,
                         processed)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                        """,
                        (
                            point.series_id,
                            ts,
                            val,
                            ts,
                            val,
                            point.source,
                            point.collected_at_utc,
                            point.source_lag_seconds,
                            point.query_identity or point.source,
                            point.query_hash or "",
                            point.grid_status or "on_grid",
                            int(point.schema_version or SCHEMA_VERSION),
                        ),
                    )
                    conn.commit()
                    return True, False, None
                except sqlite3.IntegrityError as exc:
                    error_text = str(exc).lower()
                    expected_unique = (
                        "unique constraint failed" in error_text
                        and f"{self.table}.series_id".lower() in error_text
                        and (
                            f"{self.table}.timestamp_ms".lower() in error_text
                            or f"{self.table}.source_timestamp_ms".lower() in error_text
                        )
                    )
                    if not expected_unique:
                        raise
                    row = conn.execute(
                        f"""
                        SELECT value, value_raw, source_timestamp_ms, timestamp_ms
                        FROM {self.table}
                        WHERE series_id = ? AND timestamp_ms = ?
                        LIMIT 1
                        """,
                        (point.series_id, ts),
                    ).fetchone()
                    if row is None:
                        raise
                    stored = row["value_raw"] if row["value_raw"] is not None else row["value"]
                    conflict = not _values_equal(stored, val)
                    return False, conflict, stored

    def fetch_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 100_000:
            raise ValueError("limit must be an integer between 0 and 100000")
        if limit == 0:
            return []
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value,
                       source_timestamp_ms, value_raw,
                       source, collected_at_utc, source_lag_seconds,
                       query_identity, query_hash, grid_status, schema_version,
                       created_at_utc
                FROM {self.table}
                WHERE processed = 0
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [row_to_raw_point(r) for r in rows]

    def mark_processed(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._write_lock:
            with self._connection() as conn:
                conn.executemany(
                    f"UPDATE {self.table} SET processed = 1 WHERE id = ?",
                    [(int(i),) for i in ids],
                )
                conn.commit()

    def stats(self) -> dict[str, int]:
        """Return exact per-table counters without scanning the point history."""
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(total), 0) AS total,
                       COALESCE(SUM(pending), 0) AS pending
                FROM collector_bus_stats
                WHERE table_name = ?
                """,
                (self.table,),
            ).fetchone()
        total = int(row["total"] or 0) if row is not None else 0
        pending = int(row["pending"] or 0) if row is not None else 0
        return {"total": total, "pending": pending, "processed": max(0, total - pending)}

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 100_000:
            raise ValueError("limit must be an integer between 0 and 100000")
        if limit == 0:
            return []
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value,
                       source_timestamp_ms, value_raw,
                       source, collected_at_utc, source_lag_seconds,
                       query_identity, query_hash, grid_status, schema_version,
                       processed, created_at_utc
                FROM {self.table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [row_to_raw_point(r) for r in rows]
