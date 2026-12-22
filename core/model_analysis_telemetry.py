"""Compact, privacy-safe telemetry for later Formula V4/Baseline analysis.

Writes JSON Lines to data/logs/model_analysis.jsonl. The log contains:
- one-time 91-day raw source snapshots per series,
- incremental source changes,
- point-in-time model outputs,
- five-minute model/collector snapshots,
- important state transitions and Baseline workflow events.

This module is deliberately fail-open: telemetry failures never stop collection,
model evaluation, or the dashboard.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import math
import os
import platform
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 2
SNAPSHOT_INTERVAL_SECONDS = 300
SOURCE_DELTA_INTERVAL_SECONDS = 300
SOURCE_HASH_RETENTION_MS = 8 * 24 * 60 * 60 * 1000
MAX_LOG_BYTES = 16 * 1024 * 1024
BACKUP_COUNT = 3
HISTORY_CHUNK_ROWS = 500

_instances: dict[str, "ModelAnalysisTelemetry"] = {}
_instances_lock = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe(value: Any, depth: int = 0) -> Any:
    """Convert runtime values to strict JSON without leaking arbitrary objects."""
    if depth > 8:
        return str(value)[:500]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        redacted = re.sub(
            r"(?i)(password|token|api[_-]?key|authorization)(\s*[=:]\s*)([^&\s,;]+)",
            r"\1\2[REDACTED]",
            value,
        )
        return redacted[:2000]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {
            str(k): _safe(v, depth + 1)
            for k, v in value.items()
            if not any(
                marker in str(k).casefold()
                for marker in ("password", "token", "secret", "authorization", "api_key", "apikey")
            )
        }
    if isinstance(value, (list, tuple, set)):
        return [_safe(v, depth + 1) for v in value]
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _safe(item(), depth + 1)
        except Exception:
            pass
    return str(value)[:500]


def _point_hash(row: dict[str, Any]) -> str:
    payload = [
        int(row.get("timestamp_ms") or 0),
        row.get("value"),
        row.get("value_raw"),
        str(row.get("source_quality") or row.get("grid_status") or ""),
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()[:20]


def _source_row_array(row: dict[str, Any]) -> list[Any]:
    """Compact stable row layout for raw source history chunks."""
    return [
        int(row.get("timestamp_ms") or 0),
        int(row.get("baseline_slot_timestamp_ms") or row.get("timestamp_ms") or 0),
        _safe(row.get("baseline_slot_offset_ms")),
        _safe(row.get("value")),
        _safe(row.get("value_raw")),
        str(row.get("source_quality") or row.get("grid_status") or "unknown"),
        _safe(row.get("source_lag_seconds")),
        _safe(row.get("collected_at_utc")),
        str(row.get("query_hash") or ""),
    ]


def _raw_source_row_array(row: dict[str, Any]) -> list[Any]:
    timestamp_ms = int(row.get("timestamp_ms") or 0)
    baseline_slot_ms = ((timestamp_ms - 60_000) // 120_000) * 120_000 + 60_000 if timestamp_ms > 0 else 0
    return [
        str(row.get("source_store") or "unknown"),
        _safe(row.get("row_id")),
        timestamp_ms,
        baseline_slot_ms,
        timestamp_ms - baseline_slot_ms if timestamp_ms > 0 else None,
        _safe(row.get("value")),
        _safe(row.get("value_raw")),
        str(row.get("grid_status") or "unknown"),
        bool(row.get("conflict_marker")),
        _safe(row.get("source_lag_seconds")),
        _safe(row.get("collected_at_utc")),
        str(row.get("query_hash") or ""),
    ]


def _raw_source_day_digests(rows: list[dict[str, Any]]) -> dict[str, str]:
    by_day: dict[str, list[tuple[Any, ...]]] = {}
    for row in rows:
        ts = int(row.get("timestamp_ms") or 0)
        if ts <= 0:
            continue
        day = datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append((
            str(row.get("source_store") or "unknown"),
            int(row.get("row_id") or 0),
            ts,
            _finite_number(row.get("value")),
            _finite_number(row.get("value_raw")),
            str(row.get("grid_status") or "unknown"),
            bool(row.get("conflict_marker")),
            _finite_number(row.get("source_lag_seconds")),
            str(row.get("query_hash") or ""),
        ))
    result = {}
    for day, day_rows in by_day.items():
        digest = hashlib.sha256()
        for item in sorted(day_rows, key=lambda value: (value[0], value[2], value[1])):
            digest.update(json.dumps(item, separators=(",", ":"), default=str).encode("utf-8"))
            digest.update(b"\n")
        result[day] = digest.hexdigest()
    return result


def _raw_source_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    from collections import Counter, defaultdict
    import numpy as np

    by_quality: dict[str, list[float]] = defaultdict(list)
    by_store: dict[str, list[float]] = defaultdict(list)
    lags, timestamps = [], []
    conflict_count = 0
    for row in rows:
        quality = str(row.get("grid_status") or "unknown")
        store = str(row.get("source_store") or "unknown")
        value = _finite_number(row.get("value"))
        if value is not None:
            by_quality[quality].append(value)
            by_store[store].append(value)
        lag = _finite_number(row.get("source_lag_seconds"))
        if lag is not None:
            lags.append(lag)
        ts = int(row.get("timestamp_ms") or 0)
        if ts > 0:
            timestamps.append(ts)
        conflict_count += int(bool(row.get("conflict_marker")))
    timestamp_counts = Counter(timestamps)
    return {
        "raw_row_count": len(rows),
        "rows_by_store": dict(Counter(str(row.get("source_store") or "unknown") for row in rows)),
        "rows_by_quality": dict(Counter(str(row.get("grid_status") or "unknown") for row in rows)),
        "per_quality_value_statistics": {
            key: _stats(values) for key, values in by_quality.items()
        },
        "per_store_value_statistics": {
            key: _stats(values) for key, values in by_store.items()
        },
        "source_lag_seconds": _stats(lags),
        "unique_timestamps": len(timestamp_counts),
        "duplicate_timestamp_rows": int(sum(count - 1 for count in timestamp_counts.values() if count > 1)),
        "timestamps_with_multiple_store_rows": int(sum(1 for count in timestamp_counts.values() if count > 1)),
        "conflict_marker_rows": conflict_count,
        "negative_or_nonfinite_values": sum(
            1 for row in rows
            if _finite_number(row.get("value")) is None or float(row.get("value")) < 0
        ),
        "off_grid_offset_ms": _stats([
            float(
                int(row.get("timestamp_ms") or 0)
                - (((int(row.get("timestamp_ms") or 0) - 60_000) // 120_000) * 120_000 + 60_000)
            )
            for row in rows if int(row.get("timestamp_ms") or 0) > 0
        ]),
    }


_SOURCE_AUDIT_FIELDS = (
    "graph_id", "series_id", "data_version_id", "rows_sha256",
    "rows_read_by_database", "rows_in_union", "rows_included",
    "rows_included_by_quality", "rows_excluded_by_reason",
    "duplicate_hot_cold_rows", "cross_store_value_mismatches",
    "conflict_timestamps", "source_timestamp_min_ms", "source_timestamp_max_ms",
    "expected_two_minute_slots", "observed_two_minute_slots", "slot_coverage_ratio",
    "requested_window_expected_two_minute_slots",
    "requested_window_observed_two_minute_slots",
    "requested_window_missing_two_minute_slots",
    "requested_window_slot_coverage_ratio", "source_cadence",
    "ingest_lag_seconds_at_collection", "timestamp_offset_ms", "collection_health",
)


_DIAGNOSTIC_FIELDS = (
    "algorithm_version", "algorithm_revision", "artifact_schema_version",
    "formula_config_sha256", "history_context_days", "history_context_start_ms",
    "history_context_end_ms", "historical_context_rows", "collector_v4_rows",
    "model_input_rows", "latest_input_timestamp_ms", "calculation_mode",
    "cache_hit", "cache_preflight_hit", "checkpoint_hit",
    "incremental_recomputed_points", "checkpoint_reused_points",
    "checkpoint_seed_source", "baseline_artifact_seeded",
    "ready_points", "matched_points", "requested_points",
    "matched_coverage_ratio", "ready_coverage_ratio",
    "ready_coverage_of_matched_ratio", "source_feed_status",
    "source_feed_age_seconds", "source_feed_limit_seconds",
    "requested_view_feed_scope", "reference_count", "reference_week_count",
    "reference_median", "reference_sigma", "adaptation_scale",
    "effective_level_parameters", "level_sample_count",
    "current_level_samples", "level_last_update_timestamp_ms",
    "level_staleness_ms", "max_level_staleness_ms",
    "level_rate_limited_share_24h", "level_rate_limited_fraction_24h",
    "level_winsorized_share_24h", "seasonal_reference_score",
    "seasonal_reference_break", "seasonal_reference_freeze_active",
    "calibration_source", "calibration_effective_n",
    "calibration_sample_count", "calibration_primary_count",
    "calibration_secondary_count", "calibration_q025", "calibration_q10",
    "calibration_q25", "calibration_q75", "calibration_q90",
    "calibration_q975", "calibration_coverage95_14d",
    "calibration_coverage_sample_count_14d", "band_volatility_multiplier",
    "short_volatility_scale", "band_volatility_reference_scale",
    "paired_live_build_lock_wait_seconds", "reference_compute_seconds",
    "source_data_version_id", "collector_v4_revision_token",
    "active_core_baseline", "active_core_baseline_store",
    "historical_context_source", "historical_context_artifact",
    "source_storage_summary", "checkpoint_rebuild_reason",
    "checkpoint_revision", "source_revision_rebuild",
    "minimum_global_calibration_samples",
    "calibration_quantiles_computed_from_timestamp_ms",
    "calibration_quantile_coverage_lookback_ms",
    "reference_window_start_ms", "reference_window_end_ms",
    "reference_candidate_count", "reference_excluded_count",
    "level_window_start_ms", "level_window_end_ms",
    "level_candidate_count", "level_excluded_count",
    "level_winsorization_passes", "level_winsor_radius_floor_log",
    "level_rate_limit_max_step_log", "level_abs_cap_log",
    "calibration_window_start_ms", "calibration_window_end_ms",
    "calibration_error_count", "calibration_error_effective_n",
    "calibration_fallback_reason", "calibration_hierarchy_level",
    "calibration_weighting_method", "calibration_temporal_decay",
    "band_width_floor_log", "band_width_cap_log",
    "volatility_window_samples", "volatility_quantile",
    "seasonal_reference_timezone", "seasonal_reference_slot",
    "seasonal_reference_weekdays", "seasonal_reference_sample_timestamps",
    "source_data_revision", "checkpoint_source_revision",
    "model_rebuild_reason", "model_input_sha256",
)


_POINT_FIELDS = (
    "timestamp_ms", "expected", "lower_50", "upper_50", "lower_80", "upper_80",
    "lower_95", "upper_95", "s95", "base", "level", "level_applied",
    "seasonal_base_source", "active_baseline_sample_count", "sigma",
    "reference_sigma", "adaptation_scale", "level_absolute_cap_log", "residual",
    "clean_residual", "expected_log1p", "value_log1p", "forecast_error",
    "short_volatility_scale", "band_volatility_reference_scale",
    "band_volatility_multiplier", "seasonal_reference_score",
    "calibration_q025", "calibration_q10", "calibration_q25",
    "calibration_q75", "calibration_q90", "calibration_q975",
    "calibration_effective_n", "reference_count", "reference_week_count",
    "level_sample_count", "last_level_update_timestamp_ms", "level_staleness_ms",
    "calibration_sample_count", "calibration_primary_count",
    "calibration_secondary_count", "excursion_count", "excursion_duration_ms",
    "warning_start_ms", "confidence_score", "data_quality_score",
    "calibration_quality_score", "calibration_coverage95_14d",
    "calibration_coverage_sample_count_14d", "band_efficiency_score",
    "model_stability_score", "level_rate_limited_fraction_24h",
    "benchmark_last_week", "status", "anomaly_status", "anomaly_direction",
    "calibration_source", "confidence", "data_quality_status",
    "timestamp_gap_ms", "flatline_duration_ms", "level_winsorized",
    "level_rate_limited", "seasonal_reference_break",
    "baseline_slot_timestamp_ms", "value", "value_raw",
    "reference_median", "reference_mad", "reference_sigma",
    "level_target", "level_delta", "level_raw", "level_clipped",
    "level_rate_limit_applied", "level_winsorization_radius",
    "calibration_q005", "calibration_q995", "calibration_source_count",
    "band_width_50", "band_width_80", "band_width_95",
    "band_lower_tail_width", "band_upper_tail_width",
    "residual_z", "residual_abs", "log_residual",
    "seasonal_reference_deviation", "source_lag_seconds",
    "source_quality", "baseline_slot_offset_ms",
    "active_baseline_log1p", "active_baseline_sigma_log",
    "active_baseline_count", "active_baseline_ready",
    "local_trend", "detrended_residual", "prior_level",
    "first_winsorized", "preliminary_level", "level_candidate",
    "level_is_fresh", "forecast_error_valid", "calibration_inlier",
    "has_reference", "has_level", "calibrated", "outside_95",
    "alert_outside_95", "anomaly_evidence",
    "seasonal_reference_freeze_active", "seasonal_reference_freeze_release_count",
    "calibration_evaluated_14d", "calibration_hits_14d",
    "flatline_start_ms", "flatline_transitions", "critical_score_streak",
    "anomaly_streak",
)




RESEARCH_PROFILE_VERSION = 2
FULL_SOURCE_AUDIT_INTERVAL_SECONDS = 6 * 60 * 60
RECENT_PROFILE_INTERVAL_SECONDS = 6 * 60 * 60
CROSS_SERIES_PROFILE_INTERVAL_SECONDS = 6 * 60 * 60
SOURCE_DELTA_LOOKBACK_MS = 7 * 24 * 60 * 60 * 1000
ANALYSIS_TIMEZONE = "Asia/Tehran"


def _finite_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _stats(values: list[float] | Any) -> dict[str, Any]:
    """Descriptive and robust statistics; no model decisions are made here."""
    try:
        import numpy as np
        arr = np.asarray(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if arr.size == 0:
            return {"count": 0}
        q = np.quantile(arr, [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99])
        median = float(q[4])
        mad = float(np.median(np.abs(arr - median)))
        mean = float(np.mean(arr))
        std = float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0
        centered = arr - mean
        m2 = float(np.mean(centered ** 2))
        m3 = float(np.mean(centered ** 3))
        m4 = float(np.mean(centered ** 4))
        skew = m3 / (m2 ** 1.5) if m2 > 0 else 0.0
        kurtosis = m4 / (m2 ** 2) - 3.0 if m2 > 0 else 0.0
        hist, _ = np.histogram(arr, bins=min(64, max(8, int(math.sqrt(arr.size)))))
        probs = hist[hist > 0] / max(1, int(hist.sum()))
        entropy = float(-np.sum(probs * np.log2(probs))) if probs.size else 0.0
        return {
            "count": int(arr.size),
            "min": float(np.min(arr)),
            "max": float(np.max(arr)),
            "mean": mean,
            "std": std,
            "variance": float(np.var(arr)),
            "coefficient_of_variation": float(std / abs(mean)) if mean else None,
            "skewness": float(skew),
            "excess_kurtosis": float(kurtosis),
            "entropy_bits_histogram": entropy,
            "median": median,
            "mad": mad,
            "robust_sigma_1_4826_mad": float(1.4826 * mad),
            "q01": float(q[0]), "q05": float(q[1]), "q10": float(q[2]),
            "q25": float(q[3]), "q50": median, "q75": float(q[5]),
            "q90": float(q[6]), "q95": float(q[7]), "q99": float(q[8]),
            "zero_ratio": float(np.mean(arr == 0)),
            "positive_ratio": float(np.mean(arr > 0)),
            "negative_ratio": float(np.mean(arr < 0)),
            "unique_ratio": float(np.unique(arr).size / arr.size),
        }
    except Exception as exc:
        return {"count": 0, "statistics_error": f"{type(exc).__name__}: {exc}"[:300]}


def _pearson(left: list[float] | Any, right: list[float] | Any) -> float | None:
    try:
        import numpy as np
        a = np.asarray(left, dtype=float)
        b = np.asarray(right, dtype=float)
        mask = np.isfinite(a) & np.isfinite(b)
        a, b = a[mask], b[mask]
        if a.size < 8 or float(np.std(a)) <= 0 or float(np.std(b)) <= 0:
            return None
        return float(np.corrcoef(a, b)[0, 1])
    except Exception:
        return None


def _slot_value_map(rows: list[dict[str, Any]]) -> dict[int, float]:
    import numpy as np
    grouped: dict[int, list[float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        value = _finite_number(row.get("value"))
        if value is None or value < 0:
            continue
        slot = row.get("baseline_slot_timestamp_ms")
        if slot is None:
            slot = int(row.get("timestamp_ms") or 0)
        try:
            slot = int(slot)
        except (TypeError, ValueError, OverflowError):
            continue
        if slot > 0:
            grouped.setdefault(slot, []).append(value)
    # Median aggregation is explicit and robust to multiple off-grid samples
    # mapping to one canonical 2-minute slot. Collision counts are recorded
    # separately by the source profile.
    return {
        slot: float(np.median(values)) if len(values) > 1 else float(values[0])
        for slot, values in grouped.items()
    }


def _source_day_digests(rows: list[dict[str, Any]]) -> dict[str, str]:
    by_day: dict[str, list[tuple[Any, ...]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts = int(row.get("timestamp_ms") or 0)
        if ts <= 0:
            continue
        day = datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m-%d")
        by_day.setdefault(day, []).append((
            ts, _finite_number(row.get("value")),
            _finite_number(row.get("value_raw")),
            str(row.get("source_quality") or row.get("grid_status") or "unknown"),
            _finite_number(row.get("source_lag_seconds")),
        ))
    output: dict[str, str] = {}
    for day, values in by_day.items():
        digest = hashlib.sha256()
        for value in sorted(values, key=lambda item: item[0]):
            digest.update(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8"))
            digest.update(b"\n")
        output[day] = digest.hexdigest()
    return output


def _source_research_profile(
    series_id: str,
    rows: list[dict[str, Any]],
    *,
    window_start_ms: int,
    window_end_ms: int,
    timezone_name: str = ANALYSIS_TIMEZONE,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build descriptive research features from accepted raw observations.

    It deliberately does not label anomalies or change model parameters.
    """
    import numpy as np
    from collections import Counter, defaultdict
    from zoneinfo import ZoneInfo

    ordered = sorted(
        (row for row in rows if isinstance(row, dict) and int(row.get("timestamp_ms") or 0) > 0),
        key=lambda row: int(row["timestamp_ms"]),
    )
    values = [_finite_number(row.get("value")) for row in ordered]
    valid = [(row, value) for row, value in zip(ordered, values) if value is not None and value >= 0]
    accepted_rows = [item[0] for item in valid]
    accepted_values = [float(item[1]) for item in valid]
    profile: dict[str, Any] = {
        "profile_version": RESEARCH_PROFILE_VERSION,
        "series_id": series_id,
        "timezone": timezone_name,
        "window_start_ms": int(window_start_ms),
        "window_end_ms": int(window_end_ms),
        "rows_seen": len(ordered),
        "valid_nonnegative_rows": len(accepted_rows),
        "source_quality_counts": dict(Counter(
            str(row.get("source_quality") or row.get("grid_status") or "unknown")
            for row in ordered
        )),
        "value": _stats(accepted_values),
    }
    raw_values = [_finite_number(row.get("value_raw")) for row in accepted_rows]
    profile["value_raw"] = _stats([value for value in raw_values if value is not None])

    timestamps = [int(row["timestamp_ms"]) for row in accepted_rows]
    slots = [
        int(row.get("baseline_slot_timestamp_ms") or row["timestamp_ms"])
        for row in accepted_rows
    ]
    if timestamps:
        slot_diffs = np.diff(np.asarray(sorted(set(slots)), dtype=np.int64))
        cadence_seconds = slot_diffs / 1000.0
        expected_slots = int((max(slots) - min(slots)) // 120_000 + 1)
        observed_slots = len(set(slots))
        missing_slots = max(0, expected_slots - observed_slots)
        gap_slots = np.maximum(0, np.rint(cadence_seconds / 120.0).astype(int) - 1)
        slot_multiplicity = Counter(slots)
        profile["time_axis"] = {
            "source_rows_colliding_in_same_model_slot": int(sum(
                count - 1 for count in slot_multiplicity.values() if count > 1
            )),
            "model_slots_with_multiple_source_rows": int(sum(
                1 for count in slot_multiplicity.values() if count > 1
            )),
            "first_timestamp_ms": min(timestamps),
            "last_timestamp_ms": max(timestamps),
            "span_days": (max(timestamps) - min(timestamps)) / 86_400_000.0,
            "expected_2m_slots": expected_slots,
            "observed_unique_slots": observed_slots,
            "missing_2m_slots_estimate": missing_slots,
            "slot_coverage_ratio": float(observed_slots / expected_slots) if expected_slots else None,
            "cadence_seconds": _stats(cadence_seconds.tolist()),
            "missing_slots_between_observations": _stats(gap_slots.tolist()),
            "longest_gap_minutes": float(np.max(gap_slots) * 2.0) if gap_slots.size else 0.0,
            "timestamp_phase_offset_ms": _stats([
                float(int(row.get("baseline_slot_offset_ms") or 0))
                for row in accepted_rows
            ]),
        }
    else:
        profile["time_axis"] = {"expected_2m_slots": 0, "observed_unique_slots": 0}

    lags = []
    lag_values = []
    for row in accepted_rows:
        lag = _finite_number(row.get("source_lag_seconds"))
        if lag is not None:
            lag_values.append(lag)
    profile["ingestion_lag_seconds"] = _stats(lag_values)

    if len(accepted_values) >= 2:
        value_arr = np.asarray(accepted_values, dtype=float)
        diff = np.diff(value_arr)
        log_values = np.log1p(np.maximum(value_arr, 0))
        log_diff = np.diff(log_values)
        profile["first_difference"] = _stats(diff.tolist())
        profile["absolute_first_difference"] = _stats(np.abs(diff).tolist())
        profile["log1p_first_difference"] = _stats(log_diff.tolist())
        elapsed_hours = np.diff(np.asarray(timestamps, dtype=float)) / 3_600_000.0
        valid_elapsed = elapsed_hours > 0
        profile["change_rate_per_hour"] = _stats(
            (diff[valid_elapsed] / elapsed_hours[valid_elapsed]).tolist()
        )
        profile["log_change_rate_per_hour"] = _stats(
            (log_diff[valid_elapsed] / elapsed_hours[valid_elapsed]).tolist()
        )
        if value_arr.size > 2:
            profile["second_difference"] = _stats(np.diff(value_arr, n=2).tolist())
        same_value = 0
        longest_same = 0
        current_same = 0
        for left, right in zip(value_arr[:-1], value_arr[1:]):
            if left == right:
                same_value += 1
                current_same += 1
                longest_same = max(longest_same, current_same)
            else:
                current_same = 0
        profile["flatline"] = {
            "adjacent_equal_pairs": int(same_value),
            "adjacent_equal_pair_ratio": float(same_value / max(1, value_arr.size - 1)),
            "longest_equal_transition_run": int(longest_same),
        }
        profile["change_magnitude"] = {
            "absolute_change_q95": float(np.quantile(np.abs(diff), 0.95)),
            "absolute_change_q99": float(np.quantile(np.abs(diff), 0.99)),
            "absolute_change_max": float(np.max(np.abs(diff))),
            "positive_change_ratio": float(np.mean(diff > 0)),
            "negative_change_ratio": float(np.mean(diff < 0)),
            "unchanged_ratio": float(np.mean(diff == 0)),
        }
        x = np.arange(value_arr.size, dtype=float)
        x -= float(np.mean(x))
        denom = float(np.sum(x * x))
        elapsed_hours_all = (np.asarray(timestamps, dtype=float) - float(timestamps[0])) / 3_600_000.0
        elapsed_centered = elapsed_hours_all - float(np.mean(elapsed_hours_all))
        elapsed_denom = float(np.sum(elapsed_centered ** 2))
        profile["trend"] = {
            "linear_slope_value_per_observation": float(np.sum(x * (value_arr - np.mean(value_arr))) / denom) if denom else 0.0,
            "linear_slope_value_per_hour": float(np.sum(elapsed_centered * (value_arr - np.mean(value_arr))) / elapsed_denom) if elapsed_denom else 0.0,
            "first_value": float(value_arr[0]),
            "last_value": float(value_arr[-1]),
            "absolute_change": float(value_arr[-1] - value_arr[0]),
            "relative_change": float((value_arr[-1] - value_arr[0]) / max(abs(value_arr[0]), 1e-12)),
        }
    else:
        profile["first_difference"] = {"count": 0}
        profile["flatline"] = {"adjacent_equal_pairs": 0, "longest_equal_transition_run": 0}

    # Timestamp-aware autocorrelation: pair only observations exactly one or
    # more canonical 2-minute slots apart; never interpolate missing values.
    slot_map = _slot_value_map(accepted_rows)
    slot_keys = sorted(slot_map)
    slot_min = slot_keys[0] if slot_keys else 0
    slot_index_map = {int(round((slot - slot_min) / 120_000)): value for slot, value in slot_map.items()}
    acf: dict[str, Any] = {}
    for lag in (1, 2, 3, 6, 12, 30, 60, 180, 360, 720, 1440, 5040):
        left_values, right_values = [], []
        for index, value in slot_index_map.items():
            other = slot_index_map.get(index - lag)
            if other is not None:
                left_values.append(value)
                right_values.append(other)
        acf[str(lag * 2)] = {
            "lag_minutes": lag * 2,
            "pair_count": len(left_values),
            "pearson": _pearson(left_values, right_values),
        }
    profile["autocorrelation"] = acf

    # Windowed statistics are all anchored to the same latest source timestamp.
    latest = max(timestamps) if timestamps else int(window_end_ms)
    windows = {
        "15m": 15 * 60_000, "1h": 60 * 60_000, "6h": 6 * 60 * 60_000,
        "24h": 24 * 60 * 60_000, "7d": 7 * 86_400_000,
        "14d": 14 * 86_400_000, "28d": 28 * 86_400_000,
        "42d": 42 * 86_400_000, "91d": 91 * 86_400_000,
    }
    window_profiles = {}
    for label, width in windows.items():
        selected = [
            float(value) for row, value in valid
            if int(row["timestamp_ms"]) >= latest - width
        ]
        window_profiles[label] = _stats(selected)
    profile["rolling_windows"] = window_profiles

    try:
        tz = ZoneInfo(timezone_name)
    except Exception:
        tz = timezone.utc
        profile["timezone_fallback"] = "UTC"

    slot_groups: dict[int, list[float]] = defaultdict(list)
    weekday_hour_groups: dict[str, list[float]] = defaultdict(list)
    hour_groups: dict[str, list[float]] = defaultdict(list)
    weekday_groups: dict[str, list[float]] = defaultdict(list)
    for row, value in valid:
        local_dt = datetime.fromtimestamp(int(row["timestamp_ms"]) / 1000, timezone.utc).astimezone(tz)
        slot_in_week = (
            local_dt.weekday() * 720
            + local_dt.hour * 30
            + local_dt.minute // 2
        )
        slot_groups[slot_in_week].append(float(value))
        weekday_hour_groups[f"{local_dt.weekday()}:{local_dt.hour}"].append(float(value))
        hour_groups[str(local_dt.hour)].append(float(value))
        weekday_groups[str(local_dt.weekday())].append(float(value))

    def compact_groups(groups: dict[Any, list[float]], min_count: int = 1) -> list[dict[str, Any]]:
        output = []
        for key in sorted(groups, key=lambda item: str(item)):
            values_for_group = groups[key]
            if len(values_for_group) < min_count:
                continue
            stat = _stats(values_for_group)
            output.append({"group_key": key, **{
                field: stat.get(field) for field in ("count", "mean", "std", "median", "mad", "q10", "q25", "q75", "q90")
            }})
        return output

    temporal = {
        "slot_of_week_2m": compact_groups(slot_groups, min_count=3),
        "weekday_hour": compact_groups(weekday_hour_groups, min_count=2),
        "hour_of_day": compact_groups(hour_groups, min_count=2),
        "weekday": compact_groups(weekday_groups, min_count=2),
    }
    profile["temporal_profile_counts"] = {
        key: len(value) for key, value in temporal.items()
    }

    # Dispersion of counts over fixed wall-clock windows is useful for bursty
    # sessions and traffic; it is descriptive, not a threshold detector.
    burstiness = {}
    for label, width in (("10m", 10 * 60_000), ("30m", 30 * 60_000), ("1h", 60 * 60_000), ("6h", 6 * 60 * 60_000)):
        buckets: dict[int, int] = {}
        for ts in timestamps:
            bucket = ts // width
            buckets[bucket] = buckets.get(bucket, 0) + 1
        if buckets:
            first_bucket, last_bucket = min(buckets), max(buckets)
            counts = [buckets.get(bucket, 0) for bucket in range(first_bucket, last_bucket + 1)]
        else:
            counts = []
        stat = _stats(counts)
        burstiness[label] = {
            "occupied_buckets": stat.get("count", 0),
            "mean_points_per_occupied_bucket": stat.get("mean"),
            "cv_points_per_occupied_bucket": stat.get("coefficient_of_variation"),
            "fano_factor": (
                float(stat.get("variance", 0) / stat.get("mean"))
                if stat.get("mean") not in (None, 0) else None
            ),
        }
    profile["sampling_burstiness"] = burstiness

    # Preserve the largest raw changes with timestamps for later incident review.
    jump_records = []
    if len(accepted_rows) >= 2:
        changes = []
        for left, right in zip(accepted_rows[:-1], accepted_rows[1:]):
            lv, rv = _finite_number(left.get("value")), _finite_number(right.get("value"))
            if lv is None or rv is None:
                continue
            changes.append((
                abs(rv - lv),
                int(right["timestamp_ms"]),
                lv,
                rv,
                int(right["timestamp_ms"]) - int(left["timestamp_ms"]),
            ))
        for magnitude, ts, before, after, elapsed in sorted(changes, reverse=True)[:50]:
            jump_records.append({
                "timestamp_ms": ts,
                "before": before,
                "after": after,
                "absolute_change": magnitude,
                "relative_change": (after - before) / max(abs(before), 1e-12),
                "elapsed_ms": elapsed,
            })
    profile["largest_changes_count"] = len(jump_records)
    profile["largest_changes"] = jump_records
    return profile, temporal


def _cross_series_research_profile(
    rows_by_series: dict[str, list[dict[str, Any]]],
    *,
    window_start_ms: int,
    window_end_ms: int,
) -> dict[str, Any]:
    import numpy as np
    traffic_id = "SHAD_RUBIKA_TRAFFIC"
    sessions_id = "SHAD_RUBIKA_SESSIONS"
    traffic = _slot_value_map(rows_by_series.get(traffic_id, []))
    sessions = _slot_value_map(rows_by_series.get(sessions_id, []))
    common = sorted(set(traffic) & set(sessions))
    result: dict[str, Any] = {
        "profile_version": RESEARCH_PROFILE_VERSION,
        "window_start_ms": int(window_start_ms),
        "window_end_ms": int(window_end_ms),
        "matched_slots": len(common),
        "traffic_points": len(traffic),
        "sessions_points": len(sessions),
    }
    if len(common) < 30:
        result["status"] = "INSUFFICIENT_OVERLAP"
        return result

    t = np.asarray([traffic[slot] for slot in common], dtype=float)
    s = np.asarray([sessions[slot] for slot in common], dtype=float)
    result["status"] = "READY"
    traffic_rank = np.argsort(np.argsort(t, kind="mergesort"), kind="mergesort").astype(float)
    sessions_rank = np.argsort(np.argsort(s, kind="mergesort"), kind="mergesort").astype(float)
    result["level_correlation"] = {
        "pearson_raw": _pearson(t, s),
        "pearson_log1p": _pearson(np.log1p(np.maximum(t, 0)), np.log1p(np.maximum(s, 0))),
        "spearman_rank_approx": _pearson(traffic_rank, sessions_rank),
        "traffic_stats": _stats(t.tolist()),
        "sessions_stats": _stats(s.tolist()),
    }
    dt = np.diff(t)
    ds = np.diff(s)
    result["change_correlation"] = {
        "pearson_raw_differences": _pearson(dt, ds),
        "pearson_log1p_differences": _pearson(
            np.diff(np.log1p(np.maximum(t, 0))).tolist(),
            np.diff(np.log1p(np.maximum(s, 0))).tolist(),
        ),
    }
    common_arr = np.asarray(common, dtype=np.int64)
    window_correlations = {}
    latest_slot = int(common_arr[-1])
    for label, width_ms in (
        ("1h", 60 * 60_000), ("6h", 6 * 60 * 60_000),
        ("24h", 24 * 60 * 60_000), ("7d", 7 * 86_400_000),
    ):
        mask = common_arr >= latest_slot - width_ms
        wt, ws = t[mask], s[mask]
        window_correlations[label] = {
            "matched_slots": int(np.sum(mask)),
            "pearson_raw": _pearson(wt, ws),
            "pearson_log1p": _pearson(
                np.log1p(np.maximum(wt, 0)),
                np.log1p(np.maximum(ws, 0)),
            ),
            "pearson_log1p_differences": _pearson(
                np.diff(np.log1p(np.maximum(wt, 0))),
                np.diff(np.log1p(np.maximum(ws, 0))),
            ) if len(wt) > 1 else None,
            "sessions_to_traffic_ratio": _stats([
                float(session / traffic_value)
                for session, traffic_value in zip(ws, wt) if traffic_value > 0
            ]),
        }
    result["rolling_window_correlations"] = window_correlations
    lag_results = []
    slot_to_index = {slot: index for index, slot in enumerate(common)}
    for lag in range(-30, 31):
        left, right = [], []
        for slot in common:
            other_slot = slot + lag * 120_000
            if other_slot in sessions and slot in traffic:
                left.append(traffic[slot])
                right.append(sessions[other_slot])
        if len(left) >= 30:
            lag_results.append({
                "lag_slots": lag,
                "lag_minutes": lag * 2,
                "pair_count": len(left),
                "pearson_log1p": _pearson(
                    np.log1p(np.maximum(left, 0)),
                    np.log1p(np.maximum(right, 0)),
                ),
            })
    result["cross_correlation_lags"] = lag_results
    finite_lags = [item for item in lag_results if item.get("pearson_log1p") is not None]
    result["strongest_absolute_lag"] = (
        max(finite_lags, key=lambda item: abs(item["pearson_log1p"]))
        if finite_lags else None
    )
    result["lag_convention"] = (
        "lag_minutes > 0 compares traffic(t) with sessions(t+lag), "
        "so sessions occur later; negative values mean traffic occurs later."
    )
    result["sessions_to_traffic_ratio"] = _stats([
        sessions[slot] / traffic[slot]
        for slot in common if traffic[slot] > 0
    ])
    return result


def _code_fingerprints(project_root: Path) -> dict[str, str]:
    files = (
        "src/formula_v4_incremental.py",
        "web-dashboard/dashboard_api/web_dashboard_live_formula_v3.py",
        "collector_v4/baseline_source.py",
        "collector_v4/collector.py",
        "scripts/replay_formula_v4.py",
    )
    output = {}
    for relative in files:
        path = Path(project_root) / relative
        try:
            output[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            output[relative] = "unavailable"
    return output


def _process_metrics() -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "pid": os.getpid(),
        "process_cpu_seconds": round(time.process_time(), 3),
        "thread_count": threading.active_count(),
    }
    try:
        import psutil  # optional; telemetry remains dependency-free without it
        process = psutil.Process(os.getpid())
        metrics["rss_mb"] = round(process.memory_info().rss / (1024 * 1024), 2)
        metrics["open_files"] = len(process.open_files())
        metrics["num_threads"] = process.num_threads()
        return metrics
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            process_handle = ctypes.windll.kernel32.GetCurrentProcess()
            ok = ctypes.windll.psapi.GetProcessMemoryInfo(
                process_handle, ctypes.byref(counters), counters.cb
            )
            if ok:
                metrics["rss_mb"] = round(counters.WorkingSetSize / (1024 * 1024), 2)
                metrics["peak_rss_mb"] = round(counters.PeakWorkingSetSize / (1024 * 1024), 2)
        except Exception:
            pass
    else:
        try:
            import resource
            usage = resource.getrusage(resource.RUSAGE_SELF)
            metrics["peak_rss_mb"] = round(float(usage.ru_maxrss) / 1024.0, 2)
        except Exception:
            pass
    return metrics


def _select(source: dict[str, Any], fields: Iterable[str]) -> dict[str, Any]:
    return {key: _safe(source.get(key)) for key in fields if key in source}


def _dependency_versions() -> dict[str, str]:
    from importlib import metadata
    versions = {}
    for package in ("numpy", "pandas", "pyarrow", "psutil", "pytest"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = "not-installed"
        except Exception:
            versions[package] = "unknown"
    return versions


def _config_fingerprints(project_root: Path) -> dict[str, str]:
    files = (
        "config/baseline.json",
        "config/baseline_creator.json",
        "config/collector.json",
        "config/core.json",
        "collector_v4/registry.json",
    )
    output = {}
    for relative in files:
        path = Path(project_root) / relative
        try:
            output[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            output[relative] = "unavailable"
    return output


class _CrossProcessFileLock:
    """Small cross-process lock used only while appending/rotating the JSONL file."""
    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        self.handle.seek(0, os.SEEK_END)
        if self.handle.tell() == 0:
            self.handle.write(b"0")
            self.handle.flush()
        self.handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.handle is not None:
            try:
                self.handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            finally:
                self.handle.close()
                self.handle = None


class ModelAnalysisTelemetry:
    def __init__(self, project_root: Path, *, compact: bool = True):
        self.compact = compact
        self.project_root = Path(project_root).resolve()
        self.log_dir = self.project_root / "data" / "logs"
        self.log_path = self.log_dir / "model_analysis.jsonl"
        self.state_path = self.log_dir / "model_analysis_state.json"
        self.lock_path = self.log_dir / "model_analysis.lock"
        self.index_path = self.log_dir / "model_analysis_index.sqlite"
        self.session_id = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._closed = False
        self._state = self._load_state()
        self._state.setdefault("schema_version", SCHEMA_VERSION)
        self._state.setdefault("history_snapshots", {})
        self._state.setdefault("source_hashes", {})
        self._state.setdefault("model_point_keys", {})
        self._state.setdefault("last_model_state", {})
        self._state.setdefault("last_snapshot_at", {})
        self._state.setdefault("last_source_delta_at", {})
        self._state.setdefault("last_collector_state", {})
        self._state.setdefault("config_hashes", {})
        self._initialize_point_index()
        self._state.setdefault("source_day_hashes", {})
        self._state.setdefault("raw_source_day_hashes", {})
        self._state.setdefault("raw_history_snapshots", {})
        self._state.setdefault("raw_source_hashes", {})
        self._state.setdefault("research_history_profiles", {})
        self._state.setdefault("last_full_source_audit", {})
        self._state.setdefault("last_research_profile", {})
        self._state.setdefault("last_cross_series_profile", 0.0)
        self._state.setdefault("model_point_fingerprints", {})
        self._write_record({
            "record_type": "session_start",
            "session_id": self.session_id,
            "project": self.project_root.name,
            "pid": os.getpid(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "log_schema_version": SCHEMA_VERSION,
            "snapshot_interval_seconds": SNAPSHOT_INTERVAL_SECONDS,
            "source_history_policy": (
                "compact history summaries; source corrections; model points; 6-hour research profiles"
                if self.compact else "full diagnostic history"
            ),
            "analysis_timezone": ANALYSIS_TIMEZONE,
            "research_profile_version": RESEARCH_PROFILE_VERSION,
            "code_fingerprints": _code_fingerprints(self.project_root),
            "runtime_config_fingerprints": _config_fingerprints(self.project_root),
            "dependency_versions": _dependency_versions(),
            "process_metrics": _process_metrics(),
        })
        atexit.register(self.close)

    def _initialize_point_index(self) -> None:
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.index_path, timeout=10.0)) as connection:
                connection.execute("PRAGMA busy_timeout=10000")
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS model_point_fingerprints(
                        series_id TEXT NOT NULL,
                        config_sha256 TEXT NOT NULL,
                        timestamp_ms INTEGER NOT NULL,
                        fingerprint TEXT NOT NULL,
                        revision INTEGER NOT NULL DEFAULT 1,
                        updated_at_utc TEXT NOT NULL,
                        PRIMARY KEY(series_id, config_sha256, timestamp_ms)
                    ) WITHOUT ROWID"""
                )
                connection.commit()
        except Exception:
            return

    def _load_state(self) -> dict[str, Any]:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save_state(self, keys: tuple[str, ...] = ()) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        # Collector, Dashboard and Baseline workers are separate processes.
        # Merge only the state maps changed by this process; otherwise a stale
        # in-memory copy from one process could overwrite another process's
        # newer deduplication cursor.
        with _CrossProcessFileLock(self.lock_path):
            disk_state = self._load_state()
            merged = dict(disk_state)
            merged.pop("model_point_keys", None)
            merged.pop("model_point_fingerprints", None)
            for key in keys:
                value = self._state.get(key)
                if isinstance(value, dict) and isinstance(merged.get(key), dict):
                    combined = dict(merged[key])
                    combined.update(value)
                    merged[key] = combined
                else:
                    merged[key] = value
            merged["schema_version"] = SCHEMA_VERSION
            temporary = self.state_path.with_suffix(f".{self.session_id[:8]}.tmp")
            temporary.write_text(
                json.dumps(_safe(merged), ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temporary, self.state_path)
            self._state = merged

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        try:
            if not self.log_path.exists() or self.log_path.stat().st_size + incoming_bytes <= MAX_LOG_BYTES:
                return
        except OSError:
            return
        oldest = self.log_path.with_name(self.log_path.name + f".{BACKUP_COUNT}")
        try:
            oldest.unlink(missing_ok=True)
        except OSError:
            pass
        for index in range(BACKUP_COUNT - 1, 0, -1):
            source = self.log_path.with_name(self.log_path.name + f".{index}")
            target = self.log_path.with_name(self.log_path.name + f".{index + 1}")
            try:
                if source.exists():
                    os.replace(source, target)
            except OSError:
                pass
        try:
            if self.log_path.exists():
                os.replace(self.log_path, self.log_path.with_name(self.log_path.name + ".1"))
        except OSError:
            pass

    def _compact_record(self, record: dict[str, Any]) -> dict[str, Any] | None:
        kind = record.get("record_type")
        if kind in {"source_history_chunk", "raw_source_history_chunk", "temporal_profile_chunk"}:
            # The source databases remain authoritative; snapshot metadata and profiles remain.
            return None
        result = {k: v for k, v in record.items() if not k.endswith("_full")}
        if kind in {"source_history_revision_chunk", "raw_source_history_revision_chunk", "raw_source_point_delta"}:
            rows = result.pop("rows", [])
            result["omitted_row_count"] = len(rows)
            if kind == "raw_source_point_delta":
                result["corrected_row_count"] = sum(r.get("revision_kind") == "corrected" for r in rows if isinstance(r, dict))
        if kind == "source_point_delta":
            rows = result.get("rows", [])
            result["new_row_count"] = sum(r.get("revision_kind") == "new" for r in rows)
            result["rows"] = [r for r in rows if r.get("revision_kind") == "corrected"]
        if kind in {"model_point", "model_point_revision"}:
            point = result.get("point", {})
            result["point"] = {k: v for k, v in point.items() if v is not None}
        return result

    def _write_record(self, record: dict[str, Any]) -> bool:
        try:
            if self.compact:
                record = self._compact_record(record)
                if record is None:
                    return True
            payload = {
                "schema_version": SCHEMA_VERSION,
                "telemetry_mode": "compact" if self.compact else "full",
                "session_id": self.session_id,
                "ts_utc": _now_iso(),
                **_safe(record),
            }
            line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
            encoded_size = len(line.encode("utf-8"))
            if encoded_size > MAX_LOG_BYTES:
                return False
            with self._lock:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                with _CrossProcessFileLock(self.lock_path):
                    self._rotate_if_needed(encoded_size)
                    with self.log_path.open("a", encoding="utf-8", newline="\n") as handle:
                        handle.write(line)
            return True
        except Exception:
            # Telemetry must never break the production data/model path.
            return False

    def record_event(self, event_type: str, **fields: Any) -> None:
        self._write_record({"record_type": "event", "event_type": str(event_type), **fields})

    def record_session_event(self, event_type: str, **fields: Any) -> None:
        self.record_event(event_type, **fields)

    def record_config(self, series_id: str, formula_config: dict[str, Any], config_sha256: str) -> None:
        with self._lock:
            previous = str(self._state["config_hashes"].get(series_id) or "")
            if previous == str(config_sha256):
                return
            self._write_record({
                "record_type": "formula_config",
                "series_id": series_id,
                "formula_config_sha256": str(config_sha256),
                "formula_config": _safe(formula_config),
                "code_fingerprints": _code_fingerprints(self.project_root),
                "runtime_config_fingerprints": _config_fingerprints(self.project_root),
            })
            self._state["config_hashes"][series_id] = str(config_sha256)
            self._save_state(("config_hashes",))

    def needs_history_snapshot(self, series_id: str) -> bool:
        with self._lock:
            return not bool(self._state["history_snapshots"].get(series_id))

    def record_history_snapshot(
        self,
        series_id: str,
        rows: list[dict[str, Any]],
        source_audit: dict[str, Any],
        *,
        lower_ms: int,
        upper_ms: int,
        formula_config_sha256: str | None = None,
    ) -> None:
        with self._lock:
            if self._state["history_snapshots"].get(series_id):
                return
            usable = [
                row for row in rows
                if isinstance(row, dict) and int(row.get("timestamp_ms") or 0) > 0
            ]
            self._write_record({
                "record_type": "source_history_snapshot_start",
                "series_id": series_id,
                "window_start_ms": int(lower_ms),
                "window_end_ms": int(upper_ms),
                "row_count": len(usable),
                "data_version_id": source_audit.get("data_version_id"),
                "rows_sha256": source_audit.get("rows_sha256"),
                "formula_config_sha256": formula_config_sha256,
                "source_audit": _select(source_audit, _SOURCE_AUDIT_FIELDS),
                "row_layout": [
                    "timestamp_ms", "baseline_slot_timestamp_ms",
                    "baseline_slot_offset_ms", "value", "value_raw",
                    "source_quality", "source_lag_seconds",
                    "collected_at_utc", "query_hash",
                ],
            })
            for offset in range(0, len(usable), HISTORY_CHUNK_ROWS):
                chunk = usable[offset:offset + HISTORY_CHUNK_ROWS]
                self._write_record({
                    "record_type": "source_history_chunk",
                    "series_id": series_id,
                    "chunk_index": offset // HISTORY_CHUNK_ROWS,
                    "rows": [_source_row_array(row) for row in chunk],
                })
            self._write_record({
                "record_type": "source_history_snapshot_complete",
                "series_id": series_id,
                "row_count": len(usable),
                "first_timestamp_ms": min((int(row["timestamp_ms"]) for row in usable), default=None),
                "last_timestamp_ms": max((int(row["timestamp_ms"]) for row in usable), default=None),
                "data_version_id": source_audit.get("data_version_id"),
                "rows_sha256": source_audit.get("rows_sha256"),
            })
            try:
                research_profile, temporal_profile = _source_research_profile(
                    series_id, usable, window_start_ms=lower_ms, window_end_ms=upper_ms
                )
                self._write_record({
                    "record_type": "source_research_profile",
                    "profile_scope": "initial_full_history",
                    "series_id": series_id,
                    "source_data_version_id": source_audit.get("data_version_id"),
                    "rows_sha256": source_audit.get("rows_sha256"),
                    "profile": research_profile,
                })
                for profile_name, profile_rows in temporal_profile.items():
                    for offset in range(0, len(profile_rows), 250):
                        self._write_record({
                            "record_type": "temporal_profile_chunk",
                            "profile_scope": "initial_full_history",
                            "series_id": series_id,
                            "profile_name": profile_name,
                            "chunk_index": offset // 250,
                            "rows": profile_rows[offset:offset + 250],
                        })
                self._state["research_history_profiles"][series_id] = RESEARCH_PROFILE_VERSION
            except Exception as profile_exc:
                self._write_record({
                    "record_type": "research_profile_error",
                    "series_id": series_id,
                    "profile_scope": "initial_full_history",
                    "error_type": type(profile_exc).__name__,
                    "error": str(profile_exc)[:1000],
                })
            cutoff = int(upper_ms) - SOURCE_HASH_RETENTION_MS
            hashes = {}
            for row in usable:
                ts = int(row["timestamp_ms"])
                if ts >= cutoff:
                    hashes[str(ts)] = _point_hash(row)
            self._state["source_hashes"][series_id] = hashes
            self._state["source_day_hashes"][series_id] = _source_day_digests(usable)
            self._state["history_snapshots"][series_id] = {
                "window_start_ms": int(lower_ms),
                "window_end_ms": int(upper_ms),
                "row_count": len(usable),
                "data_version_id": source_audit.get("data_version_id"),
                "rows_sha256": source_audit.get("rows_sha256"),
            }
            now = time.time()
            self._state["last_source_delta_at"][series_id] = 0
            self._state["last_full_source_audit"][series_id] = now
            self._state["last_research_profile"][series_id] = now
            self._save_state((
                "history_snapshots", "source_hashes", "source_day_hashes",
                "last_source_delta_at", "last_full_source_audit", "last_research_profile",
                "research_history_profiles",
            ))

    def should_capture_source_delta(self, series_id: str, now_seconds: float | None = None) -> bool:
        now = float(now_seconds if now_seconds is not None else time.time())
        with self._lock:
            last = float(self._state["last_source_delta_at"].get(series_id) or 0)
            return now - last >= SOURCE_DELTA_INTERVAL_SECONDS

    def needs_raw_history_snapshot(self, series_id: str) -> bool:
        with self._lock:
            return not bool(self._state["raw_history_snapshots"].get(series_id))

    def needs_full_research_profile(self, series_id: str) -> bool:
        with self._lock:
            return int(self._state["research_history_profiles"].get(series_id) or 0) < RESEARCH_PROFILE_VERSION

    def record_full_research_profile(
        self,
        series_id: str,
        rows: list[dict[str, Any]],
        source_audit: dict[str, Any],
        *,
        lower_ms: int,
        upper_ms: int,
    ) -> None:
        try:
            profile, temporal = _source_research_profile(
                series_id, rows, window_start_ms=lower_ms, window_end_ms=upper_ms
            )
            self._write_record({
                "record_type": "source_research_profile",
                "profile_scope": "full_history",
                "series_id": series_id,
                "source_data_version_id": source_audit.get("data_version_id"),
                "rows_sha256": source_audit.get("rows_sha256"),
                "profile": profile,
            })
            for profile_name, profile_rows in temporal.items():
                for offset in range(0, len(profile_rows), 250):
                    self._write_record({
                        "record_type": "temporal_profile_chunk",
                        "profile_scope": "full_history",
                        "series_id": series_id,
                        "profile_name": profile_name,
                        "chunk_index": offset // 250,
                        "rows": profile_rows[offset:offset + 250],
                    })
            with self._lock:
                self._state["research_history_profiles"][series_id] = RESEARCH_PROFILE_VERSION
                self._save_state(("research_history_profiles",))
        except Exception as exc:
            self._write_record({
                "record_type": "research_profile_error",
                "series_id": series_id,
                "profile_scope": "full_history",
                "error_type": type(exc).__name__,
                "error": str(exc)[:1000],
            })

    def record_raw_source_delta(
        self,
        series_id: str,
        rows: list[dict[str, Any]],
        raw_audit: dict[str, Any],
        *,
        now_seconds: float | None = None,
    ) -> None:
        now = float(now_seconds if now_seconds is not None else time.time())
        cutoff_ms = int(now * 1000) - SOURCE_HASH_RETENTION_MS
        with self._lock:
            hashes = self._state["raw_source_hashes"].setdefault(series_id, {})
            updates = []
            seen_keys = set()
            for row in rows:
                ts = int(row.get("timestamp_ms") or 0)
                if ts <= 0:
                    continue
                key = f"{row.get('source_store') or 'unknown'}:{row.get('row_id') or 0}"
                seen_keys.add(key)
                digest = hashlib.sha256(json.dumps(
                    _raw_source_row_array(row), ensure_ascii=False, separators=(",", ":"), default=str
                ).encode("utf-8")).hexdigest()
                previous = hashes.get(key)
                if previous != digest:
                    updates.append({
                        "revision_kind": "new" if previous is None else "corrected",
                        "row": _raw_source_row_array(row),
                    })
                    hashes[key] = digest
            hashes = {
                key: value for key, value in hashes.items()
                if int(key.rsplit(":", 1)[-1]) > 0
            }
            # Retain row timestamps separately for bounded cleanup.
            timestamp_map = self._state.setdefault("raw_source_hash_timestamps", {}).setdefault(series_id, {})
            for row in rows:
                key = f"{row.get('source_store') or 'unknown'}:{row.get('row_id') or 0}"
                timestamp_map[key] = int(row.get("timestamp_ms") or 0)
            timestamp_map = {
                key: ts for key, ts in timestamp_map.items() if int(ts) >= cutoff_ms
            }
            hashes = {key: value for key, value in hashes.items() if key in timestamp_map}
            self._state["raw_source_hashes"][series_id] = hashes
            self._state["raw_source_hash_timestamps"][series_id] = timestamp_map
            if updates:
                self._write_record({
                    "record_type": "raw_source_point_delta",
                    "series_id": series_id,
                    "changed_raw_row_count": len(updates),
                    "rows": updates,
                    "raw_audit": _safe(raw_audit),
                    "raw_data_profile": _raw_source_summary(rows),
                })
            self._save_state(("raw_source_hashes", "raw_source_hash_timestamps"))

    def record_raw_history_snapshot(
        self, series_id: str, rows: list[dict[str, Any]], raw_audit: dict[str, Any],
        *, lower_ms: int, upper_ms: int,
    ) -> None:
        with self._lock:
            if self._state["raw_history_snapshots"].get(series_id):
                return
            self._write_record({
                "record_type": "raw_source_history_snapshot_start",
                "series_id": series_id, "window_start_ms": int(lower_ms),
                "window_end_ms": int(upper_ms), "raw_row_count": len(rows),
                "raw_audit": _safe(raw_audit),
                "raw_data_profile": _raw_source_summary(rows),
                "row_layout": [
                    "source_store", "row_id", "timestamp_ms",
                    "baseline_slot_timestamp_ms", "baseline_slot_offset_ms",
                    "value", "value_raw", "grid_status", "conflict_marker",
                    "source_lag_seconds", "collected_at_utc", "query_hash",
                ],
            })
            for offset in range(0, len(rows), HISTORY_CHUNK_ROWS):
                self._write_record({
                    "record_type": "raw_source_history_chunk",
                    "series_id": series_id, "chunk_index": offset // HISTORY_CHUNK_ROWS,
                    "rows": [_raw_source_row_array(row) for row in rows[offset:offset + HISTORY_CHUNK_ROWS]],
                })
            day_hashes = _raw_source_day_digests(rows)
            self._write_record({
                "record_type": "raw_source_history_snapshot_complete",
                "series_id": series_id, "raw_row_count": len(rows),
                "utc_day_count": len(day_hashes), "raw_audit": _safe(raw_audit),
                "raw_data_profile": _raw_source_summary(rows),
            })
            self._state["raw_source_day_hashes"][series_id] = day_hashes
            cutoff_ms = int(upper_ms) - SOURCE_HASH_RETENTION_MS
            raw_hashes, raw_timestamps = {}, {}
            for row in rows:
                ts = int(row.get("timestamp_ms") or 0)
                if ts < cutoff_ms:
                    continue
                key = f"{row.get('source_store') or 'unknown'}:{row.get('row_id') or 0}"
                raw_hashes[key] = hashlib.sha256(json.dumps(
                    _raw_source_row_array(row), ensure_ascii=False,
                    separators=(",", ":"), default=str
                ).encode("utf-8")).hexdigest()
                raw_timestamps[key] = ts
            self._state["raw_source_hashes"][series_id] = raw_hashes
            self._state.setdefault("raw_source_hash_timestamps", {})[series_id] = raw_timestamps
            self._state["raw_history_snapshots"][series_id] = {
                "window_start_ms": int(lower_ms), "window_end_ms": int(upper_ms),
                "raw_row_count": len(rows),
            }
            self._save_state((
                "raw_source_day_hashes", "raw_history_snapshots",
                "raw_source_hashes", "raw_source_hash_timestamps",
            ))

    def record_raw_source_audit(
        self, series_id: str, rows: list[dict[str, Any]], raw_audit: dict[str, Any],
        *, lower_ms: int, upper_ms: int,
    ) -> None:
        lower_day = datetime.fromtimestamp(int(lower_ms) / 1000, timezone.utc).strftime("%Y-%m-%d")
        upper_day = datetime.fromtimestamp(int(upper_ms) / 1000, timezone.utc).strftime("%Y-%m-%d")
        new_hashes = _raw_source_day_digests(rows)
        with self._lock:
            old_hashes = self._state["raw_source_day_hashes"].setdefault(series_id, {})
            changed_days = [day for day, digest in new_hashes.items() if old_hashes.get(day) != digest]
            missing_days = [
                day for day in old_hashes if lower_day <= day <= upper_day and day not in new_hashes
            ]
            self._write_record({
                "record_type": "raw_source_full_audit", "series_id": series_id,
                "window_start_ms": int(lower_ms), "window_end_ms": int(upper_ms),
                "raw_row_count": len(rows), "changed_day_count": len(changed_days),
                "changed_days": changed_days, "missing_days": sorted(missing_days),
                "raw_audit": _safe(raw_audit),
                "raw_data_profile": _raw_source_summary(rows),
            })
            changed_set = set(changed_days)
            rows_by_day: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                ts = int(row.get("timestamp_ms") or 0)
                if ts <= 0:
                    continue
                day = datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m-%d")
                if day in changed_set:
                    rows_by_day.setdefault(day, []).append(row)
            for day in changed_days:
                day_rows = rows_by_day.get(day, [])
                self._write_record({
                    "record_type": "raw_source_history_revision_chunk",
                    "series_id": series_id, "utc_day": day,
                    "row_count": len(day_rows),
                    "rows": [_raw_source_row_array(row) for row in day_rows],
                    "new_day_sha256": new_hashes.get(day),
                    "previous_day_sha256": old_hashes.get(day),
                })
            for day in missing_days:
                self._write_record({
                    "record_type": "raw_source_history_revision_chunk",
                    "series_id": series_id, "utc_day": day,
                    "revision_kind": "day_missing_from_source", "row_count": 0,
                    "previous_day_sha256": old_hashes.get(day),
                })
            self._state["raw_source_day_hashes"][series_id] = new_hashes
            cutoff_ms = int(upper_ms) - SOURCE_HASH_RETENTION_MS
            raw_hashes, raw_timestamps = {}, {}
            for row in rows:
                ts = int(row.get("timestamp_ms") or 0)
                if ts < cutoff_ms:
                    continue
                key = f"{row.get('source_store') or 'unknown'}:{row.get('row_id') or 0}"
                raw_hashes[key] = hashlib.sha256(json.dumps(
                    _raw_source_row_array(row), ensure_ascii=False,
                    separators=(",", ":"), default=str
                ).encode("utf-8")).hexdigest()
                raw_timestamps[key] = ts
            self._state["raw_source_hashes"][series_id] = raw_hashes
            self._state.setdefault("raw_source_hash_timestamps", {})[series_id] = raw_timestamps
            self._save_state((
                "raw_source_day_hashes", "raw_source_hashes", "raw_source_hash_timestamps"
            ))

    def should_capture_full_source_audit(self, series_id: str, now_seconds: float | None = None) -> bool:
        now = float(now_seconds if now_seconds is not None else time.time())
        with self._lock:
            last = float(self._state["last_full_source_audit"].get(series_id) or 0)
            return now - last >= FULL_SOURCE_AUDIT_INTERVAL_SECONDS

    def should_capture_recent_profile(self, series_id: str, now_seconds: float | None = None) -> bool:
        now = float(now_seconds if now_seconds is not None else time.time())
        with self._lock:
            last = float(self._state["last_research_profile"].get(series_id) or 0)
            return now - last >= RECENT_PROFILE_INTERVAL_SECONDS

    def should_capture_cross_series_profile(self, now_seconds: float | None = None) -> bool:
        now = float(now_seconds if now_seconds is not None else time.time())
        with self._lock:
            last = float(self._state.get("last_cross_series_profile") or 0)
            return now - last >= CROSS_SERIES_PROFILE_INTERVAL_SECONDS

    def record_full_source_audit(
        self,
        series_id: str,
        rows: list[dict[str, Any]],
        source_audit: dict[str, Any],
        *,
        lower_ms: int,
        upper_ms: int,
        now_seconds: float | None = None,
    ) -> None:
        now = float(now_seconds if now_seconds is not None else time.time())
        lower_day = datetime.fromtimestamp(int(lower_ms) / 1000, timezone.utc).strftime("%Y-%m-%d")
        upper_day = datetime.fromtimestamp(int(upper_ms) / 1000, timezone.utc).strftime("%Y-%m-%d")
        new_day_hashes = _source_day_digests(rows)
        with self._lock:
            old_day_hashes = self._state["source_day_hashes"].setdefault(series_id, {})
            changed_days = [
                day for day, digest in new_day_hashes.items()
                if old_day_hashes.get(day) != digest
            ]
            missing_days = sorted(
                day for day in old_day_hashes
                if lower_day <= day <= upper_day and day not in new_day_hashes
            )
            self._write_record({
                "record_type": "source_full_history_audit",
                "series_id": series_id,
                "audit_interval_seconds": FULL_SOURCE_AUDIT_INTERVAL_SECONDS,
                "row_count": len(rows),
                "changed_day_count": len(changed_days),
                "changed_days": changed_days,
                "missing_days": missing_days,
                "source_audit": _select(source_audit, _SOURCE_AUDIT_FIELDS),
                "data_version_id": source_audit.get("data_version_id"),
                "rows_sha256": source_audit.get("rows_sha256"),
            })
            if changed_days or missing_days:
                changed_set = set(changed_days)
                rows_by_day: dict[str, list[dict[str, Any]]] = {}
                for row in rows:
                    ts = int(row.get("timestamp_ms") or 0)
                    if ts <= 0:
                        continue
                    day = datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m-%d")
                    if day in changed_set:
                        rows_by_day.setdefault(day, []).append(row)
                for day in changed_days:
                    changed_rows = rows_by_day.get(day, [])
                    self._write_record({
                        "record_type": "source_history_revision_chunk",
                        "series_id": series_id,
                        "utc_day": day,
                        "revision_kind": "day_content_changed",
                        "row_count": len(changed_rows),
                        "rows": [_source_row_array(row) for row in changed_rows],
                        "new_day_sha256": new_day_hashes.get(day),
                        "previous_day_sha256": old_day_hashes.get(day),
                    })
                for day in missing_days:
                    self._write_record({
                        "record_type": "source_history_revision_chunk",
                        "series_id": series_id,
                        "utc_day": day,
                        "revision_kind": "day_missing_from_source",
                        "row_count": 0,
                        "previous_day_sha256": old_day_hashes.get(day),
                    })
            self._state["source_day_hashes"][series_id] = new_day_hashes
            self._state["last_full_source_audit"][series_id] = now
            self._state["last_source_delta_at"][series_id] = now
            self._save_state((
                "source_day_hashes", "last_full_source_audit", "last_source_delta_at"
            ))

    def record_source_research_profile(
        self,
        series_id: str,
        rows: list[dict[str, Any]],
        source_audit: dict[str, Any],
        *,
        now_seconds: float | None = None,
    ) -> None:
        now = float(now_seconds if now_seconds is not None else time.time())
        if not rows:
            return
        lower = min(int(row.get("timestamp_ms") or 0) for row in rows)
        upper = max(int(row.get("timestamp_ms") or 0) for row in rows)
        try:
            profile, temporal = _source_research_profile(
                series_id, rows, window_start_ms=lower, window_end_ms=upper
            )
            self._write_record({
                "record_type": "source_research_profile",
                "profile_scope": "rolling_recent_7d",
                "series_id": series_id,
                "source_data_version_id": source_audit.get("data_version_id"),
                "rows_sha256": source_audit.get("rows_sha256"),
                "profile": profile,
            })
            # Recent seven-day data is too short to estimate all 5,040 weekly
            # slots reliably. Only log hourly/weekday aggregates in this profile.
            self._write_record({
                "record_type": "recent_temporal_profile",
                "series_id": series_id,
                "window_start_ms": lower,
                "window_end_ms": upper,
                "weekday_hour": temporal.get("weekday_hour", []),
                "hour_of_day": temporal.get("hour_of_day", []),
                "weekday": temporal.get("weekday", []),
            })
        except Exception as exc:
            self._write_record({
                "record_type": "research_profile_error",
                "series_id": series_id,
                "profile_scope": "rolling_recent_7d",
                "error_type": type(exc).__name__,
                "error": str(exc)[:1000],
            })
        with self._lock:
            self._state["last_research_profile"][series_id] = now
            self._save_state(("last_research_profile",))

    def record_cross_series_profile(
        self,
        rows_by_series: dict[str, list[dict[str, Any]]],
        *,
        now_seconds: float | None = None,
    ) -> None:
        now = float(now_seconds if now_seconds is not None else time.time())
        if not rows_by_series:
            return
        all_timestamps = [
            int(row.get("timestamp_ms") or 0)
            for rows in rows_by_series.values()
            for row in rows if isinstance(row, dict) and int(row.get("timestamp_ms") or 0) > 0
        ]
        if not all_timestamps:
            return
        profile = _cross_series_research_profile(
            rows_by_series,
            window_start_ms=min(all_timestamps),
            window_end_ms=max(all_timestamps),
        )
        self._write_record({
            "record_type": "cross_series_research_profile",
            "series_ids": sorted(rows_by_series),
            "profile": profile,
        })
        with self._lock:
            self._state["last_cross_series_profile"] = now
            self._save_state(("last_cross_series_profile",))

    def record_source_delta(
        self,
        series_id: str,
        rows: list[dict[str, Any]],
        source_audit: dict[str, Any],
        *,
        now_seconds: float | None = None,
    ) -> None:
        now = float(now_seconds if now_seconds is not None else time.time())
        now_ms = int(now * 1000)
        with self._lock:
            hashes = self._state["source_hashes"].setdefault(series_id, {})
            updates = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                ts = int(row.get("timestamp_ms") or 0)
                if ts <= 0:
                    continue
                digest = _point_hash(row)
                key = str(ts)
                previous = hashes.get(key)
                if previous != digest:
                    updates.append({
                        "timestamp_ms": ts,
                        "revision_kind": "new" if previous is None else "corrected",
                        "row": _source_row_array(row),
                    })
                    hashes[key] = digest
            cutoff = now_ms - SOURCE_HASH_RETENTION_MS
            hashes = {key: value for key, value in hashes.items() if int(key) >= cutoff}
            self._state["source_hashes"][series_id] = hashes
            self._state["last_source_delta_at"][series_id] = now
            if updates:
                self._write_record({
                    "record_type": "source_point_delta",
                    "series_id": series_id,
                    "changed_point_count": len(updates),
                    "rows": updates,
                    "source_audit": _select(source_audit, _SOURCE_AUDIT_FIELDS),
                })
            previous_revision = (
                self._state.get("last_source_revision", {}).get(series_id)
            )
            current_revision = source_audit.get("data_version_id")
            has_corrections = any(item.get("revision_kind") == "corrected" for item in updates)
            has_integrity_issue = bool(
                int(source_audit.get("cross_store_value_mismatches") or 0)
                or int(source_audit.get("conflict_timestamps") or 0)
            )
            if current_revision and previous_revision and current_revision != previous_revision and (
                has_corrections or has_integrity_issue or not updates
            ):
                self._write_record({
                    "record_type": "source_revision_change",
                    "series_id": series_id,
                    "previous_data_version_id": previous_revision,
                    "data_version_id": current_revision,
                    "rows_sha256": source_audit.get("rows_sha256"),
                    "rows_included": source_audit.get("rows_included"),
                    "corrected_point_count": sum(1 for item in updates if item.get("revision_kind") == "corrected"),
                    "full_history_resnapshot_recommended": bool(not updates),
                    "cross_store_value_mismatches": source_audit.get("cross_store_value_mismatches"),
                    "conflict_timestamps": source_audit.get("conflict_timestamps"),
                })
            self._state.setdefault("last_source_revision", {})[series_id] = current_revision
            self._save_state(("source_hashes", "last_source_delta_at", "last_source_revision"))

    def record_model_result(
        self,
        series_id: str,
        result: dict[str, Any],
        *,
        requested_timestamps: list[int] | None = None,
        formula_config_sha256: str | None = None,
        execution_seconds: float | None = None,
        source_observations: dict[int, dict[str, Any]] | None = None,
    ) -> None:
        now = time.time()
        status = str(result.get("status") or "unknown")
        formula = result.get("formula_v3") if isinstance(result.get("formula_v3"), dict) else {}
        diagnostics = formula.get("diagnostics") if isinstance(formula.get("diagnostics"), dict) else {}
        points = result.get("points") if isinstance(result.get("points"), list) else []
        latest_point = max(
            (point for point in points if isinstance(point, dict)),
            key=lambda point: int(point.get("timestamp_ms") or 0),
            default={},
        )
        source_audit = result.get("collector_v4_source_audit")
        if not isinstance(source_audit, dict):
            source_audit = diagnostics.get("collector_v4_source_audit")
        if not isinstance(source_audit, dict):
            source_audit = {}

        with self._lock:
            config_key = str(
                formula_config_sha256 or diagnostics.get("formula_config_sha256") or "unknown"
            )
            point_index_ok = True
            try:
                with closing(sqlite3.connect(self.index_path, timeout=10.0)) as point_conn:
                    point_conn.execute("PRAGMA busy_timeout=10000")
                    for point in sorted(
                        (p for p in points if isinstance(p, dict)),
                        key=lambda p: int(p.get("timestamp_ms") or 0),
                    ):
                        ts = int(point.get("timestamp_ms") or 0)
                        if ts <= 0:
                            continue
                        observed = (source_observations or {}).get(ts) or {}
                        enriched_point = _select(point, _POINT_FIELDS)
                        observed_value = _finite_number(observed.get("value"))
                        if observed_value is not None:
                            enriched_point["observed_value"] = observed_value
                            enriched_point["source_value_raw"] = _finite_number(observed.get("value_raw"))
                            enriched_point["source_quality"] = observed.get("source_quality") or observed.get("grid_status")
                            enriched_point["source_lag_seconds"] = _finite_number(observed.get("source_lag_seconds"))
                            enriched_point["source_collected_at_utc"] = observed.get("collected_at_utc")
                            expected_value = _finite_number(point.get("expected"))
                            if expected_value is not None:
                                enriched_point["observed_minus_expected"] = observed_value - expected_value
                                enriched_point["observed_to_expected_ratio"] = (
                                    observed_value / expected_value if expected_value != 0 else None
                                )
                        canonical = json.dumps(
                            _safe(enriched_point), ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False,
                        )
                        fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                        previous = point_conn.execute(
                            """SELECT fingerprint,revision
                               FROM model_point_fingerprints
                               WHERE series_id=? AND config_sha256=? AND timestamp_ms=?""",
                            (series_id, config_key, ts),
                        ).fetchone()
                        if previous is None:
                            revision = 1
                            written = self._write_record({
                                "record_type": "model_point",
                                "series_id": series_id,
                                "timestamp_ms": ts,
                                "revision": revision,
                                "point_fingerprint": fingerprint,
                                "formula_config_sha256": config_key,
                                "algorithm_version": diagnostics.get("algorithm_version"),
                                "algorithm_revision": diagnostics.get("algorithm_revision"),
                                "point": enriched_point,
                                "point_full": _safe(point),
                            })
                            if written:
                                point_conn.execute(
                                    """INSERT INTO model_point_fingerprints
                                       (series_id,config_sha256,timestamp_ms,fingerprint,revision,updated_at_utc)
                                       VALUES(?,?,?,?,?,?)""",
                                    (series_id, config_key, ts, fingerprint, revision, _now_iso()),
                                )
                        elif str(previous[0]) != fingerprint:
                            revision = int(previous[1] or 1) + 1
                            written = self._write_record({
                                "record_type": "model_point_revision",
                                "series_id": series_id,
                                "timestamp_ms": ts,
                                "revision": revision,
                                "previous_fingerprint": str(previous[0]),
                                "point_fingerprint": fingerprint,
                                "formula_config_sha256": config_key,
                                "algorithm_version": diagnostics.get("algorithm_version"),
                                "algorithm_revision": diagnostics.get("algorithm_revision"),
                                "point": enriched_point,
                                "point_full": _safe(point),
                            })
                            if written:
                                point_conn.execute(
                                    """UPDATE model_point_fingerprints
                                       SET fingerprint=?,revision=?,updated_at_utc=?
                                       WHERE series_id=? AND config_sha256=? AND timestamp_ms=?""",
                                    (fingerprint, revision, _now_iso(), series_id, config_key, ts),
                                )
                    point_conn.commit()
            except Exception as point_index_exc:
                point_index_ok = False
                self._write_record({
                    "record_type": "event",
                    "event_type": "model_point_index_error",
                    "series_id": series_id,
                    "error_type": type(point_index_exc).__name__,
                    "error": str(point_index_exc)[:1000],
                })

            snapshot = {
                "record_type": "model_snapshot",
                "series_id": series_id,
                "result_status": status,
                "result_source": result.get("source"),
                "reason": result.get("reason"),
                "formula_config_sha256": formula_config_sha256 or diagnostics.get("formula_config_sha256"),
                "diagnostics": _select(diagnostics, _DIAGNOSTIC_FIELDS),
                "diagnostics_full": _safe(diagnostics),
                "source_audit": _select(source_audit, _SOURCE_AUDIT_FIELDS),
                "source_audit_full": _safe(source_audit),
                "latest_point": _select(latest_point, _POINT_FIELDS),
                "requested_timestamp_count": len(requested_timestamps or []),
                "execution_seconds": round(float(execution_seconds), 3) if execution_seconds is not None else None,
                "process_metrics": _process_metrics(),
                "research_context": {
                    "source_observation_match_count": sum(
                        1 for point in points
                        if int(point.get("timestamp_ms") or 0) in (source_observations or {})
                    ),
                    "model_point_count": len(points),
                    "model_point_revision_tracking": True,
                    "model_point_index_status": "READY" if point_index_ok else "DEGRADED",
                    "model_point_index_path": "data/logs/model_analysis_index.sqlite",
                },
            }

            previous = self._state["last_model_state"].get(series_id) or {}
            current_state = {
                "result_status": status,
                "source_feed_status": diagnostics.get("source_feed_status"),
                "calculation_mode": diagnostics.get("calculation_mode"),
                "anomaly_status": latest_point.get("anomaly_status"),
                "anomaly_direction": latest_point.get("anomaly_direction"),
                "seasonal_reference_break": bool(latest_point.get("seasonal_reference_break")),
                "level_rate_limited": bool(latest_point.get("level_rate_limited")),
                "data_quality_status": latest_point.get("data_quality_status"),
                "formula_config_sha256": formula_config_sha256 or diagnostics.get("formula_config_sha256"),
                "latest_point_timestamp_ms": int(latest_point.get("timestamp_ms") or 0),
            }
            new_latest_point = (
                current_state["latest_point_timestamp_ms"] > 0
                and current_state["latest_point_timestamp_ms"] != previous.get("latest_point_timestamp_ms")
            )
            event_fields = {
                "series_id": series_id,
                "timestamp_ms": latest_point.get("timestamp_ms"),
                "previous": previous,
                "current": current_state,
            }
            if previous and previous.get("result_status") != status:
                self._write_record({"record_type": "event", "event_type": "model_status_changed", **event_fields})
            if previous and previous.get("source_feed_status") != current_state["source_feed_status"]:
                self._write_record({"record_type": "event", "event_type": "feed_freshness_changed", **event_fields})
            if previous and previous.get("calculation_mode") != current_state["calculation_mode"]:
                self._write_record({"record_type": "event", "event_type": "calculation_mode_changed", **event_fields})
            if previous and previous.get("anomaly_status") != current_state["anomaly_status"]:
                self._write_record({"record_type": "event", "event_type": "anomaly_state_changed", **event_fields})
            if current_state["seasonal_reference_break"] and (
                not previous.get("seasonal_reference_break") or new_latest_point
            ):
                self._write_record({"record_type": "event", "event_type": "seasonal_reference_break", **event_fields})
            if current_state["level_rate_limited"] and new_latest_point:
                self._write_record({
                    "record_type": "event", "event_type": "level_rate_limited",
                    "series_id": series_id, "timestamp_ms": latest_point.get("timestamp_ms"),
                    "level": latest_point.get("level"),
                    "level_rate_limited_fraction_24h": latest_point.get("level_rate_limited_fraction_24h"),
                })
            if latest_point.get("anomaly_status") in {"WARNING", "CRITICAL"} and new_latest_point:
                self._write_record({
                    "record_type": "event", "event_type": "anomaly_active",
                    "series_id": series_id, "timestamp_ms": latest_point.get("timestamp_ms"),
                    "anomaly_status": latest_point.get("anomaly_status"),
                    "anomaly_direction": latest_point.get("anomaly_direction"),
                    "s95": latest_point.get("s95"),
                    "expected": latest_point.get("expected"),
                    "lower_95": latest_point.get("lower_95"),
                    "upper_95": latest_point.get("upper_95"),
                    "excursion_duration_ms": latest_point.get("excursion_duration_ms"),
                })
            s95_value = latest_point.get("s95")
            try:
                outside_95 = s95_value is not None and abs(float(s95_value)) > 1.0
            except (TypeError, ValueError, OverflowError):
                outside_95 = False
            if outside_95 and new_latest_point:
                self._write_record({
                    "record_type": "event",
                    "event_type": "band_exit_95",
                    "series_id": series_id,
                    "timestamp_ms": latest_point.get("timestamp_ms"),
                    "s95": s95_value,
                    "expected": latest_point.get("expected"),
                    "lower_95": latest_point.get("lower_95"),
                    "upper_95": latest_point.get("upper_95"),
                })
            if status in {"live_shadow_error", "error", "failed"}:
                self._write_record({
                    "record_type": "event", "event_type": "model_error",
                    "series_id": series_id, "status": status, "reason": result.get("reason"),
                })

            last_snapshot = float(self._state["last_snapshot_at"].get(series_id) or 0)
            if now - last_snapshot >= SNAPSHOT_INTERVAL_SECONDS or not previous:
                self._write_record(snapshot)
                self._state["last_snapshot_at"][series_id] = now
            self._state["last_model_state"][series_id] = current_state
            self._save_state(("last_model_state", "last_snapshot_at"))

    def record_collector_cycle(
        self,
        graph: dict[str, Any],
        *,
        success: bool,
        duration_seconds: float,
        storage_summary: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        unresolved_chunks: list[dict[str, Any]] | None = None,
        error: str | None = None,
    ) -> None:
        series_id = str(graph.get("series_id") or "unknown")
        metadata = metadata if isinstance(metadata, dict) else {}
        initial = metadata.get("initial_collection") if isinstance(metadata.get("initial_collection"), dict) else {}
        legacy = metadata.get("legacy_bus_history_import") if isinstance(metadata.get("legacy_bus_history_import"), dict) else {}
        summary = storage_summary if isinstance(storage_summary, dict) else {}
        collector_state = {
            "success": bool(success),
            "initial_collection_status": initial.get("status"),
            "initial_collection": _select(initial, (
                "requested_from_ms", "requested_to_ms", "chunk_days",
                "expected_chunks", "completed_chunks", "failed_chunks",
                "status", "last_error", "started_at_utc", "finished_at_utc",
            )),
            "last_collection_status": metadata.get("last_collection_status"),
            "last_collection_mode": metadata.get("last_collection_mode"),
            "last_collection": _select(metadata.get("last_collection") or {}, (
                "started_at_utc", "finished_at_utc", "status", "mode",
                "rows_received", "rows_inserted", "rows_updated", "error",
            )),
            "total_raw_points": summary.get("total_points", summary.get("total_raw_points")),
            "hot_points": summary.get("hot_points"),
            "cold_points": summary.get("cold_points"),
            "first_timestamp_ms": summary.get("first_timestamp_ms"),
            "last_timestamp_ms": summary.get("last_timestamp_ms"),
            "coverage_days": summary.get("coverage_days"),
            "coverage_ratio": summary.get("coverage_ratio"),
            "inferred_cadence_seconds": summary.get("inferred_cadence_seconds"),
            "legacy_import_status": legacy.get("status"),
            "legacy_imported_rows": legacy.get("imported_rows"),
            "unresolved_initial_chunks": unresolved_chunks or [],
            "unresolved_initial_chunk_count": len(unresolved_chunks or []),
        }
        with self._lock:
            previous = self._state["last_collector_state"].get(series_id) or {}
            important = (
                not previous
                or any(previous.get(key) != collector_state.get(key) for key in (
                    "success", "initial_collection_status", "last_collection_status",
                    "last_collection_mode", "legacy_import_status",
                ))
                or bool(error)
            )
            if important:
                self._write_record({
                    "record_type": "collector_event",
                    "series_id": series_id,
                    "graph_id": graph.get("graph_id"),
                    "success": bool(success),
                    "duration_seconds": round(float(duration_seconds), 3),
                    "state": collector_state,
                    "storage_summary_full": _safe(summary),
                    "metadata_full": _safe(metadata),
                    "process_metrics": _process_metrics(),
                    "error": error,
                })
            else:
                # A compact two-minute cycle record is still useful for lag and
                # throughput analysis; avoid copying verbose metadata each time.
                self._write_record({
                    "record_type": "collector_cycle",
                    "series_id": series_id,
                    "graph_id": graph.get("graph_id"),
                    "success": bool(success),
                    "duration_seconds": round(float(duration_seconds), 3),
                    "state": collector_state,
                    "process_metrics": _process_metrics(),
                })
            self._state["last_collector_state"][series_id] = collector_state
            self._save_state(("last_collector_state",))

    def record_baseline_event(
        self,
        stage: str,
        manifest: dict[str, Any],
        *,
        current_panel: str | None = None,
    ) -> None:
        panels = manifest.get("panels") if isinstance(manifest.get("panels"), list) else []
        panel_summary = []
        for panel in panels:
            if not isinstance(panel, dict):
                continue
            panel_summary.append({
                "panel_folder": panel.get("panel_folder"),
                "series_id": panel.get("series_id"),
                "status": panel.get("status"),
                "rows": panel.get("rows"),
                "ready_rows": panel.get("ready_rows"),
                "error": panel.get("error"),
            })
        self._write_record({
            "record_type": "baseline_event",
            "stage": str(stage),
            "run_id": manifest.get("run_id"),
            "status": manifest.get("status"),
            "current_panel": current_panel,
            "summary": manifest.get("summary"),
            "mode": manifest.get("mode"),
            "effective_baseline_window_days": manifest.get("effective_baseline_window_days"),
            "settings": manifest.get("settings"),
            "collector_v4_snapshots": manifest.get("collector_v4_snapshots"),
            "formula_v4_profile_replay": manifest.get("formula_v4_profile_replay"),
            "formula_config_sha256": manifest.get("formula_config_sha256"),
            "code_fingerprints": _code_fingerprints(self.project_root),
            "panels": panel_summary,
            "manifest_full": _safe(manifest),
            "error": manifest.get("error"),
        })

    def record_core_cycle(self, result: dict[str, Any], *, duration_seconds: float) -> None:
        fields = (
            "fetched", "processed", "errors", "evaluation_errors", "rule_matches",
            "retrying_points", "quarantined_points", "invalid_samples", "stale_samples",
            "baseline_errors", "monitored_series", "config_reloaded",
            "config_reload_status", "baseline_reloaded", "processing_seconds",
            "throughput_points_per_second", "batch_capacity_utilization",
            "batch_full", "cycle_seconds", "bus",
        )
        summary = _select(result, fields)
        self._write_record({
            "record_type": "core_cycle",
            "duration_seconds": round(float(duration_seconds), 3),
            "summary": summary,
            "result_full": _safe(result),
            "process_metrics": _process_metrics(),
        })
        if any(int(result.get(key) or 0) > 0 for key in (
            "errors", "evaluation_errors", "quarantined_points",
            "invalid_samples", "stale_samples", "baseline_errors",
        )) or result.get("config_reload_status") in {"invalid", "restart_required", "unavailable"}:
            self._write_record({
                "record_type": "event",
                "event_type": "core_cycle_degraded",
                "summary": summary,
            })
        if result.get("baseline_reloaded") or result.get("config_reloaded"):
            self._write_record({
                "record_type": "event",
                "event_type": "core_runtime_configuration_changed",
                "summary": summary,
            })

    def record_heartbeat(self, *, uptime_seconds: float | None = None, extra: dict[str, Any] | None = None) -> None:
        self._write_record({
            "record_type": "heartbeat",
            "uptime_seconds": round(float(uptime_seconds), 1) if uptime_seconds is not None else None,
            "extra": extra or {},
            "process_metrics": _process_metrics(),
        })

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._write_record({"record_type": "session_end", "session_id": self.session_id})
        except Exception:
            pass


def get_model_analysis_telemetry(project_root: Path) -> ModelAnalysisTelemetry:
    root = Path(project_root).resolve()
    key = str(root)
    with _instances_lock:
        instance = _instances.get(key)
        if instance is None:
            instance = ModelAnalysisTelemetry(root)
            _instances[key] = instance
        return instance
