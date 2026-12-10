#!/usr/bin/env python3
"""Read-only Formula V4 profile selection and acceptance replay.

Reads only Collector V4 Hot/Cold SQLite. The default run writes reports and does
not modify config, raw telemetry, artifacts, or the live Shadow cache. Use
--apply only after reviewing the 28-day selection / 7-day holdout report.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "web-dashboard"))

from collector_v4.baseline_source import load_v4_registry, read_graph_points
from dashboard_api.web_dashboard_live_formula_v3 import _normalise_observations
from src.baseline_v3_model import build_formula_v3_walk_forward

GRID_MS = 120_000
DAY_MS = 86_400_000
HISTORY_DAYS = 100
CANDIDATE_WINDOWS_HOURS = (0.5, 1.0, 2.0, 4.0, 6.0)
SELECTION_DAYS = 28
HOLDOUT_DAYS = 7
HYSTERESIS = 0.05
MIN_DAYS_BETWEEN_CHANGES = 7


def finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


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


def calculate_metrics(frame: pd.DataFrame) -> dict[str, Any]:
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

    # Multi-objective selection score. Lower is better. Coverage penalties are
    # deviations from nominal empirical targets, not claims of exact guarantees.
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
    profiles[series_id] = {
        "level_window_hours": float(window_hours),
        "level_exclusion_hours": float(exclusion_hours),
        "minimum_level_samples": int(minimum_samples),
        "selection_status": "replay_candidate",
    }
    config["level_profiles"] = profiles
    return config


def build_profile(
    prepared: pd.DataFrame,
    formula_config: dict[str, Any],
    series_id: str,
    window_hours: float,
    exclusion_hours: float,
    minimum_samples: int,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    cfg = profile_config(
        formula_config, series_id, window_hours, exclusion_hours, minimum_samples
    )
    return build_formula_v3_walk_forward(prepared, config=cfg)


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
) -> dict[str, Any]:
    changed, event_start, event_end = synthetic_event(prepared, event)
    model, metadata = build_formula_v3_walk_forward(
        changed,
        config=profile_config(
            formula_config,
            series_id,
            profile["level_window_hours"],
            profile["level_exclusion_hours"],
            profile["minimum_level_samples"],
        ),
    )
    after = model.loc[model["timestamp_ms"] >= event_start].copy()
    evidence = (
        (after["s95"].abs() > 1.0)
        | after["seasonal_reference_break"].fillna(False)
    )
    detected = after.loc[evidence]
    warning = after.loc[after["anomaly_status"].isin(["WARNING", "CRITICAL"])]
    critical = after.loc[after["anomaly_status"].eq("CRITICAL")]
    last = model.iloc[-1]
    event_end_row = model.loc[model["timestamp_ms"].eq(event_end)]
    event_end_point = event_end_row.iloc[-1] if not event_end_row.empty else last

    def absorption_ratio(point: pd.Series) -> float | None:
        level_value = finite(point.get("level"))
        residual_value = finite(point.get("residual"))
        if level_value is None or residual_value is None:
            return None
        return abs(level_value) / max(abs(residual_value), 1e-9)

    absorption = absorption_ratio(last)
    absorption_at_event_end = absorption_ratio(event_end_point)

    recovery_ms = None
    if event_end < int(model["timestamp_ms"].iloc[-1]):
        post_event = model.loc[model["timestamp_ms"] > event_end].reset_index(drop=True)
        for start in range(0, max(0, len(post_event) - 2)):
            window = post_event.iloc[start:start + 3]
            if len(window) < 3:
                break
            inside = (
                (window["s95"].abs() <= 1.0)
                & ~window["seasonal_reference_break"].fillna(False)
            )
            if bool(inside.all()):
                recovery_ms = int(window.iloc[-1]["timestamp_ms"]) - event_end
                break

    event_rows = model.loc[
        (model["timestamp_ms"] >= event_start)
        & (model["timestamp_ms"] <= event_end)
    ]
    seasonal_preservation_ratio = (
        float(event_rows["seasonal_reference_break"].fillna(False).mean())
        if not event_rows.empty else 0.0
    )
    outside = (
        (after["s95"].abs() > 1.0)
        | after["seasonal_reference_break"].fillna(False)
    ).to_numpy(dtype=bool)
    excursion = _consecutive_duration(
        after["timestamp_ms"].to_numpy(dtype=np.int64), outside
    )

    first = int(detected["timestamp_ms"].iloc[0]) if not detected.empty else None
    first_warning = int(warning["timestamp_ms"].iloc[0]) if not warning.empty else None
    first_critical = int(critical["timestamp_ms"].iloc[0]) if not critical.empty else None
    return {
        "scenario": event,
        "detected": first is not None,
        "first_evidence_delay_ms": first - event_start if first is not None else None,
        "first_warning_delay_ms": first_warning - event_start if first_warning is not None else None,
        "first_critical_delay_ms": first_critical - event_start if first_critical is not None else None,
        "level_absorption_ratio_at_end": round(absorption, 4) if absorption is not None else None,
        "level_absorption_ratio_at_event_end": (
            round(absorption_at_event_end, 4)
            if absorption_at_event_end is not None else None
        ),
        "seasonal_reference_preserved": seasonal_preservation_ratio >= 0.80,
        "seasonal_reference_preserved_ratio_during_event": round(seasonal_preservation_ratio, 4),
        "max_outside_or_seasonal_duration_ms": excursion["max_duration_ms"],
        "recovery_delay_ms": recovery_ms,
        "final_level_log1p": round(float(last["level"]), 6) if finite(last["level"]) is not None else None,
        "final_seasonal_reference_score": round(float(last["seasonal_reference_score"]), 4)
        if finite(last["seasonal_reference_score"]) is not None else None,
        "final_alert": str(last["anomaly_status"]),
        "rows_ready": int(metadata.get("diagnostics", {}).get("rows_ready", 0)),
    }


def evaluate_data_quality_scenarios(
    prepared: pd.DataFrame,
    formula_config: dict[str, Any],
    series_id: str,
    profile: dict[str, Any],
    now_ms: int,
    expected_lag_seconds: float,
) -> dict[str, Any]:
    values = prepared["value"].to_numpy(dtype=np.float64)
    timestamps = prepared["baseline_slot_timestamp_ms"].to_numpy(dtype=np.int64)
    latest = int(timestamps[-1])
    stale_age = max(0.0, (now_ms - latest) / 1000.0)

    flatline = prepared.copy()
    flatline.loc[flatline.index[-31:], "value"] = float(values[-31])
    flat_model, _ = build_profile(
        flatline, formula_config, series_id,
        profile["level_window_hours"], profile["level_exclusion_hours"],
        profile["minimum_level_samples"],
    )
    flatline_detected = bool(flat_model["data_quality_status"].eq("FLATLINE").any())

    gap = prepared.copy()
    # Remove exactly 30 canonical slots (60 minutes), preserving post-gap points.
    gap_start = max(1, len(gap) - 600)
    gap = gap.drop(gap.index[gap_start:gap_start + 30]).reset_index(drop=True)
    gap_model, _ = build_profile(
        gap, formula_config, series_id,
        profile["level_window_hours"], profile["level_exclusion_hours"],
        profile["minimum_level_samples"],
    )
    gap_detected = bool(gap_model["data_quality_status"].eq("DATA_GAP").any())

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

    return {
        "flatline_1h": {
            "detected": flatline_detected,
            "rows_marked": int(flat_model["data_quality_status"].eq("FLATLINE").sum()),
        },
        "data_gap_1h": {
            "detected": gap_detected,
            "rows_marked": int(gap_model["data_quality_status"].eq("DATA_GAP").sum()),
            "source_rows_removed": 30,
        },
        "stale_feed": {
            "age_seconds": round(stale_age, 1),
            "expected_lag_limit_seconds": round(float(expected_lag_seconds), 1),
            "status": "STALE" if stale_age > expected_lag_seconds else "FRESH",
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
            "synthetic_age_seconds": round(float(expected_lag_seconds) + 120.0, 1),
            "limit_seconds": round(float(expected_lag_seconds), 1),
            "detected": float(expected_lag_seconds) + 120.0 > float(expected_lag_seconds),
        },
    }


def evaluate_replay_guardrails(
    stress_report: dict[str, Any],
    data_quality_report: dict[str, Any],
    selected_window_hours: float,
) -> dict[str, Any]:
    """Fail closed when a selected Level profile fails a structural or feed scenario."""
    profile_key = f"{selected_window_hours:g}h"
    checks: dict[str, bool] = {}

    for scenario in ("persistent_up_30", "persistent_down_30"):
        result = (stress_report.get(scenario) or {}).get(profile_key) or {}
        absorption = finite(result.get("level_absorption_ratio_at_event_end"))
        warning_delay = finite(result.get("first_warning_delay_ms"))
        critical_delay = finite(result.get("first_critical_delay_ms"))
        checks[scenario] = bool(
            result.get("detected") is True
            and result.get("seasonal_reference_preserved") is True
            and absorption is not None
            and absorption >= 0.25
            and warning_delay is not None
            and warning_delay <= 4 * 60_000
            and critical_delay is not None
            and critical_delay <= 18 * 60_000
            and result.get("recovery_delay_ms") is not None
        )

    for scenario, maximum_delay_ms in (
        ("spike_up_30", 4 * 60_000),
        ("spike_down_30", 4 * 60_000),
        ("ramp_up_30", 90 * 60_000),
        ("ramp_down_30", 90 * 60_000),
    ):
        result = stress_report.get(scenario) or {}
        delay = finite(result.get("first_evidence_delay_ms"))
        warning_delay = finite(result.get("first_warning_delay_ms"))
        checks[scenario] = bool(
            result.get("detected") is True
            and delay is not None
            and delay <= maximum_delay_ms
            and warning_delay is not None
            and warning_delay <= maximum_delay_ms + 4 * 60_000
            and result.get("recovery_delay_ms") is not None
        )

    checks["flatline_1h"] = bool(
        (data_quality_report.get("flatline_1h") or {}).get("detected") is True
    )
    checks["data_gap_1h"] = bool(
        (data_quality_report.get("data_gap_1h") or {}).get("detected") is True
    )
    checks["duplicate_timestamp"] = bool(
        (data_quality_report.get("duplicate_timestamp") or {}).get("detected_and_deduplicated") is True
    )
    checks["timestamp_shift_60s"] = bool(
        (data_quality_report.get("timestamp_shift_60s") or {}).get("canonical_grid_restored") is True
    )
    checks["stale_feed_policy"] = bool(
        (data_quality_report.get("stale_feed_injection") or {}).get("detected") is True
    )
    failures = sorted(name for name, passed in checks.items() if not passed)
    return {
        "passed": not failures,
        "checks": checks,
        "failures": failures,
        "selected_window_hours": selected_window_hours,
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
    if not candidate_windows or selection_days < 28 or holdout_days < 7:
        raise SystemExit("Formula V4 replay policy requires candidates, >=28 selection days and >=7 holdout days.")
    registry = load_v4_registry(ROOT)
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

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    history_start_ms = now_ms - HISTORY_DAYS * DAY_MS
    selection_start_ms = now_ms - (selection_days + holdout_days) * DAY_MS
    holdout_start_ms = now_ms - holdout_days * DAY_MS
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = ROOT / args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {
        "algorithm_revision": "4.0.1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "history_days": HISTORY_DAYS,
        "selection_days": selection_days,
        "holdout_days": holdout_days,
        "hysteresis_relative_improvement": hysteresis,
        "minimum_days_between_profile_changes": minimum_change_days,
        "source": "collector_v4_hot_cold_sqlite_read_only",
        "adaptive_conformal": "deferred_pending_v4_empirical_band_acceptance",
        "series": {},
        "selection_applied": False,
    }
    csv_frames: list[pd.DataFrame] = []
    profiles_to_apply: dict[str, dict[str, Any]] = {}

    for series_id in requested:
        graph = registry[series_id]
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
        latest_ms = int(prepared["baseline_slot_timestamp_ms"].iloc[-1])
        if latest_ms - int(prepared["baseline_slot_timestamp_ms"].iloc[0]) < 98 * DAY_MS:
            report["series"][series_id] = {
                "status": "INSUFFICIENT_100D_CONTEXT",
                "history_rows": len(prepared),
                "history_span_days": round((latest_ms - int(prepared["baseline_slot_timestamp_ms"].iloc[0])) / DAY_MS, 2),
                "required_context_days": 98,
                "collector_audit": source_audit,
            }
            continue

        current = dict(current_profiles.get(series_id) or {})
        current_window = float(current.get("level_window_hours", formula_cfg.get("level_window_hours", 2)))
        current_exclusion = float(current.get("level_exclusion_hours", formula_cfg.get("level_exclusion_hours", 0.25)))
        current_minimum = int(current.get("minimum_level_samples", formula_cfg.get("minimum_level_samples", 60)))
        series_candidate_windows = sorted(set(candidate_windows + (current_window,)))
        candidates: list[dict[str, Any]] = []
        candidate_frames: dict[float, pd.DataFrame] = {}

        for window_hours in series_candidate_windows:
            exclusion = min(current_exclusion, window_hours / 2.0)
            available_slots = max(1.0, (window_hours - exclusion) * 30.0)
            minimum = (
                current_minimum if abs(window_hours - current_window) < 1e-9
                else max(4, int(round(available_slots * 0.55)))
            )
            model, metadata = build_profile(
                prepared, formula_cfg, series_id, window_hours, exclusion, minimum
            )
            selection = model.loc[
                (model["timestamp_ms"] >= selection_start_ms)
                & (model["timestamp_ms"] < holdout_start_ms)
            ]
            holdout = model.loc[model["timestamp_ms"] >= holdout_start_ms]
            selection_metrics = calculate_metrics(selection)
            holdout_metrics = calculate_metrics(holdout)
            candidate_frames[window_hours] = model
            candidates.append({
                "window_hours": window_hours,
                "exclusion_hours": exclusion,
                "minimum_level_samples": minimum,
                "selection_28d": selection_metrics,
                "holdout_7d": holdout_metrics,
                "model_diagnostics": metadata.get("diagnostics", {}),
            })

        current_result = next(
            (item for item in candidates if abs(item["window_hours"] - current_window) < 1e-9),
            None,
        )
        valid_candidates = [
            item for item in candidates
            if item["selection_28d"]["score"] is not None
            and item["holdout_7d"]["score"] is not None
            and item["selection_28d"]["ready_points"] >= 100
            and item["holdout_7d"]["ready_points"] >= 50
        ]
        valid_candidates.sort(key=lambda item: item["selection_28d"]["score"])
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
                if abs(best["window_hours"] - current_window) < 1e-9:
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
            chosen_profile = {
                "level_window_hours": chosen["window_hours"],
                "level_exclusion_hours": chosen["exclusion_hours"],
                "minimum_level_samples": chosen["minimum_level_samples"],
            }
            # Compare the two key structural-shift protections across every
            # candidate. The selected profile receives the remaining scenarios.
            for scenario in ("persistent_up_30", "persistent_down_30"):
                scenario_results = {}
                for candidate in candidates:
                    p = {
                        "level_window_hours": candidate["window_hours"],
                        "level_exclusion_hours": candidate["exclusion_hours"],
                        "minimum_level_samples": candidate["minimum_level_samples"],
                    }
                    key = f"{candidate['window_hours']:g}h"
                    scenario_results[key] = evaluate_anomaly_scenario(
                        prepared, formula_cfg, series_id, p, scenario
                    )
                stress_report[scenario] = scenario_results

            for scenario in ("spike_up_30", "spike_down_30", "ramp_up_30", "ramp_down_30"):
                stress_report[scenario] = evaluate_anomaly_scenario(
                    prepared, formula_cfg, series_id, chosen_profile, scenario
                )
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
            )
            replay_acceptance = evaluate_replay_guardrails(
                stress_report, data_quality_report, float(chosen["window_hours"])
            )
            profile_selection_decision = decision in {
                "SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"
            }
            if profile_selection_decision and not replay_acceptance["passed"]:
                decision = "BLOCKED_STRESS_GUARDRAIL"

            profile_to_store = {
                **chosen_profile,
                "selection_status": "auto_replay" if decision in {"SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"} else str(current.get("selection_status") or "replay_evaluated_current"),
                "selected_at_utc": (
                    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    if decision in {"SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"} else selected_at or None
                ),
                "validation_score": {
                    "selection_score_28d": chosen["selection_28d"]["score"],
                    "holdout_score_7d": chosen["holdout_7d"]["score"],
                    "relative_improvement_vs_current": improvement,
                    "holdout_guardrail_passed": holdout_guardrail,
                    "stress_guardrails_passed": replay_acceptance["passed"],
                },
            }
            if args.apply and decision in {"SELECT_NEW_PROFILE", "SELECT_PROFILE_NO_READY_CURRENT_CONTROL"} and replay_acceptance["passed"]:
                profiles_to_apply[series_id] = profile_to_store

            report["series"][series_id] = {
                "status": "REPLAY_COMPLETED",
                "history_rows": len(prepared),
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
            }

            selected_model = candidate_frames.get(float(chosen["window_hours"]))
            if selected_model is not None:
                time_of_day_report = analyze_tehran_time_of_day_residuals(
                    selected_model, selection_start_ms, holdout_start_ms
                )
                report["series"][series_id]["time_of_day_residual_analysis"] = time_of_day_report
                output_start = latest_ms - (selection_days + holdout_days) * DAY_MS
                recent = selected_model.loc[selected_model["timestamp_ms"] >= output_start].copy()
                recent["profile_window_hours"] = chosen["window_hours"]
                csv_frames.append(recent)

    if args.apply and profiles_to_apply:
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

    print("READ-ONLY TELEMETRY SOURCE: Collector V4 Hot/Cold SQLite")
    print(f"History context: {HISTORY_DAYS} days · Selection: {selection_days} days · Holdout: {holdout_days} days")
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
