"""Initial Formula V4 baseline builder. This module only builds versioned baseline artifacts."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import statistics
import threading
import time
import uuid
import re
from decimal import Decimal, InvalidOperation
from typing import Any
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import parse_qs

from .baseline_v4_common import decimal_offset_number, median_per_key
from history_collector.storage import write_json_atomic

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "collector_v4" / "registry.json"
OUTPUT = ROOT / "data" / "baseline_v4"
try:
    TZ = ZoneInfo("Asia/Tehran")
except ZoneInfoNotFoundError:
    # The supported Windows portable-Python runtime may not ship an IANA
    # timezone database. Iran has used UTC+03:30 without DST since 2023,
    # which covers the V4 100-day source window.
    TZ = timezone(timedelta(hours=3, minutes=30))
SLOT_MS = 120_000
DAY_MS = 86_400_000
HISTORY_DAYS = 43
SEASONAL_TRAINING_DAYS = 36
LIVE_TAIL_DAYS = 7
# Retained as an API/schema compatibility alias; this is not a replay holdout.
CALIBRATION_VALIDATION_DAYS = LIVE_TAIL_DAYS
VALIDATION_MATURITY_MARGIN_MS = 0
WINDOW_EDGE_TOLERANCE_MS = SLOT_MS
HISTORY_REQUIRED_MS = HISTORY_DAYS * DAY_MS
MIN_SLOT_DAYS = 8
MIN_DAY_SLOT_COVERAGE = 360
MIN_DAILY_LEVEL_DAYS = 28
MIN_RECENT_LEVEL_DAYS = 4


class BaselineV4BuildError(RuntimeError):
    pass


def _read_registry():
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return {g["graph_id"]: g for g in data.get("graphs", [])}


def _read_points_unlocked(graph_id: str):
    graph = _read_registry().get(graph_id)
    if not graph:
        raise BaselineV4BuildError("Unknown V4 graph.")
    base = ROOT / "data" / "graphs" / graph_id
    dbs = [
        base / "hot" / f"{graph_id}_hot.sqlite",
        base / "cold" / f"{graph_id}_cold.sqlite",
    ]
    latest_values, first_values, store_counts = [], [], []
    for path in dbs:
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20) as conn:
                row = conn.execute("SELECT MIN(CASE WHEN grid_status!='future_timestamp' THEN timestamp_ms END),MAX(CASE WHEN grid_status!='future_timestamp' THEN timestamp_ms END),COUNT(*) FROM raw_points").fetchone()
                if row:
                    store_counts.append(int(row[2] or 0))
                    if row[1] is not None:
                        first_values.append(int(row[0]))
                        latest_values.append(int(row[1]))
        except sqlite3.Error as exc:
            raise BaselineV4BuildError(f"Cannot inspect {path.name}: {exc}") from exc
    if not latest_values:
        raise BaselineV4BuildError("No raw points are available in the V4 graph stores.")

    store_first_ts = min(first_values)
    store_last_ts = max(latest_values)
    # Read the 43-day static-profile window plus one local-day boundary margin.
    # build_one uses 36 days for training and withholds the latest 7 days.
    read_cutoff = store_last_ts - (HISTORY_DAYS + 1) * DAY_MS - VALIDATION_MATURITY_MARGIN_MS
    rows = {}
    conflicted = set()
    for path in dbs:
        if not path.is_file():
            continue
        try:
            with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20) as conn:
                try:
                    conflicted.update(int(x[0]) for x in conn.execute(
                        "SELECT DISTINCT timestamp_ms FROM conflicts WHERE timestamp_ms >= ?",
                        (read_cutoff,),
                    ))
                except sqlite3.OperationalError as exc:
                    if "no such table: conflicts" not in str(exc).casefold():
                        raise BaselineV4BuildError(
                            f"Cannot inspect conflict records in {path.name}: {exc}"
                        ) from exc
                columns = {str(column[1]) for column in conn.execute("PRAGMA table_info(raw_points)")}
                raw_value_expression = "value_raw" if "value_raw" in columns else "CAST(value AS TEXT)"
                query = (
                    "SELECT timestamp_ms,value," + raw_value_expression
                    + ",collected_at_utc,source_lag_seconds,grid_status,query_hash "
                    "FROM raw_points WHERE timestamp_ms >= ? ORDER BY timestamp_ms"
                )
                for ts, value, value_raw, collected, lag, grid, query_hash in conn.execute(query, (read_cutoff,)):
                    ts = int(ts)
                    raw_exact = str(value_raw if value_raw is not None else value)
                    try:
                        raw_decimal = Decimal(raw_exact)
                        numeric_value = float(value)
                    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
                        raise BaselineV4BuildError(
                            f"Invalid numeric source value at timestamp {ts} in {path.name}."
                        ) from exc
                    row = (
                        numeric_value, collected, lag, str(grid or "unknown"),
                        str(query_hash or ""), raw_exact,
                    )
                    if ts in rows:
                        try:
                            existing_decimal = Decimal(rows[ts][5])
                            values_match = (
                                existing_decimal == raw_decimal
                                if existing_decimal.is_finite() and raw_decimal.is_finite()
                                else rows[ts][5] == raw_exact
                            )
                        except (InvalidOperation, TypeError, ValueError):
                            values_match = False
                        if not values_match:
                            conflicted.add(ts)
                    else:
                        rows[ts] = row
        except sqlite3.Error as exc:
            raise BaselineV4BuildError(f"Cannot read {path.name}: {exc}") from exc
    conflict_count_total = len(conflicted)
    for ts in conflicted:
        rows.pop(ts, None)
    points = [(ts, *rows[ts]) for ts in sorted(rows)]
    graph["_store_first_timestamp_ms"] = store_first_ts
    graph["_store_last_timestamp_ms"] = store_last_ts
    graph["_conflicted_timestamps"] = conflicted
    graph["_read_quality"] = {
        "conflicted_timestamps_excluded": conflict_count_total,
        "rows_remaining_after_conflict_exclusion": len(points),
        "all_store_raw_point_count": sum(store_counts),
        "query_hashes": sorted({row[5] for row in points if row[5]}),
        "read_window_grid_status_counts": {
            status: sum(1 for row in points if row[4] == status)
            for status in sorted({row[4] for row in points})
        },
        "non_finite_values": sum(1 for row in points if not math.isfinite(row[1])),
        "negative_values": sum(1 for row in points if math.isfinite(row[1]) and row[1] < 0),
    }
    return graph, points


def _read_points(graph_id: str):
    """Build from a stable per-graph store view; writers use the same lock."""
    from collector_v4.storage import GraphStore
    graph = _read_registry().get(graph_id)
    if not graph:
        raise BaselineV4BuildError("Unknown V4 graph.")
    store = GraphStore(graph, initialize=False)
    with store.data_snapshot_lock(wait_seconds=120):
        return _read_points_unlocked(graph_id)


def _slot_key(ts_ms: int) -> int:
    local = datetime.fromtimestamp(ts_ms / 1000, timezone.utc).astimezone(TZ)
    return local.hour * 30 + local.minute // 2


def _median(values):
    return float(statistics.median(values)) if values else None


def _mad(values):
    if not values:
        return None
    center = statistics.median(values)
    return float(statistics.median(abs(x - center) for x in values))


def _weighted_median(weighted):
    if not weighted:
        return None
    ordered = sorted((float(value), float(weight)) for value, weight in weighted if weight > 0)
    if not ordered:
        return None
    midpoint = sum(weight for _, weight in ordered) / 2.0
    running = 0.0
    for value, weight in ordered:
        running += weight
        if running >= midpoint:
            return value
    return ordered[-1][0]


def build_one(graph_id: str, *, min_points: int = 1000):
    started = time.perf_counter()
    graph, points = _read_points(graph_id)
    if len(points) < min_points:
        raise BaselineV4BuildError(
            f"Insufficient raw data: {len(points)} points; minimum is {min_points}."
        )
    timestamps = [p[0] for p in points]
    excluded_quality = {
        "invalid", "conflict", "stale", "future_timestamp", "collector_error", "interpolated",
    }
    usable_all = [
        p for p in points
        if math.isfinite(p[1])
        and Decimal(str(p[6])).is_finite()
        and Decimal(str(p[6])) >= 0
        and str(p[4] or "unknown").casefold() not in excluded_quality
    ]
    if not usable_all:
        raise BaselineV4BuildError("No valid raw source observations were found.")
    first_ts = int(usable_all[0][0])
    last_ts = int(usable_all[-1][0])
    span_days = (last_ts - first_ts) / 86_400_000
    cutoff = last_ts - HISTORY_DAYS * DAY_MS - WINDOW_EDGE_TOLERANCE_MS
    history = [p for p in points if p[0] >= cutoff]
    valid = [
        p for p in history
        if math.isfinite(p[1])
        and Decimal(str(p[6])).is_finite()
        and Decimal(str(p[6])) >= 0
        and str(p[4] or "unknown").casefold() not in excluded_quality
    ]
    if not valid:
        raise BaselineV4BuildError("No valid observations remain inside the recent baseline window.")
    history_span_days = (valid[-1][0] - valid[0][0]) / 86_400_000 if len(valid) > 1 else 0.0

    # Decimal-center exact integer counters before float-based statistical operations.
    # This is an affine offset only; all residual units remain unchanged.
    try:
        origin_decimal = statistics.median(Decimal(str(point[6])) for point in valid)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BaselineV4BuildError("Unable to derive an exact Decimal analysis origin.") from exc
    if not origin_decimal.is_finite():
        raise BaselineV4BuildError("The exact Decimal analysis origin is not finite.")
    origin_raw = format(origin_decimal, "f")
    points = [
        (point[0], decimal_offset_number(point[6], origin_raw), *point[2:])
        for point in points
    ]
    history = [point for point in points if point[0] >= cutoff]
    valid = [
        point for point in history
        if math.isfinite(point[1])
        and Decimal(str(point[6])).is_finite()
        and Decimal(str(point[6])) >= 0
        and str(point[4] or "unknown").casefold() not in excluded_quality
    ]
    if not valid:
        raise BaselineV4BuildError("No valid observations remain after exact-value centering.")

    # Keep the latest seven days outside the profile so the live week never
    # trains its own expected values. The previous 36 days contain up to six prior weekly
    # occurrences for the recent live chart; the last seven days stay out.
    full_split_available = history_span_days >= (HISTORY_REQUIRED_MS - WINDOW_EDGE_TOLERANCE_MS) / DAY_MS
    training_end_ms = last_ts - LIVE_TAIL_DAYS * DAY_MS + WINDOW_EDGE_TOLERANCE_MS
    training_start_ms = cutoff
    training_history = [
        point for point in history
        if training_start_ms <= point[0] <= training_end_ms
    ]
    validation_history = [
        point for point in history
        if full_split_available and point[0] > training_end_ms
    ]
    training_valid = [
        point for point in training_history
        if math.isfinite(point[1]) and Decimal(str(point[6])).is_finite()
        and Decimal(str(point[6])) >= 0
        and str(point[4] or "unknown").casefold() not in excluded_quality
    ]
    validation_valid = [
        point for point in validation_history
        if math.isfinite(point[1]) and Decimal(str(point[6])).is_finite()
        and Decimal(str(point[6])) >= 0
        and str(point[4] or "unknown").casefold() not in excluded_quality
    ]
    training_span_days = (
        (training_valid[-1][0] - training_valid[0][0]) / 86_400_000
        if len(training_valid) > 1 else 0.0
    )
    validation_span_days = (
        (validation_valid[-1][0] - validation_valid[0][0]) / 86_400_000
        if len(validation_valid) > 1 else 0.0
    )
    training_conflict_count = sum(
        1 for ts in (graph.get("_conflicted_timestamps") or set())
        if training_start_ms <= int(ts) <= training_end_ms
    )
    validation_conflict_count = sum(
        1 for ts in (graph.get("_conflicted_timestamps") or set())
        if full_split_available and training_end_ms < int(ts) <= last_ts
    )
    training_raw_count = len(training_history) + training_conflict_count
    validation_raw_count = len(validation_history) + validation_conflict_count
    training_valid_ratio = len(training_valid) / max(1, training_raw_count)
    validation_valid_ratio = len(validation_valid) / max(1, validation_raw_count)

    # Semantics are deliberately unknown until verified from source metadata.
    # Therefore the initial artifact preserves raw scale and does not apply log1p.
    # Collapse each clock-time slot to one robust value per local date.
    # Estimate one robust level per local day from all valid observations.
    # The latest seven days anchor the saved live profile; the older 36 days
    # remain reserved for learning the weekday/time-of-day seasonal shape.
    slot_day_values = defaultdict(lambda: defaultdict(list))
    for ts, value, _collected, _lag, grid, _query_hash, _raw_exact in valid:
        if grid in {"invalid", "conflict"}:
            continue
        local_day = datetime.fromtimestamp(ts / 1000, timezone.utc).astimezone(TZ).date().isoformat()
        slot_day_values[_slot_key(ts)][local_day].append(value)
    slot_day_medians = {
        slot: median_per_key(days)
        for slot, days in slot_day_values.items()
    }

    daily_values = defaultdict(list)
    for days in slot_day_medians.values():
        for day, value in days.items():
            daily_values[day].append(value)
    daily_levels = {
        day: _median(values)
        for day, values in daily_values.items()
        if len(values) >= MIN_DAY_SLOT_COVERAGE
    }
    recent_level_days = sorted(daily_levels)[-LIVE_TAIL_DAYS:]
    global_level = _median([daily_levels[day] for day in recent_level_days])

    slot_day_offsets = {
        slot: {
            day: value - daily_levels[day]
            for day, value in days.items()
            if day in daily_levels
        }
        for slot, days in slot_day_medians.items()
    }

    slot_profile = {}
    supported = []
    neighbor_weights = {0: 4.0, 1: 3.0, 2: 2.0, 3: 1.0}
    for slot in range(720):
        exact_days = slot_day_offsets.get(slot, {})
        if len(exact_days) < MIN_SLOT_DAYS or global_level is None:
            continue
        weighted = []
        for offset, weight in neighbor_weights.items():
            neighbors = {(slot + offset) % 720} if offset == 0 else {(slot - offset) % 720, (slot + offset) % 720}
            for neighbor in neighbors:
                weighted.extend((value, weight) for value in slot_day_offsets.get(neighbor, {}).values())
        if not weighted:
            continue
        ordered = sorted((float(value), float(weight)) for value, weight in weighted)
        total_weight = sum(weight for _, weight in ordered)
        midpoint = total_weight / 2.0
        running = 0.0
        center_offset = None
        for value, weight in ordered:
            running += weight
            if running >= midpoint:
                center_offset = value
                break
        deviations = sorted((abs(value - center_offset), weight) for value, weight in ordered)
        running = 0.0
        mad_value = 0.0
        for deviation, weight in deviations:
            running += weight
            if running >= midpoint:
                mad_value = float(deviation)
                break
        slot_profile[str(slot)] = {
            "seasonal_base_raw": float(global_level + center_offset),
            "seasonal_shape_offset_raw": float(center_offset),
            "daily_level_anchor_raw": float(global_level),
            "mad_raw": mad_value,
            "sigma_mad_raw": 1.4826 * mad_value,
            "sample_count": len(exact_days),
            "neighbor_sample_count": len(weighted),
            "support_days_estimate": len(exact_days),
        }
        supported.append(len(exact_days))
    total_slots = 720
    coverage = len(slot_profile) / total_slots

    # Initialize Near/Middle from the same recent ~60-minute support at
    # every source cadence. Collapse raw observations to two-minute bucket
    # medians before choosing the last 30 seed samples.
    seed_bucket_values = defaultdict(list)
    for point in training_valid:
        seed_bucket_values[point[0] // SLOT_MS].append(point)
    seasonal_residuals = []
    for bucket_id in sorted(seed_bucket_values)[-30:]:
        bucket_points = seed_bucket_values[bucket_id]
        ts = max(point[0] for point in bucket_points)
        value = _median([point[1] for point in bucket_points])
        if value is None:
            continue
        local_day = datetime.fromtimestamp(ts / 1000, timezone.utc).astimezone(TZ).date().isoformat()
        prior_level = _median([level for day, level in daily_levels.items() if day < local_day])
        if prior_level is None:
            continue
        slot = _slot_key(ts)
        weighted_prior_offsets = []
        for offset, weight in neighbor_weights.items():
            neighbors = {(slot + offset) % 720} if offset == 0 else {(slot - offset) % 720, (slot + offset) % 720}
            for neighbor in neighbors:
                weighted_prior_offsets.extend(
                    (prior_value, weight)
                    for day, prior_value in slot_day_offsets.get(neighbor, {}).items()
                    if day < local_day
                )
        prior_shape = _weighted_median(weighted_prior_offsets)
        if prior_shape is not None:
            seasonal_residuals.append(value - (prior_level + prior_shape))
    residual_seed = _median(seasonal_residuals)
    residual_seed_mad = _mad(seasonal_residuals)
    residual_seed_sigma = 1.4826 * residual_seed_mad if residual_seed_mad is not None and residual_seed_mad > 0 else None
    conflicted_timestamps = graph.get("_conflicted_timestamps") or set()
    history_conflict_count = sum(1 for ts in conflicted_timestamps if cutoff <= int(ts) <= last_ts)
    history_raw_count = len(history) + history_conflict_count
    valid_ratio = len(valid) / max(1, history_raw_count)
    gaps = max(0, history_raw_count - len(valid))
    quality_counts = {
        status: sum(1 for point in history if point[4] == status)
        for status in sorted({point[4] for point in history})
    }
    read_quality = dict(graph.get("_read_quality") or {})
    history_non_finite_count = sum(1 for point in history if not math.isfinite(point[1]))
    history_negative_count = sum(
        1 for point in history
        if Decimal(str(point[6])).is_finite() and Decimal(str(point[6])) < 0
    )
    history_quality_excluded_count = sum(
        1 for point in history
        if str(point[4] or "unknown").casefold() in excluded_quality
    )
    lags = [float(p[3]) for p in valid if p[3] is not None and math.isfinite(float(p[3]))]
    values = [p[1] for p in valid]
    training_values = [p[1] for p in training_valid]
    # Robust initial level estimates use training only, never the holdout.
    global_center = _median(training_values)
    global_mad = _mad(training_values)

    # Keep weekday identity and remove each source day's own robust level
    # before learning the intraday shape. This prevents a temporary high/low
    # traffic day from shifting the weekday slot profile. The latest 7-day
    # level anchor is added back once, when the static artifact is published.
    weekly_slot_day_values = defaultdict(lambda: defaultdict(list))
    for ts, value, _collected, _lag, grid, _query_hash, _raw_exact in training_valid:
        if grid in {"invalid", "conflict"}:
            continue
        local = datetime.fromtimestamp(ts / 1000, timezone.utc).astimezone(TZ)
        weekly_slot = local.weekday() * 720 + local.hour * 30 + local.minute // 2
        weekly_slot_day_values[weekly_slot][local.date().isoformat()].append(value)

    weekly_slot_day_offsets = {
        slot: {
            day: _median(values_for_day) - daily_levels[day]
            for day, values_for_day in days.items()
            if day in daily_levels
        }
        for slot, days in weekly_slot_day_values.items()
    }
    weekly_slot_profile = {}
    weekly_supported = []
    for weekly_slot in range(7 * 720):
        exact_days = weekly_slot_day_offsets.get(weekly_slot, {})
        # Keep each historical sample in its exact weekday / two-minute slot.
        # Do not blend adjacent slots: doing so flattens peaks and shifts sharp
        # transitions away from the actual source timestamps.
        if len(exact_days) < 4 or global_level is None:
            continue
        exact_offsets = [float(value) for value in exact_days.values()]
        center_offset = _median(exact_offsets)
        if center_offset is None:
            continue
        mad_value = _median([abs(value - center_offset) for value in exact_offsets])
        if mad_value is None:
            continue
        weekly_slot_profile[str(weekly_slot)] = {
            "seasonal_base_raw": float(global_level + center_offset),
            "seasonal_shape_offset_raw": float(center_offset),
            "daily_level_anchor_raw": float(global_level),
            "mad_raw": float(mad_value),
            "sigma_mad_raw": float(1.4826 * mad_value),
            "sample_count": len(exact_days),
            "neighbor_sample_count": 0,
            "support_weeks_estimate": len(exact_days),
        }
        weekly_supported.append(len(exact_days))
    weekly_total_slots = 7 * 720
    weekly_coverage = len(weekly_slot_profile) / weekly_total_slots

    median_interval = _median([
        (valid[i][0] - valid[i - 1][0]) / 1000
        for i in range(1, len(valid))
        if valid[i][0] > valid[i - 1][0]
    ])
    readiness_reasons = []
    if history_span_days < (HISTORY_REQUIRED_MS - WINDOW_EDGE_TOLERANCE_MS) / DAY_MS:
        readiness_reasons.append("Less than 43 days of recent source history are available for the six-week seasonal profile.")
    if training_span_days < (SEASONAL_TRAINING_DAYS * DAY_MS - 0.5 * DAY_MS) / DAY_MS:
        readiness_reasons.append("The seasonal training window does not contain six complete weekly repetitions.")
    if validation_span_days < (LIVE_TAIL_DAYS - 0.5):
        readiness_reasons.append("The most recent seven-day live tail is incomplete; source freshness cannot be confirmed.")
    if valid_ratio < 0.80:
        readiness_reasons.append("Valid source observations are below 80% of the available raw history window.")
    if training_valid_ratio < 0.80:
        readiness_reasons.append("Seasonal training observations are below 80% valid coverage.")
    if validation_valid_ratio < 0.80:
        readiness_reasons.append("The recent seven-day live tail is below 80% valid source coverage.")
    if weekly_coverage < 0.80:
        readiness_reasons.append("Weekday-aware weekly reference coverage is below 80%.")
    if len(weekly_slot_profile) == 0:
        readiness_reasons.append("No weekly seasonal slots meet the minimum four-week sample support.")
    if len(daily_levels) < MIN_DAILY_LEVEL_DAYS:
        readiness_reasons.append(
            f"Only {len(daily_levels)} complete daily level profiles are available; {MIN_DAILY_LEVEL_DAYS} are required."
        )
    if len(recent_level_days) < MIN_RECENT_LEVEL_DAYS:
        readiness_reasons.append(
            f"Only {len(recent_level_days)} daily levels are available in the recent seven-day anchor; at least {MIN_RECENT_LEVEL_DAYS} are required."
        )
    if median_interval is None or median_interval <= 0:
        readiness_reasons.append("Unable to infer a positive source cadence from timestamps.")
    latest_valid_age_hours = max(0.0, (datetime.now(timezone.utc).timestamp() * 1000 - last_ts) / 3_600_000)
    if latest_valid_age_hours > 24.0:
        readiness_reasons.append(
            f"The latest quality-valid source observation is {latest_valid_age_hours:.1f} hours old; a stale history tail cannot publish a READY live baseline."
        )
    status = "READY" if not readiness_reasons else "DEGRADED"
    artifact_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    artifact = {
        "schema_version": 1,
        "formula": "formula-v4-exact-weekly-slot-mad-corrected",
        "formula_version": "4.0",
        "artifact_id": artifact_id,
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "graph_id": graph_id,
        "series_id": graph["series_id"],
        "display_name": graph["display_name"],
        "source": {
            "storage": "collector_v4_hot_cold_sqlite",
            "query_hashes": (graph.get("_read_quality") or {}).get("query_hashes", []),
            "registry_hash": hashlib.sha256(REGISTRY.read_bytes()).hexdigest(),
            "builder_engine_version": "formula-v4-weekly-exact-slot-mad-36d-recent-level-7d-static-v11",
            "analysis_value_origin_raw": origin_raw,
            "analysis_value_space": "decimal_offset_from_history_median",
            "snapshot_hash": hashlib.sha256("".join(
                f"{p[0]}|{p[6]}|{p[5]}\n" for p in points
            ).encode("utf-8")).hexdigest(),
            "seasonal_training_snapshot_hash": hashlib.sha256("".join(
                f"{p[0]}|{p[6]}|{p[5]}\n" for p in training_history
            ).encode("utf-8")).hexdigest(),
            "validation_snapshot_hash": hashlib.sha256("".join(
                f"{p[0]}|{p[6]}|{p[5]}\n" for p in validation_history
            ).encode("utf-8")).hexdigest(),
            "first_timestamp_ms": first_ts,
            "last_timestamp_ms": last_ts,
            "artifact_cutoff_timestamp_ms": training_end_ms,
            "seasonal_training_start_ms": training_start_ms,
            "seasonal_training_end_ms": training_end_ms,
            "validation_window_start_ms": training_end_ms,
            "validation_window_end_ms": last_ts,
            "history_window_start_ms": cutoff,
            "history_window_end_ms": last_ts,
            "read_window_start_ms": int(timestamps[0]),
            "read_window_end_ms": int(timestamps[-1]),
            "history_days_available": round(span_days, 3),
            "history_days_used": round(history_span_days, 3),
            "seasonal_training_days_used": round(training_span_days, 3),
            "validation_days_used": round(validation_span_days, 3),
            "raw_point_count": int(read_quality.get("all_store_raw_point_count") or len(points)),
            "valid_point_count": len(valid),
            "invalid_or_excluded_count": gaps,
            "valid_ratio": round(valid_ratio, 6),
            "seasonal_training_raw_points": training_raw_count,
            "seasonal_training_valid_points": len(training_valid),
            "seasonal_training_valid_ratio": round(training_valid_ratio, 6),
            "validation_raw_points": validation_raw_count,
            "validation_valid_points": len(validation_valid),
            "validation_valid_ratio": round(validation_valid_ratio, 6),
            "median_interval_seconds": median_interval,
            "timestamp_alignment": "none",
            "slot_ms": SLOT_MS,
            "median_source_lag_seconds": _median(lags),
            "quality_breakdown": {
                "history_raw_points": history_raw_count,
                "history_valid_points": len(valid),
                "seasonal_training_raw_points": training_raw_count,
                "seasonal_training_valid_points": len(training_valid),
                "validation_raw_points": validation_raw_count,
                "validation_valid_points": len(validation_valid),
                "history_conflicted_timestamps_excluded": history_conflict_count,
                "history_quality_excluded_points": history_quality_excluded_count,
                "history_non_finite_values": history_non_finite_count,
                "history_negative_values": history_negative_count,
                "history_grid_status_counts": quality_counts,
                "read_window_conflicted_timestamps_excluded": int(read_quality.get("conflicted_timestamps_excluded") or 0),
                "read_window_rows_remaining_after_conflict_exclusion": int(read_quality.get("rows_remaining_after_conflict_exclusion") or 0),
                "read_window_grid_status_counts": read_quality.get("read_window_grid_status_counts") or {},
            },
        },
        "semantics": {"type": "unknown", "transform": "none", "reason": "No verified Gauge/Counter metadata in V4 registry."},
        "seasonal": {
            "timezone": "Asia/Tehran",
            "method": "weekday_aware_exact_slot_median_absolute_deviation",
            "history_days": SEASONAL_TRAINING_DAYS,
            "validation_days": LIVE_TAIL_DAYS,
            "training_days": SEASONAL_TRAINING_DAYS,
            "live_tail_days": LIVE_TAIL_DAYS,
            "seasonal_training_days_used": round(training_span_days, 3),
            "daily_level_method": "median_of_daily_slot_medians",
            "daily_level_minimum_slots": MIN_DAY_SLOT_COVERAGE,
            "daily_level_days_used": len(daily_levels),
            "daily_level_anchor_window_days": LIVE_TAIL_DAYS,
            "daily_level_anchor_days_used": len(recent_level_days),
            "daily_level_anchor_start_day": recent_level_days[0] if recent_level_days else None,
            "daily_level_anchor_end_day": recent_level_days[-1] if recent_level_days else None,
            "daily_level_anchor_raw": float(origin_decimal + Decimal(str(global_level))) if global_level is not None else None,
            "neighbor_slots": 0,
            "weekday_weighting": True,
            "calendar_weighting": False,
            "weekly_slot_method": "same_weekday_same_two_minute_slot_exact_previous_six_weeks_mad_corrected",
            "weekly_slot_count": len(weekly_slot_profile),
            "weekly_total_slots": weekly_total_slots,
            "weekly_slot_coverage": round(weekly_coverage, 6),
            "min_distinct_weeks_per_slot": 4,
            "weekly_slots": weekly_slot_profile,
            "weekly_supported_weeks_median": _median(weekly_supported),
            # Keep the prior 720-slot daily profile only for old artifact readers.
            "legacy_daily_slot_count": len(slot_profile),
            "legacy_daily_slot_coverage": round(coverage, 6),
            "slot_count": len(slot_profile),
            "slot_coverage": round(coverage, 6),
            "min_distinct_days_per_slot": MIN_SLOT_DAYS,
            "slots": slot_profile,
        },
        "initial_state": {
            "near_tau_minutes": 6,
            "near_clip_sigma": 2.5,
            "middle_clip_sigma": 2.5,
            "middle_tau_minutes": 24,
            "middle_status": "experimental",
            "near_residual_seed_raw": residual_seed,
            "middle_residual_seed_raw": residual_seed,
            "near_sigma_seed_raw": residual_seed_sigma,
            "middle_sigma_seed_raw": residual_seed_sigma,
            "reference_method": "weighted_median_window_26h_to_2h_before_target",
            "reference_alternatives": ["8h", "EWMA_tau_3_to_6h"],
            "global_level_median_raw": float(origin_decimal + Decimal(str(global_center))) if global_center is not None else None,
            "daily_level_anchor_raw": float(origin_decimal + Decimal(str(global_level))) if global_level is not None else None,
            "daily_level_anchor_days_used": len(recent_level_days),
            "global_mad_raw": global_mad,
        },
        "calibration": {
            "target_days": 0,
            "status": "NOT_REQUIRED_STATIC_ARTIFACT",
            "note": "The saved weekday-aware Median/MAD profile is applied directly to live timestamps. Dashboard refreshes do not replay history or recalibrate the artifact.",
            "bias": None, "sigma_mad": None, "effective_sample_size": None,
        },
        "quality": {
            "status": status,
            "reasons": readiness_reasons,
            # Report coverage for the weekly profile actually used by the live chart.
            "slot_coverage": round(weekly_coverage, 6),
            "weekly_slot_coverage": round(weekly_coverage, 6),
            "valid_ratio": round(valid_ratio, 6),
            "supported_slots": len(weekly_supported),
            "median_slot_samples": _median(weekly_supported),
            "weekly_mad_definition": "median(abs(each_exact_slot_offset - exact_slot_median))",
            "latest_valid_source_age_hours": round(latest_valid_age_hours, 3),
        },
        "diagnostics": {
            "compute_seconds": round(time.perf_counter() - started, 4),
            "raw_value_min": float(origin_decimal + Decimal(str(min(values)))),
            "raw_value_max": float(origin_decimal + Decimal(str(max(values)))),
            "raw_value_median": float(origin_decimal + Decimal(str(global_center))) if global_center is not None else None,
            "recent_daily_level_anchor_raw": float(origin_decimal + Decimal(str(global_level))) if global_level is not None else None,
            "recent_daily_level_anchor_days": len(recent_level_days),
            "raw_value_mad": global_mad,
        },
    }
    out_dir = OUTPUT / graph_id / "versions" / artifact_id
    out_dir.mkdir(parents=True, exist_ok=False)
    # Use the same durable, Windows-lock-aware atomic JSON publisher as the
    # History collector. Artifact and pointer publication must survive short
    # antivirus/indexer locks without exposing truncated JSON.
    write_json_atomic(out_dir / "artifact.json", artifact)
    pointer = OUTPUT / graph_id / "latest.json"
    write_json_atomic(pointer, {"artifact_id": artifact_id, "status": status})
    # A READY static artifact is immediately usable by the live chart.
    # No replay job, cache warm-up, or rolling recalibration is required.
    if status == "READY":
        active_pointer = OUTPUT / graph_id / "active.json"
        write_json_atomic(active_pointer, {"artifact_id": artifact_id, "status": status})
        # Remove an obsolete candidate marker left by pre-static V4 builds.
        try:
            (OUTPUT / graph_id / "candidate.json").unlink(missing_ok=True)
        except OSError:
            pass
    return {
        "graph_id": graph_id, "artifact_id": artifact_id, "status": status,
        "quality": artifact["quality"], "source": artifact["source"],
        "seasonal": {k: v for k, v in artifact["seasonal"].items() if k not in {"slots", "weekly_slots"}},
        "calibration": artifact["calibration"], "diagnostics": artifact["diagnostics"],
    }


_BUILD_JOBS_LOCK = threading.RLock()
_BUILD_JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE_BUILD_JOB_ID: str | None = None
_ACTIVE_BUILD_STATUSES = frozenset({"queued", "running"})
_TERMINAL_BUILD_STATUSES = frozenset({"succeeded", "completed_with_errors", "failed", "interrupted"})


def _build_jobs_dir() -> Path:
    return OUTPUT / "_build_jobs"


def _build_job_path(job_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", str(job_id or "")):
        raise BaselineV4BuildError("Invalid Formula V4 build job ID.")
    return _build_jobs_dir() / (job_id + ".json")


def _write_build_job(job: dict[str, Any]) -> None:
    path = _build_job_path(str(job["job_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, job)


def _update_build_job(job_id: str, **updates) -> dict[str, Any]:
    with _BUILD_JOBS_LOCK:
        current = _BUILD_JOBS.get(job_id)
        if current is None:
            raise BaselineV4BuildError("Formula V4 build job disappeared.")
        current = dict(current)
        current.update(updates)
        current["updated_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        _BUILD_JOBS[job_id] = current
        _write_build_job(current)
        return dict(current)


def _run_build_job(job_id: str) -> None:
    global _ACTIVE_BUILD_JOB_ID
    try:
        with _BUILD_JOBS_LOCK:
            job = dict(_BUILD_JOBS[job_id])
        graph_ids = list(job["graph_ids"])
        min_points = int(job["min_points"])
        for index, graph_id in enumerate(graph_ids, start=1):
            _update_build_job(
                job_id,
                status="running",
                stage="building_graph",
                current_graph_id=graph_id,
                completed_graphs=index - 1,
            )
            try:
                result = build_one(graph_id, min_points=min_points)
                with _BUILD_JOBS_LOCK:
                    current = dict(_BUILD_JOBS[job_id])
                    results = list(current.get("results") or [])
                    results.append(result)
                _update_build_job(
                    job_id,
                    results=results,
                    completed_graphs=index,
                    current_graph_id=None,
                )
            except Exception as exc:
                with _BUILD_JOBS_LOCK:
                    current = dict(_BUILD_JOBS[job_id])
                    errors = list(current.get("errors") or [])
                    errors.append({
                        "graph_id": graph_id,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    })
                _update_build_job(
                    job_id,
                    errors=errors,
                    completed_graphs=index,
                    current_graph_id=None,
                )
        with _BUILD_JOBS_LOCK:
            completed = dict(_BUILD_JOBS[job_id])
        result_count = len(completed.get("results") or [])
        error_count = len(completed.get("errors") or [])
        final_status = (
            "succeeded" if error_count == 0
            else "completed_with_errors" if result_count
            else "failed"
        )
        _update_build_job(
            job_id,
            status=final_status,
            stage="complete" if final_status == "succeeded" else final_status,
            current_graph_id=None,
            finished_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
    except Exception as exc:
        try:
            _update_build_job(
                job_id,
                status="failed",
                stage="worker_error",
                current_graph_id=None,
                fatal_error=f"{type(exc).__name__}: {exc}",
                finished_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            )
        except Exception:
            pass
    finally:
        with _BUILD_JOBS_LOCK:
            if _ACTIVE_BUILD_JOB_ID == job_id:
                _ACTIVE_BUILD_JOB_ID = None


def _read_build_job(job_id: str) -> dict[str, Any] | None:
    path = _build_job_path(job_id)
    with _BUILD_JOBS_LOCK:
        job = _BUILD_JOBS.get(job_id)
    if job is None:
        if not path.is_file():
            return None
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(job, dict) or job.get("job_id") != job_id:
            return None
        with _BUILD_JOBS_LOCK:
            _BUILD_JOBS[job_id] = job
    with _BUILD_JOBS_LOCK:
        still_running_here = _ACTIVE_BUILD_JOB_ID == job_id
    if job.get("status") in _ACTIVE_BUILD_STATUSES and not still_running_here:
        job = _update_build_job(
            job_id,
            status="interrupted",
            stage="interrupted",
            current_graph_id=None,
            fatal_error="Dashboard process restarted before this build job completed. Start a new build to continue.",
            finished_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
    return dict(job)


def _latest_build_job() -> dict[str, Any] | None:
    with _BUILD_JOBS_LOCK:
        active_id = _ACTIVE_BUILD_JOB_ID
        active_job = dict(_BUILD_JOBS[active_id]) if active_id and active_id in _BUILD_JOBS else None
    if active_job is not None:
        return active_job
    folder = _build_jobs_dir()
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("[0-9a-f]" + "*" + ".json"), key=lambda item: item.stat().st_mtime_ns, reverse=True)
    for path in files:
        if re.fullmatch(r"[0-9a-f]{32}\.json", path.name):
            job = _read_build_job(path.stem)
            if job is not None:
                return job
    return None


def _launch_build_worker(job_id: str) -> None:
    """Start an already-persisted job only after its HTTP acceptance is sent."""
    global _ACTIVE_BUILD_JOB_ID
    with _BUILD_JOBS_LOCK:
        job = _BUILD_JOBS.get(job_id)
        if job is None or job.get("status") not in _ACTIVE_BUILD_STATUSES:
            return
        worker = threading.Thread(
            target=_run_build_job,
            args=(job_id,),
            name=f"formula-v4-build-{job_id[:8]}",
            daemon=True,
        )
        try:
            worker.start()
        except Exception as exc:
            failed = dict(job)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            failed.update({
                "status": "failed",
                "stage": "worker_start_failed",
                "fatal_error": f"{type(exc).__name__}: {exc}",
                "finished_at_utc": now,
                "updated_at_utc": now,
            })
            _BUILD_JOBS[job_id] = failed
            if _ACTIVE_BUILD_JOB_ID == job_id:
                _ACTIVE_BUILD_JOB_ID = None
            try:
                _write_build_job(failed)
            except OSError:
                pass


def _start_build_job(graph_ids: list[str], min_points: int) -> dict[str, Any]:
    """Persist a queued job; its worker is launched after HTTP 202 is flushed."""
    global _ACTIVE_BUILD_JOB_ID
    job_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    job = {
        "job_id": job_id,
        "status": "queued",
        "stage": "queued",
        "graph_ids": list(graph_ids),
        "min_points": int(min_points),
        "total_graphs": len(graph_ids),
        "completed_graphs": 0,
        "current_graph_id": None,
        "results": [],
        "errors": [],
        "started_at_utc": now,
        "updated_at_utc": now,
        "finished_at_utc": None,
    }
    with _HISTORY_BACKFILL_LOCK:
        if _ACTIVE_HISTORY_BACKFILL_ID:
            active_history = _HISTORY_BACKFILL_JOBS.get(_ACTIVE_HISTORY_BACKFILL_ID) or {}
            if active_history.get("status") in _HISTORY_BACKFILL_ACTIVE:
                raise BaselineV4BuildError("Complete the 100-day source history refresh before building the baseline.")
        with _BUILD_JOBS_LOCK:
            if _ACTIVE_BUILD_JOB_ID:
                active = _BUILD_JOBS.get(_ACTIVE_BUILD_JOB_ID) or {}
                if active.get("status") in _ACTIVE_BUILD_STATUSES:
                    raise BaselineV4BuildError(
                        f"Formula V4 build job {_ACTIVE_BUILD_JOB_ID} is already running."
                    )
            _BUILD_JOBS[job_id] = job
            _ACTIVE_BUILD_JOB_ID = job_id
            _write_build_job(job)
    return dict(job)



_HISTORY_BACKFILL_LOCK = threading.RLock()
_HISTORY_BACKFILL_JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE_HISTORY_BACKFILL_ID: str | None = None
_HISTORY_BACKFILL_ACTIVE = frozenset({"queued", "running"})
_HISTORY_BACKFILL_TERMINAL = frozenset({"succeeded", "completed_with_gaps", "failed", "interrupted"})


def _history_backfill_dir() -> Path:
    return OUTPUT / "_history_backfill_jobs"


def _history_backfill_path(job_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", str(job_id or "")):
        raise BaselineV4BuildError("Invalid 100-day history job ID.")
    return _history_backfill_dir() / (job_id + ".json")


def _write_history_backfill_job(job: dict[str, Any]) -> None:
    path = _history_backfill_path(str(job["job_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, job)


def _update_history_backfill_job(job_id: str, **updates) -> dict[str, Any]:
    with _HISTORY_BACKFILL_LOCK:
        current = _HISTORY_BACKFILL_JOBS.get(job_id)
        if current is None:
            raise BaselineV4BuildError("100-day history job disappeared.")
        current = dict(current)
        current.update(updates)
        current["updated_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        _HISTORY_BACKFILL_JOBS[job_id] = current
        _write_history_backfill_job(current)
        return dict(current)


def _read_history_backfill_job(job_id: str) -> dict[str, Any] | None:
    path = _history_backfill_path(job_id)
    with _HISTORY_BACKFILL_LOCK:
        job = _HISTORY_BACKFILL_JOBS.get(job_id)
    if job is None:
        if not path.is_file():
            return None
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(job, dict) or job.get("job_id") != job_id:
            return None
        with _HISTORY_BACKFILL_LOCK:
            _HISTORY_BACKFILL_JOBS[job_id] = job
    with _HISTORY_BACKFILL_LOCK:
        active_here = _ACTIVE_HISTORY_BACKFILL_ID == job_id
    if job.get("status") in _HISTORY_BACKFILL_ACTIVE and not active_here:
        job = _update_history_backfill_job(
            job_id,
            status="interrupted",
            stage="interrupted",
            fatal_error="Dashboard process restarted before the 100-day history refresh finished. Start the action again to continue.",
            finished_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
    return dict(job)


def _latest_history_backfill_job() -> dict[str, Any] | None:
    with _HISTORY_BACKFILL_LOCK:
        active_id = _ACTIVE_HISTORY_BACKFILL_ID
        active_job = dict(_HISTORY_BACKFILL_JOBS[active_id]) if active_id and active_id in _HISTORY_BACKFILL_JOBS else None
    if active_job is not None:
        return active_job
    folder = _history_backfill_dir()
    if not folder.is_dir():
        return None
    files = sorted(folder.glob("[0-9a-f]*.json"), key=lambda item: item.stat().st_mtime_ns, reverse=True)
    for path in files:
        if re.fullmatch(r"[0-9a-f]{32}\.json", path.name):
            job = _read_history_backfill_job(path.stem)
            if job is not None:
                return job
    return None


def _run_history_backfill_job(job_id: str) -> None:
    global _ACTIVE_HISTORY_BACKFILL_ID
    try:
        job = dict(_HISTORY_BACKFILL_JOBS[job_id])
        _update_history_backfill_job(job_id, status="running", stage="connecting_to_collector")
        from collector_v4.collector import run_history_backfill

        def on_progress(event: dict) -> None:
            _update_history_backfill_job(
                job_id,
                stage=str(event.get("phase") or "fetching_100_day_history"),
                current_graph_id=event.get("graph_id"),
                current_chunk_start_ms=event.get("chunk_start_ms"),
                current_chunk_end_ms=event.get("chunk_end_ms"),
                completed_chunks=int(event.get("completed_chunks_total") or 0),
                total_chunks=int(event.get("total_chunks") or 0),
                completed_graphs=int(event.get("completed_graphs") or 0),
            )

        result = run_history_backfill(
            list(job["graph_ids"]),
            days=100,
            progress_callback=on_progress,
        )
        final_status = str(result.get("status") or "failed")
        _update_history_backfill_job(
            job_id,
            status=final_status,
            stage="complete" if final_status == "succeeded" else final_status,
            results=list(result.get("graphs") or []),
            completed_graphs=int(result.get("completed_graphs") or 0),
            total_graphs=int(result.get("total_graphs") or len(job["graph_ids"])),
            completed_chunks=int(result.get("completed_chunks") or 0),
            total_chunks=int(result.get("total_chunks") or 0),
            finished_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
    except Exception as exc:
        try:
            _update_history_backfill_job(
                job_id,
                status="failed",
                stage="worker_error",
                fatal_error=f"{type(exc).__name__}: {exc}",
                finished_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            )
        except Exception:
            pass
    finally:
        with _HISTORY_BACKFILL_LOCK:
            if _ACTIVE_HISTORY_BACKFILL_ID == job_id:
                _ACTIVE_HISTORY_BACKFILL_ID = None


def _launch_history_backfill_worker(job_id: str) -> None:
    global _ACTIVE_HISTORY_BACKFILL_ID
    with _HISTORY_BACKFILL_LOCK:
        job = _HISTORY_BACKFILL_JOBS.get(job_id)
        if job is None or job.get("status") not in _HISTORY_BACKFILL_ACTIVE:
            return
        worker = threading.Thread(
            target=_run_history_backfill_job,
            args=(job_id,),
            name=f"formula-v4-history-{job_id[:8]}",
            daemon=True,
        )
        try:
            worker.start()
        except Exception as exc:
            failed = dict(job)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            failed.update({
                "status": "failed",
                "stage": "worker_start_failed",
                "fatal_error": f"{type(exc).__name__}: {exc}",
                "finished_at_utc": now,
                "updated_at_utc": now,
            })
            _HISTORY_BACKFILL_JOBS[job_id] = failed
            if _ACTIVE_HISTORY_BACKFILL_ID == job_id:
                _ACTIVE_HISTORY_BACKFILL_ID = None
            try:
                _write_history_backfill_job(failed)
            except OSError:
                pass


def _start_history_backfill_job(graph_ids: list[str]) -> dict[str, Any]:
    global _ACTIVE_HISTORY_BACKFILL_ID
    job_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    job = {
        "job_id": job_id,
        "status": "queued",
        "stage": "queued",
        "graph_ids": list(graph_ids),
        "requested_days": 100,
        "total_graphs": len(graph_ids),
        "completed_graphs": 0,
        "completed_chunks": 0,
        "total_chunks": 0,
        "current_graph_id": None,
        "results": [],
        "started_at_utc": now,
        "updated_at_utc": now,
        "finished_at_utc": None,
    }
    with _HISTORY_BACKFILL_LOCK:
        if _ACTIVE_HISTORY_BACKFILL_ID:
            active = _HISTORY_BACKFILL_JOBS.get(_ACTIVE_HISTORY_BACKFILL_ID) or {}
            if active.get("status") in _HISTORY_BACKFILL_ACTIVE:
                raise BaselineV4BuildError(
                    f"100-day history job {_ACTIVE_HISTORY_BACKFILL_ID} is already running."
                )
        with _BUILD_JOBS_LOCK:
            if _ACTIVE_BUILD_JOB_ID:
                active_build = _BUILD_JOBS.get(_ACTIVE_BUILD_JOB_ID) or {}
                if active_build.get("status") in _ACTIVE_BUILD_STATUSES:
                    raise BaselineV4BuildError("Stop the active baseline build before refreshing the 100-day source history.")
        _HISTORY_BACKFILL_JOBS[job_id] = job
        _ACTIVE_HISTORY_BACKFILL_ID = job_id
        _write_history_backfill_job(job)
    return dict(job)


def _handle_history_backfill_post(handler) -> bool:
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > 16_384:
            raise BaselineV4BuildError("Invalid 100-day history request size.")
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise BaselineV4BuildError("Incomplete history request body.")
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise BaselineV4BuildError("History request body must be an object.")
        raw_ids = body.get("graph_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise BaselineV4BuildError("Select at least one graph for the 100-day history refresh.")
        registry = _read_registry()
        graph_ids = list(dict.fromkeys(str(value).strip() for value in raw_ids if str(value).strip()))
        if not graph_ids:
            raise BaselineV4BuildError("No valid graph was selected.")
        unknown = [graph_id for graph_id in graph_ids if graph_id not in registry]
        if unknown:
            raise BaselineV4BuildError("Unknown V4 graph id(s): " + ", ".join(unknown))
        job = _start_history_backfill_job(graph_ids)
    except (BaselineV4BuildError, ValueError, UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
        return True

    handler.send_json(202, {
        "ok": True,
        "job": job,
        "message": "The last 100 days are being fetched again; existing identical points are preserved and detected gaps are queued for targeted recovery.",
    })
    try:
        writer = getattr(handler, "wfile", None)
        flush = getattr(writer, "flush", None)
        if callable(flush):
            flush()
    finally:
        _launch_history_backfill_worker(job["job_id"])
    return True


def handle_get(handler, path, parsed):
    if path == "/api/baseline-v4/history-backfill/latest":
        handler.send_json(200, {"job": _latest_history_backfill_job()})
        return True
    history_prefix = "/api/baseline-v4/history-backfill/jobs/"
    if path.startswith(history_prefix):
        job = _read_history_backfill_job(path[len(history_prefix):])
        if job is None:
            handler.send_json(404, {"ok": False, "error": "100-day history job not found."})
        else:
            handler.send_json(200, {"job": job})
        return True
    if path == "/api/baseline-v4/build-jobs/latest":
        handler.send_json(200, {"job": _latest_build_job()})
        return True
    job_prefix = "/api/baseline-v4/build-jobs/"
    if path.startswith(job_prefix):
        job = _read_build_job(path[len(job_prefix):])
        if job is None:
            handler.send_json(404, {"ok": False, "error": "Formula V4 build job not found."})
        else:
            handler.send_json(200, {"job": job})
        return True
    if path in {"/api/baseline-v4/info", "/api/forecast/registry"}:
        registry = _read_registry()
        handler.send_json(200, {"graphs": [
            {"graph_id": k, "display_name": v["display_name"], "series_id": v["series_id"],
             "itemid": v.get("itemid"), "semantic": v.get("semantic"),
             "unit": v.get("unit"), "transform": v.get("transform", "none")}
            for k, v in registry.items()
        ], "formula_version": "4.0", "history_days": HISTORY_DAYS, "seasonal_training_days": SEASONAL_TRAINING_DAYS, "validation_days": CALIBRATION_VALIDATION_DAYS, "validation_maturity_margin_ms": VALIDATION_MATURITY_MARGIN_MS, "minimum_slot_support_days": MIN_SLOT_DAYS, "weekly_profile_days": 7, "weekly_profile_slots": 5040, "weekly_minimum_support_weeks": 4})
        return True
    if path == "/api/baseline-v4/runs":
        graph_id = (parse_qs(parsed.query).get("graph_id") or [""])[0]
        folder = OUTPUT / graph_id / "versions"
        runs = []
        active_artifact_id = None
        # The candidate pointer is the published live-overlay artifact for
        # the static weekly profile. It does not wait for a Replay cache.
        active_path = OUTPUT / graph_id / "active.json"
        candidate_path = OUTPUT / graph_id / "candidate.json"
        for pointer_path in (active_path, candidate_path):
            if pointer_path.is_file():
                try:
                    active_artifact_id = str(json.loads(pointer_path.read_text(encoding="utf-8")).get("artifact_id") or "")
                    if active_artifact_id:
                        break
                except (OSError, ValueError):
                    active_artifact_id = None
        if graph_id in _read_registry() and folder.is_dir():
            for item in sorted(folder.iterdir(), reverse=True):
                f = item / "artifact.json"
                if f.is_file():
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                        runs.append({"artifact_id": item.name, "active": item.name == active_artifact_id, "created_at_utc": data.get("created_at_utc"), "status": data.get("quality", {}).get("status"), "quality": data.get("quality"), "source": data.get("source")})
                    except (OSError, ValueError):
                        continue
        handler.send_json(200, {"runs": runs[:30], "active_artifact_id": active_artifact_id})
        return True
    return False


def handle_post(handler, path, parsed):
    if path == "/api/baseline-v4/history-backfill":
        return _handle_history_backfill_post(handler)
    if path != "/api/baseline-v4/build":
        return False

    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > 16_384:
            raise BaselineV4BuildError("Invalid request size.")
        raw = handler.rfile.read(length)
        if len(raw) != length:
            raise BaselineV4BuildError("Incomplete request body.")
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise BaselineV4BuildError("Request body must be a JSON object.")
        raw_graph_ids = body.get("graph_ids")
        if not isinstance(raw_graph_ids, list) or not raw_graph_ids:
            raise BaselineV4BuildError("Select at least one graph.")
        registry = _read_registry()
        graph_ids = list(dict.fromkeys(str(value).strip() for value in raw_graph_ids if str(value).strip()))
        if not graph_ids:
            raise BaselineV4BuildError("Select at least one valid graph.")
        if len(graph_ids) > len(registry):
            raise BaselineV4BuildError("The request contains more graphs than the V4 registry.")
        unknown = [graph_id for graph_id in graph_ids if graph_id not in registry]
        if unknown:
            raise BaselineV4BuildError("Unknown V4 graph ID(s): " + ", ".join(unknown))
        raw_min_points = body.get("min_points", 1000)
        if isinstance(raw_min_points, bool):
            raise BaselineV4BuildError("min_points must be an integer.")
        min_points = int(raw_min_points)
        if min_points < 100 or min_points > 10_000_000:
            raise BaselineV4BuildError("min_points is outside the allowed range.")
        job = _start_build_job(graph_ids, min_points)
    except (BaselineV4BuildError, ValueError, UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
        return True

    # Do not let the CPU-heavy builder compete with the request that must
    # return the job ID. Flush the HTTP 202 first; only then start calculation.
    handler.send_json(202, {
        "ok": True,
        "job": job,
        "message": "Formula V4 build accepted. Poll the build-job endpoint for progress and results.",
    })
    try:
        writer = getattr(handler, "wfile", None)
        flush = getattr(writer, "flush", None)
        if callable(flush):
            flush()
    finally:
        _launch_build_worker(job["job_id"])
    return True
