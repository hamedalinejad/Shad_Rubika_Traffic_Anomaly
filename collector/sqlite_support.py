"""Shared SQLite helpers for Collector stores.

SQLite UNIQUE constraints remain the source of truth for deduplication.
Per-process write locks only serialize threads in this process.
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_registry_guard = threading.Lock()
_write_locks: dict[str, threading.RLock] = {}


def write_lock_for(database_path: str | Path) -> threading.RLock:
    """Return one shared re-entrant write lock for each canonical database path."""
    key = str(Path(database_path).expanduser().resolve())
    with _registry_guard:
        lock = _write_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _write_locks[key] = lock
        return lock


def backup_sqlite_file(db_path: Path, *, reason: str = "schema_migration") -> Path | None:
    """Copy the SQLite file beside itself before schema changes. Returns backup path or None if missing."""
    db_path = Path(db_path)
    if not db_path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = db_path.with_name(f"{db_path.name}.bak.{reason}.{stamp}")
    # The SQLite backup API includes committed WAL content in a consistent
    # snapshot. A raw copy of the main file is not a safe fallback in WAL mode.
    try:
        src = sqlite3.connect(str(db_path), timeout=60)
        try:
            dst = sqlite3.connect(str(backup), timeout=60)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except (sqlite3.Error, OSError) as exc:
        try:
            backup.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(
            f"Consistent SQLite backup failed for {db_path}; schema migration was aborted: {exc}"
        ) from exc
    # Retain only a small rolling set; backups are created only for real migrations.
    backups = sorted(
        db_path.parent.glob(f"{db_path.name}.bak.{reason}.*"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    for stale in backups[5:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return backup


def _table_columns(conn: sqlite3.Connection, table: str) -> dict[str, str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    # row: cid, name, type, notnull, dflt_value, pk
    out: dict[str, str] = {}
    for row in rows:
        out[str(row[1])] = str(row[2] or "")
    return out


def compute_table_checksum(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    """Deterministic checksum over logical keys + values (order independent via sorted walk)."""
    cols = _table_columns(conn, table)
    ts_col = "source_timestamp_ms" if "source_timestamp_ms" in cols else "timestamp_ms"
    val_col = "value_raw" if "value_raw" in cols else "value"
    cursor = conn.execute(
        f'SELECT series_id, "{ts_col}" AS ts, "{val_col}" AS val FROM {table} '
        f'ORDER BY series_id ASC, ts ASC, id ASC'
    )
    h = hashlib.sha256()
    row_count = 0
    # Schema migration can run against a large, years-old Bus. Stream the
    # checksum so its one-time verification never materializes the whole table.
    while True:
        rows = cursor.fetchmany(10_000)
        if not rows:
            break
        row_count += len(rows)
        for series_id, ts, val in rows:
            # Preserve exact text form of the stored value (no float formatting drift for ints)
            if val is None:
                vtext = ""
            elif isinstance(val, float) and val.is_integer():
                vtext = str(int(val))
            else:
                vtext = str(val)
            line = f"{series_id}\t{ts}\t{vtext}\n".encode("utf-8", errors="surrogateescape")
            h.update(line)
    return {
        "table": table,
        "row_count": row_count,
        "sha256": h.hexdigest(),
        "ts_column": ts_col,
        "value_column": val_col,
    }


BUS_SCHEMA_VERSION = 4
# Bump this when migration fast-path logic changes, independently of RawPoint schema.
BUS_MIGRATION_VERSION = 5
_MIGRATION_TABLE = "_collector_schema_migrations"
_REQUIRED_RAW_COLUMNS = {
    "source_timestamp_ms", "value_raw", "source_lag_seconds",
    "query_identity", "query_hash", "grid_status", "schema_version",
}


def bus_table_needs_migration(conn: sqlite3.Connection, table: str) -> bool:
    """Cheap schema/marker check; never scans or checksums a canonical table each cycle."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if not exists:
        return False
    cols = _table_columns(conn, table)
    marker_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (_MIGRATION_TABLE,),
    ).fetchone()
    if marker_exists and _REQUIRED_RAW_COLUMNS.issubset(cols):
        marker = conn.execute(
            f"SELECT schema_version FROM {_MIGRATION_TABLE} WHERE table_name=?",
            (table.casefold(),),
        ).fetchone()
        if marker and int(marker[0]) >= BUS_MIGRATION_VERSION:
            return False
    if not _REQUIRED_RAW_COLUMNS.issubset(cols):
        return True
    incomplete = conn.execute(
        f"""
        SELECT 1 FROM {table}
        WHERE source_timestamp_ms IS NULL
           OR value_raw IS NULL
           OR query_identity IS NULL
           OR grid_status IS NULL
           OR schema_version IS NULL
           OR schema_version < {BUS_SCHEMA_VERSION}
        LIMIT 1
        """
    ).fetchone()
    return incomplete is not None


