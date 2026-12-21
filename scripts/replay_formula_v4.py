#!/usr/bin/env python3
"""Read-only Formula V4 profile selection and acceptance replay.

Reads only Collector V4 Hot/Cold SQLite. The default run writes reports and does
not modify config, raw telemetry, artifacts, or the live Shadow cache. Use
--apply only after reviewing the 28-day selection / 7-day holdout report.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "web-dashboard"))

from collector_v4.baseline_source import (
    load_v4_registry, read_graph_points, formula_v4_minimum_history_days,
)
from dashboard_api.web_dashboard_live_formula_v3 import (
    _active_core_baseline_store,
    _apply_feed_freshness,
    _attach_active_core_baseline,
    _normalise_observations,
)
from src.baseline_v3_model import ALGORITHM_REVISION, build_formula_v3_walk_forward

GRID_MS = 120_000
DAY_MS = 86_400_000
HISTORY_DAYS = 100
CANDIDATE_WINDOWS_HOURS = (0.5, 1.0, 2.0, 4.0, 6.0)
SELECTION_DAYS = 28
HOLDOUT_DAYS = 7
HYSTERESIS = 0.05
MIN_DAYS_BETWEEN_CHANGES = 7
PROFILE_APPLY_REQUIRED_SERIES = (
    "SHAD_RUBIKA_SESSIONS",
    "SHAD_RUBIKA_TRAFFIC",
)


def _has_minimum_history_span(
    first_timestamp_ms: int,
    last_timestamp_ms: int,
    minimum_days: int,
    max_source_lag_ms: int = 30 * 60_000,
) -> bool:
    """Match Collector readiness's bounded endpoint-lag tolerance.

    A verified 91-day requested window can have an observed Min/Max span up to
    the configured source lag shorter at each edge. Count the inclusive final
    two-minute source interval as well; do not reject a valid 91-day snapshot
    for harmless endpoint lag.
    """
    if minimum_days < 1 or last_timestamp_ms < first_timestamp_ms:
        return False
    observed_span_ms = int(last_timestamp_ms) - int(first_timestamp_ms)
    tolerance_ms = 2 * max(0, int(max_source_lag_ms)) + GRID_MS
    return observed_span_ms + tolerance_ms >= int(minimum_days) * DAY_MS


def finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def with_causal_reference_support(
    baseline_meta: dict[str, Any],
    model: pd.DataFrame,
    selection_start_ms: int,
    holdout_start_ms: int,
    latest_ms: int,
) -> dict[str, Any]:
    """Validate the native six-week reference when no Core Baseline is configured.

    Formula V4 can operate without a Core Baseline. Its strictly-past seasonal
    reference is a first-class fallback and must cover both profile-selection
    and holdout periods. Never synthesize a Core baseline from this same history:
    that would leak holdout observations into earlier predictions.
    """
    result = dict(baseline_meta or {})
    if str(result.get("status") or "") != "not_activated":
        return result
    if model is None or model.empty or "has_reference" not in model.columns:
        return result

    timestamps = pd.to_numeric(model["timestamp_ms"], errors="coerce")
    reference = model["has_reference"].fillna(False).astype(bool)
    selection_mask = (
        (timestamps >= int(selection_start_ms))
        & (timestamps < int(holdout_start_ms))
    )
    holdout_mask = (
        (timestamps >= int(holdout_start_ms))
        & (timestamps <= int(latest_ms))
    )
    selection_rows = int(selection_mask.sum())
    holdout_rows = int(holdout_mask.sum())
    selection_coverage = (
        float(reference.loc[selection_mask].mean()) if selection_rows else 0.0
    )
    holdout_coverage = (
        float(reference.loc[holdout_mask].mean()) if holdout_rows else 0.0
    )
    result.update({
        "selection_reference_coverage_ratio": round(selection_coverage, 6),
        "holdout_reference_coverage_ratio": round(holdout_coverage, 6),
        "selection_reference_rows": selection_rows,
        "holdout_reference_rows": holdout_rows,
    })
    if min(selection_coverage, holdout_coverage) >= 0.80 and selection_rows and holdout_rows:
        result.update({
            "status": "six_week_reference",
            "reference_source": "causal_six_week_formula_v4",
            "core_baseline_used": False,
            "coverage_ratio": round(min(selection_coverage, holdout_coverage), 6),
            "reason": (
                "No Core Active or unactivated Core candidate was used. Formula V4 "
                "used strictly-past six-week references with at least 80% support "
                "in both Selection and Holdout."
            ),
        })
    return result


def load_snapshot_history(
    snapshot_manifest_path: str | Path,
    requested_series: list[str],
    lower_ms: int,
    upper_ms: int,
) -> dict[str, tuple[list[dict[str, Any]], dict[str, Any]]]:
    """Load the exact immutable Hot/Cold snapshots used by Baseline artifacts."""
    index_path = Path(snapshot_manifest_path).expanduser()
    if not index_path.is_absolute():
        index_path = ROOT / index_path
    index_path = index_path.resolve()
    try:
        index = json.loads(index_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read Formula V4 replay snapshot index: {exc}") from exc
    if not isinstance(index, dict) or index.get("schema_version") != 1:
        raise ValueError("Formula V4 replay snapshot index has an unsupported schema.")
    series_index = index.get("series")
    if not isinstance(series_index, dict):
        raise ValueError("Formula V4 replay snapshot index is missing its Series map.")

    loaded: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
    for series_id in requested_series:
        entry = series_index.get(series_id)
        if not isinstance(entry, dict):
            raise ValueError(f"Immutable Collector V4 snapshot is missing for {series_id}.")

        def resolve_file(field: str) -> Path:
            value = str(entry.get(field) or "").strip()
            if not value:
                raise ValueError(f"{series_id} snapshot index is missing {field}.")
            candidate = Path(value).expanduser()
            if not candidate.is_absolute():
                candidate = ROOT / candidate
            return candidate.resolve()

        manifest_path = resolve_file("manifest_file")
        parquet_path = resolve_file("parquet_file")
        try:
            manifest_bytes = manifest_path.read_bytes()
            manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
            if manifest_hash.casefold() != str(entry.get("manifest_sha256") or "").casefold():
                raise ValueError(f"{series_id} snapshot manifest SHA-256 mismatch.")
            snapshot = json.loads(manifest_bytes.decode("utf-8-sig"))
        except (OSError, json.JSONDecodeError, UnicodeError) as exc:
            raise RuntimeError(f"Cannot verify {series_id} snapshot manifest: {exc}") from exc

        if (
            not isinstance(snapshot, dict)
            or snapshot.get("artifact_type") != "collector_v4_read_only_snapshot"
            or str(snapshot.get("series_id") or "") != series_id
        ):
            raise ValueError(f"{series_id} snapshot manifest identity is invalid.")
        expected_parquet_hash = str(snapshot.get("snapshot_parquet_sha256") or "").casefold()
        indexed_parquet_hash = str(entry.get("parquet_sha256") or "").casefold()
        if not expected_parquet_hash or expected_parquet_hash != indexed_parquet_hash:
            raise ValueError(f"{series_id} snapshot Parquet hash does not match the run snapshot index.")
        try:
            actual_parquet_hash = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
        except OSError as exc:
            raise RuntimeError(f"Cannot read {series_id} immutable snapshot Parquet: {exc}") from exc
        if actual_parquet_hash.casefold() != expected_parquet_hash:
            raise ValueError(f"{series_id} snapshot Parquet SHA-256 mismatch.")

        frame = pd.read_parquet(parquet_path)
        required_columns = {"series_id", "timestamp_ms", "value", "source_quality"}
        missing = sorted(required_columns - set(frame.columns))
        if missing:
            raise ValueError(f"{series_id} snapshot Parquet is missing columns: {missing}")
        frame = frame.loc[frame["series_id"].astype(str).eq(series_id)].copy()
        timestamps = pd.to_numeric(frame["timestamp_ms"], errors="coerce")
        values = pd.to_numeric(frame["value"], errors="coerce")
        valid = (
            timestamps.notna()
            & values.notna()
            & np.isfinite(timestamps.to_numpy(dtype=np.float64))
            & np.isfinite(values.to_numpy(dtype=np.float64))
            & (timestamps >= int(lower_ms))
            & (timestamps <= int(upper_ms))
        )
        frame = frame.loc[valid].copy()
        frame["timestamp_ms"] = pd.to_numeric(frame["timestamp_ms"], errors="coerce").astype("int64")
        frame = frame.sort_values("timestamp_ms").reset_index(drop=True)
        if frame.empty:
            raise ValueError(
                f"{series_id} immutable snapshot contains no observations in the configured "
                f"{(upper_ms - lower_ms) / DAY_MS:.1f}-day Replay context."
            )
        if frame["timestamp_ms"].duplicated().any():
            raise ValueError(f"{series_id} immutable snapshot contains duplicate source timestamps.")

        rows = [
            {
                "timestamp_ms": int(row["timestamp_ms"]),
                "value": float(row["value"]),
                "source_quality": str(row.get("source_quality") or "unknown"),
            }
            for row in frame.to_dict(orient="records")
        ]
        source_audit = {
            **snapshot,
            "snapshot_reused": True,
            "snapshot_manifest_file": str(manifest_path),
            "snapshot_parquet_file": str(parquet_path),
            "snapshot_index_file": str(index_path),
            "replay_context_start_ms": int(lower_ms),
            "replay_context_end_ms": int(upper_ms),
            "replay_rows": len(rows),
        }
        loaded[series_id] = (rows, source_audit)
    return loaded


def utc_iso(timestamp_ms: int) -> str:
    return datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc).isoformat()


def _consecutive_duration(timestamps: np.ndarray, mask: np.ndarray) -> dict[str, int]:
    longest_ms = 0
    longest_count = 0
    current_start = 0
    current_count = 0
    previous = None
    for timestamp, active in zip(timestamps, mask):
        timestamp = int(timestamp)
        if previous is not None and timestamp - previous > GRID_MS * 1.5:
            if current_count:
                longest_ms = max(longest_ms, previous - current_start)
                longest_count = max(longest_count, current_count)
            current_start = 0
            current_count = 0
        if active:
            if current_count == 0:
                current_start = timestamp
            current_count += 1
        elif current_count:
            longest_ms = max(longest_ms, previous - current_start)
            longest_count = max(longest_count, current_count)
            current_start = 0
            current_count = 0
        previous = timestamp
    if current_count and previous is not None:
        longest_ms = max(longest_ms, previous - current_start)
        longest_count = max(longest_count, current_count)
    return {"max_duration_ms": int(longest_ms), "max_consecutive_points": int(longest_count)}


def _alert_time_metrics(frame: pd.DataFrame) -> dict[str, float | None]:
    """Measure alert occupancy over observed elapsed time, excluding data gaps."""
    if frame.empty or len(frame) < 2:
        return {
            "warning_time_pct": None,
            "critical_time_pct": None,
            "observed_time_ms": 0.0,
        }
    ordered = frame.sort_values("timestamp_ms")
    timestamps = ordered["timestamp_ms"].to_numpy(dtype=np.int64)
    statuses = ordered["anomaly_status"].astype(str).to_numpy()
    elapsed = np.diff(timestamps)
    valid = (elapsed > 0) & (elapsed <= GRID_MS * 1.5)
    observed = float(elapsed[valid].sum())
    if observed <= 0:
        return {
            "warning_time_pct": None,
            "critical_time_pct": None,
            "observed_time_ms": 0.0,
        }
    left_status = statuses[:-1]
    warning = np.isin(left_status, ["WARNING", "CRITICAL"])
    critical = left_status == "CRITICAL"
    return {
        "warning_time_pct": round(float(elapsed[valid & warning].sum() / observed * 100), 4),
        "critical_time_pct": round(float(elapsed[valid & critical].sum() / observed * 100), 4),
        "observed_time_ms": observed,
    }


def _fixed_two_hour_coverage(selected: pd.DataFrame) -> dict[str, Any]:
    """Return per-2-hour-window empirical coverage summaries for 50/80/95 bands."""
    result: dict[str, Any] = {
        "minimum_points_per_2h_window": 50,
        "minimum_time_span_ms_per_2h_window": 90 * 60_000,
    }
    if selected.empty:
        for level in (50, 80, 95):
            result[f"coverage_{level}_2h_windows"] = 0
            result[f"coverage_{level}_2h_median_pct"] = None
            result[f"coverage_{level}_2h_p10_pct"] = None
            result[f"coverage_{level}_2h_p90_pct"] = None
        return result

    work = selected.copy()
    work["_two_hour_window"] = (
        work["timestamp_ms"].to_numpy(dtype=np.int64) // (2 * 60 * 60 * 1000)
    )
    for level in (50, 80, 95):
        lower = f"lower_{level}"
        upper = f"upper_{level}"
        window_coverages: list[float] = []
        for _, group in work.groupby("_two_hour_window", sort=True):
            actual = group["value_raw"].to_numpy(dtype=np.float64)
            lows = group[lower].to_numpy(dtype=np.float64)
            highs = group[upper].to_numpy(dtype=np.float64)
            valid = (
                np.isfinite(actual) & np.isfinite(lows) & np.isfinite(highs)
                & (lows <= highs)
            )
            # Require a substantially complete, near-contiguous 2-hour slice.
            valid_timestamps = group["timestamp_ms"].to_numpy(dtype=np.int64)[valid]
            if (
                int(valid.sum()) < 50
                or int(valid_timestamps[-1] - valid_timestamps[0]) < 90 * 60_000
            ):
                continue
            window_coverages.append(float(
                ((actual[valid] >= lows[valid]) & (actual[valid] <= highs[valid])).mean() * 100
            ))
        result[f"coverage_{level}_2h_windows"] = len(window_coverages)
        result[f"coverage_{level}_2h_median_pct"] = (
            round(float(np.median(window_coverages)), 3) if window_coverages else None
        )
        result[f"coverage_{level}_2h_p10_pct"] = (
            round(float(np.quantile(window_coverages, 0.10)), 3) if window_coverages else None
        )
        result[f"coverage_{level}_2h_p90_pct"] = (
            round(float(np.quantile(window_coverages, 0.90)), 3) if window_coverages else None
        )
    return result


def calculate_metrics(frame: pd.DataFrame) -> dict[str, Any]:
    alert_metrics = _alert_time_metrics(frame)
    if frame.empty:
        selected = frame.copy()
    else:
        selected = frame.loc[frame["status"].eq("READY")].copy()
    if selected.empty:
        return {
            "ready_points": 0,
            "wape_pct": None,
            "bias_expected_minus_actual_pct": None,
            "coverage_50_pct": None,
            "coverage_80_pct": None,
            "coverage_95_pct": None,
            "median_relative_95_width_pct": None,
            "median_abs_s95": None,
            "max_outside_95_duration_ms": 0,
            "max_outside_95_points": 0,
            "level_absorption_ratio": None,
            "score": None,
            "baseline_warning_time_pct": alert_metrics["warning_time_pct"],
            "baseline_critical_time_pct": alert_metrics["critical_time_pct"],
            "observed_time_ms": alert_metrics["observed_time_ms"],
            **_fixed_two_hour_coverage(selected),
        }

    actual = selected["value_raw"].to_numpy(dtype=np.float64)
    expected = selected["expected"].to_numpy(dtype=np.float64)
    error = expected - actual
    denominator = float(np.abs(actual).sum())
    wape = float(np.abs(error).sum() / denominator * 100) if denominator > 0 else None
    bias = float(error.sum() / denominator * 100) if denominator > 0 else None

    def coverage(lower: str, upper: str) -> float | None:
        lows = selected[lower].to_numpy(dtype=np.float64)
        highs = selected[upper].to_numpy(dtype=np.float64)
        valid = np.isfinite(lows) & np.isfinite(highs) & (lows <= highs)
        if not valid.any():
            return None
        return float(((actual[valid] >= lows[valid]) & (actual[valid] <= highs[valid])).mean() * 100)

    coverage50 = coverage("lower_50", "upper_50")
    coverage80 = coverage("lower_80", "upper_80")
    coverage95 = coverage("lower_95", "upper_95")
    width = (
        selected["upper_95"].to_numpy(dtype=np.float64)
        - selected["lower_95"].to_numpy(dtype=np.float64)
    )
    width_valid = np.isfinite(width) & np.isfinite(expected) & (expected > 0)
    relative_width = (
        float(np.median(width[width_valid] / expected[width_valid]) * 100)
        if width_valid.any() else None
    )
    s95 = selected["s95"].to_numpy(dtype=np.float64)
    finite_score = np.isfinite(s95)
    median_abs_s95 = float(np.median(np.abs(s95[finite_score]))) if finite_score.any() else None

    outside = (
        (np.isfinite(s95) & (np.abs(s95) > 1.0))
        | selected["seasonal_reference_break"].fillna(False).to_numpy(dtype=bool)
    )
    duration = _consecutive_duration(
        selected["timestamp_ms"].to_numpy(dtype=np.int64), outside
    )
    residual = selected["residual"].to_numpy(dtype=np.float64)
    level = selected["level"].to_numpy(dtype=np.float64)
    informative = np.isfinite(residual) & np.isfinite(level) & (np.abs(residual) >= 0.05)
    absorption = (
        float(np.median(np.abs(level[informative]) / np.maximum(np.abs(residual[informative]), 1e-9)))
        if informative.any() else None
    )
    absorption_penalty = (
        10.0 * max(0.0, 0.25 - absorption)
        if absorption is not None else 0.0
    )

    if wape is None or bias is None or coverage50 is None or coverage80 is None or coverage95 is None:
        score = None
    else:
        score = (
            wape
            + 0.25 * abs(bias)
            + 0.05 * abs(coverage50 - 50.0)
            + 0.08 * abs(coverage80 - 80.0)
            + 0.12 * abs(coverage95 - 95.0)
            + 0.25 * (relative_width or 0.0)
            + 0.10 * duration["max_duration_ms"] / 60_000
            + absorption_penalty
        )

    return {
        "ready_points": int(len(selected)),
        "wape_pct": round(wape, 4) if wape is not None else None,
        "bias_expected_minus_actual_pct": round(bias, 4) if bias is not None else None,
        "coverage_50_pct": round(coverage50, 3) if coverage50 is not None else None,
        "coverage_80_pct": round(coverage80, 3) if coverage80 is not None else None,
        "coverage_95_pct": round(coverage95, 3) if coverage95 is not None else None,
        "median_relative_95_width_pct": round(relative_width, 4) if relative_width is not None else None,
        "median_abs_s95": round(median_abs_s95, 4) if median_abs_s95 is not None else None,
        "max_outside_95_duration_ms": duration["max_duration_ms"],
        "max_outside_95_points": duration["max_consecutive_points"],
        "level_absorption_ratio": round(absorption, 4) if absorption is not None else None,
        "level_absorption_penalty": round(absorption_penalty, 4),
        "baseline_warning_time_pct": alert_metrics["warning_time_pct"],
        "baseline_critical_time_pct": alert_metrics["critical_time_pct"],
        "observed_time_ms": alert_metrics["observed_time_ms"],
        **_fixed_two_hour_coverage(selected),
        "score": round(float(score), 5) if score is not None else None,
    }


def profile_config(
    base_config: dict[str, Any],
    series_id: str,
    window_hours: float,
    exclusion_hours: float,
    minimum_samples: int,
) -> dict[str, Any]:
    config = dict(base_config)
    profiles = dict(config.get("level_profiles") or {})
    existing_profile = profiles.get(series_id)
    preserved_controls = (
        {
            key: existing_profile[key]
            for key in (
                "level_admission_sigma_limit",
                "level_admission_sigma_floor_log",
                "level_winsorization_passes",
                "level_winsor_radius_floor_log",
            )
            if key in existing_profile
        }
        if isinstance(existing_profile, dict) else {}
    )
    profiles[series_id] = {
        **preserved_controls,
        "level_window_hours": float(window_hours),
        "level_exclusion_hours": float(exclusion_hours),
        "minimum_level_samples": int(minimum_samples),
        "selection_status": "replay_candidate",
    }
    config["level_profiles"] = profiles
    return config


def candidate_level_profile(
    window_hours: float,
    current_window: float,
    current_exclusion: float,
    current_minimum: int,
) -> tuple[float, int]:
    """Return the standard candidate controls for one Level window."""
    if abs(float(window_hours) - 1.0) < 1e-9:
        # The 1h research candidate is a deliberate 45-minute evidence
        # window with 20 accepted two-minute samples. When this differs from
        # the configured operational profile, both must be replayed separately.
        return 0.25, 20
    exclusion = min(float(current_exclusion), float(window_hours) / 2.0)
    available_slots = max(1.0, (float(window_hours) - exclusion) * 30.0)
    minimum = (
        int(current_minimum)
        if abs(float(window_hours) - float(current_window)) < 1e-9
        else max(4, int(round(available_slots * 0.55)))
    )
    return exclusion, minimum


def candidate_profile_specs(
    candidate_windows: tuple[float, ...] | list[float],
    current_window: float,
    current_exclusion: float,
    current_minimum: int,
) -> list[tuple[float, float, int]]:
    """Return unique candidates and always retain the exact configured profile.

    The one-hour research candidate may intentionally use 0.25h/20 samples,
    while a deployed one-hour profile may use different controls. The latter
    must remain the true control in selection/holdout comparisons.
    """
    specs: list[tuple[float, float, int]] = []
    for window in sorted(set(float(value) for value in candidate_windows)):
        exclusion, minimum = candidate_level_profile(
            window, current_window, current_exclusion, current_minimum
        )
        candidate = (float(window), float(exclusion), int(minimum))
        if not any(
            abs(candidate[0] - item[0]) < 1e-9
            and abs(candidate[1] - item[1]) < 1e-9
            and candidate[2] == item[2]
            for item in specs
        ):
            specs.append(candidate)

    current = (
        float(current_window), float(current_exclusion), int(current_minimum)
    )
    if not any(
        abs(current[0] - item[0]) < 1e-9
        and abs(current[1] - item[1]) < 1e-9
        and current[2] == item[2]
        for item in specs
    ):
        specs.append(current)
    return sorted(specs, key=lambda item: (item[0], item[1], item[2]))


def _profile_key(window_hours: float, exclusion_hours: float, minimum_samples: int) -> str:
    return (
        f"{float(window_hours):g}h__{float(exclusion_hours):g}h__"
        f"{int(minimum_samples)}"
    )


def _same_profile(
    left: tuple[float, float, int],
    right: tuple[float, float, int],
) -> bool:
    return (
        abs(float(left[0]) - float(right[0])) < 1e-9
        and abs(float(left[1]) - float(right[1])) < 1e-9
        and int(left[2]) == int(right[2])
    )


def _attach_replay_baseline(
    prepared: pd.DataFrame,
    series_id: str,
    core_baseline_store: Any | None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Match the live Formula V4 baseline-source policy exactly."""
    is_shad_rubika_formula = str(series_id) in {
        "SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"
    }
    return _attach_active_core_baseline(
        prepared,
        series_id,
        core_baseline_store,
        use_core_baseline=not is_shad_rubika_formula,
        allow_unactivated_candidate=not is_shad_rubika_formula,
    )


