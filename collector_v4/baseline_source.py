"""Read-only, loss-audited snapshots from Formula V4 Hot/Cold SQLite stores.

Raw source timestamps and values are never modified. The 120-second / odd-minute
phase mapping is diagnostic metadata only; off-grid offsets are not a rejection
criterion. historical_backfill is explicitly model-eligible.
"""
from __future__ import annotations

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
DAY_MS = 86_400_000
GRID_MS = 120_000
GRID_PHASE_MS = 60_000
FUTURE_TOLERANCE_MS = 120_000
EXCLUDED_QUALITY = {"stale", "future_timestamp", "conflict", "interpolated", "invalid"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _read_only(path: Path) -> sqlite3.Connection:
    path = Path(path)
    retry_delays = (0.15, 0.35)
    for attempt in range(len(retry_delays) + 1):
        conn: sqlite3.Connection | None = None
        try:
            if not path.is_file():
                raise FileNotFoundError(f"Collector V4 SQLite database is missing: {path}")
            conn = sqlite3.connect(
                path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN")
            return conn
        except PermissionError as exc:
            if conn is not None:
                conn.close()
            if attempt < len(retry_delays):
                time.sleep(retry_delays[attempt])
                continue
            raise PermissionError(
                f"Permission denied while opening Collector V4 SQLite database '{path}': {exc}"
            ) from exc
        except sqlite3.OperationalError as exc:
            if conn is not None:
                conn.close()
            message = str(exc).casefold()
            retryable = any(token in message for token in (
                "unable to open database file", "permission denied", "access is denied",
            ))
            if retryable and attempt < len(retry_delays):
                time.sleep(retry_delays[attempt])
                continue
            raise RuntimeError(
                f"SQLite read failed for Collector V4 database '{path}': {exc}"
            ) from exc
        except sqlite3.Error as exc:
            if conn is not None:
                conn.close()
            raise RuntimeError(
                f"SQLite read failed for Collector V4 database '{path}': {exc}"
            ) from exc
    raise RuntimeError(f"Could not open Collector V4 SQLite database: {path}")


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
    with store.data_snapshot_lock(wait_seconds=3):
        for path in (store.hot_path, store.cold_path):
            if not path.is_file():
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


def _read_graph_points_once(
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
    collection_health: dict[str, Any] = {
        "collection_ledger_available": False,
        "unresolved_chunk_count": None,
        "chunk_status_counts": {},
        "initial_collection_status": "not_started",
    }

    with store.data_snapshot_lock(wait_seconds=3):
        connections: list[sqlite3.Connection] = []
        try:
            for path in databases:
                conn = _read_only(path)
                connections.append(conn)
                try:
                    stat = path.stat()
                except PermissionError as exc:
                    raise PermissionError(
                        f"Permission denied while inspecting Collector V4 SQLite database '{path}': {exc}"
                    ) from exc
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

            # Keep collection-control metadata beside the data snapshot so
            # Baseline preparation can reject a nominally complete but damaged
            # history without confusing it with Formula READY coverage.
            try:
                metadata = json.loads(store.metadata_path.read_text(encoding="utf-8"))
                initial_meta = metadata.get("initial_collection") if isinstance(metadata, dict) else {}
                collection_health["initial_collection_status"] = str(
                    (initial_meta or {}).get("status") or "not_started"
                ).casefold()
                collection_health["initial_requested_from_ms"] = (initial_meta or {}).get("requested_from_ms")
                collection_health["initial_requested_to_ms"] = (initial_meta or {}).get("requested_to_ms")
                collection_health["last_collection_status"] = str(
                    metadata.get("last_collection_status") or "unknown"
                ).casefold()
            except (OSError, UnicodeError, json.JSONDecodeError):
                collection_health["metadata_available"] = False
            else:
                collection_health["metadata_available"] = True

            if connections:
                hot_conn = connections[0]
                has_chunk_ledger = hot_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_chunks'"
                ).fetchone() is not None
                if has_chunk_ledger:
                    ledger_clauses: list[str] = []
                    ledger_params: list[int] = []
                    if lower_ms is not None:
                        ledger_clauses.append("end_ms > ?")
                        ledger_params.append(int(lower_ms))
                    if upper_ms is not None:
                        ledger_clauses.append("start_ms < ?")
                        ledger_params.append(int(upper_ms))
                    ledger_where = (
                        " WHERE " + " AND ".join(ledger_clauses)
                        if ledger_clauses else ""
                    )
                    status_rows = hot_conn.execute(
                        "SELECT status,COUNT(*) FROM collection_chunks"
                        + ledger_where + " GROUP BY status",
                        ledger_params,
                    ).fetchall()
                    collection_health["collection_ledger_available"] = True
                    collection_health["chunk_status_counts"] = {
                        str(row[0]).casefold(): int(row[1]) for row in status_rows
                    }
                    collection_health["unresolved_chunk_count"] = sum(
                        int(row[1]) for row in status_rows
                        if str(row[0]).casefold() != "success"
                    )

                    initial_from = collection_health.get("initial_requested_from_ms")
                    initial_to = collection_health.get("initial_requested_to_ms")
                    initial_chunk_days = max(
                        1,
                        int((metadata.get("initial_collection") or {}).get("chunk_days") or 5),
                    )
                    if (
                        isinstance(initial_from, int)
                        and isinstance(initial_to, int)
                        and initial_to > initial_from
                    ):
                        initial_chunk_ms = initial_chunk_days * 86_400_000
                        phase_ms, grid_ms = GRID_PHASE_MS, GRID_MS
                        aligned_start = initial_from - ((initial_from - phase_ms) % grid_ms)
                        expected_ranges = [
                            (cursor, min(initial_to, cursor + initial_chunk_ms))
                            for cursor in range(aligned_start, initial_to, initial_chunk_ms)
                        ]
                        initial_status_counts: dict[str, int] = {}
                        for range_start, range_end in expected_ranges:
                            chunk_row = hot_conn.execute(
                                """SELECT status FROM collection_chunks
                                   WHERE start_ms=? AND end_ms=?
                                     AND historical_backfill=1""",
                                (range_start, range_end),
                            ).fetchone()
                            chunk_status = (
                                str(chunk_row[0]).casefold() if chunk_row else "missing"
                            )
                            initial_status_counts[chunk_status] = (
                                initial_status_counts.get(chunk_status, 0) + 1
                            )
                        expected_initial_chunks = len(expected_ranges)
                        actual_initial_chunks = sum(initial_status_counts.values())
                        unresolved_initial_chunks = sum(
                            count for status, count in initial_status_counts.items()
                            if status != "success"
                        )
                        collection_health.update({
                            "expected_initial_chunks": int(expected_initial_chunks),
                            "initial_chunk_status_counts": initial_status_counts,
                            "initial_chunk_count": actual_initial_chunks,
                            "unresolved_initial_chunk_count": unresolved_initial_chunks,
                            "initial_chunk_ledger_complete": (
                                actual_initial_chunks == expected_initial_chunks
                                and initial_status_counts.get("success", 0) == expected_initial_chunks
                                and unresolved_initial_chunks == 0
                            ),
                        })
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
        # Coverage is measured against canonical model slots that actually
        # fall inside the requested interval. Nearest-slot mapping is only for
        # observations; it must not pull a slot from before/after the window
        # into the expected denominator.
        requested_lower = int(lower_ms) - GRID_PHASE_MS
        lower_quotient, lower_remainder = divmod(requested_lower, GRID_MS)
        if lower_remainder:
            lower_quotient += 1
        requested_first_slot = lower_quotient * GRID_MS + GRID_PHASE_MS
        requested_upper = int(upper_ms) - GRID_PHASE_MS
        upper_quotient, _upper_remainder = divmod(requested_upper, GRID_MS)
        requested_last_slot = upper_quotient * GRID_MS + GRID_PHASE_MS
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
        else:
            requested_window_expected_slots = 0
            requested_window_observed_slots = 0
            requested_window_missing_slots = 0
            requested_window_coverage_ratio = 1.0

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
        "collection_health": collection_health,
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
            "graph_id", "series_id", "db_revisions",
            # Physical copies in Hot and Cold are deliberately excluded from
            # logical data identity. A crash between Cold commit and Hot
            # deletion may temporarily leave an identical duplicate; that does
            # not change the model input and must not invalidate the cache.
            "cross_store_value_mismatches", "conflict_timestamps",
            "rows_included", "rows_included_by_quality",
            "rows_excluded_by_reason",
            "source_timestamp_min_ms", "source_timestamp_max_ms",
            "mapped_slot_min_ms", "mapped_slot_max_ms", "rows_sha256",
        )
    }
    identity["data_version_id"] = hashlib.sha256(
        json.dumps(version_identity, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()[:20]
    return accepted, identity


def read_graph_points(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
    lower_ms: int | None = None,
    upper_ms: int | None = None,
    now_ms: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Retry a whole read snapshot on short-lived Windows file ACL/rename races."""
    retry_delays = (0.2, 0.6)
    for attempt in range(len(retry_delays) + 1):
        try:
            return _read_graph_points_once(
                graph,
                project_root=project_root,
                lower_ms=lower_ms,
                upper_ms=upper_ms,
                now_ms=now_ms,
            )
        except PermissionError:
            if attempt >= len(retry_delays):
                raise
            time.sleep(retry_delays[attempt])
    raise RuntimeError("Collector V4 snapshot read exhausted its permission retries.")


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
    if lower_ms is None or upper_ms is None or int(upper_ms) <= int(lower_ms):
        raise ValueError("Collector V4 Baseline snapshots require an explicit non-empty time window.")

    project_root = Path(project_root).resolve()
    baseline_config_path = project_root / "config" / "baseline.json"
    registry_config_path = project_root / "collector_v4" / "registry.json"
    try:
        baseline_config = json.loads(baseline_config_path.read_text(encoding="utf-8-sig"))
        registry_config = json.loads(registry_config_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot load Collector V4 snapshot acceptance policy: {exc}") from exc
    formula_config = (
        (baseline_config.get("algorithm") or {}).get("formula_v3") or {}
    )
    profile_policy = formula_config.get("level_profile_policy") or {}
    minimum_history_days = int(profile_policy.get("minimum_history_days") or 98)
    minimum_coverage = float(formula_config.get("minimum_source_coverage_ratio") or 0.98)
    if minimum_history_days < 98 or int(upper_ms) - int(lower_ms) < minimum_history_days * DAY_MS:
        raise RuntimeError(
            f"Collector V4 Snapshot window must contain at least {minimum_history_days} days."
        )
    if not math.isfinite(minimum_coverage) or not 0.0 < minimum_coverage <= 1.0:
        raise RuntimeError("Formula V4 minimum_source_coverage_ratio is invalid.")
    max_source_lag_ms = max(
        30 * 60_000,
        int(registry_config.get("max_source_lag_seconds", 1800)) * 1000,
    )

    rows, audit = read_graph_points(
        graph, project_root=project_root, lower_ms=lower_ms, upper_ms=upper_ms
    )
    collection_health = (
        audit.get("collection_health")
        if isinstance(audit.get("collection_health"), dict) else {}
    )
    coverage_ratio = audit.get("requested_window_slot_coverage_ratio")
    try:
        coverage_ratio = float(coverage_ratio)
    except (TypeError, ValueError, OverflowError):
        coverage_ratio = 0.0
    first_source_ms = audit.get("source_timestamp_min_ms")
    last_source_ms = audit.get("source_timestamp_max_ms")

    if not rows:
        raise RuntimeError(
            f"No model-eligible Collector V4 rows for {series_id}; audit={audit['rows_excluded_by_reason']}"
        )
    if (
        collection_health.get("metadata_available") is not True
        or str(collection_health.get("initial_collection_status") or "").casefold()
            not in {"success", "success_with_quality_warnings"}
    ):
        raise RuntimeError(
            f"{series_id}: refusing to publish a snapshot before Initial Backfill is complete."
        )
    if (
        collection_health.get("collection_ledger_available") is not True
        or collection_health.get("initial_chunk_ledger_complete") is not True
        or int(collection_health.get("unresolved_initial_chunk_count") or 0) > 0
    ):
        raise RuntimeError(
            f"{series_id}: refusing to publish a snapshot with an incomplete or unresolved Collector ledger."
        )
    if coverage_ratio < minimum_coverage:
        raise RuntimeError(
            f"{series_id}: requested-window model-eligible coverage {coverage_ratio:.2%} "
            f"is below the required {minimum_coverage:.2%}; snapshot not published."
        )
    try:
        first_source_ms = int(first_source_ms)
        last_source_ms = int(last_source_ms)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeError(f"{series_id}: snapshot source has no valid first/last timestamp.") from exc
    if (
        first_source_ms > int(lower_ms) + max_source_lag_ms
        or last_source_ms < int(upper_ms) - max_source_lag_ms
    ):
        raise RuntimeError(
            f"{series_id}: source Min/Max do not span the requested snapshot window; "
            "the incomplete snapshot was not published."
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
