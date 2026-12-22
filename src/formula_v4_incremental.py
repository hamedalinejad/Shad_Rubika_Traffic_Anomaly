"""Append-only Formula V4 point evaluator.

Advances a completed walk-forward checkpoint using only newly appended
canonical observations. Source mutations are detected by the caller and must
fall back to the authoritative batch replay.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections import defaultdict, deque
from collections.abc import Mapping
from typing import Any

import numpy as np
import pandas as pd

from src.auto_volatility import adaptive_multiplier

from src.baseline_v3_model import _weighted_empirical_quantiles

GRID_MS = 120_000
DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS


def _finite(value: Any) -> float | None:
    if isinstance(value, (bool, np.bool_)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if np.isfinite(number) else None


def _bool(value: Any) -> bool:
    if value is None or pd.isna(value):
        return False
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "1"}
    return bool(value)


def _number(row: Mapping[str, Any], key: str, default: float = np.nan) -> float:
    value = _finite(row.get(key))
    return float(default) if value is None else value


def _profile_config(config: dict[str, Any], series_id: str) -> dict[str, Any]:
    cfg = dict(config)
    profiles = cfg.get("level_profiles")
    profile = profiles.get(series_id, {}) if isinstance(profiles, dict) else {}
    if isinstance(profile, dict):
        cfg.update({
            key: value for key, value in profile.items()
            if key in {
                "level_window_hours", "level_exclusion_hours",
                "minimum_level_samples", "level_admission_sigma_limit",
                "level_admission_sigma_floor_log", "level_winsorization_passes",
                "level_winsor_radius_floor_log",
            }
        })
    return cfg


def append_formula_v4_points(
    checkpoint: pd.DataFrame,
    new_observations: pd.DataFrame,
    *,
    config: dict[str, Any],
    series_id: str,
) -> pd.DataFrame:
    """Advance an existing model checkpoint by processing only new rows."""
    if new_observations is None or new_observations.empty:
        return pd.DataFrame()
    if checkpoint is None or checkpoint.empty:
        raise ValueError("Incremental Formula V4 requires a non-empty checkpoint.")

    cfg = _profile_config(config, series_id)
    level_window_hours = float(cfg.get("level_window_hours", 2.0))
    level_exclusion_hours = float(cfg.get("level_exclusion_hours", 0.25))
    minimum_level_samples = int(cfg.get(
        "minimum_level_samples",
        max(12, int(round(level_window_hours * 30 * 0.5))),
    ))
    adaptation_scale_floor = float(cfg.get("adaptation_scale_floor", 0.01))
    volatility_cap = cfg.get("band_volatility_cap")
    if volatility_cap is not None:
        volatility_cap = float(volatility_cap)
    if volatility_cap is not None and (not np.isfinite(volatility_cap) or not 1.0 <= volatility_cap <= 3.0):
        raise ValueError("band_volatility_cap must be between 1 and 3")
    winsor_clip_scale = float(cfg.get("winsor_clip_scale", 4.0))
    max_level_abs_log = float(cfg.get("max_level_abs_log", 0.80))
    max_level_step_log_per_sample = float(cfg.get("max_level_step_log_per_sample", 0.003))
    raw_level_admission_sigma_limit = cfg.get("level_admission_sigma_limit")
    level_admission_sigma_limit = (
        None if raw_level_admission_sigma_limit in (None, "")
        else float(raw_level_admission_sigma_limit)
    )
    level_admission_sigma_floor_log = float(
        cfg.get("level_admission_sigma_floor_log", 0.07)
    )
    level_winsorization_passes = int(cfg.get("level_winsorization_passes", 2))
    level_winsor_radius_floor_log = float(
        cfg.get("level_winsor_radius_floor_log", adaptation_scale_floor)
    )
    if level_winsorization_passes not in {1, 2}:
        raise ValueError("Formula V4 level_winsorization_passes must be 1 or 2.")
    if not np.isfinite(level_winsor_radius_floor_log) or level_winsor_radius_floor_log <= 0:
        raise ValueError("Formula V4 level_winsor_radius_floor_log must be finite and positive.")
    calibration_primary_days = float(cfg.get("calibration_primary_days", 56))
    calibration_fallback_days = float(cfg.get("calibration_fallback_days", 14))
    calibration_min_primary_samples = int(cfg.get("calibration_min_primary_samples", 4))
    calibration_min_secondary_samples = int(cfg.get("calibration_min_secondary_samples", 7))
    calibration_min_global_samples = int(cfg.get("calibration_min_global_samples", 500))
    calibration_min_effective_samples = float(cfg.get("calibration_min_effective_samples", 5))
    calibration_width_floor_log = float(cfg.get("calibration_width_floor_log", 0.01))
    alert_warning_streak = int(cfg.get("alert_warning_streak", 3))
    alert_critical_streak = int(cfg.get("alert_critical_streak", 10))
    alert_critical_score = float(cfg.get("alert_critical_score", 1.5))
    alert_critical_score_streak = int(cfg.get("alert_critical_score_streak", 3))
    alert_s95_margin = float(cfg.get("alert_s95_margin", 1.05))
    seasonal_reference_sigma_limit = float(cfg.get("seasonal_reference_sigma_limit", 3.0))
    seasonal_reference_release_sigma_limit = float(
        cfg.get("seasonal_reference_release_sigma_limit", 1.5)
    )
    seasonal_reference_min_log_deviation = float(cfg.get("seasonal_reference_min_log_deviation", 0.05))
    seasonal_reference_floor_log = float(cfg.get("seasonal_reference_floor_log", 0.01))
    seasonal_reference_freeze_release_samples = int(
        cfg.get("seasonal_reference_freeze_release_samples", 3)
    )
    minimum_reference_samples = int(cfg.get("minimum_reference_samples", 18))
    minimum_reference_weeks = int(cfg.get("minimum_reference_weeks", 4))

    if not np.isfinite(seasonal_reference_floor_log) or seasonal_reference_floor_log <= 0:
        raise ValueError("Formula V4 seasonal_reference_floor_log must be finite and positive.")
    if (
        not np.isfinite(seasonal_reference_release_sigma_limit)
        or seasonal_reference_release_sigma_limit <= 0
        or seasonal_reference_release_sigma_limit >= seasonal_reference_sigma_limit
    ):
        raise ValueError(
            "Formula V4 Seasonal Reference release threshold must be positive and below the break threshold."
        )
    if seasonal_reference_freeze_release_samples < 1:
        raise ValueError("Formula V4 seasonal_reference_freeze_release_samples must be positive.")
    if not np.isfinite(alert_s95_margin) or alert_s95_margin < 1.0:
        raise ValueError("Formula V4 alert_s95_margin must be finite and at least 1.0.")

    required = {
        "timestamp_ms", "value_raw", "value_log1p", "residual", "sigma",
        "has_reference", "first_winsorized", "clean_residual",
        "detrended_residual", "level_candidate", "level",
        "last_level_update_timestamp_ms", "forecast_error",
        "calibration_inlier", "calibrated", "outside_95",
        "anomaly_status", "anomaly_direction", "anomaly_streak",
        "warning_start_ms", "critical_score_streak", "data_quality_status",
        "flatline_start_ms", "flatline_transitions", "level_rate_limited",
        "active_baseline_ready",
        "seasonal_reference_freeze_active",
        "seasonal_reference_freeze_release_count",
        "short_volatility_scale", "band_volatility_reference_scale",
        "band_volatility_multiplier",
    }
    missing = sorted(required - set(checkpoint.columns))
    if missing:
        raise ValueError("Formula V4 checkpoint is missing state fields: " + ", ".join(missing))

    history = checkpoint
    raw_history_ts = pd.to_numeric(history["timestamp_ms"], errors="coerce").to_numpy(dtype=np.float64)
    if (np.any(~np.isfinite(raw_history_ts)) or np.any(raw_history_ts <= 0)
        or np.any(raw_history_ts != np.floor(raw_history_ts))
        or np.any(raw_history_ts % GRID_MS != 60_000)
        or np.any(raw_history_ts >= 2**63)):
        raise ValueError("Invalid canonical checkpoint timestamps.")
    history_timestamp_values = raw_history_ts.astype(np.int64)
    if np.any(np.diff(history_timestamp_values) <= 0):
        history = history.sort_values("timestamp_ms", key=lambda col: pd.to_numeric(col)).reset_index(drop=True)
        history_timestamp_values = np.sort(history_timestamp_values)
    if np.any(np.diff(history_timestamp_values) <= 0):
        raise ValueError("Duplicate checkpoint slots; rebuild required.")
    incoming = new_observations.sort_values(
        "baseline_slot_timestamp_ms"
    ).reset_index(drop=True).copy()
    last_timestamp = int(history_timestamp_values[-1])
    timestamps = pd.to_numeric(
        incoming["baseline_slot_timestamp_ms"], errors="coerce"
    ).to_numpy(dtype=np.float64)
    if (
        np.any(~np.isfinite(timestamps))
        or np.any(timestamps <= 0)
        or np.any(timestamps >= 2**63)
        or np.any(timestamps != np.floor(timestamps))
        or np.any(timestamps % GRID_MS != 60_000)
        or np.any(np.diff(timestamps) <= 0)
        or int(timestamps[0]) <= last_timestamp
    ):
        raise ValueError("Incremental Formula V4 rows must be strictly newer canonical slots.")
    if "value" not in incoming:
        raise ValueError("Incremental Formula V4 rows are missing values.")

    # Only the trailing 100-day state is needed. The durable checkpoint is
    # already timestamp-sorted; use an indexed slice instead of copying and
    # sorting every column on every two-minute append.
    history_start = int(timestamps[0]) - 100 * DAY_MS
    history_offset = int(np.searchsorted(
        history_timestamp_values, history_start, side="left"
    ))
    if history_offset:
        history = history.iloc[history_offset:]
        history_timestamp_values = history_timestamp_values[history_offset:]

    # The append evaluator needs only the columns below for rolling windows
    # and state carry-forward. Copying all display/diagnostic columns into
    # Python lists made one-point appends unnecessarily expensive.
    history_columns_required = (
        "timestamp_ms",
        "value_raw",
        "value_log1p",
        "residual",
        "sigma",
        "has_reference",
        "seasonal_reference_freeze_active",
        "detrended_residual",
        "first_winsorized",
        "clean_residual",
        "level_candidate",
        "short_volatility_scale",
        "calibration_inlier",
        "forecast_error",
        "level",
        "last_level_update_timestamp_ms",
        "anomaly_streak",
        "critical_score_streak",
        "anomaly_direction",
        "warning_start_ms",
        "flatline_start_ms",
        "flatline_transitions",
        "calibrated",
        "outside_95",
        "level_rate_limited",
    )
    history_columns = {
        column: history[column].tolist()
        for column in history_columns_required
        if column in history.columns
    }
    history_timestamps = history_timestamp_values.tolist()

    def history_bounds(timestamp_ms: int, start_offset_ms: int, end_offset_ms: int) -> tuple[int, int]:
        lower = int(timestamp_ms) + int(start_offset_ms)
        upper = int(timestamp_ms) + int(end_offset_ms)
        return (
            bisect_left(history_timestamps, lower),
            bisect_right(history_timestamps, upper),
        )

    def history_numeric_window(
        field: str,
        timestamp_ms: int,
        start_offset_ms: int,
        end_offset_ms: int,
        *,
        level_eligible_only: bool = False,
    ) -> np.ndarray:
        left, right = history_bounds(timestamp_ms, start_offset_ms, end_offset_ms)
        values = history_columns.get(field, [])[left:right]
        selected: list[float] = []
        for offset, raw in enumerate(values, start=left):
            if level_eligible_only and not history_level_eligible[offset]:
                continue
            number = _finite(raw)
            if number is not None:
                selected.append(number)
        return np.asarray(selected, dtype=np.float64)

    def history_bool_window(
        field: str,
        timestamp_ms: int,
        start_offset_ms: int,
        end_offset_ms: int,
    ) -> list[bool]:
        left, right = history_bounds(timestamp_ms, start_offset_ms, end_offset_ms)
        values = history_columns.get(field)
        if values is None:
            return [False] * max(0, right - left)
        return [_bool(value) for value in values[left:right]]

    def history_last(field: str, default: Any = None) -> Any:
        values = history_columns.get(field)
        return values[-1] if values else default

    def is_level_eligible(row: Mapping[str, Any]) -> bool:
        if (
            not _bool(row.get("has_reference"))
            or _bool(row.get("seasonal_reference_freeze_active"))
        ):
            return False
        residual_value = _finite(row.get("residual"))
        sigma_value = _finite(row.get("sigma"))
        if residual_value is None or sigma_value is None:
            return False
        if level_admission_sigma_limit is not None:
            return abs(residual_value) < level_admission_sigma_limit * max(
                sigma_value, level_admission_sigma_floor_log
            )
        return True

    history_residual = np.asarray(
        pd.to_numeric(history_columns.get("residual", []), errors="coerce"),
        dtype=np.float64,
    )
    history_sigma = np.asarray(
        pd.to_numeric(history_columns.get("sigma", []), errors="coerce"),
        dtype=np.float64,
    )
    history_has_reference = np.asarray([
        _bool(value)
        for value in history_columns.get("has_reference", [False] * len(history_timestamps))
    ], dtype=bool)
    history_frozen = np.asarray([
        _bool(value)
        for value in history_columns.get(
            "seasonal_reference_freeze_active", [False] * len(history_timestamps)
        )
    ], dtype=bool)
    history_level_eligible = (
        history_has_reference
        & ~history_frozen
        & np.isfinite(history_residual)
        & np.isfinite(history_sigma)
    )
    if level_admission_sigma_limit is not None:
        history_level_eligible &= (
            np.abs(history_residual)
            < level_admission_sigma_limit
            * np.maximum(history_sigma, level_admission_sigma_floor_log)
        )
    history_level_eligible = history_level_eligible.tolist()

    # Weekly reference lookup is immutable for old slots and updated only
    # when each new observation has been evaluated.
    slot_values = {
        timestamp: number
        for timestamp, raw in zip(
            history_timestamps, history_columns.get("value_log1p", [])
        )
        if (number := _finite(raw)) is not None
    }

    calibration_global: deque[tuple[int, float]] = deque()
    calibration_primary: dict[int, deque[tuple[int, float]]] = defaultdict(deque)
    calibration_secondary: dict[int, deque[tuple[int, float]]] = defaultdict(deque)
    volatility_reference_by_bucket: dict[int, deque[tuple[int, float]]] = defaultdict(deque)

    # Maintain the causal 84-day absolute-Level-candidate distribution in a
    # sorted index. Re-sorting 72k history values for every appended sample
    # dominated the nominal incremental path.
    cap_samples: deque[tuple[int, float]] = deque()
    cap_sorted_values: list[float] = []
    cap_initial_cutoff = int(timestamps[0]) - 84 * DAY_MS
    historical_candidates = history_columns.get("level_candidate", [])
    historical_freeze = history_columns.get(
        "seasonal_reference_freeze_active", [False] * len(history_timestamps)
    )
    for index, sample_timestamp in enumerate(history_timestamps):
        if sample_timestamp < cap_initial_cutoff or _bool(historical_freeze[index]):
            continue
        candidate_value = _finite(historical_candidates[index])
        if candidate_value is not None:
            absolute_candidate = abs(candidate_value)
            cap_samples.append((sample_timestamp, absolute_candidate))
            insort(cap_sorted_values, absolute_candidate)
    if history_timestamps:
        history_local = pd.to_datetime(
            np.asarray(history_timestamps, dtype=np.int64), unit="ms", utc=True
        ).tz_convert("Asia/Tehran")
        initial_half_hour = (
            history_local.hour.to_numpy(dtype=np.int16) * 60
            + history_local.minute.to_numpy(dtype=np.int16)
        ) // 30
        initial_primary = (
            history_local.day_of_week.to_numpy(dtype=np.int16) * 48
            + initial_half_hour
        )
        initial_short_volatility = history_columns.get(
            "short_volatility_scale", [None] * len(history_timestamps)
        )
        volatility_cutoff = int(timestamps[0]) - 14 * DAY_MS
        for index, timestamp_ms in enumerate(history_timestamps):
            if timestamp_ms < volatility_cutoff:
                continue
            short_scale_value = _finite(initial_short_volatility[index])
            if short_scale_value is not None:
                volatility_reference_by_bucket[int(initial_half_hour[index])].append(
                    (timestamp_ms, short_scale_value)
                )
        calibration_inlier_history = history_columns.get("calibration_inlier")
        if calibration_inlier_history is None:
            calibration_inlier_history = [False] * len(history_timestamps)
        forecast_error_history = history_columns.get("forecast_error")
        if forecast_error_history is None:
            forecast_error_history = [None] * len(history_timestamps)
        # Do not put large fallback-list expressions inside this loop: dict.get
        # evaluates its default eagerly even when the key exists. Rebuilding a
        # 72k-element list for every historical row made one-point appends O(n²).
        for index, timestamp_ms in enumerate(history_timestamps):
            if (
                _bool(calibration_inlier_history[index])
                and (error_value := _finite(forecast_error_history[index])) is not None
            ):
                sample = (timestamp_ms, error_value)
                calibration_global.append(sample)
                calibration_primary[int(initial_primary[index])].append(sample)
                calibration_secondary[int(initial_half_hour[index])].append(sample)

    def append_history_row(row: dict[str, Any]) -> None:
        prior_length = len(history_timestamps)
        for name, values in history_columns.items():
            values.append(row.get(name, np.nan))
        for name, value in row.items():
            if name not in history_columns:
                history_columns[name] = [np.nan] * prior_length + [value]
        history_timestamps.append(int(row["timestamp_ms"]))
        history_level_eligible.append(is_level_eligible(row))

    quantiles = {
        "q025": 0.025, "q10": 0.10, "q25": 0.25,
        "q75": 0.75, "q90": 0.90, "q975": 0.975,
    }
    q_names = tuple(quantiles)
    level_window_ms = int(level_window_hours * 3_600_000)
    exclusion_ms = int(level_exclusion_hours * 3_600_000)
    level_staleness_limit_ms = int(max(level_window_hours, 1.0 / 6.0) * 3_600_000)
    primary_window_ms = int(calibration_primary_days * DAY_MS)
    secondary_window_ms = int(calibration_fallback_days * DAY_MS)
    output: list[dict[str, Any]] = []

    for source in incoming.to_dict(orient="records"):
        timestamp = int(source["baseline_slot_timestamp_ms"])
        raw_value = _finite(source.get("value"))
        if raw_value is None or raw_value < 0:
            raise ValueError(f"Invalid Formula V4 input value at {timestamp}.")
        value_log1p = float(np.log1p(raw_value))

        active_ready = _bool(source.get("active_baseline_ready"))
        active_base = _finite(source.get("active_baseline_log1p"))
        active_sigma = _finite(source.get("active_baseline_sigma_log"))
        active_count = _finite(source.get("active_baseline_count"))
        active_ready = bool(
            active_ready and active_base is not None and active_base >= 0
            and active_count is not None and active_count >= 1
        )

        # Compute the original six-week reference for audit and for the fallback
        # path, even when an active Core Baseline supplies the seasonal center.
        references: list[float] = []
        reference_weeks = 0
        for week in range(1, 7):
            has_week = False
            target = timestamp - week * WEEK_MS
            for offset in range(-3, 4):
                sample = slot_values.get(target + offset * GRID_MS)
                if sample is not None and np.isfinite(sample):
                    references.append(float(sample))
                    has_week = True
            reference_weeks += int(has_week)
        reference_count = len(references)
        if references:
            reference_center = float(np.median(references))
            reference_mad = float(np.median(
                np.abs(np.asarray(references, dtype=np.float64) - reference_center)
            ))
            fallback_sigma = 1.4826 * reference_mad
        else:
            reference_center = fallback_sigma = float("nan")

        if active_ready:
            base = float(active_base)
            sigma = max(
                adaptation_scale_floor,
                active_sigma if active_sigma is not None else adaptation_scale_floor,
            )
            base_source = str(source.get("active_baseline_source") or "active_core_baseline")
        else:
            base = reference_center
            sigma = fallback_sigma
            base_source = "six_week_formula_reference"

        residual = value_log1p - base if np.isfinite(base) else float("nan")
        valid_residual = bool(
            np.isfinite(residual) and np.isfinite(sigma)
            and (reference_count > 0 or active_ready)
        )
        has_reference = bool(
            np.isfinite(base) and (
                active_ready
                or (
                    reference_count >= minimum_reference_samples
                    and reference_weeks >= minimum_reference_weeks
                )
            )
        )
        # Seasonal Reference breaks remain visible evidence but do not freeze
        # adaptive Level or Calibration learning. The robust Level and
        # forecast-error gates below protect against isolated outliers.
        seasonal_reference_freeze_active = False
        seasonal_reference_freeze_release_count = 0

        eligible = bool(valid_residual and has_reference)
        admission_sigma = (
            max(sigma, level_admission_sigma_floor_log)
            if np.isfinite(sigma) else float("nan")
        )
        level_base_compatible = eligible
        if level_admission_sigma_limit is not None:
            level_base_compatible = bool(
                level_base_compatible and np.isfinite(admission_sigma)
                and abs(residual) < level_admission_sigma_limit * admission_sigma
            )

        # local_trend is evaluated on the delayed residual axis at t+exclusion;
        # therefore the current residual is included in its own local median.
        trend_values = history_numeric_window(
            "residual",
            timestamp,
            -3_600_000,
            0,
            level_eligible_only=True,
        )
        if level_base_compatible:
            trend_values = np.append(trend_values, residual)
        local_trend = float(np.median(trend_values)) if trend_values.size else float("nan")
        detrended_residual = (
            residual - local_trend
            if level_base_compatible and np.isfinite(local_trend) else float("nan")
        )

        detrended_values = history_numeric_window(
            "detrended_residual",
            timestamp,
            -6 * 3_600_000 - exclusion_ms,
            -exclusion_ms,
        )
        adaptation_scale = (
            1.4826 * float(np.median(np.abs(detrended_values)))
            if detrended_values.size >= 15 else adaptation_scale_floor
        )
        adaptation_scale = max(adaptation_scale_floor, adaptation_scale)

        # One-hour robust volatility from the 30 prior two-minute residuals
        # available after the configured exclusion delay. This is measured
        # independently of the 6h adaptation scale used by Winsorization.
        short_detrended_values = history_numeric_window(
            "detrended_residual",
            timestamp,
            -3_600_000 - exclusion_ms,
            -exclusion_ms,
        )
        short_volatility_scale = (
            1.4826 * float(np.median(np.abs(short_detrended_values)))
            if short_detrended_values.size >= 15 else float("nan")
        )
        if np.isfinite(short_volatility_scale):
            short_volatility_scale = max(adaptation_scale_floor, short_volatility_scale)

        local_time = pd.to_datetime(timestamp, unit="ms", utc=True).tz_convert("Asia/Tehran")
        half_hour = (int(local_time.hour) * 60 + int(local_time.minute)) // 30
        primary_bucket = int(local_time.day_of_week) * 48 + half_hour
        volatility_queue = volatility_reference_by_bucket[half_hour]
        volatility_cutoff = timestamp - 14 * DAY_MS
        while volatility_queue and volatility_queue[0][0] < volatility_cutoff:
            volatility_queue.popleft()
        volatility_reference_scale = (
            float(np.median([value for _sample_time, value in volatility_queue]))
            if len(volatility_queue) >= 30 else float("nan")
        )
        volatility_low, volatility_high = (
            np.quantile([v for _, v in volatility_queue], [.05, .95])
            if len(volatility_queue) >= 30 else (np.nan, np.nan))
        band_volatility_multiplier = float(adaptive_multiplier(
            short_volatility_scale, volatility_reference_scale,
            volatility_low, volatility_high, adaptation_scale_floor, volatility_cap))

        seasonal_scale = max(
            sigma if np.isfinite(sigma) else 0.0,
            seasonal_reference_floor_log,
        )
        seasonal_reference_score = (
            max(
                abs(residual) / seasonal_scale,
                abs(residual) * seasonal_reference_sigma_limit / 0.18,
            )
            if np.isfinite(residual) and seasonal_scale > 0 else float("nan")
        )
        seasonal_reference_break = bool(
            has_reference
            and seasonal_reference_score >= seasonal_reference_sigma_limit
            and abs(residual) >= seasonal_reference_min_log_deviation
        )

        winsor_radius = max(level_winsor_radius_floor_log, winsor_clip_scale * adaptation_scale)

        prior_values = history_numeric_window(
            "residual",
            timestamp,
            -level_window_ms - exclusion_ms,
            -exclusion_ms,
            level_eligible_only=True,
        )
        prior_level = (
            float(np.median(prior_values))
            if prior_values.size else float("nan")
        )
        level_center_compatible = bool(
            level_base_compatible and np.isfinite(prior_level)
        )
        if level_admission_sigma_limit is not None and level_center_compatible:
            level_center_compatible = bool(
                abs(residual - prior_level)
                < level_admission_sigma_limit * admission_sigma
            )
        first_winsorized = (
            float(np.clip(residual, prior_level - winsor_radius, prior_level + winsor_radius))
            if level_center_compatible else float("nan")
        )
        if level_winsorization_passes == 1:
            # Match the full rebuild path: one clip around Prior Level, then
            # the final rolling Level median. Do not add an intermediate median.
            preliminary_level = float("nan")
            clean_residual = first_winsorized
        else:
            preliminary_values = history_numeric_window(
                "first_winsorized",
                timestamp,
                -level_window_ms - exclusion_ms,
                -exclusion_ms,
            )
            preliminary_level = (
                float(np.median(preliminary_values))
                if preliminary_values.size else float("nan")
            )
            clean_residual = (
                float(np.clip(
                    residual,
                    preliminary_level - winsor_radius,
                    preliminary_level + winsor_radius,
                ))
                if level_center_compatible and np.isfinite(preliminary_level) else float("nan")
            )
        clean_values = history_numeric_window(
            "clean_residual",
            timestamp,
            -level_window_ms - exclusion_ms,
            -exclusion_ms,
        )
        level_count = int(clean_values.size)
        level_candidate = float(np.median(clean_values)) if clean_values.size else float("nan")

        cap_cutoff = timestamp - 84 * DAY_MS
        while cap_samples and cap_samples[0][0] < cap_cutoff:
            _expired_timestamp, expired_value = cap_samples.popleft()
            expired_position = bisect_left(cap_sorted_values, expired_value)
            if expired_position < len(cap_sorted_values):
                cap_sorted_values.pop(expired_position)
        if len(cap_sorted_values) >= minimum_level_samples:
            quantile_position = (len(cap_sorted_values) - 1) * 0.99
            quantile_low = int(quantile_position)
            quantile_high = min(len(cap_sorted_values) - 1, quantile_low + 1)
            quantile_fraction = quantile_position - quantile_low
            historical_cap = (
                cap_sorted_values[quantile_low] * (1.0 - quantile_fraction)
                + cap_sorted_values[quantile_high] * quantile_fraction
            )
        else:
            historical_cap = float("nan")
        absolute_cap = (
            min(max_level_abs_log, max(adaptation_scale_floor, historical_cap))
            if np.isfinite(historical_cap) else max_level_abs_log
        )

        previous_level = _finite(history_last("level"))
        previous_update = _finite(history_last("last_level_update_timestamp_ms"))
        level_rate_limited = False
        if not np.isfinite(level_candidate) or level_count < minimum_level_samples:
            level = previous_level if previous_level is not None else float("nan")
            last_update = previous_update if previous_update is not None else float("nan")
            staleness = (
                max(0.0, timestamp - last_update)
                if np.isfinite(last_update) else float("nan")
            )
        else:
            bounded = float(np.clip(level_candidate, -absolute_cap, absolute_cap))
            if previous_level is not None:
                delta = bounded - previous_level
                limited = float(np.clip(
                    delta, -max_level_step_log_per_sample,
                    max_level_step_log_per_sample,
                ))
                level_rate_limited = abs(limited - delta) > 1e-12
                bounded = previous_level + limited
            level = bounded
            last_update = float(timestamp)
            staleness = 0.0
        level_is_fresh = bool(
            np.isfinite(level) and level_count >= minimum_level_samples
            and np.isfinite(staleness) and staleness <= level_staleness_limit_ms
        )
        level_applied = float(level) if level_is_fresh else 0.0
        expected_log1p = max(0.0, base + level_applied) if np.isfinite(base) else float("nan")
        expected = float(np.expm1(expected_log1p)) if np.isfinite(expected_log1p) else float("nan")
        forecast_error = (
            value_log1p - expected_log1p if np.isfinite(expected_log1p) else float("nan")
        )
        forecast_error_valid = bool(
            np.isfinite(forecast_error) and has_reference and level_is_fresh
        )
        calibration_inlier = bool(
            forecast_error_valid
            and abs(forecast_error) <= max(0.08, winsor_clip_scale * adaptation_scale)
        )

        secondary_bucket = half_hour
        # Calibration pools are maintained by their Tehran seasonal bucket.
        # Only the active 14/56-day tails are visited for each new sample.
        global_cutoff = timestamp - secondary_window_ms
        while calibration_global and calibration_global[0][0] < global_cutoff:
            calibration_global.popleft()
        primary_queue = calibration_primary[primary_bucket]
        while primary_queue and primary_queue[0][0] < timestamp - primary_window_ms:
            primary_queue.popleft()
        secondary_queue = calibration_secondary[secondary_bucket]
        while secondary_queue and secondary_queue[0][0] < global_cutoff:
            secondary_queue.popleft()

        primary_values = np.fromiter(
            (value for _sample_time, value in primary_queue),
            dtype=np.float64,
        )
        secondary_values = np.fromiter(
            (value for _sample_time, value in secondary_queue),
            dtype=np.float64,
        )
        global_values = np.fromiter(
            (value for _sample_time, value in calibration_global),
            dtype=np.float64,
        )
        primary_count = int(primary_values.size)
        secondary_count = int(secondary_values.size)
        global_count = int(global_values.size)
        primary_ess = min(primary_count, calibration_primary_days / 7.0)
        secondary_ess = min(secondary_count, calibration_fallback_days)
        global_ess = global_count / 15.0
        primary_weight = (
            primary_ess / (primary_ess + 8.0)
            if primary_count >= calibration_min_primary_samples else 0.0
        )
        secondary_weight = (
            secondary_ess / (secondary_ess + 14.0)
            if secondary_count >= calibration_min_secondary_samples else 0.0
        )
        global_weight = (
            global_ess / (global_ess + 80.0)
            if global_count >= calibration_min_global_samples else 0.0
        )
        total_weight = primary_weight + secondary_weight + global_weight
        calibration_q = {name: float("nan") for name in q_names}
        calibration_effective_n = 0.0
        calibration_source = "unavailable"
        if total_weight > 0:
            primary_weight /= total_weight
            secondary_weight /= total_weight
            global_weight /= total_weight
            pools: list[np.ndarray] = []
            weights: list[np.ndarray] = []
            if primary_weight > 0 and primary_values.size:
                pools.append(primary_values)
                weights.append(np.full(primary_values.size, primary_weight / primary_values.size))
            if secondary_weight > 0 and secondary_values.size:
                pools.append(secondary_values)
                weights.append(np.full(secondary_values.size, secondary_weight / secondary_values.size))
            if global_weight > 0 and global_values.size:
                selected = (
                    global_values if global_values.size <= 512
                    else global_values[np.linspace(0, global_values.size - 1, 512, dtype=np.int64)]
                )
                pools.append(selected)
                weights.append(np.full(selected.size, global_weight / selected.size))
            if pools:
                calibration_q = _weighted_empirical_quantiles(
                    np.concatenate(pools), np.concatenate(weights), quantiles
                )
            calibration_effective_n = (
                primary_weight * primary_ess
                + secondary_weight * secondary_ess
                + global_weight * global_ess
            )
            tiers = int(primary_weight > 0) + int(secondary_weight > 0) + int(global_weight > 0)
            calibration_source = (
                "hierarchical_blend" if tiers > 1
                else "weekday_time_56d" if primary_weight > 0
                else "time_of_day_14d" if secondary_weight > 0
                else "global_14d"
            )

        q = calibration_q
        for quantile_name in q_names:
            if np.isfinite(q[quantile_name]):
                q[quantile_name] *= band_volatility_multiplier
        q["q025"] = min(q["q025"], -calibration_width_floor_log) if np.isfinite(q["q025"]) else float("nan")
        q["q10"] = min(q["q10"], -0.65 * calibration_width_floor_log) if np.isfinite(q["q10"]) else float("nan")
        q["q25"] = min(q["q25"], -0.25 * calibration_width_floor_log) if np.isfinite(q["q25"]) else float("nan")
        q["q75"] = max(q["q75"], 0.25 * calibration_width_floor_log) if np.isfinite(q["q75"]) else float("nan")
        q["q90"] = max(q["q90"], 0.65 * calibration_width_floor_log) if np.isfinite(q["q90"]) else float("nan")
        q["q975"] = max(q["q975"], calibration_width_floor_log) if np.isfinite(q["q975"]) else float("nan")
        q_finite = all(np.isfinite(q[name]) for name in q_names)
        has_level = bool(has_reference and level_is_fresh)
        calibrated = bool(
            has_level and q_finite and total_weight > 0
            and calibration_effective_n >= calibration_min_effective_samples
        )
        lower_50 = upper_50 = lower_80 = upper_80 = lower_95 = upper_95 = float("nan")
        s95 = float("nan")
        outside_95 = False
        if q_finite and np.isfinite(expected_log1p):
            lower_50 = float(np.expm1(max(0.0, expected_log1p + q["q25"])))
            upper_50 = float(np.expm1(expected_log1p + q["q75"]))
            lower_80 = float(np.expm1(max(0.0, expected_log1p + q["q10"])))
            upper_80 = float(np.expm1(expected_log1p + q["q90"]))
            lower_95 = float(np.expm1(max(0.0, expected_log1p + q["q025"])))
            upper_95 = float(np.expm1(expected_log1p + q["q975"]))
            finite_bands = all(np.isfinite(value) for value in (
                lower_50, upper_50, lower_80, upper_80, lower_95, upper_95
            )) and lower_50 <= upper_50 and lower_80 <= upper_80 and lower_95 <= upper_95
            calibrated = bool(calibrated and finite_bands)
            side = q["q975"] if forecast_error >= 0 else abs(q["q025"])
            s95 = forecast_error / side if abs(side) > 1e-9 else float("nan")
            outside_95 = bool(
                calibrated and (
                    forecast_error < q["q025"] or forecast_error > q["q975"]
                )
            )

        # Keep the statistical band decision and reported S95 untouched.
        # Require a small operational margin for the persistence-alert path;
        # Seasonal Reference breaks remain independent evidence.
        alert_outside_95 = bool(
            outside_95 and np.isfinite(s95) and abs(s95) >= alert_s95_margin
        )
        anomaly_evidence = bool(alert_outside_95 or seasonal_reference_break)

        previous_timestamp = int(history_timestamps[-1])
        streak = int(_number(
            {"anomaly_streak": history_last("anomaly_streak", 0)},
            "anomaly_streak", 0,
        ))
        critical_streak = int(_number(
            {"critical_score_streak": history_last("critical_score_streak", 0)},
            "critical_score_streak", 0,
        ))
        direction = str(history_last("anomaly_direction", "NONE") or "NONE")
        start_ms = int(_number(
            {"warning_start_ms": history_last("warning_start_ms", 0)},
            "warning_start_ms", 0,
        ))
        if timestamp - previous_timestamp > GRID_MS * 1.5:
            streak = critical_streak = 0
            direction = "NONE"
            start_ms = 0
        anomaly_status = "NONE"
        anomaly_direction = "NONE"
        excursion_count = excursion_duration_ms = warning_start_ms = 0
        next_critical_streak = 0
        if anomaly_evidence:
            signal = forecast_error if alert_outside_95 and np.isfinite(forecast_error) else residual
            current_direction = "UP" if signal >= 0 else "DOWN"
            if streak > 0 and current_direction != direction:
                streak = critical_streak = 0
                start_ms = 0
            if streak == 0:
                start_ms = timestamp
            excursion_count = min(streak + 1, np.iinfo(np.int16).max)
            excursion_duration_ms = max(0, timestamp - start_ms)
            warning_start_ms = start_ms
            next_critical_streak = (
                min(critical_streak + 1, np.iinfo(np.int16).max)
                if alert_outside_95 and np.isfinite(s95) and abs(s95) > alert_critical_score else 0
            )
            anomaly_direction = current_direction
            if (
                next_critical_streak >= alert_critical_score_streak
                or excursion_count >= alert_critical_streak
            ):
                anomaly_status = "CRITICAL"
            elif excursion_count >= alert_warning_streak:
                anomaly_status = "WARNING"

        previous_value = _finite(history_last("value_raw"))
        elapsed = timestamp - previous_timestamp
        timestamp_gap_ms = max(0, elapsed - GRID_MS) if elapsed > GRID_MS * 1.5 else 0
        flatline_start = int(_number(
            {"flatline_start_ms": history_last("flatline_start_ms", previous_timestamp)},
            "flatline_start_ms", previous_timestamp,
        ))
        flatline_transitions = int(_number(
            {"flatline_transitions": history_last("flatline_transitions", 0)},
            "flatline_transitions", 0,
        ))
        flatline_duration = 0
        if elapsed > GRID_MS * 1.5:
            data_quality_status = "DATA_GAP"
            flatline_start = timestamp
            flatline_transitions = 0
        elif raw_value == previous_value:
            if flatline_transitions == 0:
                flatline_start = previous_timestamp
            flatline_transitions += 1
            flatline_duration = max(0, timestamp - flatline_start)
            data_quality_status = "FLATLINE" if flatline_duration >= 3_600_000 else "OK"
        else:
            flatline_start = timestamp
            flatline_transitions = 0
            data_quality_status = "OK"

        observed_left, observed_right = history_bounds(
            timestamp, -6 * 3_600_000, -1
        )
        observed_6h = (observed_right - observed_left) + 1
        data_quality_score = (
            min(1.0, observed_6h / 180.0) * min(1.0, reference_count / 42.0)
        )
        data_quality_score *= (
            1.0 if data_quality_status == "OK"
            else 0.65 if data_quality_status == "DATA_GAP" else 0.40
        )

        calibrated_history = np.asarray(
            history_bool_window(
                "calibrated", timestamp, -secondary_window_ms, -1
            ),
            dtype=bool,
        )
        outside_history = np.asarray(
            history_bool_window(
                "outside_95", timestamp, -secondary_window_ms, -1
            ),
            dtype=bool,
        )
        calibration_evaluated_14d = int(calibrated_history.sum())
        calibration_hits_14d = int(
            (calibrated_history & ~outside_history).sum()
        )
        coverage_14d = (
            calibration_hits_14d / calibration_evaluated_14d
            if calibration_evaluated_14d >= 30 else float("nan")
        )
        coverage_quality = (
            float(np.clip(1.0 - abs(coverage_14d - 0.95) / 0.20, 0.0, 1.0))
            if np.isfinite(coverage_14d) else 0.0
        )
        calibration_quality_score = min(1.0, calibration_effective_n / 60.0) * coverage_quality
        width_relative = (
            (upper_95 - lower_95) / max(expected, 1.0)
            if np.isfinite(upper_95) and np.isfinite(lower_95) and np.isfinite(expected)
            else float("nan")
        )
        band_efficiency_score = (
            1.0 / (1.0 + max(width_relative, 0.0))
            if np.isfinite(width_relative) else 0.0
        )
        previous_level_step = _finite(history_last("level"))
        level_step = (
            abs(level - previous_level_step)
            if previous_level_step is not None and np.isfinite(level) else float("nan")
        )
        step_ratio = (
            level_step / max_level_step_log_per_sample
            if np.isfinite(level_step) else 0.0
        )
        limited = history_bool_window(
            "level_rate_limited", timestamp, -DAY_MS, -1
        )
        limited.append(level_rate_limited)
        level_rate_limited_fraction_24h = float(np.mean(limited)) if limited else 0.0
        model_stability_score = float(np.clip(
            1.0 - min(
                1.0,
                step_ratio * 0.15 + level_rate_limited_fraction_24h * 0.35,
            ),
            0.0, 1.0,
        ))
        confidence_score = (
            0.25 * data_quality_score
            + 0.35 * calibration_quality_score
            + 0.15 * band_efficiency_score
            + 0.25 * model_stability_score
        )
        confidence = "LOW"
        if confidence_score >= 0.60 and calibrated:
            confidence = "MEDIUM"
        if (
            confidence_score >= 0.80 and calibrated
            and calibration_effective_n >= 60
            and calibration_evaluated_14d >= 30
            and np.isfinite(coverage_14d) and 0.90 <= coverage_14d <= 0.99
            and data_quality_score >= 0.95
            and model_stability_score >= 0.75
        ):
            confidence = "HIGH"

        status = "INSUFFICIENT_REFERENCE"
        if has_reference:
            status = "INSUFFICIENT_LEVEL"
        if has_level:
            status = "CALIBRATION_WARMUP"
        if calibrated:
            status = "READY"

        last_week = slot_values.get(timestamp - WEEK_MS)
        output.append({
            "series_id": series_id,
            "timestamp_ms": timestamp,
            "value_raw": raw_value,
            "value_log1p": value_log1p,
            "active_baseline_log1p": active_base,
            "active_baseline_sigma_log": active_sigma,
            "active_baseline_count": active_count,
            "active_baseline_ready": active_ready,
            "base": base,
            "reference_count": reference_count,
            "reference_week_count": reference_weeks,
            "reference_sigma": sigma,
            "sigma": sigma,
            "adaptation_scale": adaptation_scale,
            "short_volatility_scale": short_volatility_scale,
            "band_volatility_reference_scale": volatility_reference_scale,
            "band_volatility_multiplier": band_volatility_multiplier,
            "local_trend": local_trend,
            "detrended_residual": detrended_residual,
            "residual": residual,
            "prior_level": prior_level,
            "first_winsorized": first_winsorized,
            "preliminary_level": preliminary_level,
            "clean_residual": clean_residual,
            "level_candidate": level_candidate,
            "level": level,
            "level_applied": level_applied,
            "level_sample_count": level_count,
            "last_level_update_timestamp_ms": last_update,
            "level_staleness_ms": staleness,
            "level_is_fresh": level_is_fresh,
            "level_winsorized": bool(
                np.isfinite(clean_residual) and abs(clean_residual - residual) > 1e-12
            ),
            "level_absolute_cap_log": absolute_cap,
            "level_rate_limited": level_rate_limited,
            "expected": expected,
            "expected_log1p": expected_log1p,
            "forecast_error": forecast_error,
            "forecast_error_valid": forecast_error_valid,
            "calibration_inlier": calibration_inlier,
            "s95": s95,
            "outside_95": outside_95,
            "alert_outside_95": alert_outside_95,
            "seasonal_reference_score": seasonal_reference_score,
            "seasonal_reference_break": seasonal_reference_break,
            "seasonal_reference_freeze_active": seasonal_reference_freeze_active,
            "seasonal_reference_freeze_release_count": seasonal_reference_freeze_release_count,
            "calibration_q025": q["q025"],
            "calibration_q10": q["q10"],
            "calibration_q25": q["q25"],
            "calibration_q75": q["q75"],
            "calibration_q90": q["q90"],
            "calibration_q975": q["q975"],
            "calibration_source": calibration_source,
            "calibration_effective_n": calibration_effective_n,
            "calibration_primary_count": primary_count,
            "calibration_secondary_count": secondary_count,
            "calibration_sample_count": global_count,
            "calibration_evaluated_14d": calibration_evaluated_14d,
            "calibration_hits_14d": calibration_hits_14d,
            "lower_50": lower_50,
            "upper_50": upper_50,
            "lower_80": lower_80,
            "upper_80": upper_80,
            "lower_95": lower_95,
            "upper_95": upper_95,
            "has_reference": has_reference,
            "has_level": has_level,
            "calibrated": calibrated,
            "anomaly_evidence": anomaly_evidence,
            "anomaly_status": anomaly_status,
            "anomaly_direction": anomaly_direction,
            "anomaly_streak": excursion_count,
            "excursion_count": excursion_count,
            "excursion_duration_ms": excursion_duration_ms,
            "warning_start_ms": warning_start_ms,
            "critical_score_streak": next_critical_streak,
            "confidence_score": confidence_score,
            "confidence": confidence,
            "data_quality_status": data_quality_status,
            "timestamp_gap_ms": timestamp_gap_ms,
            "flatline_duration_ms": flatline_duration,
            "flatline_start_ms": flatline_start,
            "flatline_transitions": flatline_transitions,
            "data_quality_score": data_quality_score,
            "calibration_quality_score": calibration_quality_score,
            "calibration_coverage95_14d": coverage_14d,
            "calibration_coverage_sample_count_14d": calibration_evaluated_14d,
            "band_efficiency_score": band_efficiency_score,
            "model_stability_score": model_stability_score,
            "level_rate_limited_fraction_24h": level_rate_limited_fraction_24h,
            "benchmark_last_week": (
                float(last_week)
                if last_week is not None and np.isfinite(last_week)
                else None
            ),
            "seasonal_base_source": base_source,
            "status": status,
        })
        row = output[-1]

        # Advance all state only after the current point has been evaluated,
        # preserving strict-past Calibration semantics.
        slot_values[timestamp] = value_log1p
        if calibration_inlier:
            calibration_sample = (timestamp, float(forecast_error))
            calibration_global.append(calibration_sample)
            calibration_primary[primary_bucket].append(calibration_sample)
            calibration_secondary[secondary_bucket].append(calibration_sample)
        if np.isfinite(level_candidate):
            absolute_candidate = abs(float(level_candidate))
            cap_samples.append((timestamp, absolute_candidate))
            insort(cap_sorted_values, absolute_candidate)
        append_history_row(row)
        if np.isfinite(short_volatility_scale):
            volatility_queue.append((timestamp, float(short_volatility_scale)))

    return pd.DataFrame(output)