def build_profile(
    prepared: pd.DataFrame,
    formula_config: dict[str, Any],
    series_id: str,
    window_hours: float,
    exclusion_hours: float,
    minimum_samples: int,
    *,
    calibration_output_start_ms: int | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    cfg = profile_config(
        formula_config, series_id, window_hours, exclusion_hours, minimum_samples
    )
    return build_formula_v3_walk_forward(
        prepared,
        config=cfg,
        calibration_output_start_ms=calibration_output_start_ms,
    )


def synthetic_event(
    prepared: pd.DataFrame,
    event: str,
) -> tuple[pd.DataFrame, int, int]:
    """Inject a deterministic event with an observable post-event recovery period."""
    frame = prepared.copy()
    values = frame["value"].to_numpy(dtype=np.float64).copy()
    count = len(values)
    timestamps = frame["baseline_slot_timestamp_ms"].to_numpy(dtype=np.int64)
    slots_per_hour = 30
    slots_per_day = 24 * slots_per_hour

    if event in {"spike_up_30", "spike_down_30"}:
        # Put the isolated event three days before the end so recovery is measurable.
        index = count - 3 * slots_per_day
        values[index] *= 1.30 if event == "spike_up_30" else 0.70
        start_index = end_index = index
    elif event in {"ramp_up_30", "ramp_down_30"}:
        # Four-hour ramp followed by at least two days of unchanged source regime.
        size = 4 * slots_per_hour
        start_index = count - (2 * slots_per_day + size)
        end_index = start_index + size - 1
        factor = np.linspace(
            1.0, 1.30 if event == "ramp_up_30" else 0.70, size
        )
        values[start_index:end_index + 1] *= factor
    elif event in {"persistent_up_30", "persistent_down_30"}:
        # Four-day persistent shift, followed by two days of baseline recovery.
        size = 4 * slots_per_day
        start_index = count - (6 * slots_per_day)
        end_index = start_index + size - 1
        values[start_index:end_index + 1] *= (
            1.30 if event == "persistent_up_30" else 0.70
        )
    else:
        raise ValueError(f"Unknown anomaly scenario: {event}")

    frame["value"] = values
    return frame, int(timestamps[start_index]), int(timestamps[end_index])


def evaluate_anomaly_scenario(
    prepared: pd.DataFrame,
    formula_config: dict[str, Any],
    series_id: str,
    profile: dict[str, Any],
    event: str,
    baseline_model: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Measure only the effect introduced by the synthetic event.

    The clean and injected runs use identical timestamps and profile settings.
    Natural evidence/alerts already present in the clean run are subtracted from
    the injected run before detection delay is measured.
    """
    changed, event_start, event_end = synthetic_event(prepared, event)
    cfg = profile_config(
        formula_config,
        series_id,
        profile["level_window_hours"],
        profile["level_exclusion_hours"],
        profile["minimum_level_samples"],
    )
    # Keep the preceding fallback-calibration window materialized here because
    # it also preserves any anomaly persistence streak already active before
    # the injected event. Candidate-selection and live-tail optimizations must
    # not reset that state in counterfactual alert tests.
    scenario_calibration_start_ms = (
        int(event_start)
        - int(max(1.0, float(cfg.get("calibration_fallback_days", 14))) * DAY_MS)
        - GRID_MS
    )
    if baseline_model is None:
        baseline_model, _ = build_formula_v3_walk_forward(
            prepared,
            config=cfg,
            calibration_output_start_ms=scenario_calibration_start_ms,
        )
    model, metadata = build_formula_v3_walk_forward(
        changed,
        config=cfg,
        calibration_output_start_ms=scenario_calibration_start_ms,
    )

    baseline = baseline_model.set_index("timestamp_ms").reindex(model["timestamp_ms"])
    baseline_evidence = (
        (baseline["s95"].abs().to_numpy(dtype=np.float64) > 1.0)
        | baseline["seasonal_reference_break"].fillna(False).to_numpy(dtype=bool)
    )
    injected_evidence = (
        (model["s95"].abs().to_numpy(dtype=np.float64) > 1.0)
        | model["seasonal_reference_break"].fillna(False).to_numpy(dtype=bool)
    )
    induced_evidence = injected_evidence & ~baseline_evidence
    baseline_alert = baseline["anomaly_status"].astype(str).isin(
        ["WARNING", "CRITICAL"]
    ).to_numpy(dtype=bool)
    injected_alert = model["anomaly_status"].astype(str).isin(
        ["WARNING", "CRITICAL"]
    ).to_numpy(dtype=bool)
    induced_warning = injected_alert & ~baseline_alert
    baseline_critical = baseline["anomaly_status"].astype(str).eq("CRITICAL").to_numpy(dtype=bool)
    injected_critical = model["anomaly_status"].astype(str).eq("CRITICAL").to_numpy(dtype=bool)
    induced_critical = injected_critical & ~baseline_critical
    induced_alert = induced_warning | induced_critical

    timestamps = model["timestamp_ms"].to_numpy(dtype=np.int64)
    event_mask = (timestamps >= event_start) & (timestamps <= event_end)
    event_indices = np.flatnonzero(event_mask)
    if not event_indices.size:
        raise RuntimeError(f"Synthetic event window is absent from replay output: {event}")

    def first_timestamp(
        mask: np.ndarray,
        include_post_event: bool = False,
    ) -> int | None:
        eligible = (
            timestamps >= event_start if include_post_event else event_mask
        )
        positions = np.flatnonzero(mask & eligible)
        return int(timestamps[positions[0]]) if positions.size else None

    # Evidence is measured inside the injected event. Persistence alerts are
    # tracked from injection onward because a single spike can cause a delayed
    # warning even after its one-point event window has ended.
    first = first_timestamp(induced_evidence)
    first_warning = first_timestamp(induced_warning, include_post_event=True)
    first_critical = first_timestamp(induced_critical, include_post_event=True)

    event_frame = model.iloc[event_indices]
    baseline_event = baseline.iloc[event_indices]
    seasonal_preservation_ratio = float(
        event_frame["seasonal_reference_break"].fillna(False).mean()
    )
    event_end_position = int(event_indices[-1])
    event_start_position = int(event_indices[0])

    def absorption_ratio(point: pd.Series) -> float | None:
        level_value = finite(point.get("level"))
        residual_value = finite(point.get("residual"))
        if level_value is None or residual_value is None:
            return None
        return abs(level_value) / max(abs(residual_value), 1e-9)

    last = model.iloc[-1]
    event_end_point = model.iloc[event_end_position]
    baseline_event_end = baseline_event.iloc[-1]
    absorption_at_event_end = absorption_ratio(event_end_point)
    level_change_start = finite(
        abs(
            float(model.iloc[event_start_position]["level"])
            - float(baseline_event.iloc[0]["level"])
        )
    )
    level_change_end = finite(
        abs(
            float(event_end_point["level"])
            - float(baseline_event_end["level"])
        )
    )

    recovery_ms = None
    post_event_positions = np.flatnonzero(timestamps > event_end)
    for offset in range(0, max(0, len(post_event_positions) - 2)):
        positions = post_event_positions[offset:offset + 3]
        if len(positions) < 3:
            break
        if np.any(np.diff(timestamps[positions]) > GRID_MS * 1.5):
            continue
        if (
            not bool(induced_evidence[positions].any())
            and not bool(induced_alert[positions].any())
        ):
            recovery_ms = int(timestamps[positions[-1]]) - event_end
            break

    induced_after = induced_evidence & (timestamps >= event_start)
    excursion = _consecutive_duration(timestamps[timestamps >= event_start], induced_after[timestamps >= event_start])
    base_alert_metrics = _alert_time_metrics(baseline_model)
    baseline_event_evidence_pct = float(baseline_evidence[event_mask].mean() * 100)
    baseline_event_warning_pct = float(baseline_alert[event_mask].mean() * 100)

    return {
        "scenario": event,
        "detected": first is not None,
        "first_evidence_delay_ms": first - event_start if first is not None else None,
        "first_warning_delay_ms": first_warning - event_start if first_warning is not None else None,
        "first_critical_delay_ms": first_critical - event_start if first_critical is not None else None,
        "level_change_log_at_event_start": round(level_change_start, 6) if level_change_start is not None else None,
        "level_change_log_at_event_end": round(level_change_end, 6) if level_change_end is not None else None,
        "level_absorption_ratio_at_event_end": (
            round(absorption_at_event_end, 4) if absorption_at_event_end is not None else None
        ),
        "seasonal_reference_preserved": seasonal_preservation_ratio >= 0.80,
        "seasonal_reference_preserved_ratio_during_event": round(seasonal_preservation_ratio, 4),
        "baseline_natural_evidence_pct_during_event": round(baseline_event_evidence_pct, 4),
        "baseline_natural_warning_pct_during_event": round(baseline_event_warning_pct, 4),
        "baseline_normal_history_warning_time_pct": base_alert_metrics["warning_time_pct"],
        "baseline_baseline_critical_time_pct": base_alert_metrics["critical_time_pct"],
        "induced_max_outside_duration_ms": excursion["max_duration_ms"],
        "recovery_delay_ms": recovery_ms,
        "final_level_log1p": round(float(last["level"]), 6) if finite(last["level"]) is not None else None,
        "final_seasonal_reference_score": round(float(last["seasonal_reference_score"]), 4)
        if finite(last["seasonal_reference_score"]) is not None else None,
        "final_alert": str(last["anomaly_status"]),
        "rows_ready": int(metadata.get("diagnostics", {}).get("rows_ready", 0)),
        "counterfactual_replay": True,
    }




def evaluate_selected_persistent_scenarios(
    prepared: pd.DataFrame,
    formula_config: dict[str, Any],
    series_id: str,
    selected_profile: dict[str, Any],
    selected_window_hours: float,
    baseline_model: pd.DataFrame,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Run persistent-shift guardrails only for the profile actually evaluated.

    ``evaluate_replay_guardrails`` consumes only the selected profile key. The
    previous implementation also replayed both persistent events for every
    losing candidate (typically four extra profiles), adding full-history model
    builds without affecting profile ranking, holdout metrics, or acceptance.
    """
    profile_key = f"{float(selected_window_hours):g}h"
    report: dict[str, dict[str, dict[str, Any]]] = {}
    for scenario in ("persistent_up_30", "persistent_down_30"):
        report[scenario] = {
            profile_key: evaluate_anomaly_scenario(
                prepared,
                formula_config,
                series_id,
                selected_profile,
                scenario,
                baseline_model=baseline_model,
            )
        }
    return report


def evaluate_data_quality_scenarios(
    prepared: pd.DataFrame,
    formula_config: dict[str, Any],
    series_id: str,
    profile: dict[str, Any],
    now_ms: int,
    expected_lag_seconds: float,
    reference_model: pd.DataFrame | None = None,
) -> dict[str, Any]:
    values = prepared["value"].to_numpy(dtype=np.float64)
    timestamps = prepared["baseline_slot_timestamp_ms"].to_numpy(dtype=np.int64)
    gap_start = max(1, len(prepared) - 600)
    gap_intervals = min(150, max(1, len(prepared) - gap_start - 1))
    if gap_intervals < 2:
        raise ValueError("Replay needs enough trailing data to inject a five-hour gap.")
    resume_index = gap_start + gap_intervals
    resume_timestamp = int(timestamps[resume_index])
    gap_duration_ms = resume_timestamp - int(timestamps[gap_start - 1])
    removed_gap_rows = max(0, gap_intervals - 1)

    flatline = prepared.copy()
    flatline.loc[flatline.index[-31:], "value"] = float(values[-31])
    profile_cfg = profile_config(
        formula_config,
        series_id,
        profile["level_window_hours"],
        profile["level_exclusion_hours"],
        profile["minimum_level_samples"],
    )
    fallback_days = max(
        1.0, float(profile_cfg.get("calibration_fallback_days", 14))
    )
    flat_calibration_start = (
        int(timestamps[-31]) - int(fallback_days * DAY_MS) - GRID_MS
    )
    gap_calibration_start = (
        int(timestamps[gap_start]) - int(fallback_days * DAY_MS) - GRID_MS
    )
    if reference_model is None:
        reference_model, _ = build_formula_v3_walk_forward(
            prepared,
            config=profile_cfg,
            calibration_output_start_ms=min(
                flat_calibration_start, gap_calibration_start
            ),
        )
    # Flatline acceptance reads only data_quality_status, which is independent
    # of empirical-band materialization. Do not spend time sorting calibration
    # pools for 14 days of bands that this check never consumes.
    flat_model, _ = build_formula_v3_walk_forward(
        flatline,
        config=profile_cfg,
        calibration_output_start_ms=int(timestamps[-1]) + GRID_MS,
    )
    flatline_detected = bool(flat_model["data_quality_status"].eq("FLATLINE").any())

    gap = prepared.copy()
    # Five-hour source gap: the resumed point must not inherit the old
    # six-hour Sessions Level sample count or stale READY status.
    gap = gap.drop(gap.index[gap_start:resume_index]).reset_index(drop=True)
    gap_model, _ = build_formula_v3_walk_forward(
        gap,
        config=profile_cfg,
        calibration_output_start_ms=gap_calibration_start,
    )
    gap_detected = bool(gap_model["data_quality_status"].eq("DATA_GAP").any())
    gap_resume_rows = gap_model.loc[gap_model["timestamp_ms"].eq(resume_timestamp)]
    gap_resume_point = gap_resume_rows.iloc[0] if not gap_resume_rows.empty else None

    reference_resume_rows = reference_model.loc[
        reference_model["timestamp_ms"].eq(resume_timestamp)
    ]
    reference_resume_point = (
        reference_resume_rows.iloc[0] if not reference_resume_rows.empty else None
    )

    gap_level_samples = (
        int(gap_resume_point["level_sample_count"])
        if gap_resume_point is not None else None
    )
    gap_level_staleness_ms = (
        finite(gap_resume_point.get("level_staleness_ms"))
        if gap_resume_point is not None else None
    )
    gap_level_freshness_passed = bool(
        gap_resume_point is not None
        and gap_level_samples is not None
        and gap_level_samples < int(profile["minimum_level_samples"])
        and str(gap_resume_point.get("status")) != "READY"
        and gap_level_staleness_ms is not None
        and gap_level_staleness_ms > 0
    )
    normal_confidence_score = (
        finite(reference_resume_point.get("confidence_score"))
        if reference_resume_point is not None else None
    )
    gap_confidence_score = (
        finite(gap_resume_point.get("confidence_score"))
        if gap_resume_point is not None else None
    )
    gap_confidence_reduced = bool(
        normal_confidence_score is not None
        and gap_confidence_score is not None
        and gap_confidence_score < normal_confidence_score
    )

    raw_rows = [
        {"source_ts": int(ts), "raw_value": float(value), "grid_status": "unknown"}
        for ts, value in zip(timestamps, values)
    ]
    duplicated_rows = raw_rows + [dict(raw_rows[-1])]
    deduplicated = _normalise_observations(duplicated_rows)
    duplicate_removed = len(duplicated_rows) - len(deduplicated)

    shifted_rows = [dict(row) for row in raw_rows]
    for row in shifted_rows[-30:]:
        row["source_ts"] += 60_000
    shifted = _normalise_observations(shifted_rows)
    shifted_canonical = bool(
        not shifted.empty
        and np.all(
            shifted["baseline_slot_timestamp_ms"].to_numpy(dtype=np.int64) % GRID_MS == 60_000
        )
    )

    # Exercise the exact production feed freshness function with a synthetic
    # old source timestamp. This is an integration check, not a boolean age demo.
    synthetic_age_seconds = float(expected_lag_seconds) + 120.0
    synthetic_latest_ms = int(time.time() * 1000 - synthetic_age_seconds * 1000)
    freshness_points = [{
        "timestamp_ms": synthetic_latest_ms,
        "data_quality_status": "OK",
        "confidence": "HIGH",
        "confidence_score": 0.99,
    }]
    freshness_diagnostics: dict[str, Any] = {}
    _apply_feed_freshness(
        freshness_points,
        freshness_diagnostics,
        ROOT,
        series_id,
        synthetic_latest_ms,
    )
    actual_stale_detected = bool(
        freshness_diagnostics.get("source_feed_status") == "STALE"
        and freshness_points[0].get("data_quality_status") == "STALE_FEED"
        and freshness_points[0].get("confidence") == "LOW"
    )

    return {
        "flatline_1h": {
            "detected": flatline_detected,
            "rows_marked": int(flat_model["data_quality_status"].eq("FLATLINE").sum()),
        },
        "data_gap_5h": {
            "detected": gap_detected,
            "source_rows_removed": int(removed_gap_rows),
            "gap_duration_ms": int(gap_duration_ms),
            "first_resumed_timestamp_ms": resume_timestamp,
            "first_resumed_level_samples": gap_level_samples,
            "first_resumed_level_staleness_ms": gap_level_staleness_ms,
            "first_resumed_status": (
                str(gap_resume_point.get("status")) if gap_resume_point is not None else None
            ),
            "first_resumed_confidence": (
                str(gap_resume_point.get("confidence")) if gap_resume_point is not None else None
            ),
            "normal_confidence_score": normal_confidence_score,
            "gap_confidence_score": gap_confidence_score,
            "level_freshness_guard_passed": gap_level_freshness_passed,
            "confidence_reduced": gap_confidence_reduced,
        },
        "stale_feed": {
            "age_seconds": freshness_diagnostics.get("source_feed_age_seconds"),
            "expected_lag_limit_seconds": freshness_diagnostics.get("source_feed_limit_seconds"),
            "status": freshness_diagnostics.get("source_feed_status", "UNKNOWN"),
        },
        "duplicate_timestamp": {
            "detected_and_deduplicated": duplicate_removed == 1,
            "duplicate_rows_removed": duplicate_removed,
        },
        "timestamp_shift_60s": {
            "canonical_grid_restored": shifted_canonical,
            "model_rows_before": len(raw_rows),
            "model_rows_after": len(shifted),
            "shifted_source_timestamps": 30,
        },
        "stale_feed_injection": {
            "synthetic_age_seconds": round(synthetic_age_seconds, 1),
            "limit_seconds": freshness_diagnostics.get("source_feed_limit_seconds"),
            "detected": actual_stale_detected,
            "source_feed_status": freshness_diagnostics.get("source_feed_status"),
            "point_data_quality_status": freshness_points[0].get("data_quality_status"),
        },
    }






def validate_profile_apply_readiness(
    requested_series: list[str],
    registered_series: set[str],
    series_report: dict[str, Any],
) -> list[str]:
    """Require both Shad/Rubika profiles to pass data, Baseline and replay gates."""
    required = [
        series_id for series_id in PROFILE_APPLY_REQUIRED_SERIES
        if series_id in registered_series
    ]
    failures: list[str] = []
    missing_requested = sorted(set(required) - set(requested_series))
    if missing_requested:
        failures.append(
            "Both Shad/Rubika model series must be included in the same --apply run; "
            f"missing: {', '.join(missing_requested)}."
        )
    if not required:
        failures.append(
            "Neither required Shad/Rubika Formula V4 series is registered."
        )
    for series_id in required:
        result = series_report.get(series_id)
        if not isinstance(result, dict) or result.get("status") != "REPLAY_COMPLETED":
            status = result.get("status") if isinstance(result, dict) else "not_requested"
            failures.append(
                f"{series_id}: a complete 28-day selection + 7-day holdout replay "
                f"is required (status={status})."
            )
            continue

        baseline = result.get("active_core_baseline") or {}
        baseline_status = str(baseline.get("status") or "")
        accepted_reference_statuses = {
            "active", "candidate_not_activated", "six_week_reference"
        }
        if baseline_status not in accepted_reference_statuses:
            failures.append(
                f"{series_id}: no validated Core Baseline or sufficiently supported "
                f"causal six-week reference was available (status={baseline_status or 'unknown'})."
            )
        coverage = finite(baseline.get("coverage_ratio"))
        if coverage is None or coverage < 0.80:
            coverage_label = (
                "causal six-week reference"
                if baseline_status == "six_week_reference"
                else "Core Baseline READY-slot"
            )
            failures.append(
                f"{series_id}: {coverage_label} coverage must be at least "
                f"80% (observed={coverage})."
            )
        if baseline_status == "six_week_reference":
            selection_reference_coverage = finite(
                baseline.get("selection_reference_coverage_ratio")
            )
            holdout_reference_coverage = finite(
                baseline.get("holdout_reference_coverage_ratio")
            )
            if (
                selection_reference_coverage is None
                or selection_reference_coverage < 0.80
                or holdout_reference_coverage is None
                or holdout_reference_coverage < 0.80
            ):
                failures.append(
                    f"{series_id}: causal six-week reference must cover at least 80% "
                    "of both the 28-day selection and 7-day holdout windows."
                )

        acceptance = result.get("replay_acceptance") or {}
        if acceptance.get("passed") is not True:
            failures.append(
                f"{series_id}: replay stress/data-quality guardrails did not pass."
            )
        if result.get("best_selection_candidate") is None:
            failures.append(
                f"{series_id}: no candidate had sufficient READY coverage in both "
                "selection and holdout windows."
            )
        profile = result.get("selected_profile") or {}
        for key in (
            "level_window_hours",
            "level_exclusion_hours",
            "minimum_level_samples",
        ):
            if finite(profile.get(key)) is None:
                failures.append(
                    f"{series_id}: selected profile is missing valid {key}."
                )
                break
    return failures


def evaluate_replay_guardrails(
    stress_report: dict[str, Any],
    data_quality_report: dict[str, Any],
    selected_window_hours: float,
) -> dict[str, Any]:
    """Fail closed on causal event detection, correct alert persistence and feed integrity."""
    profile_key = f"{selected_window_hours:g}h"
    checks: dict[str, bool] = {}

    for scenario in ("persistent_up_30", "persistent_down_30"):
        result = (stress_report.get(scenario) or {}).get(profile_key) or {}
        absorption = finite(result.get("level_absorption_ratio_at_event_end"))
        warning_delay = finite(result.get("first_warning_delay_ms"))
        critical_delay = finite(result.get("first_critical_delay_ms"))
        checks[scenario] = bool(
            result.get("counterfactual_replay") is True
            and result.get("detected") is True
            and result.get("seasonal_reference_preserved") is True
            and absorption is not None
            and absorption >= 0.25
            and warning_delay is not None
            and warning_delay <= 4 * 60_000
            and critical_delay is not None
            and critical_delay <= 18 * 60_000
            and result.get("recovery_delay_ms") is not None
        )

    for scenario in ("spike_up_30", "spike_down_30"):
        result = stress_report.get(scenario) or {}
        delay = finite(result.get("first_evidence_delay_ms"))
        level_delta = finite(result.get("level_change_log_at_event_start"))
        checks[scenario] = bool(
            result.get("counterfactual_replay") is True
            and result.get("detected") is True
            and delay is not None
            and delay <= 4 * 60_000
            # A one-point spike is evidence, not a persistence alert.
            and result.get("first_warning_delay_ms") is None
            and result.get("first_critical_delay_ms") is None
            and level_delta is not None
            and level_delta <= 0.0031
            and result.get("recovery_delay_ms") is not None
        )

    for scenario in ("ramp_up_30", "ramp_down_30"):
        result = stress_report.get(scenario) or {}
        delay = finite(result.get("first_evidence_delay_ms"))
        warning_delay = finite(result.get("first_warning_delay_ms"))
        checks[scenario] = bool(
            result.get("counterfactual_replay") is True
            and result.get("detected") is True
            and delay is not None
            and delay <= 90 * 60_000
            and warning_delay is not None
            and warning_delay <= 94 * 60_000
            and result.get("recovery_delay_ms") is not None
        )

    checks["flatline_1h"] = bool(
        (data_quality_report.get("flatline_1h") or {}).get("detected") is True
    )
    gap = data_quality_report.get("data_gap_5h") or {}
    checks["data_gap_5h"] = bool(gap.get("detected") is True)
    checks["gap_level_freshness"] = bool(gap.get("level_freshness_guard_passed") is True)
    checks["gap_confidence_reduced"] = bool(gap.get("confidence_reduced") is True)
    checks["duplicate_timestamp"] = bool(
        (data_quality_report.get("duplicate_timestamp") or {}).get("detected_and_deduplicated") is True
    )
    checks["timestamp_shift_60s"] = bool(
        (data_quality_report.get("timestamp_shift_60s") or {}).get("canonical_grid_restored") is True
    )
    checks["stale_feed_policy"] = bool(
        (data_quality_report.get("stale_feed_injection") or {}).get("detected") is True
        and (data_quality_report.get("stale_feed_injection") or {}).get("source_feed_status") == "STALE"
    )
    failures = sorted(name for name, passed in checks.items() if not passed)
    return {
        "passed": not failures,
        "checks": checks,
        "failures": failures,
        "selected_window_hours": selected_window_hours,
        "event_detection_policy": "counterfactual_injected_minus_clean",
        "isolated_spike_policy": "evidence_required_warning_and_critical_forbidden",
        "baseline_alert_occupancy_note": "Unmodified telemetry alert occupancy is reported; without incident labels it is not asserted to be a false-positive rate.",
    }




def analyze_tehran_time_of_day_residuals(
    model: pd.DataFrame,
    start_ms: int,
    end_ms: int,
) -> dict[str, Any]:
    """Measure repeatability of signed forecast errors by Tehran hour/weekday.

    This is an evidence report only. It does not add a time-of-day Level term;
    that correction remains deferred until a real-data replay shows recurrence.
    """
    frame = model.loc[
        (model["timestamp_ms"] >= start_ms)
        & (model["timestamp_ms"] < end_ms)
        & model["status"].eq("READY")
    ].copy()
    if frame.empty:
        return {"status": "INSUFFICIENT_READY_ROWS", "strong_hourly_patterns": [], "strong_weekday_hour_patterns": []}

    local = pd.to_datetime(frame["timestamp_ms"], unit="ms", utc=True).dt.tz_convert("Asia/Tehran")
    frame["tehran_hour"] = local.dt.hour.to_numpy()
    frame["tehran_weekday"] = local.dt.dayofweek.to_numpy()
    frame["tehran_date"] = local.dt.strftime("%Y-%m-%d").to_numpy()
    daily = (
        frame.groupby(["tehran_date", "tehran_weekday", "tehran_hour"], as_index=False)
        ["forecast_error"].median()
    )

    hourly = []
    for hour, group in daily.groupby("tehran_hour"):
        values = group["forecast_error"].to_numpy(dtype=np.float64)
        sign_consistency = max(float((values > 0).mean()), float((values < 0).mean()))
        median_error = float(np.median(values))
        row = {
            "tehran_hour": int(hour),
            "days": int(len(values)),
            "median_daily_error_log1p": round(median_error, 6),
            "sign_consistency": round(sign_consistency, 4),
        }
        hourly.append(row)

    weekday_hour = []
    for (weekday, hour), group in daily.groupby(["tehran_weekday", "tehran_hour"]):
        values = group["forecast_error"].to_numpy(dtype=np.float64)
        sign_consistency = max(float((values > 0).mean()), float((values < 0).mean()))
        median_error = float(np.median(values))
        row = {
            "weekday": int(weekday),
            "tehran_hour": int(hour),
            "days": int(len(values)),
            "median_daily_error_log1p": round(median_error, 6),
            "sign_consistency": round(sign_consistency, 4),
        }
        weekday_hour.append(row)

    strong_hourly = [
        row for row in hourly
        if row["days"] >= 14
        and abs(row["median_daily_error_log1p"]) >= 0.02
        and row["sign_consistency"] >= 0.75
    ]
    strong_weekday_hour = [
        row for row in weekday_hour
        if row["days"] >= 3
        and abs(row["median_daily_error_log1p"]) >= 0.02
        and row["sign_consistency"] >= 0.75
    ]
    return {
        "status": "ANALYZED",
        "rows": int(len(frame)),
        "days": int(daily["tehran_date"].nunique()),
        "hourly_summary": sorted(hourly, key=lambda row: abs(row["median_daily_error_log1p"]), reverse=True),
        "weekday_hour_summary": sorted(
            weekday_hour, key=lambda row: abs(row["median_daily_error_log1p"]), reverse=True
        )[:24],
        "strong_hourly_patterns": strong_hourly,
        "strong_weekday_hour_patterns": strong_weekday_hour,
        "correction_policy": "DEFERRED_UNTIL_REPLAY_EVIDENCE",
    }


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    temporary.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series-id", action="append", default=[])
    parser.add_argument("--output-dir", default="reports/formula_v4_replay")
    parser.add_argument(
        "--snapshot-manifest",
        default=None,
        help="Use the exact immutable Collector V4 snapshot index supplied by Baseline Studio.",
    )
    parser.add_argument("--apply", action="store_true", help="persist selected profiles after a passing holdout")
    args = parser.parse_args()

    baseline_path = ROOT / "config" / "baseline.json"
    baseline_cfg = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
    formula_cfg = dict(((baseline_cfg.get("algorithm") or {}).get("formula_v3") or {}))
    if formula_cfg.get("enabled") is not True:
        raise SystemExit("Formula V4 is disabled in config/baseline.json")
    current_profiles = dict(formula_cfg.get("level_profiles") or {})
    level_policy = formula_cfg.get("level_profile_policy") or {}
    candidate_windows = tuple(
        float(value) for value in level_policy.get(
            "candidate_windows_hours", CANDIDATE_WINDOWS_HOURS
        )
    )
    selection_days = int(level_policy.get("minimum_evaluation_days", SELECTION_DAYS))
    holdout_days = int(level_policy.get("holdout_days", HOLDOUT_DAYS))
    hysteresis = float(level_policy.get("hysteresis_min_relative_improvement", HYSTERESIS))
    minimum_change_days = int(level_policy.get(
        "minimum_days_between_profile_changes", MIN_DAYS_BETWEEN_CHANGES
    ))
    history_days = int(formula_cfg.get("history_context_days", HISTORY_DAYS))
    minimum_history_days = formula_v4_minimum_history_days(formula_cfg)
    if (
        not candidate_windows or selection_days < 28 or holdout_days < 7
        or history_days < minimum_history_days
    ):
        raise SystemExit(
            "Formula V4 replay policy requires >=28 selection days, >=7 holdout days, "
            "and >=91 days of history context (42-day reference warm-up + 14-day fallback calibration "
            "+ 28-day selection + 7-day holdout)."
        )
    registry = load_v4_registry(ROOT)
    try:
        registry_config = json.loads(
            (ROOT / "collector_v4" / "registry.json").read_text(encoding="utf-8-sig")
        )
        max_source_lag_ms = max(
            30 * 60_000,
            int(registry_config.get("max_source_lag_seconds", 1800)) * 1000,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        max_source_lag_ms = 30 * 60_000
    requested = args.series_id or sorted(registry.keys())
    unknown = sorted(set(requested) - set(registry))
    if unknown:
        raise SystemExit(f"Unregistered Formula V4 series: {unknown}")

    collector_cfg_path = ROOT / "config" / "collector.json"
    collector_cfg = json.loads(collector_cfg_path.read_text(encoding="utf-8-sig"))
    collector_series = {
        str(item.get("series_id")): item
        for item in collector_cfg.get("series") or []
        if isinstance(item, dict) and item.get("series_id")
    }
    core_baseline_store, core_baseline_signature, core_baseline_store_meta = (
        _active_core_baseline_store(ROOT, registry, requested)
    )

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    history_start_ms = now_ms - history_days * DAY_MS
    selection_start_ms = now_ms - (selection_days + holdout_days) * DAY_MS
    holdout_start_ms = now_ms - holdout_days * DAY_MS
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshot_history = (
        load_snapshot_history(args.snapshot_manifest, requested, history_start_ms, now_ms)
        if args.snapshot_manifest else None
    )
    output_dir = ROOT / args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    telemetry = None
    formula_config_sha256 = None
    try:
        from core.model_analysis_telemetry import get_model_analysis_telemetry
        telemetry = get_model_analysis_telemetry(ROOT)
        from collector_v4.baseline_source import formula_v4_model_config_sha256
        formula_config_sha256 = formula_v4_model_config_sha256(formula_cfg)
        for sid in requested:
            telemetry.record_config(sid, formula_cfg, formula_config_sha256)
        telemetry.record_event(
            "formula_v4_replay_started",
            requested_series=requested,
            history_days=history_days,
            minimum_history_days=minimum_history_days,
            selection_days=selection_days,
            holdout_days=holdout_days,
            candidate_windows_hours=list(candidate_windows),
            formula_config_sha256=formula_config_sha256,
            source=(
                "collector_v4_immutable_baseline_studio_snapshot"
                if snapshot_history is not None
                else "collector_v4_hot_cold_sqlite_read_only"
            ),
            apply_requested=bool(args.apply),
        )
    except Exception:
        telemetry = None

    report: dict[str, Any] = {
        "algorithm_revision": ALGORITHM_REVISION,
        "core_baseline_store": core_baseline_store_meta,
        "calibration_quantile_method": "weighted_pooled_empirical_ecdf_global_temporal_sample_cap_512",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "history_days": history_days,
        "minimum_history_span_days": minimum_history_days,
        "selection_days": selection_days,
        "holdout_days": holdout_days,
        "hysteresis_relative_improvement": hysteresis,
        "minimum_days_between_profile_changes": minimum_change_days,
        "source": (
            "collector_v4_immutable_baseline_studio_snapshot"
            if snapshot_history is not None
            else "collector_v4_hot_cold_sqlite_read_only"
        ),
        "adaptive_conformal": "deferred_pending_v4_empirical_band_acceptance",
        "series": {},
        "selection_applied": False,
    }
    csv_frames: list[pd.DataFrame] = []
    profiles_to_apply: dict[str, dict[str, Any]] = {}

    for series_id in requested:
        series_started = time.perf_counter()
        graph = registry[series_id]
        if snapshot_history is not None:
            rows, source_audit = snapshot_history[series_id]
        else:
            rows, source_audit = read_graph_points(
                graph,
                project_root=ROOT,
                lower_ms=history_start_ms,
                upper_ms=now_ms,
                now_ms=now_ms,
            )
        if not rows:
            report["series"][series_id] = {"status": "NO_ELIGIBLE_SOURCE_ROWS", "collector_audit": source_audit}
            continue

        model_rows = [
            {
                "source_ts": int(row["timestamp_ms"]),
                "raw_value": row["value"],
                "grid_status": row.get("source_quality") or "unknown",
            }
            for row in rows
        ]
        prepared = _normalise_observations(model_rows)
        if prepared.empty:
            report["series"][series_id] = {"status": "NO_MODEL_ELIGIBLE_ROWS", "collector_audit": source_audit}
            continue
        prepared = prepared.copy()
        prepared["series_id"] = series_id
        prepared = prepared.sort_values("baseline_slot_timestamp_ms").reset_index(drop=True)
        # Replay must use the exact same seasonal-reference source as Live.
        # Shad/Rubika Live explicitly disables Core Baseline mixing and uses
        # the causal six-week Formula V4 reference; Replay must not tune Level
        # profiles against a different Base source.
        prepared, active_baseline_meta = _attach_replay_baseline(
            prepared, series_id, core_baseline_store
        )
        latest_ms = int(prepared["baseline_slot_timestamp_ms"].iloc[-1])
        first_ms = int(prepared["baseline_slot_timestamp_ms"].iloc[0])
        if not _has_minimum_history_span(
            first_ms, latest_ms, minimum_history_days, max_source_lag_ms
        ):
            report["series"][series_id] = {
                "status": "INSUFFICIENT_HISTORY_CONTEXT",
                "history_rows": len(prepared),
                "history_span_days": round((latest_ms - first_ms) / DAY_MS, 2),
                "required_context_days": minimum_history_days,
                "collector_audit": source_audit,
            }
            continue

        current = dict(current_profiles.get(series_id) or {})
        current_window = float(current.get("level_window_hours", formula_cfg.get("level_window_hours", 2)))
        current_exclusion = float(current.get("level_exclusion_hours", formula_cfg.get("level_exclusion_hours", 0.25)))
        current_minimum = int(current.get("minimum_level_samples", formula_cfg.get("minimum_level_samples", 60)))
        series_candidate_windows = sorted(set(candidate_windows + (current_window,)))
        candidate_specs = candidate_profile_specs(
            series_candidate_windows,
            current_window,
            current_exclusion,
            current_minimum,
        )
        current_spec = (current_window, current_exclusion, current_minimum)
        current_profile_key = _profile_key(*current_spec)
        candidates: list[dict[str, Any]] = []
        # Keep only the exact configured profile and the best eligible profile.
        # Profile keys include all three controls because two candidates may
        # share a window length but use different exclusion/sample thresholds.
        candidate_frames: dict[str, pd.DataFrame] = {}
        best_model_profile_key: str | None = None
        best_model_key: tuple[float, float, float, int] | None = None

        # Preserve the preceding fallback-calibration window so confidence and
        # alert-persistence diagnostics at the Selection boundary remain exact.
        calibration_fallback_days = max(
            1.0, float(formula_cfg.get("calibration_fallback_days", 14))
        )
        calibration_output_start_ms = (
            selection_start_ms
            - int(calibration_fallback_days * DAY_MS)
            - GRID_MS
        )
        candidate_compute_seconds: dict[str, float] = {}
        candidate_profiles_started = time.perf_counter()
        for window_hours, exclusion, minimum in candidate_specs:
            candidate_started = time.perf_counter()
            profile_key = _profile_key(window_hours, exclusion, minimum)
            model, metadata = build_profile(
                prepared,
                formula_cfg,
                series_id,
                window_hours,
                exclusion,
                minimum,
                calibration_output_start_ms=calibration_output_start_ms,
            )
            selection = model.loc[
                (model["timestamp_ms"] >= selection_start_ms)
                & (model["timestamp_ms"] < holdout_start_ms)
            ]
            holdout = model.loc[model["timestamp_ms"] >= holdout_start_ms]
            selection_metrics = calculate_metrics(selection)
            holdout_metrics = calculate_metrics(holdout)
            candidate_compute_seconds[profile_key] = round(
                time.perf_counter() - candidate_started, 3
            )
            is_current = _same_profile(
                (window_hours, exclusion, minimum), current_spec
            )
            candidates.append({
                "profile_key": profile_key,
                "is_current_profile": is_current,
                "window_hours": window_hours,
                "exclusion_hours": exclusion,
                "minimum_level_samples": minimum,
                "selection_28d": selection_metrics,
                "holdout_7d": holdout_metrics,
                "model_diagnostics": metadata.get("diagnostics", {}),
            })
            is_valid_candidate = bool(
                selection_metrics["score"] is not None
                and holdout_metrics["score"] is not None
                and selection_metrics["ready_points"] >= 100
                and holdout_metrics["ready_points"] >= 50
            )
            if is_current:
                candidate_frames[profile_key] = model
            candidate_rank = (
                float(selection_metrics["score"]),
                float(window_hours),
                float(exclusion),
                int(minimum),
            ) if is_valid_candidate else None
            if is_valid_candidate and (
                best_model_key is None or candidate_rank < best_model_key
            ):
                if (
                    best_model_profile_key is not None
                    and best_model_profile_key != current_profile_key
                ):
                    candidate_frames.pop(best_model_profile_key, None)
                best_model_profile_key = profile_key
                best_model_key = candidate_rank
                candidate_frames[profile_key] = model
            # The compact candidate record is retained for every profile;
            # only the current and best full DataFrames remain in memory.
            del model, selection, holdout, metadata
        candidate_profiles_seconds = time.perf_counter() - candidate_profiles_started

        current_result = next(
            (item for item in candidates if item["profile_key"] == current_profile_key),
            None,
        )
        valid_candidates = [
            item for item in candidates
            if item["selection_28d"]["score"] is not None
            and item["holdout_7d"]["score"] is not None
            and item["selection_28d"]["ready_points"] >= 100
            and item["holdout_7d"]["ready_points"] >= 50
        ]
        valid_candidates.sort(key=lambda item: (
            item["selection_28d"]["score"],
            item["window_hours"],
            item["exclusion_hours"],
            item["minimum_level_samples"],
        ))
        best = valid_candidates[0] if valid_candidates else None
        decision = "NO_VALID_CANDIDATE"
        selected = current_result
        improvement = None
        holdout_guardrail = False

        if best is not None:
            best_holdout = best["holdout_7d"]
            if current_result is None or current_result["selection_28d"]["score"] is None:
                holdout_guardrail = (
                    best_holdout["wape_pct"] is not None
                    and best_holdout["coverage_95_pct"] is not None
                    and best_holdout["ready_points"] >= 50
                )
                improvement = None
                if holdout_guardrail:
                    selected = best
                    decision = "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"
            else:
                current_score = current_result["selection_28d"]["score"]
                best_score = best["selection_28d"]["score"]
                improvement = (
                    (current_score - best_score) / max(abs(current_score), 1e-9)
                )
                current_holdout = current_result["holdout_7d"]
                holdout_guardrail = (
                    best_holdout["wape_pct"] is not None
                    and current_holdout["wape_pct"] is not None
                    and best_holdout["wape_pct"] <= current_holdout["wape_pct"] * 1.20 + 0.5
                    and best_holdout["coverage_95_pct"] is not None
                    and current_holdout["coverage_95_pct"] is not None
                    and best_holdout["coverage_95_pct"] >= current_holdout["coverage_95_pct"] - 5.0
                )
                best_spec = (
                    float(best["window_hours"]),
                    float(best["exclusion_hours"]),
                    int(best["minimum_level_samples"]),
                )
                if _same_profile(best_spec, current_spec):
                    decision = "KEEP_CURRENT_PROFILE"
                elif improvement is not None and improvement >= hysteresis and holdout_guardrail:
                    selected = best
                    decision = "SELECT_NEW_PROFILE"
                else:
                    decision = "KEEP_CURRENT_PROFILE_HYSTERESIS_OR_HOLDOUT"

        selected_at = str(current.get("selected_at_utc") or "").strip()
        change_blocked = False
        if selected_at and selected is not None and decision in {"SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"}:
            try:
                previous_change = datetime.fromisoformat(selected_at.replace("Z", "+00:00"))
                age_days = (datetime.now(timezone.utc) - previous_change).total_seconds() / 86_400
                change_blocked = age_days < minimum_change_days
            except ValueError:
                change_blocked = True
        if change_blocked:
            selected = current_result
            decision = "KEEP_CURRENT_PROFILE_MINIMUM_CHANGE_INTERVAL"

        chosen = selected or current_result or (best if best is not None else None)
        stress_report: dict[str, Any] = {}
        data_quality_report: dict[str, Any] = {}
        if chosen is not None:
            # The native causal six-week reference is a valid seasonal basis
            # when no Core Active or unactivated Core candidate is configured.
            # The helper requires >=80% support independently in Selection and
            # Holdout, so no same-window baseline can leak future observations.
            chosen_profile_key = str(chosen["profile_key"])
            selected_reference_model = candidate_frames.get(chosen_profile_key)
            active_baseline_meta = with_causal_reference_support(
                active_baseline_meta,
                selected_reference_model,
                selection_start_ms,
                holdout_start_ms,
                latest_ms,
            )
            admission_controls = {
                key: current[key]
                for key in (
                    "level_admission_sigma_limit",
                    "level_admission_sigma_floor_log",
                    "level_winsorization_passes",
                    "level_winsor_radius_floor_log",
                )
                if key in current
            }
            chosen_profile = {
                **admission_controls,
                "level_window_hours": chosen["window_hours"],
                "level_exclusion_hours": chosen["exclusion_hours"],
                "minimum_level_samples": chosen["minimum_level_samples"],
            }
            # Guardrails are evaluated against the chosen profile only:
            # evaluate_replay_guardrails reads exactly this profile key. Running
            # persistent-shift counterfactuals for every losing candidate added
            # 8 full 91-day model replays per paired run without changing any
            # selection or acceptance decision.
            selected_window_hours = float(chosen["window_hours"])
            persistent_started = time.perf_counter()
            stress_report.update(evaluate_selected_persistent_scenarios(
                prepared,
                formula_cfg,
                series_id,
                chosen_profile,
                selected_window_hours,
                candidate_frames[chosen_profile_key],
            ))
            gc.collect()
            persistent_stress_seconds = time.perf_counter() - persistent_started

            for profile_key in list(candidate_frames):
                if profile_key != chosen_profile_key:
                    del candidate_frames[profile_key]
            gc.collect()

            event_stress_started = time.perf_counter()
            for scenario in ("spike_up_30", "spike_down_30", "ramp_up_30", "ramp_down_30"):
                stress_report[scenario] = evaluate_anomaly_scenario(
                    prepared, formula_cfg, series_id, chosen_profile, scenario,
                    baseline_model=candidate_frames[chosen_profile_key],
                )
                gc.collect()
            event_stress_seconds = time.perf_counter() - event_stress_started
            data_quality_started = time.perf_counter()
            schedule = collector_series.get(series_id, {}).get("schedule") or {}
            expected_lag = float(schedule.get("expected_lag_seconds", 300))
            retry_tolerance = max(0.0, float(schedule.get("retry_lag_tolerance_seconds", 0)))
            data_quality_report = evaluate_data_quality_scenarios(
                prepared,
                formula_cfg,
                series_id,
                chosen_profile,
                now_ms,
                expected_lag + retry_tolerance,
                reference_model=candidate_frames.get(chosen_profile_key),
            )
            gc.collect()
            data_quality_seconds = time.perf_counter() - data_quality_started
            replay_acceptance = evaluate_replay_guardrails(
                stress_report, data_quality_report, float(chosen["window_hours"])
            )
            profile_selection_decision = decision in {
                "SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"
            }
            if profile_selection_decision and not replay_acceptance["passed"]:
                decision = "BLOCKED_STRESS_GUARDRAIL"

            profile_was_changed = decision in {
                "SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"
            }
            profile_to_store = {
                **chosen_profile,
                "selection_status": (
                    "blocked_stress_guardrail"
                    if decision == "BLOCKED_STRESS_GUARDRAIL"
                    else "auto_replay" if profile_was_changed
                    else "replay_evaluated_current"
                ),
                "selected_at_utc": (
                    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    if profile_was_changed else selected_at or None
                ),
                "validation_score": {
                    "selection_score_28d": chosen["selection_28d"]["score"],
                    "holdout_score_7d": chosen["holdout_7d"]["score"],
                    "relative_improvement_vs_current": improvement,
                    "holdout_guardrail_passed": holdout_guardrail,
                    "stress_guardrails_passed": replay_acceptance["passed"],
                },
            }
            if (
                args.apply
                and series_id in PROFILE_APPLY_REQUIRED_SERIES
                and replay_acceptance["passed"]
                and decision != "BLOCKED_STRESS_GUARDRAIL"
                and chosen is not None
            ):
                # --apply persists an accepted current profile as evaluated too;
                # it does not require a parameter change to clear pending replay.
                profiles_to_apply[series_id] = profile_to_store

            report["series"][series_id] = {
                "status": "REPLAY_COMPLETED",
                "history_rows": len(prepared),
                "active_core_baseline": active_baseline_meta,
                "active_core_baseline_signature": core_baseline_signature,
                "history_start_utc": utc_iso(int(prepared["baseline_slot_timestamp_ms"].iloc[0])),
                "history_end_utc": utc_iso(latest_ms),
                "history_span_days": round((latest_ms - int(prepared["baseline_slot_timestamp_ms"].iloc[0])) / DAY_MS, 2),
                "current_profile": current,
                "decision": decision,
                "best_selection_candidate": best["window_hours"] if best else None,
                "selected_profile": profile_to_store,
                "relative_improvement_vs_current": improvement,
                "holdout_guardrail_passed": holdout_guardrail,
                "replay_acceptance": replay_acceptance,
                "candidate_profiles": candidates,
                "stress_replay": stress_report,
                "data_quality_replay": data_quality_report,
                "collector_audit": source_audit,
                "performance": {
                    "candidate_profiles_seconds": round(candidate_profiles_seconds, 3),
                    "candidate_seconds_by_window": candidate_compute_seconds,
                    "series_total_seconds": round(time.perf_counter() - series_started, 3),
                    "persistent_stress_seconds": round(persistent_stress_seconds, 3),
                    "spike_ramp_stress_seconds": round(event_stress_seconds, 3),
                    "data_quality_seconds": round(data_quality_seconds, 3),
                },
            }

            selected_model = candidate_frames.get(str(chosen["profile_key"]))
            if selected_model is not None:
                time_of_day_report = analyze_tehran_time_of_day_residuals(
                    selected_model, selection_start_ms, holdout_start_ms
                )
                report["series"][series_id]["time_of_day_residual_analysis"] = time_of_day_report
                output_start = latest_ms - (selection_days + holdout_days) * DAY_MS
                recent = selected_model.loc[selected_model["timestamp_ms"] >= output_start].copy()
                recent["profile_window_hours"] = chosen["window_hours"]
                csv_frames.append(recent)

    if args.apply:
        apply_failures = validate_profile_apply_readiness(
            requested,
            set(registry),
            report["series"],
        )
        if apply_failures:
            profiles_to_apply.clear()
            report["selection_applied"] = False
            report["apply_blocked"] = True
            report["apply_blocked_reasons"] = apply_failures
        elif not all(
            series_id in profiles_to_apply
            for series_id in PROFILE_APPLY_REQUIRED_SERIES
            if series_id in registry
        ):
            report["selection_applied"] = False
            report["apply_blocked"] = True
            report["apply_blocked_reasons"] = [
                "No complete, guardrail-passing profile pair is available to persist."
            ]
        else:
            baseline_cfg.setdefault("algorithm", {}).setdefault("formula_v3", {})["level_profiles"] = {
                **current_profiles,
                **profiles_to_apply,
            }
            backup = baseline_path.with_suffix(".json.bak")
            shutil.copy2(baseline_path, backup)
            write_json_atomic(baseline_path, baseline_cfg)
            report["selection_applied"] = True
            report["backup_config"] = str(backup)
            report["applied_series"] = sorted(profiles_to_apply)

    combined = pd.concat(csv_frames, ignore_index=True) if csv_frames else pd.DataFrame()
    csv_path = output_dir / f"formula_v4_replay_{stamp}.csv"
    json_path = output_dir / f"formula_v4_replay_{stamp}.json"
    combined.to_csv(csv_path, index=False, encoding="utf-8-sig")
    write_json_atomic(json_path, report)
    if telemetry is not None:
        try:
            telemetry.record_event(
                "formula_v4_replay_completed",
                report_path=str(json_path.relative_to(ROOT)),
                csv_path=str(csv_path.relative_to(ROOT)),
                selection_applied=bool(report.get("selection_applied")),
                apply_blocked=bool(report.get("apply_blocked")),
                applied_series=report.get("applied_series") or [],
                series_results=report.get("series") or {},
            )
        except Exception:
            pass

    print("READ-ONLY TELEMETRY SOURCE: Collector V4 Hot/Cold SQLite")
    print(f"History context target: {history_days} days · Minimum actual span: {minimum_history_days} days · Selection: {selection_days} days · Holdout: {holdout_days} days")
    print(f"Series replayed: {len(report['series'])}")
    print(f"CSV: {csv_path}")
    print(f"JSON: {json_path}")
    print(f"Profiles written: {', '.join(sorted(profiles_to_apply)) if profiles_to_apply else 'none'}")
    for series_id, item in report["series"].items():
        if item.get("status") != "REPLAY_COMPLETED":
            print(f"{series_id}: {item.get('status')}")
            continue
        print(
            f"{series_id}: {item.get('decision')} · "
            f"current={item.get('current_profile', {}).get('level_window_hours')}h · "
            f"selected={item.get('selected_profile', {}).get('level_window_hours')}h · "
            f"improvement={item.get('relative_improvement_vs_current')}"
        )


if __name__ == "__main__":
    main()
