"""Static Formula V4 historical-artifact overlay for Shad/Rubika live charts.

The baseline is built from historical GraphStore data as a versioned artifact.
Live requests only read recent raw points and map each source timestamp to the
saved weekday / two-minute profile slot. No replay, rolling calibration, job
queue, or live model mutation is performed here.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "collector_v4" / "registry.json"
ARTIFACT_ROOT = ROOT / "data" / "baseline_v4"
GRID_MS = 120_000
DAY_MS = 86_400_000
INVALID_QUALITY = {
    "invalid", "conflict", "stale", "future_timestamp", "collector_error", "interpolated",
}
try:
    TZ = ZoneInfo("Asia/Tehran")
except ZoneInfoNotFoundError:
    # Iran has used UTC+03:30 without DST since 2023; all supported V4 data
    # falls within this fixed-offset period.
    TZ = timezone(timedelta(hours=3, minutes=30))


class FormulaV4LiveError(RuntimeError):
    """Expected, user-safe Formula V4 raw/overlay error."""


def _registry():
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    return {
        str(row["series_id"]): row
        for row in data.get("graphs", [])
        if row.get("series_id")
    }


def _artifact_for(graph: dict):
    """Return the newest READY static artifact, preferring the published pointer."""
    root = ARTIFACT_ROOT / graph["graph_id"]
    versions_root = root / "versions"
    ready_states = {"READY", "READY_FOR_REPLAY_CALIBRATION"}

    def read_artifact(artifact_id: str):
        if not artifact_id or Path(artifact_id).name != artifact_id:
            return None, None
        artifact_path = versions_root / artifact_id / "artifact.json"
        if not artifact_path.is_file():
            return None, None
        try:
            artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, None
        if (
            artifact.get("graph_id") != graph.get("graph_id")
            or artifact.get("series_id") != graph.get("series_id")
        ):
            raise FormulaV4LiveError("The saved V4 artifact does not match the selected graph.")
        return artifact_id, artifact

    def read_pointer(name: str):
        path = root / name
        if not path.is_file():
            return None, None
        try:
            pointer = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None, None
        return read_artifact(str(pointer.get("artifact_id") or ""))

    # A new static build is published directly to active.json. Older
    # installations may still have a READY candidate waiting for legacy replay;
    # accept that candidate as a static artifact rather than replaying it.
    ready = []
    degraded = None
    for priority, pointer_name in enumerate(("active.json", "candidate.json", "latest.json")):
        artifact_id, artifact = read_pointer(pointer_name)
        if artifact is None:
            continue
        quality_status = str((artifact.get("quality") or {}).get("status") or "").upper()
        if quality_status in ready_states:
            created = str(artifact.get("created_at_utc") or artifact_id)
            ready.append((created, -priority, artifact_id, artifact))
        elif pointer_name == "latest.json":
            degraded = (artifact_id, artifact)

    if ready:
        _created, _priority, artifact_id, artifact = max(ready, key=lambda row: (row[0], row[1]))
        return artifact_id, artifact

    # Migration fallback for deployments whose pointer files are missing.
    if versions_root.is_dir():
        for item in sorted(versions_root.iterdir(), reverse=True):
            if not item.is_dir():
                continue
            artifact_id, artifact = read_artifact(item.name)
            if artifact is not None and str((artifact.get("quality") or {}).get("status") or "").upper() in ready_states:
                return artifact_id, artifact
    return None, None


def _db_paths(graph_id: str):
    base = ROOT / "data" / "graphs" / graph_id
    return [
        base / "hot" / f"{graph_id}_hot.sqlite",
        base / "cold" / f"{graph_id}_cold.sqlite",
    ]


def _slot(timestamp_ms: int) -> int:
    local = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).astimezone(TZ)
    return local.hour * 30 + local.minute // 2


def _audit_timestamps(raw, *, conflict_count=0, conflict_timestamps=()):
    """Describe source clock/grid quality without rewriting or excluding raw points."""
    timestamps = np.asarray([int(row[0]) for row in raw], dtype=np.int64)
    if timestamps.size == 0:
        return {
            "sample_count": 0, "storage_point_count": 0, "model_usable_point_count": 0,
            "expected_grid_points": 0, "stored_on_grid_points": 0, "model_usable_on_grid_points": 0,
            "missing_grid_points": 0, "missing_model_grid_points": 0,
            "storage_grid_coverage_ratio": 0.0, "model_usable_coverage_ratio": 0.0,
            "missing_grid_ranges": [], "missing_model_grid_ranges": [],
            "median_interval_seconds": None,
            "expected_phase_ms": None, "phase_conformity_ratio": 0.0,
            "off_phase_count": 0, "gap_count": 0, "conflict_count": int(conflict_count),
            "source_lag_p50_seconds": None, "source_lag_p95_seconds": None,
            "quality_status_counts": {},
        }
    intervals = np.diff(timestamps)
    positive_intervals = intervals[intervals > 0]
    cadence_ms = float(np.median(positive_intervals)) if positive_intervals.size else None
    phase_ms = None
    phase_ratio = 1.0
    off_phase = 0
    gap_count = 0
    if cadence_ms is not None and cadence_ms > 0:
        cadence_bucket_ms = max(1, int(round(cadence_ms)))
        remainders, counts = np.unique(timestamps % cadence_bucket_ms, return_counts=True)
        phase_ms = int(remainders[int(np.argmax(counts))])
        if abs(cadence_ms - GRID_MS) <= 1000:
            phase_reference = 60_000
            phase_distance = min(
                (phase_ms - phase_reference) % GRID_MS,
                (phase_reference - phase_ms) % GRID_MS,
            )
        else:
            phase_reference = phase_ms
            phase_distance = 0
        phase_tolerance = max(1000.0, min(5000.0, cadence_ms * 0.05))
        distances = np.minimum(
            (timestamps % cadence_bucket_ms - phase_reference) % cadence_bucket_ms,
            (phase_reference - timestamps % cadence_bucket_ms) % cadence_bucket_ms,
        )
        off_phase = int(np.count_nonzero(distances > phase_tolerance))
        phase_ratio = float(1.0 - off_phase / timestamps.size)
        gap_count = int(np.count_nonzero(positive_intervals > 3.0 * cadence_ms))
    else:
        phase_reference = None
        phase_distance = None
    lag_values = []
    quality_counts = defaultdict(int)
    for row in raw:
        quality_counts[str(row[4] or "unknown").casefold()] += 1
        try:
            lag = float(row[3])
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(lag):
            lag_values.append(lag)
    # Independently measure storage presence and model-usable coverage on
    # the contractual 120s/:01 source grid. This is an audit only: no points
    # are synthesized, snapped, or interpolated.
    conflicted = {int(ts) for ts in conflict_timestamps}
    stored_timestamps = sorted(
        {int(row[0]) for row in raw if str(row[4] or "unknown").casefold() != "future_timestamp"}
        | conflicted
    )
    usable_timestamps = sorted(
        int(row[0]) for row in raw
        if str(row[4] or "unknown").casefold() not in INVALID_QUALITY
        and int(row[0]) not in conflicted
    )
    expected_grid = range(0)
    stored_grid = set()
    usable_grid = set()
    missing_grid = []
    missing_model_grid = []
    if stored_timestamps:
        expected_first = stored_timestamps[0] + ((60_000 - stored_timestamps[0]) % GRID_MS)
        expected_last = stored_timestamps[-1]
        if expected_first <= expected_last:
            expected_grid = range(expected_first, expected_last + 1, GRID_MS)
            stored_grid = {ts for ts in stored_timestamps if ts % GRID_MS == 60_000}
            usable_grid = {ts for ts in usable_timestamps if ts % GRID_MS == 60_000}
            missing_grid = [int(ts) for ts in expected_grid if int(ts) not in stored_grid]
            missing_model_grid = [int(ts) for ts in expected_grid if int(ts) not in usable_grid]
    def _compress_ranges(values):
        ranges = []
        if values:
            range_start = previous = values[0]
            for ts in values[1:]:
                if ts == previous + GRID_MS:
                    previous = ts
                else:
                    ranges.append([range_start, previous])
                    range_start = previous = ts
            ranges.append([range_start, previous])
        return ranges[:500]
    missing_ranges = _compress_ranges(missing_grid)
    missing_model_ranges = _compress_ranges(missing_model_grid)
    model_usable_count = len(usable_timestamps)
    expected_grid_count = len(expected_grid)
    return {
        "sample_count": int(timestamps.size),
        "storage_point_count": int(len(stored_timestamps)),
        "model_usable_point_count": int(model_usable_count),
        "expected_grid_points": int(expected_grid_count),
        "stored_on_grid_points": int(len(stored_grid)),
        "model_usable_on_grid_points": int(len(usable_grid)),
        "missing_grid_points": int(len(missing_grid)),
        "missing_model_grid_points": int(len(missing_model_grid)),
        "storage_grid_coverage_ratio": min(1.0, float(len(stored_grid) / expected_grid_count)) if expected_grid_count else 0.0,
        "model_usable_coverage_ratio": min(1.0, float(len(usable_grid) / expected_grid_count)) if expected_grid_count else 0.0,
        "missing_grid_ranges": missing_ranges,
        "missing_model_grid_ranges": missing_model_ranges,
        "median_interval_seconds": cadence_ms / 1000.0 if cadence_ms is not None else None,
        "expected_phase_ms": phase_reference,
        "observed_phase_ms": phase_ms,
        "phase_distance_from_expected_ms": phase_distance,
        "phase_conformity_ratio": phase_ratio,
        "off_phase_count": off_phase,
        "gap_count": gap_count,
        "conflict_count": int(conflict_count),
        "source_lag_p50_seconds": float(np.quantile(lag_values, 0.50)) if lag_values else None,
        "source_lag_p95_seconds": float(np.quantile(lag_values, 0.95)) if lag_values else None,
        "quality_status_counts": dict(quality_counts),
    }

def _raw_only_points(raw):
    """Expose independent source telemetry even before the initial model exists."""
    points = []
    for timestamp_ms, value, collected_at, source_lag, quality, raw_exact in raw:
        points.append({
            "timestamp_ms": int(timestamp_ms),
            "source_timestamp_ms": int(timestamp_ms),
            "receive_timestamp_utc": collected_at,
            "source_lag_seconds": source_lag,
            "transform": "none",
            "seasonal_source": "not_available_before_initial_baseline",
            "actual_raw": float(value),
            "actual_raw_exact": str(raw_exact),
            "seasonal_base": None,
            "seasonal_sigma_mad": None,
            "near_expected": None,
            "middle_expected": None,
            "reference_expected": None,
            "quality": str(quality or "unknown"),
            "status": "RAW_ONLY",
        })
    return points

def _read_recent_raw(graph: dict, limit: int):
    """Read a consistent bounded Hot/Cold tail without blocking on Grafana fetches."""
    from collector_v4.storage import GraphStore

    store = GraphStore(graph, initialize=False)
    with store.data_snapshot_lock(wait_seconds=30):
        return _read_recent_raw_unlocked(graph, limit)


def _read_recent_raw_unlocked(graph: dict, limit: int):
    """Read a bounded Hot/Cold tail and reject unusable quality labels before charting."""
    requested_limit = max(1, min(720, int(limit)))
    fetch_limit = min(5000, max(requested_limit + 300, requested_limit * 4))
    rows_by_timestamp = {}
    conflicted = set()
    candidate_timestamps = set()
    latest_stored = None
    quality_counts = defaultdict(int)
    rejected_quality_counts = defaultdict(int)
    rejected_negative = 0
    rejected_future = 0
    now_ms = int(time.time() * 1000)

    for path in _db_paths(graph["graph_id"]):
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(
                f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0
            ) as conn:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(raw_points)")}
                if not columns:
                    raise FormulaV4LiveError(f"raw_points table is missing from {path.name}.")
                raw_value_expression = "value_raw" if "value_raw" in columns else "NULL"
                query = (
                    "SELECT timestamp_ms,value," + raw_value_expression +
                    ",collected_at_utc,source_lag_seconds,grid_status "
                    "FROM raw_points WHERE grid_status!='future_timestamp' "
                    "ORDER BY timestamp_ms DESC LIMIT ?"
                )
                fetched = list(conn.execute(query, (fetch_limit,)))
                local_candidate_timestamps = []
                for timestamp_ms, value, value_raw, collected, lag, quality in fetched:
                    timestamp_ms = int(timestamp_ms)
                    latest_stored = timestamp_ms if latest_stored is None else max(latest_stored, timestamp_ms)
                    local_candidate_timestamps.append(timestamp_ms)
                    candidate_timestamps.add(timestamp_ms)
                    quality_name = str(quality or "unknown").casefold()
                    quality_counts[quality_name] += 1
                    if quality_name in INVALID_QUALITY:
                        rejected_quality_counts[quality_name] += 1
                        continue
                    if timestamp_ms > now_ms + 120_000:
                        rejected_future += 1
                        rejected_quality_counts["future_clock_skew"] += 1
                        continue
                    try:
                        raw_exact = str(value_raw if value_raw is not None else value)
                        decimal_value = Decimal(raw_exact)
                        numeric_value = float(value)
                    except (InvalidOperation, TypeError, ValueError, OverflowError):
                        rejected_quality_counts["invalid_numeric"] += 1
                        continue
                    if not decimal_value.is_finite() or not math.isfinite(numeric_value):
                        rejected_quality_counts["non_finite"] += 1
                        continue
                    if decimal_value < 0:
                        rejected_negative += 1
                        rejected_quality_counts["negative_value"] += 1
                        continue
                    record = (
                        numeric_value, collected, lag, quality_name, raw_exact
                    )
                    previous = rows_by_timestamp.get(timestamp_ms)
                    if previous is None:
                        rows_by_timestamp[timestamp_ms] = record
                    else:
                        try:
                            values_match = Decimal(previous[4]) == decimal_value
                        except (InvalidOperation, TypeError, ValueError):
                            values_match = previous[0] == numeric_value
                        if not values_match:
                            conflicted.add(timestamp_ms)

                # Check durable conflict markers for every candidate, including
                # quality-excluded rows, so no ambiguous timestamp slips through.
                for offset in range(0, len(local_candidate_timestamps), 500):
                    batch = local_candidate_timestamps[offset:offset + 500]
                    if not batch:
                        continue
                    placeholders = ",".join("?" for _ in batch)
                    try:
                        conflicted.update(
                            int(row[0]) for row in conn.execute(
                                f"SELECT DISTINCT timestamp_ms FROM conflicts WHERE timestamp_ms IN ({placeholders})",
                                batch,
                            )
                        )
                    except sqlite3.OperationalError as exc:
                        if "no such table" not in str(exc).casefold():
                            raise
        except sqlite3.Error as exc:
            raise FormulaV4LiveError(f"Cannot read recent rows from {path.name}: {exc}") from exc

    for timestamp_ms in conflicted:
        rows_by_timestamp.pop(timestamp_ms, None)

    ordered = [
        (timestamp_ms, *rows_by_timestamp[timestamp_ms])
        for timestamp_ms in sorted(rows_by_timestamp)
    ]
    raw = ordered[-requested_limit:]
    latest_valid = ordered[-1][0] if ordered else None
    audit = _audit_timestamps(raw, conflict_count=len(conflicted), conflict_timestamps=conflicted)
    metadata = {
        "raw_count": len(candidate_timestamps),
        "valid_count": len(raw),
        "eligible_candidate_count": len(rows_by_timestamp),
        "excluded_quality_counts": dict(rejected_quality_counts),
        "excluded_quality_total": int(sum(rejected_quality_counts.values())),
        "negative_value_count": int(rejected_negative),
        "future_clock_skew_count": int(rejected_future),
        "conflict_timestamp_count": int(len(conflicted)),
        "latest_timestamp_ms": latest_stored,
        "latest_valid_timestamp_ms": latest_valid,
        "timestamp_audit": audit,
        "read_scope": "bounded_recent_tail_quality_filtered",
    }
    return raw, metadata

def handle_get(handler, path, parsed):
    """Serve recent raw telemetry independently of the saved-baseline lookup."""
    if path not in {"/api/baseline-v4/raw", "/api/forecast/live"}:
        return False
    try:
        query = parse_qs(parsed.query)
        requested_ids = query.get("series_id") or []
        limit_raw = (query.get("limit") or ["180"])[0]
        limit = max(1, min(720, int(limit_raw)))
        registry = _registry()
        if not requested_ids:
            requested_ids = list(registry)
        requested_ids = list(dict.fromkeys(str(value).strip() for value in requested_ids if str(value).strip()))
        if not requested_ids or len(requested_ids) > 200:
            raise FormulaV4LiveError("Provide between 1 and 200 registered series_id values.")
        response = {}
        for series_id in requested_ids:
            graph = registry.get(series_id)
            if graph is None:
                response[series_id] = {
                    "status": "NOT_IN_V4_REGISTRY",
                    "reason": "This signal is not registered in the Formula V4 graph registry.",
                    "points": [],
                }
                continue
            try:
                raw, source_meta = _read_recent_raw(graph, limit)
                points = _raw_only_points(raw)
                audit = source_meta.get("timestamp_audit") or {}
                response[series_id] = {
                    "status": "RAW_READY" if points else "NO_DATA",
                    "reason": None if points else "No valid raw observations are stored for this graph.",
                    "matched_points": len(points),
                    "latest_timestamp_ms": source_meta.get("latest_timestamp_ms"),
                    "latest_valid_timestamp_ms": source_meta.get("latest_valid_timestamp_ms"),
                    "diagnostics": {
                        "raw_count": source_meta.get("raw_count", 0),
                        "valid_count": source_meta.get("valid_count", 0),
                        "median_interval_seconds": audit.get("median_interval_seconds"),
                        "expected_phase_ms": audit.get("expected_phase_ms"),
                        "observed_phase_ms": audit.get("observed_phase_ms"),
                        "phase_conformity_ratio": audit.get("phase_conformity_ratio"),
                        "gap_count": audit.get("gap_count"),
                        "off_phase_count": audit.get("off_phase_count"),
                        "source_lag_p50_seconds": audit.get("source_lag_p50_seconds"),
                        "source_lag_p95_seconds": audit.get("source_lag_p95_seconds"),
                    },
                    "points": points,
                }
            except Exception as exc:
                response[series_id] = {
                    "status": "RAW_READ_ERROR",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "points": [],
                }
        handler.send_json(200, {"ok": True, "items": response, "point_limit_per_series": limit})
    except (FormulaV4LiveError, ValueError, TypeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    return True

def _weekly_slot_for_timestamp(timestamp_ms: int) -> int:
    local = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).astimezone(TZ)
    return local.weekday() * 720 + local.hour * 30 + local.minute // 2


def _static_artifact_overlay(graph: dict, requested_timestamps: list[int]):
    """Map the saved historical profile onto live source points without replay."""
    started = time.perf_counter()
    artifact_id, artifact = _artifact_for(graph)
    raw_limit = max(1, min(720, max(180, len(requested_timestamps))))
    raw, source_meta = _read_recent_raw(graph, raw_limit)
    if not artifact_id or artifact is None:
        return _raw_only_points(raw), {
            "status": "BASELINE_NOT_BUILT",
            "model_readiness": "BASELINE_NOT_BUILT",
            "raw_only": True,
            "overlay_mode": "NO_ARTIFACT",
            "reason": "No READY Formula V4 historical artifact is available. Build the baseline once, then live points will use its saved weekly profile.",
            **source_meta,
        }, None

    artifact_source = artifact.get("source") or {}
    seasonal = artifact.get("seasonal") or {}
    weekly_slots = seasonal.get("weekly_slots")
    legacy_slots = seasonal.get("slots") or {}
    uses_weekly_profile = isinstance(weekly_slots, dict) and bool(weekly_slots)
    profile_slots = weekly_slots if uses_weekly_profile else legacy_slots
    try:
        origin = Decimal(str(artifact_source.get("analysis_value_origin_raw") or "0"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise FormulaV4LiveError("The saved baseline contains an invalid exact-value origin.") from exc
    if not origin.is_finite():
        raise FormulaV4LiveError("The saved baseline exact-value origin is not finite.")

    requested = set(requested_timestamps)
    selected_raw = [row for row in raw if int(row[0]) in requested]
    points = []
    matched = 0
    for row in selected_raw:
        timestamp_ms, source_value, collected_at, source_lag, quality, raw_exact = row
        timestamp_ms = int(timestamp_ms)
        quality_name = str(quality or "unknown").casefold()
        try:
            exact_value = Decimal(str(raw_exact))
        except (InvalidOperation, TypeError, ValueError):
            exact_value = Decimal("NaN")
        if (
            quality_name in INVALID_QUALITY
            or not exact_value.is_finite()
            or exact_value < 0
            or timestamp_ms > int(time.time() * 1000) + 120_000
        ):
            point = {
                "timestamp_ms": timestamp_ms,
                "source_timestamp_ms": timestamp_ms,
                "actual_raw": None,
                "quality": quality_name,
                "status": "INVALID_SOURCE_QUALITY",
            }
            points.append(point)
            continue
        profile_key = (
            _weekly_slot_for_timestamp(timestamp_ms)
            if uses_weekly_profile
            else _slot(timestamp_ms)
        )
        profile = profile_slots.get(str(profile_key))
        actual_raw = float(Decimal(str(raw_exact)))
        point = {
            "timestamp_ms": timestamp_ms,
            "source_timestamp_ms": timestamp_ms,
            "receive_timestamp_utc": collected_at,
            "source_lag_seconds": source_lag,
            "actual_raw": actual_raw,
            "actual_raw_exact": str(raw_exact),
            "quality": str(quality or "unknown"),
            "transform": "none",
            "seasonal_source": "saved_weekly_artifact" if uses_weekly_profile else "saved_legacy_daily_artifact",
            "seasonal_base": None,
            "seasonal_sigma_mad": None,
            "seasonal_inner_low": None,
            "seasonal_inner_high": None,
            "seasonal_outer_low": None,
            "seasonal_outer_high": None,
            "near_expected": None,
            "near_sigma": None,
            "near_inner_lower": None,
            "near_inner_upper": None,
            "status": "NO_PROFILE_SLOT",
        }
        minimum_support = 4 if uses_weekly_profile else 8
        profile_support = int((profile or {}).get("sample_count") or 0) if isinstance(profile, dict) else 0
        if isinstance(profile, dict) and profile_support >= minimum_support:
            try:
                base_offset = Decimal(str(profile.get("seasonal_base_raw")))
                base_decimal = origin + base_offset
                mad_raw = profile.get("mad_raw")
                mad = float(mad_raw) if mad_raw is not None else None
                sigma_raw = profile.get("sigma_mad_raw")
                sigma = float(sigma_raw) if sigma_raw is not None else (
                    1.4826 * mad if mad is not None else None
                )
                if mad is None and sigma is not None:
                    mad = sigma / 1.4826
                baseline = float(base_decimal)
                valid_spread = (
                    mad is not None and math.isfinite(mad) and mad >= 0
                    and sigma is not None and math.isfinite(sigma) and sigma >= 0
                )
                if math.isfinite(baseline) and valid_spread:
                    outer_low = baseline - sigma if sigma is not None else None
                    outer_high = baseline + sigma if sigma is not None else None
                    inner_low = baseline - mad if mad is not None else None
                    inner_high = baseline + mad if mad is not None else None
                    point.update({
                        "seasonal_base": baseline,
                        "seasonal_sigma_mad": sigma,
                        "seasonal_inner_low": inner_low,
                        "seasonal_inner_high": inner_high,
                        "seasonal_outer_low": outer_low,
                        "seasonal_outer_high": outer_high,
                        "near_expected": baseline,
                        "near_sigma": sigma,
                        "near_inner_lower": inner_low,
                        "near_inner_upper": inner_high,
                        "status": "READY",
                    })
                    matched += 1
            except (InvalidOperation, TypeError, ValueError, OverflowError):
                point["status"] = "INVALID_PROFILE_SLOT"
        elif isinstance(profile, dict):
            point["status"] = "INSUFFICIENT_PROFILE_SUPPORT"
        points.append(point)

    latest_timestamp = source_meta.get("latest_valid_timestamp_ms")
    now_ms = int(time.time() * 1000)
    latest_age = ((now_ms - int(latest_timestamp)) / 1000.0) if latest_timestamp else None
    median_interval = (source_meta.get("timestamp_audit") or {}).get("median_interval_seconds")
    fresh_limit = max(300.0, 3.0 * float(median_interval or 120.0))
    delayed_limit = max(600.0, 6.0 * float(median_interval or 120.0))
    if latest_age is None:
        data_health = "UNKNOWN"
    elif latest_age < 0:
        data_health = "CLOCK_SKEW"
    elif latest_age <= fresh_limit:
        data_health = "FRESH"
    elif latest_age <= delayed_limit:
        data_health = "DELAYED"
    else:
        data_health = "STALE"

    diagnostics = {
        "status": "STATIC_ARTIFACT_OVERLAY",
        "model_readiness": "STATIC_WEEKLY_PROFILE_READY" if uses_weekly_profile else "STATIC_LEGACY_PROFILE",
        "raw_only": False,
        "overlay_mode": "STATIC_WEEKLY_ARTIFACT" if uses_weekly_profile else "STATIC_LEGACY_DAILY_ARTIFACT",
        "artifact_quality_status": (artifact.get("quality") or {}).get("status"),
        "artifact_created_at_utc": artifact.get("created_at_utc"),
        "artifact_cutoff_timestamp_ms": artifact_source.get("artifact_cutoff_timestamp_ms"),
        "artifact_history_days": artifact_source.get("history_days_used"),
        "daily_level_anchor_raw": seasonal.get("daily_level_anchor_raw"),
        "daily_level_anchor_window_days": seasonal.get("daily_level_anchor_window_days"),
        "daily_level_anchor_days_used": seasonal.get("daily_level_anchor_days_used"),
        "daily_level_anchor_start_day": seasonal.get("daily_level_anchor_start_day"),
        "daily_level_anchor_end_day": seasonal.get("daily_level_anchor_end_day"),
        "weekly_profile_slots": len(weekly_slots or {}),
        "weekly_profile_coverage": seasonal.get("weekly_slot_coverage"),
        "profile_slot_coverage": seasonal.get("weekly_slot_coverage") if uses_weekly_profile else seasonal.get("slot_coverage"),
        "matched_profile_points": matched,
        "requested_profile_points": len(selected_raw),
        "replay_refresh_status": "NOT_REQUIRED",
        "replay_refresh_note": "Live points use the saved historical profile directly. No history replay or recalibration runs during dashboard refresh.",
        "compute_seconds": round(time.perf_counter() - started, 6),
        "data_health": data_health,
        "latest_valid_point_age_seconds": latest_age,
        **source_meta,
    }
    return points, diagnostics, artifact_id

def handle_post(handler, path, parsed):
    if path != "/api/baseline-v4/live":
        return False
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > 2_000_000:
            raise FormulaV4LiveError("Invalid request size.")
        body = json.loads(handler.rfile.read(length).decode("utf-8"))
        requested = body.get("series_timestamps")
        if not isinstance(requested, dict) or not requested:
            raise FormulaV4LiveError("series_timestamps must be a non-empty object.")
        if len(requested) > 200:
            raise FormulaV4LiveError("An overlay request may contain at most 200 graphs.")
        registry = _registry()
        response = {}
        for series_id, raw_timestamps in requested.items():
            graph = registry.get(str(series_id))
            if not graph:
                response[str(series_id)] = {
                    "status": "NOT_IN_V4_REGISTRY",
                    "reason": "This live signal is not registered in the Formula V4 graph registry.",
                    "points": [],
                }
                continue
            if not isinstance(raw_timestamps, list):
                response[series_id] = {
                    "status": "INVALID_REQUEST",
                    "points": [],
                    "reason": "Timestamp list is invalid.",
                }
                continue
            timestamps = sorted({
                int(value)
                for value in raw_timestamps
                if not isinstance(value, bool)
                and str(value).isdigit()
                and 0 < int(value) <= 9_007_199_254_740_991
            })
            if len(timestamps) > 720:
                timestamps = timestamps[-720:]
            try:
                points, diagnostics, artifact_id = _static_artifact_overlay(graph, timestamps)
                matched_points = [point for point in points if point.get("status") == "READY"]
                if not artifact_id:
                    status = "BASELINE_NOT_BUILT"
                    reason = diagnostics.get("reason")
                elif not matched_points:
                    status = "NO_MATCHING_PROFILE_SLOT"
                    reason = "The saved artifact has no supported weekly profile slot for the requested live samples."
                else:
                    status = "READY"
                    reason = None
                response[series_id] = {
                    "status": status,
                    "reason": reason,
                    "artifact_id": artifact_id,
                    "matched_points": len(matched_points),
                    "exact_timestamp_matches": len(matched_points),
                    "time_alignment": "source_timestamp_weekday_slot",
                    "diagnostics": diagnostics,
                    "points": points,
                }
            except Exception as exc:
                response[series_id] = {
                    "status": "OVERLAY_ERROR",
                    "reason": f"{type(exc).__name__}: {exc}",
                    "points": [],
                }
        handler.send_json(200, {
            "ok": True,
            "mode": "static_historical_artifact_overlay",
            "replay_required": False,
            "items": response,
        })
    except (FormulaV4LiveError, ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    return True
