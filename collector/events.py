"""
Collector-side operational events (connection, timeout, duplicate, snap, empty).
Stored in same SQLite file, separate table. Core can later read them for alerts.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class EventStore:
    def __init__(self, db_path: Path, table: str = "collector_events"):
        self.db_path = Path(db_path)
        self.table = table
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {self.table} (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    series_id TEXT,
                    message TEXT NOT NULL,
                    detail_json TEXT,
                    created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                )
                """
            )
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{self.table}_type ON {self.table}(event_type, id)"
            )
            conn.commit()

    def emit(
        self,
        level: str,
        event_type: str,
        message: str,
        series_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                f"""
                INSERT INTO {self.table}
                (level, event_type, series_id, message, detail_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    level,
                    event_type,
                    series_id,
                    message,
                    json.dumps(detail or {}, ensure_ascii=False),
                ),
            )
            conn.commit()

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, level, event_type, series_id, message, detail_json, created_at_utc
                FROM {self.table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["detail"] = json.loads(d.pop("detail_json") or "{}")
            except Exception:
                d["detail"] = {}
            out.append(d)
        return out

    def count_by_level(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT level, COUNT(*) AS c FROM {self.table} GROUP BY level"
            ).fetchall()
        return {str(r["level"]): int(r["c"]) for r in rows}
