"""Read/acknowledge points from Collector SQLite bus tables.

Reads are fair across tables, preserve per-table ID order, and share one SQLite
connection per batch. The consumer deliberately does not change the Collector
database's journal mode on every read.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

_SAFE_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BusConsumer:
    def __init__(self, db_path: Path, table: str = "points"):
        self.db_path = Path(db_path)
        self.table = table
        self._table_cursor = 0

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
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

    @staticmethod
    def _existing_tables(conn: sqlite3.Connection) -> set[str]:
        """Read the SQLite catalog once instead of querying it per bus table."""
        return {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

    def fetch_pending(self, limit: int = 50, tables: list[str] | None = None) -> list[dict[str, Any]]:
        """Fetch unprocessed rows fairly; retain oldest-first order within each table."""
        if not self.db_path.is_file():
            return []
        limit = max(1, int(limit))
        raw_tables = tables or [self.table]
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in raw_tables))
        if not use_tables:
            return []

        count = len(use_tables)
        start = self._table_cursor % count
        rotated = use_tables[start:] + use_tables[:start]

        # When there are more tables than available batch slots, query only a
        # rotating subset. This avoids repeatedly querying every idle table and
        # prevents earlier tables from monopolizing a small batch.
        if count > limit:
            selected = rotated[:limit]
            quotas = {table: 1 for table in selected}
            self._table_cursor = (start + len(selected)) % count
        else:
            selected = rotated
            base, remainder = divmod(limit, count)
            quotas = {
                table: base + (1 if index < remainder else 0)
                for index, table in enumerate(selected)
            }
            # Move the extra slots each call so no table permanently receives
            # the remainder when the batch limit is not divisible by table count.
            self._table_cursor = (start + 1) % count

        rows_by_table: dict[str, list[dict[str, Any]]] = {}
        with self._connect() as conn:
            existing_tables = self._existing_tables(conn)
            for table in selected:
                if table not in existing_tables:
                    rows_by_table[table] = []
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
                    (quotas[table],),
                ).fetchall()
                rows_by_table[table] = []
                for row in rows:
                    item = dict(row)
                    item["_table"] = table
                    rows_by_table[table].append(item)

            # If some selected tables are idle or have less backlog than their
            # fair-share quota, use the spare batch capacity from already-active
            # tables. This keeps high-volume queues flowing even when the catalog
            # contains many low-volume or never-seen series.
            fetched_count = sum(len(rows) for rows in rows_by_table.values())
            remaining = limit - fetched_count
            if remaining > 0:
                for table in selected:
                    if remaining <= 0:
                        break
                    existing_rows = rows_by_table.get(table) or []
                    if not existing_rows:
                        continue
                    last_id = int(existing_rows[-1]["id"])
                    extra = conn.execute(
                        f"""
                        SELECT id, series_id, timestamp_ms, value, source,
                               collected_at_utc, created_at_utc
                        FROM {table}
                        WHERE processed = 0 AND id > ?
                        ORDER BY id ASC
                        LIMIT ?
                        """,
                        (last_id, remaining),
                    ).fetchall()
                    for row in extra:
                        item = dict(row)
                        item["_table"] = table
                        rows_by_table[table].append(item)
                    remaining -= len(extra)

        # Round-robin multiplexing keeps per-table order while making each cycle
        # less sensitive to local SQLite row IDs, which are not globally unique.
        out: list[dict[str, Any]] = []
        max_rows = max((len(rows) for rows in rows_by_table.values()), default=0)
        for row_index in range(max_rows):
            for table in selected:
                rows = rows_by_table.get(table, [])
                if row_index < len(rows):
                    out.append(rows[row_index])
        return out[:limit]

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
        """Mark (table, id) rows in one transaction; IDs are table-local."""
        if not items or not self.db_path.is_file():
            return
        by_table: dict[str, list[int]] = {}
        for table, point_id in items:
            by_table.setdefault(self._safe_table(table), []).append(int(point_id))
        with self._connect() as conn:
            existing_tables = self._existing_tables(conn)
            for table, ids in by_table.items():
                if table not in existing_tables:
                    continue
                conn.executemany(
                    f"UPDATE {table} SET processed = 1 WHERE id = ?",
                    [(point_id,) for point_id in ids],
                )
            conn.commit()

    def latest_points_by_table(
        self,
        series_by_table: dict[str, list[str]],
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Read latest points with indexed per-series seeks, in bounded SQL chunks.

        Do not use ROW_NUMBER over all historical points here: on an append-only
        bus that repeatedly scans every historical sample in each table. The
        Collector's UNIQUE(series_id, timestamp_ms) index makes the correlated
        ORDER BY ... LIMIT 1 lookup proportional to monitored series instead.
        """
        if not self.db_path.is_file() or not series_by_table:
            return {}
        out: dict[tuple[str, str], dict[str, Any]] = {}
        chunk_size = 500  # Well below SQLite's traditional 999 bind-variable limit.
        with self._connect() as conn:
            existing_tables = self._existing_tables(conn)
            for raw_table, raw_series_ids in series_by_table.items():
                table = self._safe_table(raw_table)
                series_ids = list(dict.fromkeys(str(s) for s in raw_series_ids if str(s)))
                if not series_ids or table not in existing_tables:
                    continue
                for offset in range(0, len(series_ids), chunk_size):
                    chunk = series_ids[offset:offset + chunk_size]
                    values_sql = ", ".join("(?)" for _ in chunk)
                    rows = conn.execute(
                        f"""
                        WITH wanted(series_id) AS (VALUES {values_sql})
                        SELECT p.id, p.series_id, p.timestamp_ms, p.value, p.collected_at_utc
                        FROM wanted
                        JOIN {table} AS p ON p.id = (
                            SELECT q.id
                            FROM {table} AS q
                            WHERE q.series_id = wanted.series_id
                            ORDER BY q.timestamp_ms DESC, q.id DESC
                            LIMIT 1
                        )
                        """,
                        chunk,
                    ).fetchall()
                    for row in rows:
                        out[(table, str(row["series_id"]))] = dict(row)
        return out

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
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                    (series_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc
                    FROM {table}
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                ).fetchone()
        return dict(row) if row else None

    def stats_many(
        self,
        tables: list[str] | None = None,
        *,
        exact_total: bool = True,
    ) -> dict[str, Any]:
        """Aggregate multi-table counts in one connection.

        The worker uses exact_total=False on its hot path: pending rows are counted
        through each table's (processed, id) index, while the append-only total is
        read from sqlite_sequence in O(1) rather than scanning every historical row.
        CLI status can request exact_total=True when an operator explicitly asks for
        a full count.
        """
        if not self.db_path.is_file():
            result: dict[str, Any] = {"pending": 0, "total": 0, "processed": 0}
            if not exact_total:
                result["total_exact"] = False
            return result
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in (tables or [self.table])))
        total = pending = 0
        with self._connect() as conn:
            existing_tables = self._existing_tables(conn)
            for table in use_tables:
                if table not in existing_tables:
                    continue
                if exact_total:
                    row = conn.execute(
                        f"""
                        SELECT COUNT(*) AS total,
                               COALESCE(SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END), 0) AS pending
                        FROM {table}
                        """
                    ).fetchone()
                    table_total = int(row["total"] or 0)
                    table_pending = int(row["pending"] or 0)
                else:
                    # Collector bus tables are append-only by design. sqlite_sequence
                    # supplies the committed AUTOINCREMENT high-water mark without a
                    # full historical scan. Manual deletion makes this total an upper
                    # bound until the table is rebuilt; status output labels it as such.
                    sequence = conn.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = ?",
                        (table,),
                    ).fetchone()
                    table_total = int(sequence["seq"] or 0) if sequence else 0
                    pending_row = conn.execute(
                        f"SELECT COUNT(*) AS pending FROM {table} WHERE processed = 0"
                    ).fetchone()
                    table_pending = int(pending_row["pending"] or 0)
                total += table_total
                pending += table_pending
        result = {
            "pending": pending,
            "total": total,
            "processed": max(0, total - pending),
        }
        if not exact_total:
            result["total_exact"] = False
        return result

    def stats(self, table: str | None = None) -> dict[str, Any]:
        return self.stats_many([self._safe_table(table or self.table)])
