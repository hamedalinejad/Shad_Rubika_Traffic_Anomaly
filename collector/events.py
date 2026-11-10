"""
Collector operational events — only meaningful signals for Core/NOC.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
import sqlite3
from pathlib import Path
from typing import Any
from collector.sqlite_support import write_lock_for

_initialized_stores: set[tuple[str, str]] = set()

EVENT_TYPES = [
    "init",
    "loop_start",
    "loop_stop",
    "ping_ok",
    "ping_fail",
    "auth_config",
    "query_timeout",
    "query_unauthorized",
    "query_fail",
    "extract_fail",
    "datasource_query_error",
    "source_empty_result",
    "field_mapping_error",
    "collect_exception",
    "off_grid_sample",
    "new_fresh",
    "duplicate_no_new_sample",
    "stale_warning",
    "stale_error",
    "transport_failure",
    "duplicate_streak",
    "collect_failed",
    "cycle_error",
    "consecutive_fail",
    "endpoint_circuit_open",
    "endpoint_circuit_skipped",
    "freshness_retry",
    "series_preflight_failed",
    "series_config_invalid",
    "series_config_duplicate",
    "point_value_conflict",
    "worker_boundary_error",
]


class EventStore:
    def __init__(self, db_path: Path, table: str = "collector_events"):
        self.db_path = Path(db_path)
        self.table = table
        self._write_lock = write_lock_for(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _connection(self):
        """Commit/rollback transaction and always close the SQLite handle."""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init(self) -> None:
        key = (str(self.db_path.resolve()), self.table.casefold())
        if key in _initialized_stores:
            return
        with self._write_lock:
            if key in _initialized_stores:
                return
            with self._connection() as conn:
                mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                if mode != "wal":
                    conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.table} (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        level TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        series_id TEXT,
                        message TEXT NOT NULL,
                        detail_json TEXT,
                        created_at_utc TEXT NOT NULL
                            DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                    )
                    """
                )
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{self.table}_type "
                    f"ON {self.table}(event_type, id)"
                )
                # Match the operational dashboard's case-insensitive 15-minute
                # severity filters and the EventStore's grouped severity counts.
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{self.table}_level_created "
                    f"ON {self.table}(lower(level), created_at_utc)"
                )
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_{self.table}_level "
                    f"ON {self.table}(level)"
                )
                conn.commit()
            _initialized_stores.add(key)

    def emit(
        self,
        level: str,
        event_type: str,
        message: str,
        series_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        with self._write_lock:
            with self._connection() as conn:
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
                        json.dumps(detail or {}, ensure_ascii=False, allow_nan=False),
                    ),
                )
                conn.commit()

    def recent(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT id, level, event_type, series_id, message,
                       detail_json, created_at_utc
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
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT level, COUNT(*) AS c FROM {self.table} GROUP BY level"
            ).fetchall()
        return {str(r["level"]): int(r["c"]) for r in rows}

    def count_by_type(self, limit_types: int = 20) -> list[tuple[str, int]]:
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT event_type, COUNT(*) AS c
                FROM {self.table}
                GROUP BY event_type
                ORDER BY c DESC
                LIMIT ?
                """,
                (int(limit_types),),
            ).fetchall()
        return [(str(r["event_type"]), int(r["c"])) for r in rows]
