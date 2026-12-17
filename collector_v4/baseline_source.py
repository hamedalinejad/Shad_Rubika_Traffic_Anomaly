"""Read-only, loss-audited snapshots from Formula V4 Hot/Cold SQLite stores.

Raw source timestamps and values are never modified. The 120-second / odd-minute
phase mapping is diagnostic metadata only; off-grid offsets are not a rejection
criterion. historical_backfill is explicitly model-eligible.
"""
from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import sqlite3
import time
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

from collector_v4.storage import GraphStore

ROOT = Path(__file__).resolve().parents[1]
GRID_MS = 120_000
GRID_PHASE_MS = 60_000
FUTURE_TOLERANCE_MS = 120_000
EXCLUDED_QUALITY = {"stale", "future_timestamp", "conflict", "interpolated", "invalid"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_READ_RETRY_DELAYS_SECONDS = (0.10, 0.20, 0.40, 0.80, 1.20, 1.60)
_TRANSIENT_WIN_ERRORS = {5, 32, 33}  # access denied / sharing / lock violation


def _is_transient_file_access_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _TRANSIENT_WIN_ERRORS:
            return True
        if getattr(exc, "errno", None) in {errno.EACCES, errno.EPERM, errno.EBUSY, errno.EAGAIN}:
            return True
    if isinstance(exc, sqlite3.OperationalError):
        code = getattr(exc, "sqlite_errorcode", None)
        message = str(exc).casefold()
        return code == getattr(sqlite3, "SQLITE_CANTOPEN", 14) or "unable to open database file" in message
    return False


def _stat_with_retry(path: Path):
    last_error: BaseException | None = None
    for attempt in range(len(_READ_RETRY_DELAYS_SECONDS) + 1):
        try:
            return path.stat()
        except FileNotFoundError:
            raise
        except OSError as exc:
            last_error = exc
            if not _is_transient_file_access_error(exc) or attempt >= len(_READ_RETRY_DELAYS_SECONDS):
                raise
            time.sleep(_READ_RETRY_DELAYS_SECONDS[attempt])
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"Unable to stat Collector V4 file: {path}")


def _read_only(path: Path) -> sqlite3.Connection:
    """Open a stable read-only SQLite snapshot, retrying transient Windows sharing failures.

    Collector V4 remains authoritative and read-only here. Retries are bounded;
    persistent ACL/configuration errors are still surfaced to the dashboard.
    """
    last_error: BaseException | None = None
    for attempt in range(len(_READ_RETRY_DELAYS_SECONDS) + 1):
        conn: sqlite3.Connection | None = None
        try:
            _stat_with_retry(path)
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("BEGIN")
            return conn
        except (OSError, sqlite3.OperationalError) as exc:
            last_error = exc
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if not _is_transient_file_access_error(exc) or attempt >= len(_READ_RETRY_DELAYS_SECONDS):
                raise
            time.sleep(_READ_RETRY_DELAYS_SECONDS[attempt])
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"Unable to open Collector V4 SQLite database: {path}")


def _numeric_equal(left: Any, right: Any) -> bool:
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, TypeError, ValueError):
        return str(left) == str(right)


def _slot(timestamp_ms: int) -> tuple[int, int]:
    # The source phase is 00:01, 00:03, 00:05 ...; nearest-slot mapping is
    # diagnostic/model-only and never changes timestamp_ms in the snapshot.
    remainder = (int(timestamp_ms) - GRID_PHASE_MS) % GRID_MS
    signed_offset = remainder if remainder <= GRID_MS // 2 else remainder - GRID_MS
    return int(timestamp_ms) - signed_offset, abs(int(signed_offset))


def load_v4_registry(project_root: Path = ROOT) -> dict[str, dict[str, Any]]:
    path = Path(project_root) / "collector_v4" / "registry.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    graphs = payload.get("graphs") or []
    result = {}
    for graph in graphs:
        if not isinstance(graph, dict):
            continue
        graph_id = str(graph.get("graph_id") or "").strip()
        series_id = str(graph.get("series_id") or "").strip()
        if graph_id and series_id:
            if series_id in result:
                raise ValueError(f"Duplicate Formula V4 series_id: {series_id}")
            result[series_id] = dict(graph)
    return result