def migrate_bus_table(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    """Add RawPoint columns and backfill without dropping legacy columns (A4.5.2).

    - timestamp_ms remains; source_timestamp_ms is added and backfilled
    - value remains; value_raw REAL is added and backfilled without int() truncation
    - query_identity, query_hash, grid_status, schema_version added when missing
    """
    cols = _table_columns(conn, table)
    if not cols:
        raise sqlite3.OperationalError(f"table {table} does not exist")

    # The marker table column named schema_version stores BUS_MIGRATION_VERSION;
    # point rows keep their independent RawPoint schema_version (BUS_SCHEMA_VERSION).
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_MIGRATION_TABLE} (
            table_name TEXT PRIMARY KEY,
            schema_version INTEGER NOT NULL,
            migrated_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        )
        """
    )
    marker = conn.execute(
        f"SELECT schema_version FROM {_MIGRATION_TABLE} WHERE table_name=?",
        (table.casefold(),),
    ).fetchone()
    if marker and int(marker[0]) >= BUS_MIGRATION_VERSION and _REQUIRED_RAW_COLUMNS.issubset(cols):
        return {"table": table, "actions": [], "verified": True, "skipped": True}

    actions: list[str] = []
    if _REQUIRED_RAW_COLUMNS.issubset(cols):
        incomplete = conn.execute(
            f"""
            SELECT 1 FROM {table}
            WHERE source_timestamp_ms IS NULL
               OR value_raw IS NULL
               OR query_identity IS NULL
               OR grid_status IS NULL
               OR schema_version IS NULL
               OR schema_version < {BUS_SCHEMA_VERSION}
            LIMIT 1
            """
        ).fetchone()
        if incomplete is None:
            conn.execute(
                f"INSERT OR REPLACE INTO {_MIGRATION_TABLE}(table_name, schema_version) VALUES (?, ?)",
                (table.casefold(), BUS_MIGRATION_VERSION),
            )
            return {"table": table, "actions": ["mark:canonical"], "verified": True, "skipped": True}

    # Full checksum is deliberately migration-only, never part of the live poll path.
    before = compute_table_checksum(conn, table)

    def add(col: str, decl: str) -> None:
        nonlocal cols
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            actions.append(f"add:{col}")
            cols = _table_columns(conn, table)

    add("source_timestamp_ms", "INTEGER")
    add("value_raw", "REAL")
    add("source_lag_seconds", "REAL")
    add("query_identity", "TEXT")
    add("query_hash", "TEXT")
    add("grid_status", "TEXT")
    add("schema_version", "INTEGER")

    # Backfill canonical columns from legacy only where NULL (idempotent).
    if "timestamp_ms" in cols and "source_timestamp_ms" in cols:
        conn.execute(
            f"""
            UPDATE {table}
            SET source_timestamp_ms = timestamp_ms
            WHERE source_timestamp_ms IS NULL AND timestamp_ms IS NOT NULL
            """
        )
        actions.append("backfill:source_timestamp_ms")
    if "value" in cols and "value_raw" in cols:
        # CAST preserves integer magnitudes that fit float64 mantissa; no Python int().
        conn.execute(
            f"""
            UPDATE {table}
            SET value_raw = CAST(value AS REAL)
            WHERE value_raw IS NULL AND value IS NOT NULL
            """
        )
        actions.append("backfill:value_raw")
    conn.execute(
        f"""
        UPDATE {table}
        SET grid_status = COALESCE(grid_status, 'on_grid'),
            schema_version = CASE WHEN schema_version IS NULL OR schema_version < {BUS_SCHEMA_VERSION} THEN {BUS_SCHEMA_VERSION} ELSE schema_version END,
            query_identity = COALESCE(query_identity, source, '')
        WHERE grid_status IS NULL
           OR schema_version IS NULL
           OR schema_version < {BUS_SCHEMA_VERSION}
           OR query_identity IS NULL
        """
    )
    actions.append("defaults:grid_status,schema_version,query_identity")

    after = compute_table_checksum(conn, table)
    # Logical equality: same count; checksum may change column preference but values must match.
    # Compare via explicit join of legacy vs canonical where both exist.
    mismatches = 0
    if "timestamp_ms" in cols and "source_timestamp_ms" in cols:
        mismatches += int(
            conn.execute(
                f"""
                SELECT COUNT(*) FROM {table}
                WHERE source_timestamp_ms IS NOT NULL
                  AND timestamp_ms IS NOT NULL
                  AND source_timestamp_ms != timestamp_ms
                """
            ).fetchone()[0]
        )
    if "value" in cols and "value_raw" in cols:
        mismatches += int(
            conn.execute(
                f"""
                SELECT COUNT(*) FROM {table}
                WHERE value_raw IS NOT NULL
                  AND value IS NOT NULL
                  AND value_raw != CAST(value AS REAL)
                """
            ).fetchone()[0]
        )

    if mismatches:
        raise RuntimeError(
            f"Bus migration verification failed for {table}: {mismatches} mismatched rows"
        )
    if before["row_count"] != after["row_count"]:
        raise RuntimeError(
            f"Bus migration row_count changed for {table}: {before['row_count']} -> {after['row_count']}"
        )

    conn.execute(
        f"INSERT OR REPLACE INTO {_MIGRATION_TABLE}(table_name, schema_version) VALUES (?, ?)",
        (table.casefold(), BUS_MIGRATION_VERSION),
    )
    return {
        "table": table,
        "actions": actions,
        "before": before,
        "after": after,
        "verified": True,
    }
