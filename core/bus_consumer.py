"""Read/mark points from Collector bus SQLite (read+update processed only)."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

_SAFE_TABLE = re.compile(r"^[A-Za-z0-9_]+$")


class BusConsumer:
    def __init__(self, db_path: Path, table: str = "points"):
        self.db_path = Path(db_path)
        self.table = table
        self._table_cursor = 0

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _safe_table(self, table: str) -> str:
        name = str(table or self.table)
        if not _SAFE_TABLE.match(name):
            raise ValueError(f"Unsafe table name: {table!r}")
        return name

    def _table_exists(self, conn: sqlite3.Connection, table: str) -> bool:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        return row is not None

    def fetch_pending(self, limit: int = 50, tables: list[str] | None = None) -> list[dict[str, Any]]:
        """Fetch unprocessed rows from one or many series tables."""
        if not self.db_path.is_file():
            return []
        limit = max(0, int(limit))
        if limit == 0:
            return []
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in (tables or [self.table])))
        if not use_tables:
            return []

        # Fair finite batch allocation. Rotate the start when table count exceeds
        # the batch size so a stable low-ID table cannot starve the others.
        count = len(use_tables)
        start = self._table_cursor % count
        ordered = use_tables[start:] + use_tables[:start]
        base, remainder = divmod(limit, count)
        quotas = {table: base for table in ordered}
        if base == 0:
            for table in ordered[:limit]:
                quotas[table] = 1
            self._table_cursor = (start + limit) % count
        else:
            for table in ordered[:remainder]:
                quotas[table] += 1
            self._table_cursor = (start + max(1, remainder)) % count

        out: list[dict[str, Any]] = []
        with self._connect() as conn:
            for table in ordered:
                quota = quotas.get(table, 0)
                if quota <= 0 or not self._table_exists(conn, table):
                    continue
                rows = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, source,
                           collected_at_utc, created_at_utc
                    FROM {table}
                    WHERE processed = 0
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (int(quota),),
                ).fetchall()
                for r in rows:
                    d = dict(r)
                    d["_table"] = table
                    out.append(d)
        out.sort(key=lambda r: (int(r.get("timestamp_ms") or 0), int(r.get("id") or 0), str(r.get("_table") or "")))
        return out

    def fetch_recent(
        self,
        limit: int = 200,
        tables: list[str] | None = None,
        series_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return newest points (processed or not) for replay/health. Does not mark."""
        if not self.db_path.is_file():
            return []
        use_tables = [self._safe_table(t) for t in (tables or [self.table])]
        per = max(1, int(limit // max(1, len(use_tables))))
        out: list[dict[str, Any]] = []
        with self._connect() as conn:
            for table in use_tables:
                if not self._table_exists(conn, table):
                    continue
                if series_id:
                    rows = conn.execute(
                        f"""
                        SELECT id, series_id, timestamp_ms, value, source,
                               collected_at_utc, created_at_utc, processed
                        FROM {table}
                        WHERE series_id = ?
                        ORDER BY timestamp_ms DESC, id DESC
                        LIMIT ?
                        """,
                        (series_id, int(per)),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"""
                        SELECT id, series_id, timestamp_ms, value, source,
                               collected_at_utc, created_at_utc, processed
                        FROM {table}
                        ORDER BY timestamp_ms DESC, id DESC
                        LIMIT ?
                        """,
                        (int(per),),
                    ).fetchall()
                for r in rows:
                    d = dict(r)
                    d["_table"] = table
                    out.append(d)
        out.sort(key=lambda r: (int(r.get("timestamp_ms") or 0), int(r.get("id") or 0)))
        # chronological for replay
        return out[-int(limit):] if len(out) > int(limit) else out

    def mark_processed(self, ids: list[int], table: str | None = None) -> None:
        if not ids or not self.db_path.is_file():
            return
        table = self._safe_table(table or self.table)
        with self._connect() as conn:
            if not self._table_exists(conn, table):
                return
            conn.executemany(
                f"UPDATE {table} SET processed = 1 WHERE id = ?",
                [(int(i),) for i in ids],
            )
            conn.commit()

    def mark_processed_grouped(self, items: list[tuple[str, int]]) -> None:
        """items: list of (table, id)."""
        if not items or not self.db_path.is_file():
            return
        by_table: dict[str, list[int]] = {}
        for table, pid in items:
            by_table.setdefault(self._safe_table(table), []).append(int(pid))
        with self._connect() as conn:
            for table, ids in by_table.items():
                if not self._table_exists(conn, table):
                    continue
                conn.executemany(
                    f"UPDATE {table} SET processed = 1 WHERE id = ?",
                    [(i,) for i in ids],
                )
            conn.commit()

    def latest_point(self, table: str, series_id: str | None = None) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        table = self._safe_table(table)
        with self._connect() as conn:
            if not self._table_exists(conn, table):
                return None
            if series_id:
                row = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc
                    FROM {table}
                    WHERE series_id = ?
                    ORDER BY timestamp_ms DESC
                    LIMIT 1
                    """,
                    (series_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc
                    FROM {table}
                    ORDER BY timestamp_ms DESC
                    LIMIT 1
                    """,
                ).fetchone()
        return dict(row) if row else None

    def stats(self, table: str | None = None) -> dict[str, int]:
        table = self._safe_table(table or self.table)
        if not self.db_path.is_file():
            return {"pending": 0, "total": 0, "processed": 0}
        with self._connect() as conn:
            if not self._table_exists(conn, table):
                return {"pending": 0, "total": 0, "processed": 0}
            total = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            pending = conn.execute(
                f"SELECT COUNT(*) AS c FROM {table} WHERE processed = 0"
            ).fetchone()["c"]
        return {
            "pending": int(pending),
            "total": int(total),
            "processed": int(total) - int(pending),
        }
