
"""Read/mark points from Collector bus SQLite (read+update processed only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any


class BusConsumer:
    def __init__(self, db_path: Path, table: str = "points"):
        self.db_path = Path(db_path)
        self.table = table

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def fetch_pending(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.db_path.is_file():
            return []
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, created_at_utc
                FROM {self.table}
                WHERE processed = 0
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_processed(self, ids: list[int]) -> None:
        if not ids or not self.db_path.is_file():
            return
        with self._connect() as conn:
            conn.executemany(
                f"UPDATE {self.table} SET processed = 1 WHERE id = ?",
                [(int(i),) for i in ids],
            )
            conn.commit()

    def stats(self) -> dict[str, int]:
        if not self.db_path.is_file():
            return {"total": 0, "pending": 0, "processed": 0}
        with self._connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM {self.table}").fetchone()[0])
            pending = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {self.table} WHERE processed = 0"
                ).fetchone()[0]
            )
        return {"total": total, "pending": pending, "processed": total - pending}
