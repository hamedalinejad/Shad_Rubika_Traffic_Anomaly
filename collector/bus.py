"""
SQLite message bus between Collector and Core.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

from collector.schema import SCHEMA_VERSION, TrafficPoint
from collector.sqlite_support import write_lock_for


def row_to_raw_point(row: dict[str, Any] | Any) -> dict[str, Any]:
    """Map a Bus SQLite row to canonical RawPoint field names (A4.5.1)."""
    data = dict(row)
    ts = data.get("source_timestamp_ms", data.get("timestamp_ms"))
    val = data.get("value_raw", data.get("value"))
    out = {
        "id": data.get("id"),
        "series_id": str(data.get("series_id") or ""),
        "source_timestamp_ms": int(ts) if ts is not None else None,
        "timestamp_ms": int(ts) if ts is not None else None,  # alias
        "value_raw": val,
        "value": val,  # alias
        "source": data.get("source"),
        "collected_at_utc": data.get("collected_at_utc"),
        "source_lag_seconds": data.get("source_lag_seconds"),
        "query_identity": data.get("query_identity") or data.get("source") or "",
        "query_hash": data.get("query_hash") or "",
        "grid_status": data.get("grid_status") or "on_grid",
        "schema_version": int(data.get("schema_version") or SCHEMA_VERSION),
        "processed": data.get("processed"),
        "created_at_utc": data.get("created_at_utc"),
    }
    if "_table" in data:
        out["_table"] = data["_table"]
    return out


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
        """Create table if missing; return validated table name."""
        name = self._safe_table(table or self.table)
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                self._create_table(conn, name)
                conn.commit()
        return name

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

    def _create_table(self, conn: sqlite3.Connection, table: str) -> None:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                value INTEGER NOT NULL,
                source TEXT,
                collected_at_utc TEXT,
                processed INTEGER NOT NULL DEFAULT 0,
                created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                UNIQUE(series_id, timestamp_ms)
            )
            """
        )
        columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "source_lag_seconds" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN source_lag_seconds REAL")

        conn.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_{table}_pending
            ON {table}(processed, id)
            """
        )

    def _init_db(self) -> None:
        with self._write_lock:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                self._create_table(conn, self.table)
                conn.commit()

    def publish(self, point: TrafficPoint) -> bool:
        """Insert a point and return True only when a new row was written."""
        inserted, _value_conflict, _stored_value = self.publish_detailed(point)
        return inserted

    def publish_detailed(self, point: TrafficPoint) -> tuple[bool, bool, int | None]:
        """Insert idempotently, also detecting a conflicting value at the same timestamp.

        The first value remains authoritative for a (series_id, timestamp_ms) key.
        A conflict is returned for explicit warning/diagnostics rather than silently
        replacing a row that may already have been consumed by Core.
        """
        with self._write_lock:
            with self._connect() as conn:
                try:
                    conn.execute(
                        f"""
                        INSERT INTO {self.table}
                        (series_id, timestamp_ms, value, source, collected_at_utc, source_lag_seconds, processed)
                        VALUES (?, ?, ?, ?, ?, ?, 0)
                        """,
                        (
                            point.series_id,
                            point.timestamp_ms,
                            point.value,
                            point.source,
                            point.collected_at_utc,
                            point.source_lag_seconds,
                        ),
                    )
                    conn.commit()
                    return True, False, None
                except sqlite3.IntegrityError as exc:
                    error_text = str(exc).lower()
                    expected_unique = (
                        "unique constraint failed" in error_text
                        and f"{self.table}.series_id".lower() in error_text
                        and f"{self.table}.timestamp_ms".lower() in error_text
                    )
                    if not expected_unique:
                        raise
                    row = conn.execute(
                        f"SELECT value FROM {self.table} WHERE series_id = ? AND timestamp_ms = ? LIMIT 1",
                        (point.series_id, point.timestamp_ms),
                    ).fetchone()
                    if row is None:
                        raise
                    stored_value = int(row["value"])
                    return False, stored_value != int(point.value), stored_value

    def fetch_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, source_lag_seconds, created_at_utc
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
            with self._connect() as conn:
                conn.executemany(
                    f"UPDATE {self.table} SET processed = 1 WHERE id = ?",
                    [(int(i),) for i in ids],
                )
                conn.commit()

    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM {self.table}").fetchone()[0]
            pending = conn.execute(
                f"SELECT COUNT(*) FROM {self.table} WHERE processed = 0"
            ).fetchone()[0]
        return {"total": int(total), "pending": int(pending), "processed": int(total) - int(pending)}

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, source_lag_seconds, processed, created_at_utc
                FROM {self.table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [row_to_raw_point(r) for r in rows]

