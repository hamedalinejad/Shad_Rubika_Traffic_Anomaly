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
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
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
# `stale` describes collection delay, not a bad historical measurement.
# Keep delayed observations in historical model inputs; live-feed freshness is
# evaluated separately. Only ambiguous, synthetic, future, or invalid rows are excluded.
EXCLUDED_QUALITY = {"future_timestamp", "conflict", "interpolated", "invalid"}
DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO = 0.90


def formula_v4_minimum_history_days(formula_config: dict[str, Any]) -> int:
    """Derive and validate the minimum source history from the active Replay policy.

    Current minimum: 6 weekly-reference warm-up weeks + 14-day fallback
    calibration + 28-day selection + 7-day holdout = 91 days. If any of those
    policy windows are increased later, the required minimum rises with them.
    The configured minimum may be more conservative, but never lower.
    """
    if not isinstance(formula_config, dict):
        raise ValueError("Formula V4 configuration must be an object.")
    policy = formula_config.get("level_profile_policy")
    policy = policy if isinstance(policy, dict) else {}
    try:
        history_weeks = int(formula_config.get("history_weeks", 6))
        fallback_days = float(formula_config.get("calibration_fallback_days", 14))
        selection_days = int(policy.get("minimum_evaluation_days", 28))
        holdout_days = int(policy.get("holdout_days", 7))
        configured_value = policy.get("minimum_history_days", 91)
        if isinstance(configured_value, bool):
            raise ValueError("minimum_history_days must be an integer.")
        configured_days = int(configured_value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Formula V4 history policy is invalid: {exc}") from exc

    if history_weeks != 6:
        raise ValueError("Formula V4 currently requires exactly six seasonal-reference weeks.")
    if not math.isfinite(fallback_days) or fallback_days <= 0:
        raise ValueError("Formula V4 fallback calibration days must be finite and positive.")
    if selection_days < 28 or holdout_days < 7:
        raise ValueError("Formula V4 requires at least 28 selection days and 7 holdout days.")

    derived_minimum = math.ceil(
        history_weeks * 7 + fallback_days + selection_days + holdout_days
    )
    if configured_days < derived_minimum:
        raise ValueError(
            f"Formula V4 minimum_history_days={configured_days} cannot be below the "
            f"{derived_minimum}-day minimum derived from the active reference, "
            "fallback-calibration, selection and holdout windows."
        )
    return configured_days


def formula_v4_minimum_source_coverage_ratio(
    formula_config: dict[str, Any],
) -> float:
    """Return the Baseline source-window floor, independently of Collector recovery.

    Collector ingestion continues to target 98% coverage and retries incomplete
    historical chunks. Baseline publication may use a 90% source-window floor
    because Formula V4 separately gates each point on causal reference/Level/
    calibration readiness and the 28-day selection + 7-day holdout Replay has
    its own minimum READY-coverage guardrails. Missing source observations are
    never synthesized by this setting.
    """
    if not isinstance(formula_config, dict):
        raise ValueError("Formula V4 configuration must be an object.")
    raw_value = formula_config.get(
        "minimum_source_coverage_ratio",
        DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO,
    )
    try:
        value = float(raw_value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Formula V4 minimum_source_coverage_ratio must be numeric.") from exc
    if not math.isfinite(value) or not 0.0 < value <= 1.0:
        raise ValueError("Formula V4 minimum_source_coverage_ratio must be between 0 and 1.")
    return value


def formula_v4_model_config_sha256(formula_config: dict[str, Any]) -> str:
    """Hash model settings without the operational source-coverage admission floor.

    ``minimum_source_coverage_ratio`` controls whether a source window may enter
    snapshot/Replay; it does not change Formula V4's point calculations. Keep
    its historical 0.98 signature value so changing the admission floor does
    not invalidate an otherwise identical live cache or previously built
    candidate artifact and trigger an unnecessary full replay.
    """
    if not isinstance(formula_config, dict):
        raise ValueError("Formula V4 configuration must be an object.")
    signature_config = dict(formula_config)
    signature_config["minimum_source_coverage_ratio"] = 0.98
    return hashlib.sha256(
        json.dumps(
            signature_config,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _read_only(path: Path) -> sqlite3.Connection:
    """Open a read-only SQLite snapshot, retrying only transient Windows sharing violations."""
    path = Path(path)
    attempts = 3
    for attempt in range(attempts):
        conn: sqlite3.Connection | None = None
        try:
            if not path.is_file():
                raise FileNotFoundError(f"Collector V4 SQLite database is missing: {path}")
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN")
            return conn
        except PermissionError as exc:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            winerror = getattr(exc, "winerror", None)
            retryable = sys.platform == "win32" and winerror in {32, 33}
            if retryable and attempt + 1 < attempts:
                time.sleep(0.10 * (2 ** attempt))
                continue
            raise PermissionError(
                "Permission denied while opening Collector V4 SQLite database "
                f"'{path}' (errno={getattr(exc, 'errno', None)}, "
                f"winerror={winerror}, attempt={attempt + 1}/{attempts}, "
                f"retryable_sharing_violation={retryable}): {exc}"
            ) from exc
        except sqlite3.Error as exc:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            raise RuntimeError(
                f"SQLite read failed for Collector V4 database '{path}': {exc}"
            ) from exc
    raise RuntimeError(f"Collector V4 SQLite read retries exhausted for '{path}'.")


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


def read_graph_storage_summary(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
) -> dict[str, Any] | None:
    """Read cheap Hot/Cold revision and row-count summaries without scanning history."""
    project_root = Path(project_root).resolve()
    store = GraphStore(
        graph,
        root=project_root / "data" / "graphs",
        initialize=False,
    )
    revisions: dict[str, int] = {}
    totals: list[int] = []
    first_values: list[int] = []
    last_values: list[int] = []
    with store.data_snapshot_lock(wait_seconds=3):
        for path in (store.hot_path, store.cold_path):
            if not path.is_file():
                return None
            conn = _read_only(path)
            try:
                has_revision = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='raw_data_revision'"
                ).fetchone()
                has_stats = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='store_stats'"
                ).fetchone()
                if not has_revision or not has_stats:
                    return None
                revision_row = conn.execute(
                    "SELECT revision FROM raw_data_revision WHERE id=1"
                ).fetchone()
                stats_row = conn.execute(
                    "SELECT total_points,first_timestamp_ms,last_timestamp_ms "
                    "FROM store_stats WHERE id=1"
                ).fetchone()
                if revision_row is None or stats_row is None:
                    return None
                key = str(path.relative_to(project_root))
                revisions[key] = int(revision_row[0])
                totals.append(int(stats_row[0]))
                if stats_row[1] is not None:
                    first_values.append(int(stats_row[1]))
                if stats_row[2] is not None:
                    last_values.append(int(stats_row[2]))
            finally:
                conn.rollback()
                conn.close()
    return {
        "db_revisions": revisions,
        "total_raw_points": int(sum(totals)),
        "first_timestamp_ms": min(first_values) if first_values else None,
        "last_timestamp_ms": max(last_values) if last_values else None,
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
            metadata: dict[str, Any] = {}
            try:
                loaded_metadata = json.loads(store.metadata_path.read_text(encoding="utf-8-sig"))
                if not isinstance(loaded_metadata, dict):
                    raise ValueError("Collector V4 metadata must be a JSON object.")
                metadata = loaded_metadata
                legacy_import = metadata.get("legacy_bus_history_import")
                if isinstance(legacy_import, dict):
                    collection_health["legacy_bus_history_import"] = legacy_import
                raw_initial_meta = metadata.get("initial_collection")
                initial_meta = raw_initial_meta if isinstance(raw_initial_meta, dict) else {}
                collection_health["initial_collection_status"] = str(
                    initial_meta.get("status") or "not_started"
                ).casefold()
                collection_health["initial_requested_from_ms"] = initial_meta.get("requested_from_ms")
                collection_health["initial_requested_to_ms"] = initial_meta.get("requested_to_ms")
                collection_health["last_collection_status"] = str(
                    metadata.get("last_collection_status") or "unknown"
                ).casefold()
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
                # A damaged sidecar must not prevent a read-only telemetry
                # snapshot. Readiness remains conservative because the audit
                # explicitly reports metadata_available=False.
                metadata = {}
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
                    initial_meta = metadata.get("initial_collection")
                    initial_meta = initial_meta if isinstance(initial_meta, dict) else {}
                    try:
                        initial_chunk_days = max(1, int(initial_meta.get("chunk_days") or 5))
                    except (TypeError, ValueError, OverflowError):
                        # Without a valid chunk contract, retain the conservative
                        # default for diagnostics; the missing metadata still
                        # prevents startup Baseline readiness.
                        initial_chunk_days = 5
                    try:
                        expected_ranges = _initial_backfill_chunk_ranges(
                            int(initial_from), int(initial_to), initial_chunk_days
                        )
                    except (TypeError, ValueError, OverflowError):
                        expected_ranges = []

                    # Always populate the exact initial-ledger audit when the
                    # metadata bounds are valid. In V7 this block was indented
                    # under the exception handler, so valid metadata left
                    # initial_chunk_ledger_complete unset and snapshot publication
                    # rejected an otherwise complete Baseline.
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
                            expected_initial_chunks > 0
                            and actual_initial_chunks == expected_initial_chunks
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
        "quality_policy": "include accepted, historical_backfill, repaired, unknown and delayed/stale observed rows; exclude conflict, future_timestamp, interpolated and invalid; feed freshness is evaluated separately",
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


def _initial_backfill_chunk_ranges(
    requested_from_ms: int, requested_to_ms: int, chunk_days: int
) -> list[tuple[int, int]]:
    """Return the exact persisted initial-backfill chunk boundaries."""
    start_ms = max(0, int(requested_from_ms))
    end_ms = int(requested_to_ms)
    if end_ms <= start_ms:
        return []
    chunk_ms = max(1, int(chunk_days)) * DAY_MS
    aligned_start = start_ms - ((start_ms - GRID_PHASE_MS) % GRID_MS)
    aligned_start = max(0, aligned_start)
    return [
        (cursor, min(end_ms, cursor + chunk_ms))
        for cursor in range(aligned_start, end_ms, chunk_ms)
    ]


def _read_window_slot_coverage(
    graph: dict[str, Any],
    *,
    project_root: Path,
    lower_ms: int,
    upper_ms: int,
) -> dict[str, Any]:
    """Read model-eligible slot coverage for the exact requested window, read-only."""
    lower_ms, upper_ms = int(lower_ms), int(upper_ms)
    if upper_ms <= lower_ms:
        raise ValueError("Baseline readiness window must be non-empty.")

    store = GraphStore(
        graph, root=Path(project_root) / "data" / "graphs", initialize=False
    )
    if not store.hot_path.is_file() or not store.cold_path.is_file():
        missing = [
            str(path) for path in (store.hot_path, store.cold_path)
            if not path.is_file()
        ]
        raise FileNotFoundError(
            "Collector V4 Hot/Cold SQLite store is incomplete; missing: "
            + "; ".join(missing)
        )

    def first_slot_at_or_after(timestamp_ms: int) -> int:
        quotient, remainder = divmod(int(timestamp_ms) - GRID_PHASE_MS, GRID_MS)
        if remainder:
            quotient += 1
        return quotient * GRID_MS + GRID_PHASE_MS

    first_slot = first_slot_at_or_after(lower_ms)
    last_slot = ((upper_ms - GRID_PHASE_MS) // GRID_MS) * GRID_MS + GRID_PHASE_MS
    expected = (
        (last_slot - first_slot) // GRID_MS + 1
        if last_slot >= first_slot else 0
    )
    if expected <= 0:
        raise ValueError("Baseline readiness window contains no canonical 120-second slots.")

    with store.data_snapshot_lock(wait_seconds=3):
        conn = _read_only(store.hot_path)
        try:
            cold_uri = store.cold_path.resolve().as_uri() + "?mode=ro"
            conn.execute("ATTACH DATABASE ? AS cold_db", (cold_uri,))
            first_slot_index = (first_slot - GRID_PHASE_MS) // GRID_MS
            last_slot_index = (last_slot - GRID_PHASE_MS) // GRID_MS
            database_audit: dict[str, dict[str, Any]] = {}
            for database_name, database_path, schema_name in (
                ("hot", store.hot_path, "main"),
                ("cold", store.cold_path, "cold_db"),
            ):
                row_audit = conn.execute(
                    f"""
                    SELECT
                        COUNT(*),
                        COUNT(DISTINCT p.timestamp_ms),
                        MIN(p.timestamp_ms),
                        MAX(p.timestamp_ms),
                        SUM(CASE WHEN p.grid_status NOT IN
                            ('future_timestamp','conflict','interpolated','invalid')
                            AND NOT EXISTS (
                                SELECT 1 FROM {schema_name}.conflicts c
                                WHERE c.timestamp_ms=p.timestamp_ms
                            ) THEN 1 ELSE 0 END)
                    FROM {schema_name}.raw_points p
                    WHERE p.timestamp_ms >= ? AND p.timestamp_ms <= ?
                    """,
                    (lower_ms, upper_ms),
                ).fetchone()
                database_audit[database_name] = {
                    "path": str(database_path.resolve()),
                    "raw_rows": int(row_audit[0] or 0),
                    "distinct_timestamps": int(row_audit[1] or 0),
                    "eligible_rows_before_cross_store_dedup": int(row_audit[4] or 0),
                    "first_timestamp_ms": int(row_audit[2]) if row_audit[2] is not None else None,
                    "last_timestamp_ms": int(row_audit[3]) if row_audit[3] is not None else None,
                }
            row = conn.execute(
                """
                WITH eligible_timestamps AS (
                    SELECT timestamp_ms
                    FROM raw_points
                    WHERE timestamp_ms >= ? AND timestamp_ms <= ?
                      AND grid_status NOT IN ('future_timestamp','conflict','interpolated','invalid')
                      AND NOT EXISTS (
                          SELECT 1 FROM conflicts c WHERE c.timestamp_ms=raw_points.timestamp_ms
                      )
                    UNION
                    SELECT timestamp_ms
                    FROM cold_db.raw_points
                    WHERE timestamp_ms >= ? AND timestamp_ms <= ?
                      AND grid_status NOT IN ('future_timestamp','conflict','interpolated','invalid')
                      AND NOT EXISTS (
                          SELECT 1 FROM cold_db.conflicts c
                          WHERE c.timestamp_ms=cold_db.raw_points.timestamp_ms
                      )
                ),
                canonical_slots AS (
                    SELECT
                        timestamp_ms,
                        CAST(
                            (timestamp_ms - ?) / ?
                            + CASE
                                WHEN (timestamp_ms - ?) % ? > ? THEN 1
                                ELSE 0
                              END
                            AS INTEGER
                        ) AS slot_index
                    FROM eligible_timestamps
                )
                SELECT COUNT(DISTINCT slot_index), MIN(timestamp_ms), MAX(timestamp_ms)
                FROM canonical_slots
                WHERE slot_index BETWEEN ? AND ?
                """,
                (
                    lower_ms, upper_ms, lower_ms, upper_ms,
                    GRID_PHASE_MS, GRID_MS, GRID_PHASE_MS, GRID_MS, GRID_MS // 2,
                    first_slot_index, last_slot_index,
                ),
            ).fetchone()

            # Distinguish genuinely absent source timestamps from rows present
            # in SQLite but excluded by quality/conflict policy. Hot/Cold overlap
            # is deduplicated by timestamp before these diagnostics are counted.
            quality_rows = conn.execute(
                """
                WITH all_rows AS (
                    SELECT timestamp_ms,COALESCE(grid_status,'unknown') AS grid_status
                    FROM raw_points WHERE timestamp_ms>=? AND timestamp_ms<=?
                    UNION ALL
                    SELECT timestamp_ms,COALESCE(grid_status,'unknown') AS grid_status
                    FROM cold_db.raw_points WHERE timestamp_ms>=? AND timestamp_ms<=?
                ),
                all_conflicts AS (
                    SELECT timestamp_ms FROM conflicts
                    WHERE timestamp_ms>=? AND timestamp_ms<=?
                    UNION
                    SELECT timestamp_ms FROM cold_db.conflicts
                    WHERE timestamp_ms>=? AND timestamp_ms<=?
                ),
                per_timestamp AS (
                    SELECT r.timestamp_ms,
                           CASE
                             WHEN MAX(CASE WHEN c.timestamp_ms IS NOT NULL THEN 1 ELSE 0 END)=1
                             THEN 'conflict'
                             WHEN MAX(CASE WHEN r.grid_status NOT IN
                               ('future_timestamp','conflict','interpolated','invalid')
                               THEN 1 ELSE 0 END)=1
                             THEN 'eligible'
                             ELSE MIN(r.grid_status)
                           END AS quality
                    FROM all_rows r
                    LEFT JOIN all_conflicts c ON c.timestamp_ms=r.timestamp_ms
                    GROUP BY r.timestamp_ms
                )
                SELECT quality,COUNT(*) FROM per_timestamp GROUP BY quality
                """,
                (lower_ms, upper_ms, lower_ms, upper_ms,
                 lower_ms, upper_ms, lower_ms, upper_ms),
            ).fetchall()
            quality_counts = {
                str(quality): int(count) for quality, count in quality_rows
            }
            conflict_count = int(conn.execute(
                """
                SELECT COUNT(DISTINCT timestamp_ms) FROM (
                    SELECT timestamp_ms FROM conflicts
                    WHERE timestamp_ms>=? AND timestamp_ms<=?
                    UNION
                    SELECT timestamp_ms FROM cold_db.conflicts
                    WHERE timestamp_ms>=? AND timestamp_ms<=?
                )
                """,
                (lower_ms, upper_ms, lower_ms, upper_ms),
            ).fetchone()[0] or 0)
        finally:
            conn.rollback()
            conn.close()

    observed = int(row[0] or 0)
    return {
        "requested_window_start_ms": lower_ms,
        "requested_window_end_ms": upper_ms,
        "expected_slots": int(expected),
        "observed_slots": observed,
        "missing_slots": max(0, expected - observed),
        "coverage_ratio": round(min(1.0, observed / expected), 6),
        "first_timestamp_ms": int(row[1]) if row[1] is not None else None,
        "last_timestamp_ms": int(row[2]) if row[2] is not None else None,
        "raw_timestamp_count": int(sum(quality_counts.values())),
        "eligible_timestamp_count": int(quality_counts.get("eligible", 0)),
        "excluded_quality_counts": {
            key: value for key, value in quality_counts.items() if key != "eligible"
        },
        "conflict_timestamp_count": conflict_count,
        "database_audit": database_audit,
    }


def _parse_utc_datetime(value: Any) -> datetime | None:
    """Parse Collector UTC timestamps without assuming the host local timezone."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def read_initial_backfill_health(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
    required_from_ms: int | None = None,
    required_to_ms: int | None = None,
    minimum_coverage_ratio: float = DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO,
) -> dict[str, Any]:
    """Read exact source readiness plus actionable Collector recovery diagnostics.

    In rolling-window mode, readiness is based on the model-eligible 120-second
    slots inside the requested window. The original Initial Backfill ledger is
    still audited, but old unresolved chunks outside the current model window do
    not block a valid snapshot. Recovery queue state and Collector freshness are
    reported separately so callers can distinguish active collection, retry
    backoff, permanent source/configuration blocks, and an unqueued source gap.
    """
    project_root = Path(project_root).resolve()
    store = GraphStore(graph, root=project_root / "data" / "graphs", initialize=False)
    try:
        registry_config = json.loads(
            (project_root / "collector_v4" / "registry.json").read_text(encoding="utf-8-sig")
        )
        if not isinstance(registry_config, dict):
            registry_config = {}
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        registry_config = {}

    interval_seconds = max(
        1,
        int(graph.get("collection_interval_seconds") or registry_config.get("collection_interval_seconds") or 120),
    )
    stale_after_seconds = max(900, interval_seconds * 6)
    health: dict[str, Any] = {
        "ready": False,
        "metadata_available": False,
        "collection_ledger_available": False,
        "initial_collection_status": "unknown",
        "last_collection_status": "unknown",
        "expected_initial_chunks": 0,
        "successful_initial_chunks": 0,
        "initial_chunk_status_counts": {},
        "unresolved_initial_chunk_count": None,
        "initial_chunk_ledger_complete": False,
        "blocked_initial_chunks": 0,
        "retry_backoff_initial_chunks": 0,
        "retry_exhausted_initial_chunks": 0,  # backward-compatible alias
        "unresolved_initial_chunks": [],
        "collector_activity_state": "unknown",
        "collector_activity_age_seconds": None,
        "collector_stale_after_seconds": stale_after_seconds,
        "required_window_chunk_status_counts": {},
        "required_window_unresolved_chunks": [],
        "required_window_chunks_total": 0,
        "required_window_blocked_chunks": 0,
        "required_window_retryable_chunks_total": 0,
        "required_window_retry_due_chunks": 0,
        "required_window_retry_backoff_chunks": 0,
        "required_window_next_retry_at_utc": None,
    }

    chunk_rows: dict[tuple[int, int], sqlite3.Row] = {}
    metadata: dict[str, Any] = {}
    latest_chunk_update_utc: str | None = None
    with store.data_snapshot_lock(wait_seconds=3):
        try:
            loaded = json.loads(store.metadata_path.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError("metadata.json root must be an object")
            metadata = loaded
            health["metadata_available"] = True
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
            health["metadata_error"] = f"{type(exc).__name__}: {exc}"

        initial_raw = metadata.get("initial_collection")
        initial = initial_raw if isinstance(initial_raw, dict) else {}
        status = str(initial.get("status") or "not_started").strip().casefold()
        health.update({
            "initial_collection_status": status,
            "last_collection_status": str(metadata.get("last_collection_status") or "unknown").casefold(),
            "initial_requested_from_ms": initial.get("requested_from_ms"),
            "initial_requested_to_ms": initial.get("requested_to_ms"),
            "initial_chunk_days": initial.get("chunk_days"),
            "last_collection_attempt_utc": metadata.get("last_collection_attempt_utc"),
            "last_successful_collection_utc": metadata.get("last_successful_collection_utc"),
            "last_collection_quality": metadata.get("last_collection_quality") or {},
        })

        try:
            chunk_days = max(1, int(initial.get("chunk_days") or 5))
            requested_from = int(initial.get("requested_from_ms"))
            requested_to = int(initial.get("requested_to_ms"))
            expected_ranges = _initial_backfill_chunk_ranges(
                requested_from, requested_to, chunk_days
            )
        except (TypeError, ValueError, OverflowError):
            expected_ranges = []

        health["expected_initial_chunks"] = len(expected_ranges)
        if not store.hot_path.is_file():
            health["ledger_error"] = f"Hot SQLite database is missing: {store.hot_path}"
            return health

        conn = _read_only(store.hot_path)
        try:
            has_ledger = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_chunks'"
            ).fetchone() is not None
            if not has_ledger:
                health["ledger_error"] = "collection_chunks table is missing"
                return health
            health["collection_ledger_available"] = True
            counts: Counter[str] = Counter()
            unresolved: list[dict[str, Any]] = []
            blocked = 0
            exhausted = 0
            for range_start, range_end in expected_ranges:
                row = conn.execute(
                    """SELECT status,attempts,last_error,updated_at_utc,
                              expected_points,missing_points
                       FROM collection_chunks
                       WHERE start_ms=? AND end_ms=? AND historical_backfill=1""",
                    (range_start, range_end),
                ).fetchone()
                if row is not None:
                    chunk_rows[(range_start, range_end)] = row
                    updated = str(row["updated_at_utc"] or "")
                    if updated and (latest_chunk_update_utc is None or updated > latest_chunk_update_utc):
                        latest_chunk_update_utc = updated
                chunk_status = str(row["status"] if row else "missing").casefold()
                counts[chunk_status] += 1
                attempts = int(row["attempts"] or 0) if row else 0
                if chunk_status == "blocked":
                    blocked += 1
                if chunk_status in {"failed", "partial", "in_progress"} and attempts >= 12:
                    exhausted += 1
                if chunk_status != "success" and len(unresolved) < 12:
                    unresolved.append({
                        "from_ms": range_start,
                        "to_ms": range_end,
                        "status": chunk_status,
                        "attempts": attempts,
                        "last_error": str(row["last_error"] or "")[:400] if row else "No ledger row",
                        "updated_at_utc": row["updated_at_utc"] if row else None,
                    })
            unresolved_count = sum(count for key, count in counts.items() if key != "success")
            expected_count = len(expected_ranges)
            successful_count = counts.get("success", 0)
            health.update({
                "initial_chunk_status_counts": dict(counts),
                "successful_initial_chunks": successful_count,
                "unresolved_initial_chunk_count": unresolved_count,
                "initial_chunk_ledger_complete": (
                    expected_count > 0
                    and successful_count == expected_count
                    and unresolved_count == 0
                ),
                "blocked_initial_chunks": blocked,
                "retry_backoff_initial_chunks": exhausted,
                "retry_exhausted_initial_chunks": exhausted,  # backward-compatible alias
                "unresolved_initial_chunks": unresolved,
                "latest_chunk_update_utc": latest_chunk_update_utc,
            })
        finally:
            conn.rollback()
            conn.close()

    now = datetime.now(timezone.utc)
    activity_times = [
        parsed for parsed in (
            _parse_utc_datetime(health.get("last_collection_attempt_utc")),
            _parse_utc_datetime(latest_chunk_update_utc),
        ) if parsed is not None
    ]
    latest_activity = max(activity_times) if activity_times else None
    activity_age = max(0.0, (now - latest_activity).total_seconds()) if latest_activity else None
    health.update({
        "collector_activity_utc": latest_activity.isoformat(timespec="seconds").replace("+00:00", "Z") if latest_activity else None,
        "collector_activity_age_seconds": round(activity_age, 1) if activity_age is not None else None,
        "collector_activity_state": (
            "unknown" if activity_age is None
            else "recent" if activity_age <= stale_after_seconds
            else "stale"
        ),
        "last_collection_attempt_age_seconds": (
            round(max(0.0, (now - _parse_utc_datetime(health["last_collection_attempt_utc"])).total_seconds()), 1)
            if _parse_utc_datetime(health.get("last_collection_attempt_utc")) else None
        ),
        "last_successful_collection_age_seconds": (
            round(max(0.0, (now - _parse_utc_datetime(health["last_successful_collection_utc"])).total_seconds()), 1)
            if _parse_utc_datetime(health.get("last_successful_collection_utc")) else None
        ),
    })

    window_requested = required_from_ms is not None or required_to_ms is not None
    if window_requested:
        if required_from_ms is None or required_to_ms is None:
            health["window_coverage_error"] = (
                "Both required_from_ms and required_to_ms must be supplied."
            )
            window_audit = None
        else:
            try:
                minimum_coverage_ratio = float(minimum_coverage_ratio)
                if (
                    not math.isfinite(minimum_coverage_ratio)
                    or not 0.0 < minimum_coverage_ratio <= 1.0
                ):
                    raise ValueError("minimum_coverage_ratio must be between 0 and 1.")
                window_audit = _read_window_slot_coverage(
                    graph,
                    project_root=project_root,
                    lower_ms=int(required_from_ms),
                    upper_ms=int(required_to_ms),
                )
                max_source_lag_ms = max(
                    30 * 60_000,
                    int(registry_config.get("max_source_lag_seconds", 1800)) * 1000,
                )
                span_ready = bool(
                    window_audit["first_timestamp_ms"] is not None
                    and window_audit["last_timestamp_ms"] is not None
                    and int(window_audit["first_timestamp_ms"])
                        <= int(required_from_ms) + max_source_lag_ms
                    and int(window_audit["last_timestamp_ms"])
                        >= int(required_to_ms) - max_source_lag_ms
                )
                health.update({
                    "readiness_basis": "current_requested_model_window",
                    "required_window_coverage_ratio": window_audit["coverage_ratio"],
                    "required_window_expected_slots": window_audit["expected_slots"],
                    "required_window_observed_slots": window_audit["observed_slots"],
                    "required_window_missing_slots": window_audit["missing_slots"],
                    "required_window_first_timestamp_ms": window_audit["first_timestamp_ms"],
                    "required_window_last_timestamp_ms": window_audit["last_timestamp_ms"],
                    "required_window_raw_timestamp_count": window_audit["raw_timestamp_count"],
                    "required_window_eligible_timestamp_count": window_audit["eligible_timestamp_count"],
                    "required_window_excluded_quality_counts": window_audit["excluded_quality_counts"],
                    "required_window_conflict_timestamp_count": window_audit["conflict_timestamp_count"],
                    "required_window_database_audit": window_audit.get("database_audit", {}),
                    "required_window_minimum_coverage_ratio": minimum_coverage_ratio,
                    "required_window_span_ready": span_ready,
                })

                required_ranges = [
                    (start, end) for start, end in expected_ranges
                    if start < int(required_to_ms) and end > int(required_from_ms)
                ]
                required_counts: Counter[str] = Counter()
                required_unresolved: list[dict[str, Any]] = []
                required_blocked = 0
                required_retryable = 0
                required_due = 0
                required_backoff = 0
                next_retry_times: list[datetime] = []
                for range_start, range_end in required_ranges:
                    row = chunk_rows.get((range_start, range_end))
                    chunk_status = str(row["status"] if row else "missing").casefold()
                    required_counts[chunk_status] += 1
                    chunk_retry_at: datetime | None = None
                    chunk_retry_due: bool | None = None
                    if chunk_status == "blocked":
                        required_blocked += 1
                    elif chunk_status in {"failed", "partial", "in_progress", "missing"}:
                        required_retryable += 1
                        if row is None:
                            # Collector V4 reconstructs absent initial ledger rows
                            # from the durable Initial Backfill bounds on its next cycle.
                            required_due += 1
                            chunk_retry_due = True
                        else:
                            delay = store._retry_delay_seconds(
                                int(row["attempts"] or 0),
                                int(row["expected_points"] or 0),
                                int(row["missing_points"] or 0),
                            )
                            updated_at = str(row["updated_at_utc"] or "")
                            chunk_retry_due = store._retry_due(updated_at, delay, now)
                            updated_dt = _parse_utc_datetime(updated_at)
                            if updated_dt is not None:
                                chunk_retry_at = updated_dt + timedelta(seconds=delay)
                            if chunk_retry_due:
                                required_due += 1
                            else:
                                required_backoff += 1
                                if chunk_retry_at is not None:
                                    next_retry_times.append(chunk_retry_at)
                    if chunk_status != "success" and len(required_unresolved) < 12:
                        required_unresolved.append({
                            "from_ms": range_start,
                            "to_ms": range_end,
                            "status": chunk_status,
                            "attempts": int(row["attempts"] or 0) if row else 0,
                            "retry_due": chunk_retry_due,
                            "retry_at_utc": (
                                chunk_retry_at.isoformat(timespec="seconds").replace("+00:00", "Z")
                                if chunk_retry_at else None
                            ),
                            "last_error": str(row["last_error"] or "")[:400] if row else "No ledger row",
                            "updated_at_utc": row["updated_at_utc"] if row else None,
                        })

                health.update({
                    "required_window_chunk_status_counts": dict(required_counts),
                    "required_window_unresolved_chunks": required_unresolved,
                    "required_window_chunks_total": len(required_ranges),
                    "required_window_blocked_chunks": required_blocked,
                    "required_window_retryable_chunks_total": required_retryable,
                    "required_window_retry_due_chunks": required_due,
                    "required_window_retry_backoff_chunks": required_backoff,
                    "required_window_next_retry_at_utc": (
                        min(next_retry_times).isoformat(timespec="seconds").replace("+00:00", "Z")
                        if next_retry_times else None
                    ),
                })
            except Exception as exc:
                health["window_coverage_error"] = f"{type(exc).__name__}: {exc}"
                window_audit = None

        health["ready"] = bool(
            health.get("metadata_available") is True
            and health.get("collection_ledger_available") is True
            and window_audit is not None
            and float(window_audit["coverage_ratio"]) >= minimum_coverage_ratio
            and health.get("required_window_span_ready") is True
        )
        if health["ready"]:
            recovery_state = "ready"
            next_action = "Source history is ready. Baseline snapshot creation can proceed."
        elif int(health.get("required_window_blocked_chunks") or 0) > 0:
            recovery_state = "blocked"
            next_action = "One or more required historical chunks are permanently blocked. Correct the recorded Grafana credential, query, or source error, then resume Collector V4."
        elif int(health.get("required_window_retry_due_chunks") or 0) > 0:
            recovery_state = "retry_due"
            next_action = "Collector V4 has recoverable historical chunks ready to retry. Keep its loop running; the Baseline worker will recheck automatically."
        elif int(health.get("required_window_retry_backoff_chunks") or 0) > 0:
            recovery_state = "retry_backoff"
            next_action = "Recoverable historical chunks are in backoff. Keep Collector V4 running; the next retry time is shown below."
        elif health.get("collector_activity_state") == "stale":
            recovery_state = "collector_stale"
            next_action = "Collector V4 has not reported a recent collection cycle. Start or restart the Collector V4 loop; this Baseline run will continue checking."
        elif (
            health.get("required_window_coverage_ratio") is not None
            and float(health.get("required_window_coverage_ratio") or 0.0) < minimum_coverage_ratio
        ):
            recovery_state = "source_gap_unqueued"
            next_action = (
                f"Current source coverage is below {minimum_coverage_ratio:.0%}, "
                "but no required historical retry is queued. Check the source-gap "
                "diagnostic and Grafana retention; Baseline will not publish below "
                "the configured source-quality floor."
            )
        else:
            recovery_state = "collecting"
            next_action = "Collector V4 is still preparing the required source window. Keep it running; Baseline will recheck automatically."
        health["recovery_state"] = recovery_state
        health["next_action"] = next_action
    else:
        health["readiness_basis"] = "exact_initial_backfill_ledger"
        health["ready"] = bool(
            health.get("metadata_available") is True
            and health.get("initial_collection_status") in {"success", "success_with_quality_warnings"}
            and health.get("collection_ledger_available") is True
            and health.get("initial_chunk_ledger_complete") is True
            and int(health.get("unresolved_initial_chunk_count") or 0) == 0
        )
        health["recovery_state"] = "ready" if health["ready"] else "initial_backfill_incomplete"
        health["next_action"] = (
            "Initial Backfill is complete." if health["ready"]
            else "Initial Backfill is incomplete; inspect the unresolved chunk details and Collector activity."
        )
    return health


def read_paired_model_window_health(
    graphs: dict[str, dict[str, Any]],
    *,
    project_root: Path = ROOT,
    target_days: int = 100,
    minimum_days: int = 91,
    minimum_coverage_ratio: float = DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO,
    upper_ms: int | None = None,
) -> tuple[dict[str, dict[str, Any]], int, int, int]:
    """Prefer the configured context, but accept a fully verified 91-day pair.

    Both operational graphs always use the same exact window. The configured
    context remains preferred; the minimum fallback is derived from the active
    Formula V4 reference, fallback-calibration, selection and holdout windows
    (91 days with the current policy). Coverage and source-span checks are unchanged.
    """
    target = int(target_days)
    minimum = int(minimum_days)
    if minimum < 91 or target < minimum:
        raise ValueError("Formula V4 paired history window must satisfy 91 <= minimum <= target days.")
    if not graphs:
        raise ValueError("At least one registered graph is required for paired history readiness.")

    window_upper = int(
        upper_ms if upper_ms is not None
        else datetime.now(timezone.utc).timestamp() * 1000
    )
    preferred_readiness: dict[str, dict[str, Any]] = {}

    for days in dict.fromkeys((target, minimum)):
        window_lower = window_upper - days * DAY_MS
        readiness: dict[str, dict[str, Any]] = {}
        for series_id, graph in sorted(graphs.items()):
            health = read_initial_backfill_health(
                graph,
                project_root=project_root,
                required_from_ms=window_lower,
                required_to_ms=window_upper,
                minimum_coverage_ratio=minimum_coverage_ratio,
            )
            health["preferred_window_days"] = target
            health["effective_window_days"] = days
            health["minimum_history_days"] = minimum
            health["window_fallback_used"] = days < target
            if preferred_readiness and series_id in preferred_readiness:
                preferred = preferred_readiness[series_id]
                health["preferred_window_coverage_ratio"] = preferred.get(
                    "required_window_coverage_ratio"
                )
                health["preferred_window_missing_slots"] = preferred.get(
                    "required_window_missing_slots"
                )
            readiness[series_id] = health

        if all(item.get("ready") is True for item in readiness.values()):
            return readiness, window_lower, window_upper, days
        if days == target:
            preferred_readiness = readiness
        else:
            # When neither window is ready, report the minimum viable window.
            # This distinguishes a true 91-day data shortage from older gaps
            # that can safely remain outside the selected model context.
            for series_id, health in readiness.items():
                preferred = preferred_readiness.get(series_id) or {}
                health["preferred_window_coverage_ratio"] = preferred.get(
                    "required_window_coverage_ratio"
                )
                health["preferred_window_missing_slots"] = preferred.get(
                    "required_window_missing_slots"
                )
            return readiness, window_lower, window_upper, days

    # target == minimum: the single attempted window was not ready.
    return preferred_readiness, window_upper - minimum * DAY_MS, window_upper, minimum


def _initial_backfill_not_ready_message(series_id: str, health: dict[str, Any]) -> str:
    counts = health.get("initial_chunk_status_counts") or {}
    required_counts = health.get("required_window_chunk_status_counts") or {}
    unresolved = health.get("required_window_unresolved_chunks") or health.get("unresolved_initial_chunks") or []
    details = []
    if health.get("metadata_error"):
        details.append(f"metadata_error={health['metadata_error']}")
    if health.get("ledger_error"):
        details.append(f"ledger_error={health['ledger_error']}")
    details.extend([
        f"readiness_basis={health.get('readiness_basis', 'exact_initial_backfill_ledger')}",
        f"effective_window_days={health.get('effective_window_days')}",
        f"preferred_window_days={health.get('preferred_window_days')}",
        f"window_fallback_used={health.get('window_fallback_used')}",
        f"preferred_window_coverage={health.get('preferred_window_coverage_ratio')}",
        f"metadata_available={health.get('metadata_available')}",
        f"status={health.get('initial_collection_status')}",
        f"last_collection_status={health.get('last_collection_status')}",
        f"initial_chunks={health.get('successful_initial_chunks', 0)}/{health.get('expected_initial_chunks', 0)} successful",
        f"initial_chunk_statuses={counts}",
        f"unresolved_initial={health.get('unresolved_initial_chunk_count')}",
        f"collector_activity={health.get('collector_activity_state')} "
        f"age_seconds={health.get('collector_activity_age_seconds')}",
    ])
    if health.get("required_window_coverage_ratio") is not None:
        details.append(
            f"current_window_coverage={float(health['required_window_coverage_ratio']):.2%} "
            f"(minimum={float(health.get('required_window_minimum_coverage_ratio') or DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO):.2%}; "
            f"observed={health.get('required_window_observed_slots')}/"
            f"{health.get('required_window_expected_slots')}; "
            f"missing_slots={health.get('required_window_missing_slots')}; "
            f"span_ready={health.get('required_window_span_ready')})"
        )
        details.append(
            f"raw_timestamps={health.get('required_window_raw_timestamp_count')}; "
            f"eligible_timestamps={health.get('required_window_eligible_timestamp_count')}; "
            f"excluded_quality={health.get('required_window_excluded_quality_counts')}; "
            f"conflict_timestamps={health.get('required_window_conflict_timestamp_count')}; "
            f"first_eligible_ms={health.get('required_window_first_timestamp_ms')}; "
            f"last_eligible_ms={health.get('required_window_last_timestamp_ms')}"
        )
        details.extend([
            f"required_chunk_statuses={required_counts}",
            f"required_blocked={health.get('required_window_blocked_chunks', 0)}",
            f"required_retry_due={health.get('required_window_retry_due_chunks', 0)}",
            f"required_retry_backoff={health.get('required_window_retry_backoff_chunks', 0)}",
            f"next_retry_at={health.get('required_window_next_retry_at_utc')}",
        ])
    if health.get("window_coverage_error"):
        details.append(f"window_coverage_error={health['window_coverage_error']}")
    if health.get("last_collection_attempt_utc"):
        details.append(f"last_collection_attempt={health['last_collection_attempt_utc']}")
    if unresolved:
        details.append("required_unresolved=" + json.dumps(unresolved[:3], ensure_ascii=False, default=str))
    if health.get("next_action"):
        details.append(f"next_action={health['next_action']}")
    scope = (
        "current rolling model window"
        if health.get("readiness_basis") == "current_requested_model_window"
        else "Initial Backfill"
    )
    return (
        f"{series_id}: {scope} is not ready; snapshot was not published. "
        + "; ".join(details)
        + ". Recoverable partial/failed chunks are retried automatically with backoff; blocked chunks require fixing their recorded source/configuration error."
    )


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
    minimum_history_days = formula_v4_minimum_history_days(formula_config)
    minimum_coverage = formula_v4_minimum_source_coverage_ratio(formula_config)
    if int(upper_ms) - int(lower_ms) < minimum_history_days * DAY_MS:
        raise RuntimeError(
            f"Collector V4 Snapshot window must contain at least {minimum_history_days} days "
            "(derived from the active Formula V4 history policy)."
        )
    max_source_lag_ms = max(
        30 * 60_000,
        int(registry_config.get("max_source_lag_seconds", 1800)) * 1000,
    )

    # Fail fast before loading the full 100-day Hot/Cold telemetry set.
    # The detailed check is repeated against the actual snapshot audit below to
    # protect against a collector mutation between this preflight and the read.
    initial_health = read_initial_backfill_health(
        graph,
        project_root=project_root,
        required_from_ms=int(lower_ms),
        required_to_ms=int(upper_ms),
        minimum_coverage_ratio=minimum_coverage,
    )
    if not initial_health.get("ready"):
        raise RuntimeError(_initial_backfill_not_ready_message(series_id, initial_health))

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
    # The current requested model window is the readiness contract. The original
    # Initial Backfill ledger may still contain older unresolved chunks that have
    # aged out of this rolling window; those must not block a snapshot whose exact
    # model-eligible slot coverage is independently verified below.
    if collection_health.get("metadata_available") is not True:
        raise RuntimeError(
            f"{series_id}: Collector V4 metadata is unavailable; snapshot not published."
        )
    if collection_health.get("collection_ledger_available") is not True:
        raise RuntimeError(
            f"{series_id}: Collector V4 collection ledger is unavailable; snapshot not published."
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

def read_graph_raw_points_for_analysis(
    graph: dict[str, Any],
    *,
    project_root: Path = ROOT,
    lower_ms: int | None = None,
    upper_ms: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read every stored Hot/Cold raw row, including excluded/conflicted rows.

    This is an analysis-only, read-only path. It never feeds model calculations
    and intentionally preserves duplicate Hot/Cold records and quality states.
    """
    project_root = Path(project_root).resolve()
    store = GraphStore(graph, root=project_root / "data" / "graphs", initialize=False)
    output: list[dict[str, Any]] = []
    audit: dict[str, Any] = {
        "series_id": str(graph.get("series_id") or ""),
        "graph_id": str(graph.get("graph_id") or ""),
        "store_counts": {},
        "conflict_marker_count": 0,
        "collection_chunks": [],
        "read_only": True,
    }
    with store.data_snapshot_lock(wait_seconds=3):
        for store_name, path in (("hot", store.hot_path), ("cold", store.cold_path)):
            if not path.exists():
                audit["store_counts"][store_name] = 0
                continue
            conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
                required = {"timestamp_ms", "value", "grid_status"}
                if not required.issubset(columns):
                    audit.setdefault("schema_errors", {})[store_name] = sorted(required - columns)
                    continue
                selected = [
                    "rowid AS row_id", "timestamp_ms", "value",
                    "value_raw" if "value_raw" in columns else "NULL AS value_raw",
                    "collected_at_utc" if "collected_at_utc" in columns else "NULL AS collected_at_utc",
                    "source_lag_seconds" if "source_lag_seconds" in columns else "NULL AS source_lag_seconds",
                    "grid_status",
                    "query_hash" if "query_hash" in columns else "'' AS query_hash",
                ]
                query = "SELECT " + ", ".join(selected) + " FROM raw_points"
                clauses, params = [], []
                if lower_ms is not None:
                    clauses.append("timestamp_ms >= ?")
                    params.append(int(lower_ms))
                if upper_ms is not None:
                    clauses.append("timestamp_ms <= ?")
                    params.append(int(upper_ms))
                if clauses:
                    query += " WHERE " + " AND ".join(clauses)
                query += " ORDER BY timestamp_ms, rowid"
                rows = conn.execute(query, params).fetchall()
                audit["store_counts"][store_name] = len(rows)
                conflict_timestamps: set[int] = set()
                has_conflicts = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='conflicts'"
                ).fetchone()
                if has_conflicts:
                    conflict_query = "SELECT DISTINCT timestamp_ms FROM conflicts"
                    conflict_params: list[int] = []
                    conflict_clauses = []
                    if lower_ms is not None:
                        conflict_clauses.append("timestamp_ms >= ?")
                        conflict_params.append(int(lower_ms))
                    if upper_ms is not None:
                        conflict_clauses.append("timestamp_ms <= ?")
                        conflict_params.append(int(upper_ms))
                    if conflict_clauses:
                        conflict_query += " WHERE " + " AND ".join(conflict_clauses)
                    conflict_timestamps = {
                        int(row[0]) for row in conn.execute(conflict_query, conflict_params)
                    }
                audit["conflict_marker_count"] += len(conflict_timestamps)
                for row in rows:
                    item = dict(row)
                    item["source_store"] = store_name
                    item["conflict_marker"] = int(item["timestamp_ms"]) in conflict_timestamps
                    output.append(item)

                if store_name == "hot":
                    has_ledger = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_chunks'"
                    ).fetchone()
                    if has_ledger:
                        ledger_query = (
                            "SELECT start_ms,end_ms,status,historical_backfill,attempts,"
                            "points_received,points_inserted,points_existing,conflicts,"
                            "invalid_points,expected_points,missing_points,off_grid_points,"
                            "missing_ranges_json,last_error,updated_at_utc "
                            "FROM collection_chunks"
                        )
                        ledger_clauses, ledger_params = [], []
                        if lower_ms is not None:
                            ledger_clauses.append("end_ms > ?")
                            ledger_params.append(int(lower_ms))
                        if upper_ms is not None:
                            ledger_clauses.append("start_ms < ?")
                            ledger_params.append(int(upper_ms))
                        if ledger_clauses:
                            ledger_query += " WHERE " + " AND ".join(ledger_clauses)
                        ledger_query += " ORDER BY start_ms"
                        for chunk in conn.execute(ledger_query, ledger_params):
                            chunk_item = dict(chunk)
                            try:
                                chunk_item["missing_ranges"] = json.loads(
                                    chunk_item.pop("missing_ranges_json") or "[]"
                                )
                            except Exception:
                                chunk_item["missing_ranges"] = []
                            audit["collection_chunks"].append(chunk_item)
            finally:
                conn.close()
    audit["raw_rows_total"] = len(output)
    audit["raw_rows_min_timestamp_ms"] = min(
        (int(row["timestamp_ms"]) for row in output), default=None
    )
    audit["raw_rows_max_timestamp_ms"] = max(
        (int(row["timestamp_ms"]) for row in output), default=None
    )
    audit["quality_counts"] = dict(Counter(
        str(row.get("grid_status") or "unknown") for row in output
    ))
    return output, audit