def read_graph_revision_token(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
) -> str | None:
    """Return a cheap, consistent token for raw Hot/Cold telemetry revisions.

    This is a cache preflight only: it reads two revision counters under the
    Collector snapshot lock and never scans telemetry rows. Older stores without
    revision triggers return None so callers safely fall back to a full snapshot.
    """
    project_root = Path(project_root).resolve()
    store = GraphStore(graph, root=project_root / "data" / "graphs", initialize=False)
    revisions: dict[str, int] = {}
    with store.data_snapshot_lock(wait_seconds=60):
        for path in (store.hot_path, store.cold_path):
            try:
                _stat_with_retry(path)
            except FileNotFoundError:
                return None
            conn = _read_only(path)
            try:
                has_revision = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_data_revision'"
                ).fetchone()
                if not has_revision:
                    return None
                required_triggers = {
                    "trg_raw_points_revision_insert",
                    "trg_raw_points_revision_delete",
                    "trg_raw_points_revision_update_v2",
                    "trg_conflicts_revision_insert_v2",
                    "trg_conflicts_revision_delete_v2",
                    "trg_conflicts_revision_update_v2",
                }
                present_triggers = {
                    str(row[0]) for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='trigger'"
                    )
                }
                if not required_triggers.issubset(present_triggers):
                    return None
                row = conn.execute(
                    "SELECT revision FROM raw_data_revision WHERE id=1"
                ).fetchone()
                if row is None:
                    return None
                revisions[str(path.relative_to(project_root))] = int(row[0])
            finally:
                conn.rollback()
                conn.close()
    identity = {"graph_id": graph.get("graph_id"), "series_id": graph.get("series_id"), "revisions": revisions}
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def latest_eligible_timestamp_ms(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
    now_ms: int | None = None,
    before_ms: int | None = None,
) -> int | None:
    """Return the newest model-eligible source timestamp without scanning history.

    When ``before_ms`` is supplied, return the newest eligible point strictly
    before that boundary. The query uses the timestamp primary-key index in
    each Hot/Cold store and applies the same quality, conflict, non-negative
    and future-tolerance rules as read_graph_points. It is intended for
    dashboard window anchoring/navigation, not for model inputs.
    """
    project_root = Path(project_root).resolve()
    now_ms = int(now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000)
    store = GraphStore(graph, root=project_root / "data" / "graphs", initialize=False)
    excluded = tuple(sorted(EXCLUDED_QUALITY))
    placeholders = ",".join("?" for _ in excluded)
    candidates: list[int] = []

    with store.data_snapshot_lock(wait_seconds=60):
        for path in (store.hot_path, store.cold_path):
            try:
                _stat_with_retry(path)
            except FileNotFoundError:
                continue
            conn = _read_only(path)
            try:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
                required = {"timestamp_ms", "value", "grid_status"}
                if not required.issubset(columns):
                    raise RuntimeError(
                        f"{path} raw_points schema is missing {sorted(required - columns)}"
                    )
                has_conflicts = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflicts'"
                ).fetchone() is not None
                conflict_clause = (
                    "AND NOT EXISTS (SELECT 1 FROM conflicts AS c "
                    "WHERE c.timestamp_ms = p.timestamp_ms)"
                    if has_conflicts else ""
                )
                boundary_clause = "AND p.timestamp_ms < ?" if before_ms is not None else ""
                query = f"""
                    SELECT p.timestamp_ms
                    FROM raw_points AS p
                    WHERE p.grid_status NOT IN ({placeholders})
                      AND p.timestamp_ms > 0
                      AND p.timestamp_ms <= ?
                      {boundary_clause}
                      AND p.value IS NOT NULL
                      AND p.value >= 0
                      AND p.value < ?
                      {conflict_clause}
                    ORDER BY p.timestamp_ms DESC
                    LIMIT 1
                """
                parameters: tuple[Any, ...] = (
                    *excluded,
                    now_ms + FUTURE_TOLERANCE_MS,
                    *((int(before_ms),) if before_ms is not None else ()),
                    float.fromhex("0x1.fffffffffffffp+1023"),
                )
                row = conn.execute(query, parameters).fetchone()
                if row is not None:
                    candidates.append(int(row[0]))
            finally:
                conn.rollback()
                conn.close()

    return max(candidates) if candidates else None


