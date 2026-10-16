"""
SQLite message bus between Collector and Core.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from collector.schema import TrafficPoint


class PointBus:
    """Append-only style queue with processed flag."""

    def __init__(self, db_path: Path, table: str = "points"):
        self.db_path = Path(db_path)
        self.table = table
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {self.table} (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    series_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    value INTEGER NOT NULL,
                    source TEXT,
                    collected_at_utc TEXT,
                    payload_json TEXT,
                    processed INTEGER NOT NULL DEFAULT 0,
                    created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                    UNIQUE(series_id, timestamp_ms)
                )
                """
            )
            conn.execute(
                f"""
                CREATE INDEX IF NOT EXISTS idx_{self.table}_pending
                ON {self.table}(processed, id)
                """
            )
            conn.commit()

    def publish(self, point: TrafficPoint) -> bool:
        """
        Insert point. Returns True if inserted, False if duplicate.
        """
        payload = json.dumps(point.to_dict(), ensure_ascii=False)
        with self._connect() as conn:
            try:
                conn.execute(
                    f"""
                    INSERT INTO {self.table}
                    (series_id, timestamp_ms, value, source, collected_at_utc, payload_json, processed)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        point.series_id,
                        point.timestamp_ms,
                        point.value,
                        point.source,
                        point.collected_at_utc,
                        payload,
                    ),
                )
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def fetch_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, payload_json, created_at_utc
                FROM {self.table}
                WHERE processed = 0
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_processed(self, ids: list[int]) -> None:
        if not ids:
            return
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
                       collected_at_utc, processed, created_at_utc
                FROM {self.table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

