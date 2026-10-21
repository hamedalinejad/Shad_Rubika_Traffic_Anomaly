"""Read/mark points from Collector bus SQLite with fair multi-table batching."""
from __future__ import annotations

import math
import re
import sqlite3
from pathlib import Path
from typing import Any

_SAFE_TABLE = re.compile(r"^[A-Za-z0-9_]+$")


class BusConsumer:
    def __init__(self, db_path: Path, table: str = "points"):
        self.db_path = Path(db_path)
        self.table = self._safe_table(table)

    def _connect(self) -> sqlite3.Connection:
        # WAL mode is persistent and should be configured by the writer/DB
        # initializer, not renegotiated on every read connection.
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _safe_table(self, table: str) -> str:
        name = str(table or getattr(self, "table", "points"))
        if not _SAFE_TABLE.fullmatch(name):
            raise ValueError(f"Unsafe table name: {table!r}")
        return name

    def _table_exists(self, conn: sqlite3.Connection, table: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        return row is not None

    def fetch_pending(
        self,
        limit: int = 50,
        tables: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch a bounded, time-ordered and approximately fair batch across tables.

        Every table contributes a small head slice; candidates are then globally
        ordered by source timestamp. This avoids sorting unrelated table-local
        autoincrement IDs as though they represented one global sequence.
        """
        batch_limit = int(limit)
        if batch_limit <= 0 or not self.db_path.is_file():
            return []

        use_tables = list(dict.fromkeys(self._safe_table(t) for t in (tables or [self.table])))
        if not use_tables:
            return []
        per_table = max(1, math.ceil(batch_limit / len(use_tables)))
        out: list[dict[str, Any]] = []

        with self._connect() as conn:
            for table in use_tables:
                if not self._table_exists(conn, table):
                    continue
                rows = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, source,
                           collected_at_utc, created_at_utc
                    FROM {table}
                    WHERE processed = 0
                    ORDER BY timestamp_ms ASC, id ASC
                    LIMIT ?
                    """,
                    (per_table,),
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    item["_table"] = table
                    out.append(item)

        out.sort(
            key=lambda item: (
                int(item.get("timestamp_ms") or 0),
                str(item.get("_table") or ""),
                int(item.get("id") or 0),
            )
        )
        return out[:batch_limit]

    def mark_processed(self, ids: list[int], table: str | None = None) -> None:
        if not ids or not self.db_path.is_file():
            return
        table_name = self._safe_table(table or self.table)
        with self._connect() as conn:
            if not self._table_exists(conn, table_name):
                return
            conn.executemany(
                f"UPDATE {table_name} SET processed = 1 WHERE id = ?",
                [(int(row_id),) for row_id in ids],
            )
            conn.commit()

    def mark_processed_grouped(self, items: list[tuple[str, int]]) -> None:
        """Mark completed rows by their originating table, not table-local IDs alone."""
        if not items or not self.db_path.is_file():
            return
        by_table: dict[str, set[int]] = {}
        for table, point_id in items:
            by_table.setdefault(self._safe_table(table), set()).add(int(point_id))

        with self._connect() as conn:
            for table, ids in by_table.items():
                if not self._table_exists(conn, table):
                    continue
                conn.executemany(
                    f"UPDATE {table} SET processed = 1 WHERE id = ?",
                    [(point_id,) for point_id in sorted(ids)],
                )
            conn.commit()

    def latest_point(self, table: str, series_id: str | None = None) -> dict[str, Any] | None:
        if not self.db_path.is_file():
            return None
        table_name = self._safe_table(table)
        with self._connect() as conn:
            if not self._table_exists(conn, table_name):
                return None
            if series_id:
                row = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc
                    FROM {table_name}
                    WHERE series_id = ?
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                    (series_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc
                    FROM {table_name}
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                ).fetchone()
        return dict(row) if row else None

    def latest_points(
        self,
        table_series: dict[str, list[str]],
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Read each required table's latest row per series using one connection/table."""
        result: dict[tuple[str, str], dict[str, Any]] = {}
        if not table_series or not self.db_path.is_file():
            return result

        with self._connect() as conn:
            for table, series_ids in table_series.items():
                table_name = self._safe_table(table)
                if not series_ids or not self._table_exists(conn, table_name):
                    continue
                for series_id in dict.fromkeys(str(sid) for sid in series_ids):
                    row = conn.execute(
                        f"""
                        SELECT id, series_id, timestamp_ms, value, collected_at_utc
                        FROM {table_name}
                        WHERE series_id = ?
                        ORDER BY timestamp_ms DESC, id DESC
                        LIMIT 1
                        """,
                        (series_id,),
                    ).fetchone()
                    if row is not None:
                        result[(table_name, series_id)] = dict(row)
        return result

    def stats(self, table: str | None = None) -> dict[str, int]:
        table_name = self._safe_table(table or self.table)
        if not self.db_path.is_file():
            return {"pending": 0, "total": 0, "processed": 0}
        with self._connect() as conn:
            if not self._table_exists(conn, table_name):
                return {"pending": 0, "total": 0, "processed": 0}
            total = int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
            pending = int(conn.execute(
                f"SELECT COUNT(*) FROM {table_name} WHERE processed = 0"
            ).fetchone()[0])
        return {"pending": pending, "total": total, "processed": total - pending}

    def stats_many(self, tables: list[str]) -> dict[str, int]:
        """Aggregate queue counters over all active tables in one short read session."""
        totals = {"pending": 0, "total": 0, "processed": 0}
        if not self.db_path.is_file():
            return totals
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in tables))
        with self._connect() as conn:
            for table in use_tables:
                if not self._table_exists(conn, table):
                    continue
                row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS total,
                           COALESCE(SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END), 0) AS pending
                    FROM {table}
                    """
                ).fetchone()
                total = int(row["total"])
                pending = int(row["pending"])
                totals["total"] += total
                totals["pending"] += pending
        totals["processed"] = totals["total"] - totals["pending"]
        return totals
