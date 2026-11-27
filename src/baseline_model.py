"""Robust weighted seasonal Baseline model (v3).

The builder is intentionally a statistical reference generator only. Stateful
drift correction and online detectors belong to the Core runtime, not here.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any, Callable

import numpy as np
import pandas as pd

from core.features import IRAN


GRID_INTERVAL_MS = 120_000
DAY_SLOTS = 720
WEEK_SLOTS = 7 * DAY_SLOTS
PY_WEEKDAY_BY_PROJECT = (5, 6, 0, 1, 2, 3, 4)


def _positive_integer(value: Any, name: str) -> int:
    """Parse a positive integral setting without bool coercion or truncation."""
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be a positive integer")
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if not np.isfinite(numeric) or not numeric.is_integer() or numeric < 1:
        raise ValueError(f"{name} must be a positive integer")
    return int(numeric)


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    values = np.asarray(values, dtype=np.float64)
    weights = np.asarray(weights, dtype=np.float64)
    valid = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not np.any(valid):
        return float("nan")
    values, weights = values[valid], weights[valid]
    order = np.argsort(values, kind="mergesort")
    ordered_values, ordered_weights = values[order], weights[order]
    cutoff = float(np.sum(ordered_weights)) * 0.5
    index = int(np.searchsorted(np.cumsum(ordered_weights), cutoff, side="left"))
    return float(ordered_values[min(index, len(ordered_values) - 1)])


def _weighted_quantile(values: np.ndarray, weights: np.ndarray, quantile: float) -> float:
    values = np.asarray(values, dtype=np.float64)
    weights = np.asarray(weights, dtype=np.float64)
    valid = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not np.any(valid):
        return float("nan")
    values, weights = values[valid], weights[valid]
    order = np.argsort(values, kind="mergesort")
    ordered_values, ordered_weights = values[order], weights[order]
    cutoff = min(1.0, max(0.0, float(quantile))) * float(np.sum(ordered_weights))
    index = int(np.searchsorted(np.cumsum(ordered_weights), cutoff, side="left"))
    return float(ordered_values[min(index, len(ordered_values) - 1)])


def _acf_at_lag(timestamps: np.ndarray, values: np.ndarray, lag_slots: int) -> float | None:
    if len(timestamps) < 3 or lag_slots < 1:
        return None
    start = int(np.min(timestamps))
    end = int(np.max(timestamps))
    length = (end - start) // GRID_INTERVAL_MS + 1
    if length <= lag_slots + 10 or length > 2_000_000:
        return None
    dense = np.full(int(length), np.nan, dtype=np.float64)
    indices = ((timestamps - start) // GRID_INTERVAL_MS).astype(np.int64)
    dense[indices] = values
    left, right = dense[:-lag_slots], dense[lag_slots:]
    valid = np.isfinite(left) & np.isfinite(right)
    if int(valid.sum()) < max(100, min(500, int(length * 0.02))):
        return None
    x, y = left[valid], right[valid]
    sx, sy = float(np.std(x)), float(np.std(y))
    if sx <= 1e-12 or sy <= 1e-12:
        return None
    corr = float(np.corrcoef(x, y)[0, 1])
    return corr if np.isfinite(corr) else None


def _select_seasonality(
    timestamps: np.ndarray,
    values: np.ndarray,
    config: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    requested = str(config.get("seasonality", "auto")).strip().lower()
    if requested not in {"auto", "weekly", "daily"}:
        raise ValueError("baseline.algorithm.seasonality must be auto, weekly, or daily")
    daily_acf = _acf_at_lag(timestamps, values, DAY_SLOTS)
    weekly_acf = _acf_at_lag(timestamps, values, WEEK_SLOTS)
    if requested == "auto":
        minimum_acf = float(config.get("minimum_acf", 0.15))
        weekly_lift = float(config.get("weekly_acf_lift", 0.03))
        # Prefer weekly only when it adds measurable explanatory structure
        # beyond the daily recurrence. Otherwise use the simpler daily cycle.
        if weekly_acf is not None and (
            daily_acf is None
            or (weekly_acf >= minimum_acf and weekly_acf >= daily_acf + weekly_lift)
        ):
            selected = "weekly"
        elif daily_acf is not None and daily_acf >= minimum_acf:
            selected = "daily"
        else:
            selected = "weekly"  # conservative default for telecom traffic
    else:
        selected = requested
    return selected, {
        "requested": requested,
        "selected": selected,
        "acf_daily": daily_acf,
        "acf_weekly": weekly_acf,
        "minimum_acf": float(config.get("minimum_acf", 0.15)),
        "weekly_acf_lift": float(config.get("weekly_acf_lift", 0.03)),
    }


def _resolve_transform(values: np.ndarray, requested: str) -> str:
    requested = str(requested or "auto").strip().lower()
    if requested not in {"auto", "log1p", "identity"}:
        raise ValueError("baseline.algorithm.transform must be auto, log1p, or identity")
    if requested == "log1p":
        if np.any(values < 0):
            raise ValueError("log1p transformation cannot be used with negative observations")
        return "log1p"
    if requested == "identity":
        return "identity"
    if np.all(values >= 0) and float(np.max(values)) > 0 and float(np.ptp(values)) > 1e-12:
        return "log1p"
    return "identity"


def _forward(values: np.ndarray, transform: str) -> np.ndarray:
    if transform == "log1p":
        if np.any(values < 0):
            raise ValueError("log1p transformation received a negative value")
        return np.log1p(values)
    return values.astype(np.float64, copy=False)


def _inverse(value: float, transform: str) -> float:
    if transform == "log1p":
        return float(np.expm1(value))
    return float(value)


def _next_target_timestamp_ms(
    weekday_index: int,
    slot_index: int,
    latest_timestamp_ms: int,
    period_ms: int,
) -> int:
    latest_local = pd.Timestamp(latest_timestamp_ms, unit="ms", tz="UTC").tz_convert(IRAN)
    target_python_weekday = PY_WEEKDAY_BY_PROJECT[int(weekday_index)]
    days_ahead = (target_python_weekday - int(latest_local.weekday())) % 7
    target_date = latest_local.date() + timedelta(days=days_ahead)
    minute_of_day = int(slot_index) * 2 + 1
    candidate = pd.Timestamp(
        datetime.combine(
            target_date,
            time(hour=minute_of_day // 60, minute=minute_of_day % 60),
            tzinfo=IRAN,
        )
    ).tz_convert("UTC")
    candidate_ms = int(candidate.value // 1_000_000)
    if candidate_ms <= int(latest_timestamp_ms):
        candidate_ms += int(period_ms)
    return candidate_ms


def _next_daily_target_timestamp_ms(
    slot_index: int,
    latest_timestamp_ms: int,
) -> int:
    """Return the next occurrence of a time-of-day, independent of weekday.

    A daily seasonal model represents the shared intraday curve across all
    weekdays. Weekday-specific curves are only selected by the weekly model.
    """
    latest_local = pd.Timestamp(
        latest_timestamp_ms, unit="ms", tz="UTC"
    ).tz_convert(IRAN)
    minute_of_day = int(slot_index) * 2 + 1
    target_time = time(
        hour=minute_of_day // 60,
        minute=minute_of_day % 60,
    )
    target_date = latest_local.date()
    candidate = pd.Timestamp(
        datetime.combine(target_date, target_time, tzinfo=IRAN)
    ).tz_convert("UTC")
    candidate_ms = int(candidate.value // 1_000_000)
    if candidate_ms <= int(latest_timestamp_ms):
        target_date += timedelta(days=1)
        candidate = pd.Timestamp(
            datetime.combine(target_date, target_time, tzinfo=IRAN)
        ).tz_convert("UTC")
        candidate_ms = int(candidate.value // 1_000_000)
    return candidate_ms


def build_weighted_seasonal_baseline(
    frame: pd.DataFrame,
    *,
    config: dict[str, Any],
    min_samples_ready: int,
    check_stop: Callable[[], None] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Build 7×720 robust seasonal references from immutable prepared history."""
    if frame is None or frame.empty:
        raise RuntimeError("No valid historical observations are available for Baseline v3.")
    required = {"baseline_slot_timestamp_ms", "weekday_index", "slot_index", "value"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Baseline v3 input is missing columns: {missing}")
    min_samples_ready = _positive_integer(min_samples_ready, "min_samples_ready")

    algorithm = config if isinstance(config, dict) else {}
    weekly_cycles = _positive_integer(algorithm.get("weekly_cycles", 6), "weekly_cycles")
    daily_cycles = _positive_integer(algorithm.get("daily_cycles", 14), "daily_cycles")
    try:
        radius_minutes = float(algorithm.get("window_radius_minutes", 30))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("window_radius_minutes must be finite and non-negative") from exc
    interval_minutes = GRID_INTERVAL_MS / 60_000
    if not np.isfinite(radius_minutes) or radius_minutes < 0:
        raise ValueError("window_radius_minutes must be finite and non-negative")
    radius = int(round(radius_minutes / interval_minutes))
    if not np.isclose(radius * interval_minutes, radius_minutes):
        raise ValueError("window_radius_minutes must align to the 2-minute Baseline grid")
    lam = float(algorithm.get("recency_lambda", 0.25))
    if not np.isfinite(lam) or lam < 0:
        raise ValueError("recency_lambda must be finite and non-negative")
    sigma_floor = float(algorithm.get("sigma_floor", 0.02))
    if not np.isfinite(sigma_floor) or sigma_floor <= 0:
        raise ValueError("sigma_floor must be finite and positive")
    band_sigma = float(algorithm.get("display_band_sigma", 3.0))
    if not np.isfinite(band_sigma) or band_sigma <= 0:
        raise ValueError("display_band_sigma must be finite and positive")
    minimum_acf = float(algorithm.get("minimum_acf", 0.15))
    weekly_acf_lift = float(algorithm.get("weekly_acf_lift", 0.03))
    if not np.isfinite(minimum_acf) or not 0.0 <= minimum_acf <= 1.0:
        raise ValueError("minimum_acf must be finite and between 0 and 1")
    if not np.isfinite(weekly_acf_lift) or not 0.0 <= weekly_acf_lift <= 2.0:
        raise ValueError("weekly_acf_lift must be finite and between 0 and 2")

    ordered = frame.sort_values("baseline_slot_timestamp_ms").reset_index(drop=True)
    raw_timestamp_values = pd.to_numeric(
        ordered["baseline_slot_timestamp_ms"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)
    if (
        np.any(~np.isfinite(raw_timestamp_values))
        or np.any(raw_timestamp_values <= 0)
        or np.any(raw_timestamp_values != np.floor(raw_timestamp_values))
    ):
        raise ValueError("Baseline v3 requires positive integer millisecond grid timestamps")
    if np.any(np.abs(raw_timestamp_values) > 2**53):
        raise ValueError("Baseline v3 timestamps exceed the exact float64 integer range")
    if "series_id" in ordered.columns:
        series_ids = {
            str(value).strip()
            for value in ordered["series_id"].dropna().unique().tolist()
        }
        if len(series_ids) > 1:
            raise ValueError("Baseline v3 accepts exactly one series_id per build")
    timestamps = raw_timestamp_values.astype(np.int64)
    if np.any((timestamps - 60_000) % GRID_INTERVAL_MS != 0):
        raise ValueError("Baseline v3 timestamps must align to the Iran 2-minute :01/:03 grid")

    raw_series = ordered["value"]
    if raw_series.map(
        lambda value: isinstance(value, (bool, np.bool_))
    ).any():
        raise ValueError("Baseline v3 values must not contain booleans")
    raw_values = pd.to_numeric(raw_series, errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    valid = np.isfinite(raw_values)
    timestamps, raw_values = timestamps[valid], raw_values[valid]
    if not len(raw_values):
        raise RuntimeError("Baseline v3 has no finite observations after filtering")
    if np.any(np.diff(timestamps) <= 0):
        raise ValueError("Baseline v3 requires unique, strictly increasing grid timestamps")

    # Guard the grouping contract at the model boundary too. The builder
    # currently recomputes these fields from raw timestamps; this check prevents
    # future callers from silently publishing stale weekday/slot assignments.
    local = pd.to_datetime(timestamps, unit="ms", utc=True).tz_convert(IRAN)
    expected_weekdays = ((local.dayofweek.to_numpy(dtype=np.int64) + 2) % 7)
    expected_slots = (
        (local.hour.to_numpy(dtype=np.int64) * 60
         + local.minute.to_numpy(dtype=np.int64) - 1) // 2
    )
    provided_weekdays = pd.to_numeric(
        ordered.loc[valid, "weekday_index"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)
    provided_slots = pd.to_numeric(
        ordered.loc[valid, "slot_index"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)
    if (
        np.any(~np.isfinite(provided_weekdays))
        or np.any(~np.isfinite(provided_slots))
        or np.any(provided_weekdays != expected_weekdays)
        or np.any(provided_slots != expected_slots)
    ):
        raise ValueError(
            "Baseline v3 weekday_index/slot_index do not match the Iran grid timestamps"
        )

    seasonality, acf_meta = _select_seasonality(timestamps, raw_values, algorithm)
    transform = _resolve_transform(raw_values, str(algorithm.get("transform", "auto")))
    transformed = _forward(raw_values, transform)
    cycles = weekly_cycles if seasonality == "weekly" else daily_cycles
    period_ms = WEEK_SLOTS * GRID_INTERVAL_MS if seasonality == "weekly" else DAY_SLOTS * GRID_INTERVAL_MS
    period_samples = WEEK_SLOTS if seasonality == "weekly" else DAY_SLOTS
    period_days = 7 if seasonality == "weekly" else 1

    # A timestamp lookup preserves missing samples as missing; no interpolation
    # or forward-fill is introduced by the Baseline model.
    value_by_timestamp = {
        int(ts): float(value) for ts, value in zip(timestamps.tolist(), transformed.tolist())
    }
    raw_by_timestamp = {
        int(ts): float(value) for ts, value in zip(timestamps.tolist(), raw_values.tolist())
    }
    j_values = np.arange(-radius, radius + 1, dtype=np.int64)
    distance_weights = 1.0 - (np.abs(j_values).astype(np.float64) / (radius + 1.0)) ** 2
    records: list[dict[str, Any]] = []
    center_by_key: dict[tuple[int, int], float] = {}
    diagnostics = {
        "slots_attempted": 7 * DAY_SLOTS,
        "slots_with_reference": 0,
        "slots_ready": 0,
        "slots_insufficient_cycles": 0,
        "slots_missing_reference": 0,
        "reference_samples": 0,
        "cycle_counts": [],
    }

    for weekday_index in range(7):
        if check_stop:
            check_stop()
        for slot_index in range(DAY_SLOTS):
            if seasonality == "daily":
                # A daily curve is shared across weekdays; do not shift the
                # reference window by one calendar day for each output weekday.
                target_ms = _next_daily_target_timestamp_ms(
                    slot_index, int(timestamps[-1])
                )
            else:
                # A weekly curve compares the same weekday/time across weeks.
                target_ms = _next_target_timestamp_ms(
                    weekday_index, slot_index, int(timestamps[-1]), period_ms
                )
            sample_values: list[float] = []
            raw_samples: list[float] = []
            sample_weights: list[float] = []
            valid_cycles = 0
            for cycle in range(1, cycles + 1):
                anchor_ms = target_ms - cycle * period_ms
                cycle_found = False
                recency_weight = float(np.exp(-lam * (cycle - 1)))
                for offset, distance_weight in zip(j_values, distance_weights):
                    candidate_ms = int(anchor_ms + int(offset) * GRID_INTERVAL_MS)
                    value = value_by_timestamp.get(candidate_ms)
                    if value is None:
                        continue
                    raw_value = raw_by_timestamp[candidate_ms]
                    weight = recency_weight * float(distance_weight)
                    if weight <= 0 or not np.isfinite(weight):
                        continue
                    sample_values.append(value)
                    raw_samples.append(raw_value)
                    sample_weights.append(weight)
                    cycle_found = True
                if cycle_found:
                    valid_cycles += 1

            if not sample_values:
                diagnostics["slots_missing_reference"] += 1
                continue
            values_array = np.asarray(sample_values, dtype=np.float64)
            raw_array = np.asarray(raw_samples, dtype=np.float64)
            weights_array = np.asarray(sample_weights, dtype=np.float64)
            center_t = _weighted_median(values_array, weights_array)
            if not np.isfinite(center_t):
                diagnostics["slots_missing_reference"] += 1
                continue
            deviations_t = np.abs(values_array - center_t)
            weighted_mad_t = _weighted_median(deviations_t, weights_array)
            robust_sigma = 1.4826 * weighted_mad_t if np.isfinite(weighted_mad_t) else 0.0

            raw_center = _inverse(center_t, transform)
            raw_median = _weighted_median(raw_array, weights_array)
            raw_mad = _weighted_median(np.abs(raw_array - raw_median), weights_array)
            q_values = {
                name: _inverse(_weighted_quantile(values_array, weights_array, q), transform)
                for name, q in (("p10", 0.10), ("p25", 0.25), ("p75", 0.75), ("p90", 0.90))
            }

            # Estimate short-term measurement noise from the latest 7 days after
            # subtracting each weekday's own seasonal center. This separates
            # within-slot noise from the seasonal spread and is robust to a few
            # contaminated observations.
            center_by_key[(weekday_index, slot_index)] = center_t
            sigma = max(float(robust_sigma), sigma_floor if transform == "log1p" else max(sigma_floor, 1e-9))
            lower = _inverse(center_t - band_sigma * sigma, transform)
            upper = _inverse(center_t + band_sigma * sigma, transform)
            if transform == "log1p":
                lower = max(0.0, lower)
            cycle_count = int(valid_cycles)
            ready = cycle_count >= int(min_samples_ready)
            records.append({
                "series_id": str(ordered["series_id"].iloc[0]) if "series_id" in ordered.columns else "",
                "weekday_index": int(weekday_index),
                "slot_index": int(slot_index),
                "count": int(len(sample_values)),
                "cycle_count": cycle_count,
                "period_samples": int(period_samples),
                "median": float(raw_center),
                "mad": float(raw_mad) if np.isfinite(raw_mad) else 0.0,
                "robust_sigma": float(robust_sigma) if np.isfinite(robust_sigma) else 0.0,
                "sigma": float(sigma),
                "lower_bound": float(lower),
                "upper_bound": float(upper),
                "p10": float(q_values["p10"]),
                "p25": float(q_values["p25"]),
                "p75": float(q_values["p75"]),
                "p90": float(q_values["p90"]),
                "value_transform": transform,
                "seasonality": seasonality,
                "status": "READY" if ready else "INSUFFICIENT",
            })
            diagnostics["slots_with_reference"] += 1
            diagnostics["slots_ready"] += int(ready)
            diagnostics["slots_insufficient_cycles"] += int(not ready)
            diagnostics["reference_samples"] += len(sample_values)
            diagnostics["cycle_counts"].append(cycle_count)

    if not records:
        raise RuntimeError("No Baseline slots could be built from the selected history window.")

    result = pd.DataFrame.from_records(records)
    # Calculate sigma_noise after every weekday/slot seasonal center is known.
    latest_cutoff_ms = int(timestamps[-1]) - 7 * 86_400_000
    recent_positions = np.flatnonzero(timestamps >= latest_cutoff_ms)
    residuals_by_slot: dict[int, list[float]] = {}
    for position in recent_positions:
        ts = int(timestamps[position])
        local = pd.Timestamp(ts, unit="ms", tz="UTC").tz_convert(IRAN)
        weekday = int((int(local.weekday()) + 2) % 7)
        slot = (int(local.hour) * 60 + int(local.minute) - 1) // 2
        center = center_by_key.get((weekday, slot))
        if center is None:
            continue
        residuals_by_slot.setdefault(slot, []).append(float(transformed[position] - center))

    noise_by_slot: dict[int, float] = {}
    for slot, residuals in residuals_by_slot.items():
        values = np.asarray(residuals, dtype=np.float64)
        if len(values) >= 4:
            residual_center = float(np.median(values))
            noise_by_slot[slot] = 1.4826 * float(np.median(np.abs(values - residual_center)))
        else:
            noise_by_slot[slot] = 0.0

    result["sigma_noise"] = result["slot_index"].map(
        lambda slot: float(noise_by_slot.get(int(slot), 0.0))
    ).astype(float)
    result["sigma"] = np.sqrt(
        np.square(result["robust_sigma"].to_numpy(dtype=np.float64))
        + np.square(result["sigma_noise"].to_numpy(dtype=np.float64))
    )
    floor_value = sigma_floor if transform == "log1p" else max(sigma_floor, 1e-9)
    result["sigma"] = result["sigma"].clip(lower=floor_value)
    center_t_values = result["median"].to_numpy(dtype=np.float64)
    if transform == "log1p":
        center_t_values = np.log1p(np.maximum(0.0, center_t_values))
    else:
        center_t_values = center_t_values.astype(np.float64, copy=False)
    if transform == "log1p":
        result["lower_bound"] = np.expm1(center_t_values - band_sigma * result["sigma"].to_numpy(dtype=np.float64)).clip(min=0.0)
        result["upper_bound"] = np.expm1(center_t_values + band_sigma * result["sigma"].to_numpy(dtype=np.float64))
    else:
        result["lower_bound"] = center_t_values - band_sigma * result["sigma"].to_numpy(dtype=np.float64)
        result["upper_bound"] = center_t_values + band_sigma * result["sigma"].to_numpy(dtype=np.float64)

    result = result.sort_values(["series_id", "weekday_index", "slot_index"]).reset_index(drop=True)
    diagnostics["ready_slots"] = int((result["status"] == "READY").sum())
    diagnostics["insufficient_slots"] = int((result["status"] == "INSUFFICIENT").sum())
    diagnostics["cycle_count_min"] = int(min(diagnostics["cycle_counts"])) if diagnostics["cycle_counts"] else 0
    diagnostics["cycle_count_max"] = int(max(diagnostics["cycle_counts"])) if diagnostics["cycle_counts"] else 0
    diagnostics["cycle_count_median"] = float(np.median(diagnostics["cycle_counts"])) if diagnostics["cycle_counts"] else 0.0
    diagnostics.pop("cycle_counts", None)
    diagnostics["reference_samples"] = int(diagnostics["reference_samples"])
    metadata = {
        "algorithm": "weighted_seasonal_median_mad_v3",
        "algorithm_version": 3,
        "weekday_policy": (
            "shared_intraday_curve_repeated_across_weekdays"
            if seasonality == "daily"
            else "weekday_specific_weekly_recurrence"
        ),
        "seasonality": acf_meta,
        "selected_period": seasonality,
        "period_samples": int(period_samples),
        "period_days": int(period_days),
        "history_cycles_requested": int(cycles),
        "minimum_independent_cycles": int(min_samples_ready),
        "window_radius_minutes": radius_minutes,
        "window_radius_slots": int(radius),
        "recency_lambda": lam,
        "sigma_floor": sigma_floor,
        "display_band_sigma": band_sigma,
        "value_transform": transform,
        "scale_domain": "transformed" if transform == "log1p" else "raw",
        "diagnostics": diagnostics,
    }
    return result, metadata