def latest_raw_point_metadata(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Return the newest stored raw point and its quality label across Hot/Cold.

    Unlike latest_eligible_timestamp_ms, this diagnostic intentionally includes
    rows excluded from model/chart use. It helps distinguish a frozen dashboard
    from a Collector that is writing newer but stale/invalid source records.
    It never makes those rows eligible or plots them.
    """
    project_root = Path(project_root).resolve()
    now_ms = int(now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000)
    store = GraphStore(graph, root=project_root / "data" / "graphs", initialize=False)
    candidates: list[dict[str, Any]] = []
    with store.data_snapshot_lock(wait_seconds=60):
        for path in (store.hot_path, store.cold_path):
            try:
                _stat_with_retry(path)
            except FileNotFoundError:
                continue
            conn = _read_only(path)
            try:
                row = conn.execute(
                    """SELECT timestamp_ms, grid_status, source_lag_seconds
                       FROM raw_points
                       WHERE timestamp_ms > 0 AND timestamp_ms <= ?
                       ORDER BY timestamp_ms DESC LIMIT 1""",
                    (now_ms + FUTURE_TOLERANCE_MS,),
                ).fetchone()
                if row is not None:
                    candidates.append({
                        "timestamp_ms": int(row[0]),
                        "quality": str(row[1] or "unknown").strip().casefold(),
                        "source_lag_seconds": float(row[2]) if row[2] is not None else None,
                        "store": "hot" if path == store.hot_path else "cold",
                    })
            finally:
                conn.rollback()
                conn.close()
    return max(candidates, key=lambda item: int(item["timestamp_ms"])) if candidates else {
        "timestamp_ms": None, "quality": None, "source_lag_seconds": None, "store": None
    }


def read_graph_points(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
    lower_ms: int | None = None,
    upper_ms: int | None = None,
    now_ms: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read a consistent Hot+Cold view under the same lock used by V4 mutations."""
    project_root = Path(project_root).resolve()
    now_ms = int(now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000)
    store = GraphStore(graph, root=project_root / "data" / "graphs", initialize=False)
    databases = [store.hot_path, store.cold_path]
    read_counts: dict[str, int] = {}
    revisions: dict[str, int | None] = {}
    file_stats: dict[str, dict[str, int]] = {}
    merged: dict[int, dict[str, Any]] = {}
    conflicts: set[int] = set()
    duplicate_hot_cold = 0
    cross_store_mismatch = 0

    with store.data_snapshot_lock(wait_seconds=60):
        connections: list[sqlite3.Connection] = []
        try:
            for path in databases:
                conn = _read_only(path)
                connections.append(conn)
                stat = _stat_with_retry(path)
                file_stats[str(path.relative_to(project_root))] = {
                    "size_bytes": int(stat.st_size),
                    "modified_ns": int(stat.st_mtime_ns),
                }
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
                required = {"timestamp_ms", "value", "grid_status"}
                if not required.issubset(columns):
                    raise RuntimeError(f"{path} raw_points schema is missing {sorted(required - columns)}")
                revision = None
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_data_revision'"
                ).fetchone():
                    row = conn.execute("SELECT revision FROM raw_data_revision WHERE id=1").fetchone()
                    revision = int(row[0]) if row else 0
                revisions[str(path.relative_to(project_root))] = revision
                query = (
                    "SELECT timestamp_ms,value,value_raw,collected_at_utc,source_lag_seconds,"
                    "grid_status,query_hash FROM raw_points"
                )
                params: list[Any] = []
                clauses = []
                if lower_ms is not None:
                    clauses.append("timestamp_ms>=?")
                    params.append(int(lower_ms))
                if upper_ms is not None:
                    clauses.append("timestamp_ms<=?")
                    params.append(int(upper_ms))
                if clauses:
                    query += " WHERE " + " AND ".join(clauses)
                query += " ORDER BY timestamp_ms"
                rows = conn.execute(query, params).fetchall()
                read_counts[str(path.relative_to(project_root))] = len(rows)
                for row in rows:
                    ts = int(row["timestamp_ms"])
                    candidate = {
                        "timestamp_ms": ts,
                        "value": row["value"],
                        "value_raw": row["value_raw"],
                        "collected_at_utc": row["collected_at_utc"],
                        "source_lag_seconds": row["source_lag_seconds"],
                        "grid_status": str(row["grid_status"] or "unknown").strip().casefold(),
                        "query_hash": str(row["query_hash"] or ""),
                    }
                    previous = merged.get(ts)
                    if previous is None:
                        merged[ts] = candidate
                    else:
                        duplicate_hot_cold += 1
                        previous_raw = previous["value_raw"] if previous["value_raw"] is not None else previous["value"]
                        candidate_raw = candidate["value_raw"] if candidate["value_raw"] is not None else candidate["value"]
                        if not _numeric_equal(previous_raw, candidate_raw):
                            cross_store_mismatch += 1
                            conflicts.add(ts)
                        else:
                            # Prefer a usable classification when a migration
                            # left an identical point in both databases.
                            priority = {"accepted": 0, "historical_backfill": 0, "unknown": 1, "repaired": 1, "stale": 2, "future_timestamp": 3}
                            if priority.get(candidate["grid_status"], 1) < priority.get(previous["grid_status"], 1):
                                merged[ts] = candidate

                conflict_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflicts'"
                ).fetchone()
                if conflict_table:
                    conflict_query = "SELECT DISTINCT timestamp_ms FROM conflicts"
                    if lower_ms is not None or upper_ms is not None:
                        bounds, bound_params = [], []
                        if lower_ms is not None:
                            bounds.append("timestamp_ms>=?")
                            bound_params.append(int(lower_ms))
                        if upper_ms is not None:
                            bounds.append("timestamp_ms<=?")
                            bound_params.append(int(upper_ms))
                        conflict_query += " WHERE " + " AND ".join(bounds)
                    else:
                        bound_params = []
                    conflicts.update(int(row[0]) for row in conn.execute(conflict_query, bound_params))
        finally:
            for conn in connections:
                try:
                    conn.rollback()
                finally:
                    conn.close()

    excluded = Counter()
    accepted: list[dict[str, Any]] = []
    offset_values: list[int] = []
    slot_values: set[int] = set()
    all_valid_timestamps: list[int] = []
    for ts in sorted(merged):
        row = merged[ts]
        if ts <= 0:
            excluded["invalid_timestamp"] += 1
            continue
        try:
            value = float(row["value"])
        except (TypeError, ValueError, OverflowError):
            excluded["invalid_value"] += 1
            continue
        if not math.isfinite(value) or value < 0:
            excluded["invalid_value"] += 1
            continue
        if ts in conflicts:
            excluded["conflict"] += 1
            continue
        quality = row["grid_status"]
        if quality in EXCLUDED_QUALITY:
            excluded[quality] += 1
            continue
        if ts > now_ms + FUTURE_TOLERANCE_MS:
            excluded["future_timestamp"] += 1
            continue
        slot_ts, offset_ms = _slot(ts)
        offset_values.append(offset_ms)
        slot_values.add(slot_ts)
        all_valid_timestamps.append(ts)
        accepted.append({
            "series_id": str(graph["series_id"]),
            "timestamp_ms": ts,  # exact source timestamp; never rounded or overwritten
            "value": value,
            "value_raw": row["value_raw"],
            "point_source": "observed",
            "source_quality": quality,
            "source_lag_seconds": row["source_lag_seconds"],
            "collected_at_utc": row["collected_at_utc"],
            "baseline_slot_timestamp_ms": slot_ts,
            "baseline_slot_offset_ms": offset_ms,
        })

    if all_valid_timestamps:
        first_ts, last_ts = min(all_valid_timestamps), max(all_valid_timestamps)
        first_slot, _ = _slot(first_ts)
        last_slot, _ = _slot(last_ts)
        expected_slots = max(1, ((last_slot - first_slot) // GRID_MS) + 1)
        coverage_ratio = min(1.0, len(slot_values) / expected_slots)
    else:
        first_ts = last_ts = first_slot = last_slot = None
        expected_slots = 0
        coverage_ratio = 0.0

    ordered_offsets = sorted(offset_values)
    ordered_slots = sorted(slot_values)
    slot_intervals_seconds = [
        (right - left) / 1000.0
        for left, right in zip(ordered_slots, ordered_slots[1:])
        if right > left
    ]
    included_quality = Counter(str(row.get("source_quality") or "unknown") for row in accepted)

    def percentile(values: list[float | int], q: float) -> float | None:
        if not values:
            return None
        index = (len(values) - 1) * q
        lo, hi = math.floor(index), math.ceil(index)
        return float(values[lo] + (values[hi] - values[lo]) * (index - lo))

    # Keep the legacy first-to-last coverage metric for compatibility, but
    # measure completeness against the actual API request bounds as well.
    requested_window_expected_slots: int | None = None
    requested_window_observed_slots: int | None = None
    requested_window_missing_slots: int | None = None
    requested_window_coverage_ratio: float | None = None
    requested_first_slot: int | None = None
    requested_last_slot: int | None = None
    if lower_ms is not None and upper_ms is not None and int(upper_ms) >= int(lower_ms):
        requested_first_slot, _ = _slot(int(lower_ms))
        requested_last_slot, _ = _slot(int(upper_ms))
        if requested_last_slot >= requested_first_slot:
            requested_window_expected_slots = (
                (requested_last_slot - requested_first_slot) // GRID_MS
            ) + 1
            requested_window_observed_slots = sum(
                1 for slot in slot_values
                if requested_first_slot <= slot <= requested_last_slot
            )
            requested_window_missing_slots = max(
                0, requested_window_expected_slots - requested_window_observed_slots
            )
            requested_window_coverage_ratio = (
                min(1.0, requested_window_observed_slots / requested_window_expected_slots)
                if requested_window_expected_slots else 0.0
            )

    ingest_lags: list[float] = []
    for row in accepted:
        try:
            lag = float(row.get("source_lag_seconds"))
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(lag):
            ingest_lags.append(lag)

    digest = hashlib.sha256()
    for row in accepted:
        digest.update(f"{row['timestamp_ms']}|{row['value']:.17g}|{row.get('value_raw')}|{row['source_quality']}\n".encode("utf-8"))
    identity = {
        "graph_id": graph["graph_id"],
        "series_id": graph["series_id"],
        "db_revisions": revisions,
        "db_files": file_stats,
        "rows_read_by_database": read_counts,
        "rows_in_union": len(merged),
        "duplicate_hot_cold_rows": duplicate_hot_cold,
        "cross_store_value_mismatches": cross_store_mismatch,
        "conflict_timestamps": len(conflicts),
        "rows_included": len(accepted),
        "rows_included_by_quality": dict(sorted(included_quality.items())),
        "rows_excluded_by_reason": dict(sorted(excluded.items())),
        "source_timestamp_min_ms": first_ts,
        "source_timestamp_max_ms": last_ts,
        "mapped_slot_min_ms": first_slot,
        "mapped_slot_max_ms": last_slot,
        "expected_two_minute_slots": expected_slots,
        "observed_two_minute_slots": len(slot_values),
        "slot_coverage_ratio": round(coverage_ratio, 6),
        "source_cadence": {
            "interval_count": len(slot_intervals_seconds),
            "median_seconds": percentile(slot_intervals_seconds, 0.50),
            "p95_seconds": percentile(slot_intervals_seconds, 0.95),
            "max_seconds": max(slot_intervals_seconds) if slot_intervals_seconds else None,
            "non_120_second_intervals": sum(1 for value in slot_intervals_seconds if value != 120.0),
            "missing_two_minute_intervals": sum(
                max(0, int(round(value / 120.0)) - 1) for value in slot_intervals_seconds
            ),
        },
        "requested_window_start_ms": int(lower_ms) if lower_ms is not None else None,
        "requested_window_end_ms": int(upper_ms) if upper_ms is not None else None,
        "requested_window_first_slot_ms": requested_first_slot,
        "requested_window_last_slot_ms": requested_last_slot,
        "requested_window_expected_two_minute_slots": requested_window_expected_slots,
        "requested_window_observed_two_minute_slots": requested_window_observed_slots,
        "requested_window_missing_two_minute_slots": requested_window_missing_slots,
        "requested_window_slot_coverage_ratio": (
            round(requested_window_coverage_ratio, 6)
            if requested_window_coverage_ratio is not None else None
        ),
        "ingest_lag_seconds_at_collection": {
            "sample_count": len(ingest_lags),
            "p50": percentile(ingest_lags, 0.50),
            "p95": percentile(ingest_lags, 0.95),
            "max": max(ingest_lags) if ingest_lags else None,
        },
        "timestamp_offset_ms": {
            "nonzero_count": sum(1 for value in offset_values if value > 0),
            "max": max(offset_values) if offset_values else None,
            "p50": percentile(ordered_offsets, 0.50),
            "p95": percentile(ordered_offsets, 0.95),
        },
        "rows_sha256": digest.hexdigest(),
        "snapshot_created_at_utc": _utc_now(),
        "timestamp_policy": "preserve_exact_source_timestamp; map nearest 120s slot with 60000ms phase only for model features; never reject for offset",
        "quality_policy": "exclude conflict/stale/future/invalid; include historical_backfill, accepted, unknown and repaired",
    }
    # Do not let collector ledger writes or file mtimes invalidate Live cache.
    # raw_data_revision tracks telemetry/conflict mutations; the digest verifies
    # the exact eligible rows that this model will consume.
    version_identity = {
        key: identity[key]
        for key in (
            "graph_id", "series_id", "db_revisions", "rows_in_union",
            "duplicate_hot_cold_rows", "cross_store_value_mismatches",
            "conflict_timestamps", "rows_included", "rows_included_by_quality",
            "rows_excluded_by_reason",
            "source_timestamp_min_ms", "source_timestamp_max_ms",
            "mapped_slot_min_ms", "mapped_slot_max_ms", "rows_sha256",
        )
    }
    identity["data_version_id"] = hashlib.sha256(
        json.dumps(version_identity, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()[:20]
    return accepted, identity


def create_graph_snapshot(
    series_id: str,
    output_dir: Path,
    *,
    project_root: Path = ROOT,
    lower_ms: int | None = None,
    upper_ms: int | None = None,
) -> dict[str, Any]:
    registry = load_v4_registry(project_root)
    graph = registry.get(str(series_id))
    if graph is None:
        raise ValueError(f"Series {series_id!r} is not registered in collector_v4/registry.json")
    rows, audit = read_graph_points(
        graph, project_root=project_root, lower_ms=lower_ms, upper_ms=upper_ms
    )
    if not rows:
        raise RuntimeError(
            f"No model-eligible Collector V4 rows for {series_id}; audit={audit['rows_excluded_by_reason']}"
        )
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = output_dir / f"{graph['graph_id']}_{audit['data_version_id']}.parquet"
    temporary = parquet_path.with_name(parquet_path.name + f".{os.getpid()}.tmp")
    frame = pd.DataFrame(rows)
    try:
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, parquet_path)
    finally:
        temporary.unlink(missing_ok=True)
    manifest_path = parquet_path.with_suffix(".manifest.json")
    manifest = {
        "schema_version": 1,
        "artifact_type": "collector_v4_read_only_snapshot",
        **audit,
        "database_paths": {
            "hot": str((Path(project_root) / "data" / "graphs" / graph["graph_id"] / "hot" / f"{graph['graph_id']}_hot.sqlite").resolve()),
            "cold": str((Path(project_root) / "data" / "graphs" / graph["graph_id"] / "cold" / f"{graph['graph_id']}_cold.sqlite").resolve()),
        },
        "snapshot_parquet": str(parquet_path),
        "snapshot_parquet_sha256": hashlib.sha256(parquet_path.read_bytes()).hexdigest(),
        "snapshot_rows": len(frame),
    }
    temporary_manifest = manifest_path.with_name(manifest_path.name + f".{os.getpid()}.tmp")
    temporary_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary_manifest, manifest_path)
    return {
        "parquet_path": parquet_path,
        "manifest_path": manifest_path,
        "manifest": manifest,
    }
