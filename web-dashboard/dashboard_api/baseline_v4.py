"""Initial Formula V4 baseline builder. This module only builds versioned baseline artifacts."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import statistics
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import parse_qs

from .baseline_v4_common import median_per_key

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
HISTORY_DAYS = 42
MIN_SLOT_DAYS = 8
MIN_DAY_SLOT_COVERAGE = 360
MIN_DAILY_LEVEL_DAYS = 28


class BaselineV4BuildError(RuntimeError):
    pass


def _read_registry():
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return {g["graph_id"]: g for g in data.get("graphs", [])}


def _read_points(graph_id: str):
    graph = _read_registry().get(graph_id)
    if not graph:
        raise BaselineV4BuildError("Unknown V4 graph.")
    base = ROOT / "data" / "graphs" / graph_id
    dbs = [
        base / "cold" / f"{graph_id}_cold.sqlite",
        base / "hot" / f"{graph_id}_hot.sqlite",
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
    # Seasonal and seed construction only use the latest 42-day window.
    # Read a one-day margin for local-day boundaries, not the lifetime Cold DB.
    read_cutoff = store_last_ts - (HISTORY_DAYS + 1) * 86_400_000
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
                except sqlite3.Error:
                    pass
                for ts, value, collected, lag, grid, query_hash in conn.execute(
                    "SELECT timestamp_ms,value,collected_at_utc,source_lag_seconds,grid_status,query_hash "
                    "FROM raw_points WHERE timestamp_ms >= ? ORDER BY timestamp_ms",
                    (read_cutoff,),
                ):
                    ts = int(ts)
                    row = (float(value), collected, lag, str(grid or "unknown"), str(query_hash or ""))
                    if ts in rows and rows[ts][0] != row[0]:
                        conflicted.add(ts)
                    else:
                        rows.setdefault(ts, row)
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
    first_ts = int(graph.get("_store_first_timestamp_ms") or timestamps[0])
    last_ts = int(graph.get("_store_last_timestamp_ms") or timestamps[-1])
    span_days = (last_ts - first_ts) / 86_400_000
    cutoff = last_ts - HISTORY_DAYS * 86_400_000
    history = [p for p in points if p[0] >= cutoff]
    history_span_days = (history[-1][0] - history[0][0]) / 86_400_000 if len(history) > 1 else 0.0
    excluded_quality = {
        # off_grid/out_of_order/duplicate were legacy ingestion labels, not
        # proof that the canonical source observation is invalid. V4 preserves
        # raw timestamps and deduplicates by timestamp; these labels must not
        # discard valid source values.
        "invalid", "conflict", "stale", "future_timestamp", "collector_error", "interpolated",
    }
    valid = [
        p for p in history
        if math.isfinite(p[1]) and p[1] >= 0
        and str(p[4] or "unknown").casefold() not in excluded_quality
    ]
    if not valid:
        raise BaselineV4BuildError("No valid raw source observations were found.")

    # Semantics are deliberately unknown until verified from source metadata.
    # Therefore the initial artifact preserves raw scale and does not apply log1p.
    # Collapse each clock-time slot to one robust value per local date.
    # Estimate and remove each day's level before learning the shared intraday
    # shape, so persistent daily level changes are left to Near/Middle/Reference.
    slot_day_values = defaultdict(lambda: defaultdict(list))
    for ts, value, _collected, _lag, grid, _query_hash in valid:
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
    global_level = _median(list(daily_levels.values()))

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

    # Initialize Near/Middle from recent observations against prior local days.
    seasonal_residuals = []
    for ts, value, _collected, _lag, _grid, _query_hash in valid[-30:]:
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
    history_negative_count = sum(1 for point in history if math.isfinite(point[1]) and point[1] < 0)
    history_quality_excluded_count = sum(
        1 for point in history
        if str(point[4] or "unknown").casefold() in excluded_quality
    )
    lags = [float(p[3]) for p in valid if p[3] is not None and math.isfinite(float(p[3]))]
    values = [p[1] for p in valid]
    # Robust initial level estimates are descriptive state seeds, not live updates.
    global_center = _median(values)
    global_mad = _mad(values)
    median_interval = _median([
        (valid[i][0] - valid[i - 1][0]) / 1000
        for i in range(1, len(valid))
        if valid[i][0] > valid[i - 1][0]
    ])
    readiness_reasons = []
    if history_span_days < 28:
        readiness_reasons.append("Less than 28 days of usable-window source history; full calibration cannot be established.")
    if len(daily_levels) < MIN_DAILY_LEVEL_DAYS:
        readiness_reasons.append("Fewer than 28 adequately covered local days are available for daily-level separation.")
    if valid_ratio < 0.80:
        readiness_reasons.append("Valid source observations are below 80% of the available raw history window.")
    if coverage < 0.80:
        readiness_reasons.append("Seasonal slot coverage is below 80%.")
    if len(slot_profile) == 0:
        readiness_reasons.append("No seasonal slots meet the minimum sample support.")
    if median_interval is None or median_interval <= 0:
        readiness_reasons.append("Unable to infer a positive source cadence from timestamps.")
    status = "READY_FOR_REPLAY_CALIBRATION" if not readiness_reasons else "DEGRADED"
    artifact_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    artifact = {
        "schema_version": 1,
        "formula": "formula-v4-initial",
        "formula_version": "2.0",
        "artifact_id": artifact_id,
        "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "graph_id": graph_id,
        "series_id": graph["series_id"],
        "display_name": graph["display_name"],
        "source": {
            "storage": "collector_v4_hot_cold_sqlite",
            "query_hashes": (graph.get("_read_quality") or {}).get("query_hashes", []),
            "registry_hash": hashlib.sha256(REGISTRY.read_bytes()).hexdigest(),
            "builder_engine_version": "formula-v4-builder-slot-median-v2",
            "snapshot_hash": hashlib.sha256("".join(
                f"{p[0]}|{p[1]:.17g}|{p[5]}\n" for p in points
            ).encode("utf-8")).hexdigest(),
            "first_timestamp_ms": first_ts,
            "last_timestamp_ms": last_ts,
            "history_window_start_ms": cutoff,
            "history_window_end_ms": last_ts,
            "read_window_start_ms": int(timestamps[0]),
            "read_window_end_ms": int(timestamps[-1]),
            "history_days_available": round(span_days, 3),
            "history_days_used": round(history_span_days, 3),
            "raw_point_count": int(read_quality.get("all_store_raw_point_count") or len(points)),
            "valid_point_count": len(valid),
            "invalid_or_excluded_count": gaps,
            "valid_ratio": round(valid_ratio, 6),
            "median_interval_seconds": median_interval,
            "timestamp_alignment": "none",
            "slot_ms": SLOT_MS,
            "median_source_lag_seconds": _median(lags),
            "quality_breakdown": {
                "history_raw_points": history_raw_count,
                "history_valid_points": len(valid),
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
            "method": "daily_level_removed_same_clock_time_slot_median",
            "history_days": HISTORY_DAYS,
            "daily_level_method": "median_of_daily_slot_medians",
            "daily_level_minimum_slots": MIN_DAY_SLOT_COVERAGE,
            "daily_level_days_used": len(daily_levels),
            "daily_level_anchor_raw": global_level,
            "neighbor_slots": 3,
            "weekday_weighting": False,
            "calendar_weighting": False,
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
            "global_level_median_raw": global_center,
            "daily_level_anchor_raw": global_level,
            "global_mad_raw": global_mad,
        },
        "calibration": {
            "target_days": 28,
            "status": "PENDING_CAUSAL_REPLAY",
            "note": "Initial construction does not calibrate on in-sample residuals. Run causal replay before READY calibration.",
            "bias": None, "sigma_mad": None, "effective_sample_size": None,
        },
        "quality": {
            "status": status,
            "reasons": readiness_reasons,
            "slot_coverage": round(coverage, 6),
            "valid_ratio": round(valid_ratio, 6),
            "supported_slots": len(supported),
            "median_slot_samples": _median(supported),
        },
        "diagnostics": {
            "compute_seconds": round(time.perf_counter() - started, 4),
            "raw_value_min": min(values),
            "raw_value_max": max(values),
            "raw_value_median": global_center,
            "raw_value_mad": global_mad,
        },
    }
    out_dir = OUTPUT / graph_id / "versions" / artifact_id
    out_dir.mkdir(parents=True, exist_ok=False)
    tmp = out_dir / "artifact.json.tmp"
    tmp.write_text(json.dumps(artifact, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(out_dir / "artifact.json")
    pointer = OUTPUT / graph_id / "latest.json"
    pointer_tmp = pointer.with_suffix(".json.tmp")
    pointer_tmp.write_text(json.dumps({"artifact_id": artifact_id, "status": status}, indent=2), encoding="utf-8")
    pointer_tmp.replace(pointer)
    return {
        "graph_id": graph_id, "artifact_id": artifact_id, "status": status,
        "quality": artifact["quality"], "source": artifact["source"],
        "seasonal": {k: v for k, v in artifact["seasonal"].items() if k != "slots"},
        "calibration": artifact["calibration"], "diagnostics": artifact["diagnostics"],
    }


def handle_get(handler, path, parsed):
    if path == "/api/baseline-v4/info":
        registry = _read_registry()
        handler.send_json(200, {"graphs": [
            {"graph_id": k, "display_name": v["display_name"], "series_id": v["series_id"]}
            for k, v in registry.items()
        ], "formula_version": "2.0", "history_days": HISTORY_DAYS, "minimum_slot_support_days": MIN_SLOT_DAYS})
        return True
    if path == "/api/baseline-v4/runs":
        graph_id = (parse_qs(parsed.query).get("graph_id") or [""])[0]
        folder = OUTPUT / graph_id / "versions"
        runs = []
        if graph_id in _read_registry() and folder.is_dir():
            for item in sorted(folder.iterdir(), reverse=True):
                f = item / "artifact.json"
                if f.is_file():
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                        runs.append({"artifact_id": item.name, "created_at_utc": data.get("created_at_utc"), "status": data.get("quality", {}).get("status"), "quality": data.get("quality"), "source": data.get("source")})
                    except (OSError, ValueError):
                        continue
        handler.send_json(200, {"runs": runs[:30]})
        return True
    return False


def handle_post(handler, path, parsed):
    if path != "/api/baseline-v4/build":
        return False
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > 16_384:
            raise BaselineV4BuildError("Invalid request size.")
        body = json.loads(handler.rfile.read(length).decode("utf-8"))
        graph_ids = body.get("graph_ids")
        if not isinstance(graph_ids, list) or not graph_ids:
            raise BaselineV4BuildError("Select at least one graph.")
        min_points = int(body.get("min_points", 1000))
        if min_points < 100 or min_points > 10_000_000:
            raise BaselineV4BuildError("min_points is outside the allowed range.")
        results, errors = [], []
        for graph_id in dict.fromkeys(str(x) for x in graph_ids):
            try:
                results.append(build_one(graph_id, min_points=min_points))
            except Exception as exc:
                errors.append({"graph_id": graph_id, "error": str(exc)})
        status = 200 if results else 422
        handler.send_json(status, {"ok": bool(results) and not errors, "results": results, "errors": errors, "error": "; ".join("{}: {}".format(x.get("graph_id"), x.get("error")) for x in errors) if errors else None})
    except (BaselineV4BuildError, ValueError, json.JSONDecodeError, OSError) as exc:
        handler.send_json(400, {"ok": False, "error": str(exc)})
    return True
