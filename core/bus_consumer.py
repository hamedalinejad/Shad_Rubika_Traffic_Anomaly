"""Read/mark points from Collector bus SQLite (read+update processed only)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any



def _strict_integer(value: Any, field: str, *, minimum: int = 0, maximum: int = 100_000) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError(f"{field} must be a finite integer")
    parsed = int(number)
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return parsed

_SAFE_TABLE = re.compile(r"^[A-Za-z0-9_]+$")


@contextmanager
def _managed_connection(factory):
    """Commit/rollback transaction semantics and always close the SQLite handle."""
    conn = factory()
    try:
        with conn:
            yield conn
    finally:
        conn.close()



def _timestamp_sort_value(row: dict[str, Any]) -> Decimal:
    """Sort exact stored timestamps without truncating malformed fractions."""
    raw = row.get("source_timestamp_ms")
    if raw is None:
        raw = row.get("timestamp_ms")
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("-1")
    if not value.is_finite():
        return Decimal("-1")
    return value


def _normalize_point_row(row: dict[str, Any]) -> dict[str, Any]:
    """Canonical RawPoint names for Core consumers (A4.5.1).

    Physical SQLite columns may still be timestamp_ms/value until A4.5.2 migrates
    storage; both names always refer to the same values.
    """
    data = dict(row)
    ts = data.get("source_timestamp_ms")
    if ts is None:
        ts = data.get("timestamp_ms")
    val = data.get("value_raw")
    if val is None:
        val = data.get("value")
    if ts is not None:
        # Preserve the stored timestamp exactly; grid validation must reject
        # fractional/corrupt values rather than silently truncating them.
        data["source_timestamp_ms"] = ts
        data["timestamp_ms"] = ts
    if val is not None:
        data["value_raw"] = val
        data["value"] = val
    grid_status = str(data.get("grid_status") or "").strip().lower()
    data["grid_status"] = (
        grid_status if grid_status in {"on_grid", "off_grid", "unknown"}
        else "unknown"
    )
    data["query_identity"] = str(data.get("query_identity") or data.get("source") or "")
    data["query_hash"] = str(data.get("query_hash") or "")
    return data


class BusConsumer:
    def __init__(self, db_path: Path, table: str):
        self.db_path = Path(db_path)
        self.table = table
        self._table_cursor = 0
        self._wal_initialized = False
        self._validated_tables: set[str] = set()
        self.last_missing_tables: tuple[str, ...] = ()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            # WAL is persistent for the database. Set it once per BusConsumer
            # instance, not on every read/ack connection (which can contend
            # with the Collector's writer).
            if not self._wal_initialized:
                mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
                if not mode or str(mode[0]).lower() != "wal":
                    raise RuntimeError(f"Could not enable SQLite WAL mode for Bus DB: {self.db_path}")
                self._wal_initialized = True
        except Exception:
            conn.close()
            raise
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
            raise FileNotFoundError(f"Collector Bus database is missing: {self.db_path}")
        limit = _strict_integer(limit, "limit")
        if limit == 0:
            return []
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in (tables or [self.table])))
        if not use_tables:
            return []

        # Missing Registry tables can occur briefly while Collector starts or
        # when a new panel is added. They are a degraded condition, not a reason
        # to stop processing already initialized series.
        out: list[dict[str, Any]] = []
        with _managed_connection(self._connect) as conn:
            existing_tables = {
                str(row["name"]).casefold()
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing_tables = [table for table in use_tables if table.casefold() not in existing_tables]
            self.last_missing_tables = tuple(missing_tables)
            missing_set = set(missing_tables)
            available = [table for table in use_tables if table not in missing_set]
            if not available:
                return []

            # Fair finite batch allocation over tables that actually exist.
            count = len(available)
            start = self._table_cursor % count
            ordered = available[start:] + available[:start]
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
            for table in ordered:
                quota = quotas.get(table, 0)
                if quota <= 0:
                    continue
                if table not in self._validated_tables:
                    columns = {
                        str(row["name"])
                        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
                    }
                    required = {"id", "series_id", "timestamp_ms", "value", "processed"}
                    missing_columns = sorted(required - columns)
                    if missing_columns:
                        raise RuntimeError(
                            f"Collector Bus table {table} is missing required column(s): "
                            + ", ".join(missing_columns)
                        )
                    self._validated_tables.add(table)
                rows = conn.execute(
                    f"""
                    SELECT *
                    FROM {table}
                    WHERE processed = 0
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (_strict_integer(quota, "quota"),),
                ).fetchall()
                for r in rows:
                    item = _normalize_point_row(dict(r))
                    item["_table"] = table
                    out.append(item)
            # When there are fewer source tables than batch slots, reclaim quota
            # left unused by idle/sparse tables. Round-robin one row per table so one
            # busy series cannot monopolize the reclaimed capacity.
            if count <= limit and len(out) < limit:
                last_id_by_table = {
                    table: max((int(row["id"]) for row in out if row.get("_table") == table), default=0)
                    for table in ordered
                }
                while len(out) < limit:
                    progressed = False
                    for table in ordered:
                        if len(out) >= limit:
                            break
                        if not self._table_exists(conn, table):
                            continue
                        row = conn.execute(
                            f"""SELECT *
                                FROM {table}
                                WHERE processed = 0 AND id > ?
                                ORDER BY id ASC LIMIT 1""",
                            (last_id_by_table.get(table, 0),),
                        ).fetchone()
                        if row is None:
                            continue
                        item = _normalize_point_row(dict(row))
                        item["_table"] = table
                        # Advance the per-table cursor before validation. Otherwise a
                        # malformed row without series_id is selected forever here.
                        last_id_by_table[table] = int(item["id"])
                        progressed = True
                        # Isolation: row series_id must be present (A4.6.3)
                        if not item.get("series_id"):
                            continue
                        out.append(item)
                    if not progressed:
                        break
        out.sort(key=lambda r: (_timestamp_sort_value(r), int(r.get("id") or 0), str(r.get("_table") or "")))
        return out

    def fetch_recent(
        self,
        limit: int = 200,
        tables: list[str] | None = None,
        series_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return newest points (processed or not) for replay/health. Does not mark."""
        limit = _strict_integer(limit, "limit")
        if limit == 0 or not self.db_path.is_file():
            return []
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in (tables or [self.table])))
        if not use_tables:
            return []
        count = len(use_tables)
        start = self._table_cursor % count
        ordered = use_tables[start:] + use_tables[:start]
        base, remainder = divmod(limit, count)
        if base == 0:
            # Do not assign one row to every table when the requested limit is
            # smaller than the registry. Rotate the selected subset so repeated
            # health/replay reads do not permanently omit later tables.
            quotas = {table: 1 for table in ordered[:limit]}
            self._table_cursor = (start + limit) % count
        else:
            quotas = {
                table: base + (1 if index < remainder else 0)
                for index, table in enumerate(ordered)
            }
            self._table_cursor = (start + max(1, remainder)) % count
        out: list[dict[str, Any]] = []
        with _managed_connection(self._connect) as conn:
            for table in ordered:
                per = quotas.get(table, 0)
                if per <= 0 or not self._table_exists(conn, table):
                    continue
                if series_id:
                    rows = conn.execute(
                        f"""
                        SELECT *
                        FROM {table}
                        WHERE series_id = ?
                        ORDER BY COALESCE(source_timestamp_ms, timestamp_ms) DESC, id DESC
                        LIMIT ?
                        """,
                        (series_id, _strict_integer(per, "per_table_limit")),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"""
                        SELECT *
                        FROM {table}
                        ORDER BY COALESCE(source_timestamp_ms, timestamp_ms) DESC, id DESC
                        LIMIT ?
                        """,
                        (_strict_integer(per, "per_table_limit"),),
                    ).fetchall()
                for r in rows:
                    item = _normalize_point_row(dict(r))
                    item["_table"] = table
                    out.append(item)
        out.sort(key=lambda r: (_timestamp_sort_value(r), int(r.get("id") or 0)))
        # chronological for replay
        return out[-int(limit):] if len(out) > int(limit) else out

    def mark_processed(self, ids: list[int], table: str | None = None) -> None:
        if not ids or not self.db_path.is_file():
            return
        table = self._safe_table(table or self.table)
        with _managed_connection(self._connect) as conn:
            if not self._table_exists(conn, table):
                return
            conn.executemany(
                f"UPDATE {table} SET processed = 1 WHERE id = ?",
                [(_strict_integer(i, "bus_id", minimum=1),) for i in ids],
            )
            conn.commit()

    def mark_processed_grouped(self, items: list[tuple[str, int]]) -> None:
        """items: list of (table, id)."""
        if not items or not self.db_path.is_file():
            return
        by_table: dict[str, list[int]] = {}
        for table, pid in items:
            by_table.setdefault(self._safe_table(table), []).append(_strict_integer(pid, "bus_id", minimum=1))
        with _managed_connection(self._connect) as conn:
            for table, ids in by_table.items():
                if not self._table_exists(conn, table):
                    continue
                conn.executemany(
                    f"UPDATE {table} SET processed = 1 WHERE id = ?",
                    [(i,) for i in ids],
                )
            conn.commit()

    def latest_points_by_table(
        self,
        series_by_table: dict[str, list[str]],
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Read latest points for monitored series with indexed, bounded SQL seeks."""
        if not self.db_path.is_file() or not series_by_table:
            return {}
        out: dict[tuple[str, str], dict[str, Any]] = {}
        chunk_size = 500  # Below SQLite's traditional 999 bind-variable limit.
        with _managed_connection(self._connect) as conn:
            for raw_table, raw_series_ids in series_by_table.items():
                table = self._safe_table(raw_table)
                series_ids = list(dict.fromkeys(str(s) for s in raw_series_ids if str(s)))
                if not series_ids or not self._table_exists(conn, table):
                    continue
                for offset in range(0, len(series_ids), chunk_size):
                    chunk = series_ids[offset:offset + chunk_size]
                    values_sql = ", ".join("(?)" for _ in chunk)
                    rows = conn.execute(
                        f"""
                        WITH wanted(series_id) AS (VALUES {values_sql})
                        SELECT p.id, p.series_id, p.timestamp_ms, p.value, p.collected_at_utc, p.source_lag_seconds
                        FROM wanted
                        JOIN {table} AS p ON p.id = (
                            SELECT q.id FROM {table} AS q
                            WHERE q.series_id = wanted.series_id
                            ORDER BY q.timestamp_ms DESC, q.id DESC LIMIT 1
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
        with _managed_connection(self._connect) as conn:
            if not self._table_exists(conn, table):
                return None
            if series_id:
                row = conn.execute(
                    f"""
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc, source_lag_seconds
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
                    SELECT id, series_id, timestamp_ms, value, collected_at_utc, source_lag_seconds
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
        """Aggregate multi-table counts; fast mode avoids full historical table scans."""
        if not self.db_path.is_file():
            result: dict[str, Any] = {"pending": 0, "total": 0, "processed": 0}
            if not exact_total:
                result["total_exact"] = False
            return result
        use_tables = list(dict.fromkeys(self._safe_table(t) for t in (tables or [self.table])))
        total = pending = 0
        with _managed_connection(self._connect) as conn:
            sequence_table = self._table_exists(conn, "sqlite_sequence")
            for table in use_tables:
                if not self._table_exists(conn, table):
                    continue
                if exact_total:
                    row = conn.execute(
                        f"SELECT COUNT(*) AS total, "
                        f"COALESCE(SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END), 0) AS pending "
                        f"FROM {table}"
                    ).fetchone()
                    table_total = int(row["total"] or 0)
                    table_pending = int(row["pending"] or 0)
                else:
                    sequence = None
                    if sequence_table:
                        sequence = conn.execute(
                            "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)
                        ).fetchone()
                    if sequence is not None:
                        table_total = int(sequence["seq"] or 0)
                    else:
                        # Compatibility for pre-AUTOINCREMENT/imported test tables.
                        table_total = int(conn.execute(
                            f"SELECT COUNT(*) AS total FROM {table}"
                        ).fetchone()["total"] or 0)
                    table_pending = int(conn.execute(
                        f"SELECT COUNT(*) AS pending FROM {table} WHERE processed = 0"
                    ).fetchone()["pending"] or 0)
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

    def stats(self, table: str | None = None) -> dict[str, int]:
        table = self._safe_table(table or self.table)
        if not self.db_path.is_file():
            return {"pending": 0, "total": 0, "processed": 0}
        with _managed_connection(self._connect) as conn:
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
