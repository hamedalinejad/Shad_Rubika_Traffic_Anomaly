"""Causal formula-based anomaly reference engine (v4).

Offline walk-forward artifact builder. It does not publish an active Baseline
or evaluate live points.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from time import perf_counter
from typing import Any, Callable

import numpy as np
import pandas as pd

from core.features import _WEEKDAY_INDEX_BY_PYTHON
from src.auto_volatility import adaptive_multiplier

GRID_INTERVAL_MS = 120_000
DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS
ALGORITHM_REVISION = "4.3.10"


def _median(values: list[float] | np.ndarray) -> float:
    array = np.asarray(values, dtype=np.float64)
    array = array[np.isfinite(array)]
    return float(np.median(array)) if array.size else float("nan")


def _weighted_empirical_quantiles(
    values: np.ndarray,
    weights: np.ndarray,
    quantiles: dict[str, float],
) -> dict[str, float]:
    """Return weighted empirical inverse-CDF quantiles from a pooled sample."""
    sample_values = np.asarray(values, dtype=np.float64)
    sample_weights = np.asarray(weights, dtype=np.float64)
    valid = (
        np.isfinite(sample_values)
        & np.isfinite(sample_weights)
        & (sample_weights > 0)
    )
    if not np.any(valid):
        return {name: float("nan") for name in quantiles}
    sample_values = sample_values[valid]
    sample_weights = sample_weights[valid]
    order = np.argsort(sample_values, kind="mergesort")
    ordered_values = sample_values[order]
    cumulative_weight = np.cumsum(sample_weights[order], dtype=np.float64)
    total_weight = float(cumulative_weight[-1])
    if not np.isfinite(total_weight) or total_weight <= 0:
        return {name: float("nan") for name in quantiles}
    result: dict[str, float] = {}
    for name, q in quantiles.items():
        target = min(1.0, max(0.0, float(q))) * total_weight
        position = min(
            len(ordered_values) - 1,
            int(np.searchsorted(cumulative_weight, target, side="left")),
        )
        result[name] = float(ordered_values[position])
    return result


def build_formula_v3_walk_forward(
    frame: pd.DataFrame,
    *,
    config: dict[str, Any],
    check_stop: Callable[[], None] | None = None,
    calibration_output_start_ms: int | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Build causal seasonal Base, adaptive Expected, empirical bands and anomaly evidence.

    ``calibration_output_start_ms`` is an optional live-view optimization. The
    causal calibration history is still accumulated from the beginning of the
    supplied frame, but empirical quantiles are materialized only from this
    timestamp onward. This is safe for a live tail because past quantile
    outputs are not inputs to future Base, Level, or calibration errors. Offline
    Baseline Studio builds omit the argument and retain the complete artifact.
    """
    if frame is None or frame.empty:
        raise RuntimeError("Formula V4 requires non-empty prepared historical data.")
    required = {"baseline_slot_timestamp_ms", "value"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"Formula v3 input is missing columns: {missing}")

    cfg = dict(config) if isinstance(config, dict) else {}
    if calibration_output_start_ms is not None:
        if isinstance(calibration_output_start_ms, bool):
            raise ValueError("calibration_output_start_ms must be an integer timestamp or None.")
        try:
            calibration_output_start_ms = int(calibration_output_start_ms)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("calibration_output_start_ms must be an integer timestamp or None.") from exc
        if calibration_output_start_ms <= 0:
            raise ValueError("calibration_output_start_ms must be a positive timestamp.")
    series_id = None
    if "series_id" in frame.columns:
        series_ids = {
            str(value).strip()
            for value in frame["series_id"].dropna().unique()
            if str(value).strip()
        }
        if len(series_ids) > 1:
            raise ValueError("Formula V4 requires exactly one series_id per input frame.")
        if series_ids:
            series_id = next(iter(series_ids))

    # Automatically selected, persisted per-series profiles replace manually
    # maintained series_overrides. The replay command owns profile selection.
    level_profiles = cfg.get("level_profiles", {})
    if not isinstance(level_profiles, dict):
        raise ValueError("Formula V4 level_profiles must be an object.")
    selected_profile = level_profiles.get(series_id, {}) if series_id else {}
    if selected_profile is None:
        selected_profile = {}
    if not isinstance(selected_profile, dict):
        raise ValueError(f"Formula V4 level profile for {series_id!r} must be an object.")
    allowed_profile_keys = {
        "level_window_hours",
        "level_exclusion_hours",
        "minimum_level_samples",
        "level_admission_sigma_limit",
        "level_admission_sigma_floor_log",
        "level_winsorization_passes",
        "level_winsor_radius_floor_log",
        "selection_status",
        "selected_at_utc",
        "validation_score",
    }
    unknown_profile_keys = sorted(set(selected_profile) - allowed_profile_keys)
    if unknown_profile_keys:
        raise ValueError(
            "Formula V4 level profiles contain unsupported keys: "
            f"{unknown_profile_keys}"
        )
    cfg.update({
        key: value for key, value in selected_profile.items()
        if key in {
            "level_window_hours", "level_exclusion_hours", "minimum_level_samples",
            "level_admission_sigma_limit", "level_admission_sigma_floor_log",
            "level_winsorization_passes", "level_winsor_radius_floor_log",
        }
    })
    level_profile_source = str(selected_profile.get("selection_status") or "global_default")
    weeks = int(cfg.get("history_weeks", 6))
    radius = int(cfg.get("window_radius_slots", 3))
    minimum_reference_samples = int(cfg.get("minimum_reference_samples", 18))
    minimum_reference_weeks = int(cfg.get("minimum_reference_weeks", 4))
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
    reference_chunk_rows = int(cfg.get("reference_chunk_rows", 50_000))

    if weeks != 6 or radius != 3:
        raise ValueError("Formula V4 retains six history weeks and a +/-3-slot reference window.")
    if not 1 <= minimum_reference_samples <= weeks * (2 * radius + 1):
        raise ValueError("Formula V4 minimum_reference_samples must be between 1 and 42.")
    if not 1 <= minimum_reference_weeks <= weeks:
        raise ValueError("Formula V4 minimum_reference_weeks must be between 1 and 6.")
    if not np.isfinite(level_window_hours) or level_window_hours <= 0:
        raise ValueError("Formula V4 level_window_hours must be finite and positive.")
    if not np.isfinite(level_exclusion_hours) or level_exclusion_hours < 0:
        raise ValueError("Formula V4 level_exclusion_hours must be finite and non-negative.")
    if minimum_level_samples < 1:
        raise ValueError("Formula V4 minimum_level_samples must be positive.")
    if not np.isfinite(adaptation_scale_floor) or adaptation_scale_floor <= 0:
        raise ValueError("Formula V4 adaptation_scale_floor must be finite and positive.")
    if not np.isfinite(winsor_clip_scale) or winsor_clip_scale < 1:
        raise ValueError("Formula V4 winsor_clip_scale must be at least one.")
    if not np.isfinite(max_level_abs_log) or max_level_abs_log <= 0:
        raise ValueError("Formula V4 max_level_abs_log must be finite and positive.")
    if not np.isfinite(max_level_step_log_per_sample) or max_level_step_log_per_sample <= 0:
        raise ValueError("Formula V4 max_level_step_log_per_sample must be finite and positive.")
    if level_admission_sigma_limit is not None and (
        not np.isfinite(level_admission_sigma_limit) or level_admission_sigma_limit <= 0
    ):
        raise ValueError("Formula V4 level_admission_sigma_limit must be finite and positive.")
    if (
        not np.isfinite(level_admission_sigma_floor_log)
        or level_admission_sigma_floor_log <= 0
    ):
        raise ValueError("Formula V4 level_admission_sigma_floor_log must be finite and positive.")
    if level_winsorization_passes not in {1, 2}:
        raise ValueError("Formula V4 level_winsorization_passes must be 1 or 2.")
    if (
        not np.isfinite(level_winsor_radius_floor_log)
        or level_winsor_radius_floor_log <= 0
    ):
        raise ValueError("Formula V4 level_winsor_radius_floor_log must be finite and positive.")
    if calibration_primary_days < 28 or calibration_fallback_days <= 0:
        raise ValueError("Formula V4 calibration requires at least 28 primary days and a positive fallback window.")
    if min(calibration_min_primary_samples, calibration_min_secondary_samples,
           calibration_min_global_samples) < 1:
        raise ValueError("Formula V4 calibration minimum sample counts must be positive.")
    if calibration_min_effective_samples <= 0:
        raise ValueError("Formula V4 calibration_min_effective_samples must be positive.")
    if not np.isfinite(calibration_width_floor_log) or calibration_width_floor_log <= 0:
        raise ValueError("Formula V4 calibration_width_floor_log must be finite and positive.")
    if min(alert_warning_streak, alert_critical_streak, alert_critical_score_streak) < 1:
        raise ValueError("Formula V4 alert streaks must be positive.")
    if alert_critical_score <= 1 or seasonal_reference_sigma_limit <= 0:
        raise ValueError("Formula V4 alert score thresholds must be positive and critical score must exceed one.")
    if (
        not np.isfinite(seasonal_reference_release_sigma_limit)
        or seasonal_reference_release_sigma_limit <= 0
        or seasonal_reference_release_sigma_limit >= seasonal_reference_sigma_limit
    ):
        raise ValueError(
            "Formula V4 Seasonal Reference release threshold must be positive and below the break threshold."
        )
    if not np.isfinite(alert_s95_margin) or alert_s95_margin < 1.0:
        raise ValueError("Formula V4 alert_s95_margin must be finite and at least 1.0.")
    if seasonal_reference_min_log_deviation < 0:
        raise ValueError("Formula V4 seasonal reference minimum deviation cannot be negative.")
    if not np.isfinite(seasonal_reference_floor_log) or seasonal_reference_floor_log <= 0:
        raise ValueError("Formula V4 seasonal_reference_floor_log must be finite and positive.")
    if seasonal_reference_freeze_release_samples < 1:
        raise ValueError("Formula V4 seasonal reference freeze release samples must be positive.")

    ordered = frame.sort_values("baseline_slot_timestamp_ms").reset_index(drop=True)
    ts_raw = pd.to_numeric(ordered["baseline_slot_timestamp_ms"], errors="coerce").to_numpy(dtype=np.float64)
    y_raw = pd.to_numeric(ordered["value"], errors="coerce").to_numpy(dtype=np.float64)
    valid = np.isfinite(ts_raw) & np.isfinite(y_raw)
    ts_raw, y_raw = ts_raw[valid], y_raw[valid]
    if not y_raw.size:
        raise RuntimeError("Formula v3 has no finite observations.")
    if np.any(ts_raw <= 0) or np.any(ts_raw >= 2**63) or np.any(ts_raw != np.floor(ts_raw)):
        raise ValueError("Formula v3 requires integral millisecond timestamps.")
    timestamps = ts_raw.astype(np.int64)
    if np.any(np.diff(timestamps) <= 0):
        raise ValueError("Formula v3 requires unique, strictly increasing timestamps.")
    if np.any((timestamps % GRID_INTERVAL_MS) != 60_000):
        raise ValueError("Formula v3 requires the project's two-minute odd-minute :00 timestamp grid.")
    if np.any(y_raw < 0):
        raise ValueError("Network telemetry requires non-negative observations.")

    x = np.log1p(y_raw)
    n = len(timestamps)

    def _optional_numeric_column(name: str) -> np.ndarray:
        if name not in ordered.columns:
            return np.full(n, np.nan, dtype=np.float64)
        return pd.to_numeric(
            ordered.loc[valid, name], errors="coerce"
        ).to_numpy(dtype=np.float64)

    active_baseline_log1p = _optional_numeric_column("active_baseline_log1p")
    active_baseline_sigma_log = _optional_numeric_column("active_baseline_sigma_log")
    active_baseline_count = _optional_numeric_column("active_baseline_count")
    if "active_baseline_ready" in ordered.columns:
        active_baseline_ready = (
            ordered.loc[valid, "active_baseline_ready"]
            .map(lambda value: str(value).strip().casefold() in {"true", "1", "1.0"}).to_numpy(dtype=bool)
        )
    else:
        active_baseline_ready = np.zeros(n, dtype=bool)
    active_baseline_mask = (
        active_baseline_ready
        & np.isfinite(active_baseline_log1p)
        & (active_baseline_log1p >= 0.0)
        & np.isfinite(active_baseline_count)
        & (active_baseline_count >= 1.0)
    )
    if "active_baseline_source" in ordered.columns:
        active_baseline_source = (
            ordered.loc[valid, "active_baseline_source"]
            .fillna("").astype(str).to_numpy(dtype=object)
        )
    else:
        active_baseline_source = np.full(n, "active_core_baseline", dtype=object)

    base = np.full(n, np.nan, dtype=np.float64)
    sigma = np.full(n, np.nan, dtype=np.float64)
    reference_count = np.zeros(n, dtype=np.int16)
    reference_week_count = np.zeros(n, dtype=np.int8)

    # Build each weekly recurrence as a vectorized block. Six independent
    # recurrence blocks are computed concurrently; each uses binary search
    # against the immutable sorted timestamp array instead of Python dict
    # lookups for every timestamp × 42 reference candidates. Chunking bounds
    # peak memory and gives Stop requests a bounded checkpoint.
    reference_started = perf_counter()
    reference_chunk_rows = int(cfg.get("reference_chunk_rows", 50_000))
    if not 1_000 <= reference_chunk_rows <= 250_000:
        raise ValueError("Formula v3 reference_chunk_rows must be between 1000 and 250000.")

    def build_week_block(week: int, start: int, end: int) -> np.ndarray:
        if check_stop:
            check_stop()
        target_timestamps = timestamps[start:end]
        offsets = np.arange(-radius, radius + 1, dtype=np.int64) * GRID_INTERVAL_MS
        candidates = target_timestamps[:, None] - week * WEEK_MS + offsets[None, :]
        positions = np.searchsorted(timestamps, candidates)
        in_range = positions < n
        safe_positions = np.minimum(positions, n - 1)
        exact = in_range & (timestamps[safe_positions] == candidates)
        block = np.full(candidates.shape, np.nan, dtype=np.float64)
        block[exact] = x[safe_positions[exact]]
        return block

    requested_workers = cfg.get("reference_workers", 5)
    if isinstance(requested_workers, bool):
        raise ValueError("Formula v3 reference_workers must be an integer from 1 to 6.")
    try:
        reference_workers = int(requested_workers)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Formula v3 reference_workers must be an integer from 1 to 6.") from exc
    if str(reference_workers) != str(requested_workers).strip() or not 1 <= reference_workers <= 6:
        raise ValueError("Formula v3 reference_workers must be an integer from 1 to 6.")

    def assign_reference_chunk(start: int, end: int, executor=None) -> None:
        if check_stop:
            check_stop()
        if executor is None:
            weekly_blocks = [
                build_week_block(week, start, end)
                for week in range(1, weeks + 1)
            ]
        else:
            weekly_blocks = list(executor.map(
                lambda week: build_week_block(week, start, end),
                range(1, weeks + 1),
            ))
        reference_matrix = np.concatenate(weekly_blocks, axis=1)
        week_counts = np.column_stack([
            np.isfinite(block).any(axis=1) for block in weekly_blocks
        ]).sum(axis=1).astype(np.int8)
        reference_week_count[start:end] = week_counts
        chunk_has_reference = np.isfinite(reference_matrix).any(axis=1)
        if not np.any(chunk_has_reference):
            return
        available = reference_matrix[chunk_has_reference]
        centers = np.nanmedian(available, axis=1)
        deviations = np.abs(available - centers[:, None])
        mads = np.nanmedian(deviations, axis=1)
        base_chunk = base[start:end]
        sigma_chunk = sigma[start:end]
        count_chunk = reference_count[start:end]
        base_chunk[chunk_has_reference] = centers
        sigma_chunk[chunk_has_reference] = 1.4826 * mads
        count_chunk[chunk_has_reference] = np.isfinite(available).sum(axis=1).astype(np.int16)

    if reference_workers == 1:
        for chunk_start in range(0, n, reference_chunk_rows):
            chunk_end = min(n, chunk_start + reference_chunk_rows)
            assign_reference_chunk(chunk_start, chunk_end)
    else:
        with ThreadPoolExecutor(
            max_workers=min(reference_workers, weeks),
            thread_name_prefix="formula-v3-reference",
        ) as executor:
            for chunk_start in range(0, n, reference_chunk_rows):
                chunk_end = min(n, chunk_start + reference_chunk_rows)
                assign_reference_chunk(chunk_start, chunk_end, executor)
    reference_compute_seconds = perf_counter() - reference_started

    # A validated Core Baseline active pointer is the preferred seasonal
    # center. The six-week causal reference remains the fallback for slots
    # without an active READY Core row. Core values are stored in raw units;
    # the live Formula V4 model works in log1p space.
    if np.any(active_baseline_mask):
        base[active_baseline_mask] = active_baseline_log1p[active_baseline_mask]
        active_sigma_valid = (
            active_baseline_mask & np.isfinite(active_baseline_sigma_log)
        )
        sigma[active_baseline_mask] = adaptation_scale_floor
        sigma[active_sigma_valid] = np.maximum(
            active_baseline_sigma_log[active_sigma_valid],
            adaptation_scale_floor,
        )

    seasonal_base_source = np.full(
        n, "six_week_formula_reference", dtype=object
    )
    active_source_labels = np.where(
        active_baseline_source != "",
        active_baseline_source,
        "active_core_baseline",
    )
    seasonal_base_source[active_baseline_mask] = active_source_labels[active_baseline_mask]

    residual = x - base
    valid_reference_support = (reference_count > 0) | active_baseline_mask
    valid_residual = (
        np.isfinite(residual) & np.isfinite(sigma) & valid_reference_support
    )
    qualified_reference = (
        active_baseline_mask
        | (
            (reference_count >= minimum_reference_samples)
            & (reference_week_count >= minimum_reference_weeks)
        )
    )
    utc_index = pd.to_datetime(timestamps, unit="ms", utc=True)

    # Reference Sigma describes dispersion among the six-week seasonal
    # references; it does not size prediction bands. A Seasonal Reference
    # break is independent evidence and must never freeze adaptive Level or
    # calibration learning. Otherwise a persistent legitimate level change
    # can lock the model into Base-only Expected indefinitely.
    reference_sigma = sigma.copy()
    seasonal_reference_score = np.full(n, np.nan, dtype=np.float64)
    seasonal_reference_break = np.zeros(n, dtype=bool)
    # Retain these state fields for checkpoint/artifact compatibility. New
    # points always keep Freeze disabled; robust Level and calibration gates
    # below provide the independent protection against isolated outliers.
    seasonal_reference_freeze_active = np.zeros(n, dtype=bool)
    seasonal_reference_freeze_release_count = np.zeros(n, dtype=np.int16)

    level_admission_sigma = (
        np.maximum(reference_sigma, level_admission_sigma_floor_log)
        if level_admission_sigma_limit is not None else None
    )
    level_admission_mask = (
        valid_residual & qualified_reference & ~seasonal_reference_freeze_active
    )
    if level_admission_sigma_limit is not None:
        level_admission_mask &= (
            np.isfinite(level_admission_sigma)
            & (np.abs(residual) < level_admission_sigma_limit * level_admission_sigma)
        )
    shifted_index = utc_index + pd.Timedelta(hours=level_exclusion_hours)
    query_index = shifted_index.union(utc_index).sort_values()
    residual_source = pd.Series(
        np.where(level_admission_mask, residual, np.nan),
        index=shifted_index,
    ).reindex(query_index)

    def _rolling_median(source: pd.Series, window: str) -> np.ndarray:
        return source.rolling(window, min_periods=1, closed="both").median().reindex(
            utc_index
        ).to_numpy(dtype=np.float64)

    # Estimate scale after removing the local rolling-median trend. This avoids
    # treating a normal traffic/session ramp as white noise.
    local_trend = residual_source.rolling(
        "1h", min_periods=1, closed="both"
    ).median()
    detrended = residual_source - local_trend
    adaptation_scale = (
        1.4826
        * detrended.abs().rolling(
            "6h", min_periods=15, closed="both"
        ).median().reindex(utc_index).to_numpy(dtype=np.float64)
    )
    adaptation_scale = np.where(
        np.isfinite(adaptation_scale),
        np.maximum(adaptation_scale, adaptation_scale_floor),
        adaptation_scale_floor,
    )

    # Short-horizon volatility estimate: 30 prior two-minute observations
    # (one hour), evaluated at each timestamp using only residuals that have
    # passed the configured exclusion delay. It is later normalized against
    # the same Tehran half-hour bin over the strictly prior 14 days.
    short_volatility_scale_series = (
        1.4826 * detrended.abs().rolling(
            "1h", min_periods=15, closed="both"
        ).median()
    )
    short_volatility_scale = short_volatility_scale_series.reindex(
        utc_index
    ).to_numpy(dtype=np.float64)
    short_volatility_scale = np.where(
        np.isfinite(short_volatility_scale),
        np.maximum(short_volatility_scale, adaptation_scale_floor),
        np.nan,
    )

    # Compare a seasonal displacement with both the reference dispersion and
    # recent detrended operating variability. This avoids treating ordinary
    # short-term volatility as a structural break while preserving sensitivity
    # to a sustained shift when the local process is otherwise quiet.
    seasonal_scale = np.maximum(
        np.where(np.isfinite(reference_sigma), reference_sigma, 0.0),
        seasonal_reference_floor_log,
    )
    relative_reference_score = np.divide(
        np.abs(residual), seasonal_scale,
        out=np.full(n, np.nan, dtype=np.float64),
        where=np.isfinite(residual) & np.isfinite(seasonal_scale) & (seasonal_scale > 0),
    )
    # Preserve sensitivity to large structural shifts even when a relatively
    # wide active/reference Sigma would otherwise dilute the score. The 0.18
    # log threshold is approximately a 20% multiplicative displacement.
    severe_shift_score = (
        np.abs(residual) * seasonal_reference_sigma_limit / 0.18
    )
    seasonal_reference_score = np.maximum(
        relative_reference_score, severe_shift_score
    )
    seasonal_reference_score[~np.isfinite(residual)] = np.nan
    seasonal_reference_break = (
        qualified_reference
        & (seasonal_reference_score >= seasonal_reference_sigma_limit)
        & (np.abs(residual) >= seasonal_reference_min_log_deviation)
    )

    # V4's default path uses causal Winsorization without a hard ReferenceSigma
    # rejection. A series may opt into V3.1-compatible admission gates against
    # both Seasonal Base and the causal prior Level, independently of pass count.
    prior_level = _rolling_median(
        residual_source, f"{level_window_hours:g}h"
    )
    centered_level_admission_mask = level_admission_mask & np.isfinite(prior_level)
    if level_admission_sigma_limit is not None:
        centered_level_admission_mask &= (
            np.abs(residual - prior_level)
            < level_admission_sigma_limit * level_admission_sigma
        )
    winsor_radius = np.maximum(
        level_winsor_radius_floor_log,
        winsor_clip_scale * adaptation_scale,
    )
    first_winsorized = np.where(
        centered_level_admission_mask,
        np.clip(residual, prior_level - winsor_radius, prior_level + winsor_radius),
        np.nan,
    )
    if level_winsorization_passes == 1:
        # Sessions uses one causal clipping pass around Prior Level, followed
        # directly by the final robust Level median. No second rolling median
        # is placed between two successive clipping operations.
        preliminary_level = np.full(n, np.nan, dtype=np.float64)
        clean_residual = first_winsorized.copy()
    else:
        first_winsor_source = pd.Series(
            first_winsorized, index=shifted_index
        ).reindex(query_index)
        preliminary_level = _rolling_median(
            first_winsor_source, f"{level_window_hours:g}h"
        )
        second_winsorized = np.where(
            centered_level_admission_mask & np.isfinite(preliminary_level),
            np.clip(
                residual,
                preliminary_level - winsor_radius,
                preliminary_level + winsor_radius,
            ),
            np.nan,
        )
        clean_residual = second_winsorized
    level_source = pd.Series(
        clean_residual, index=shifted_index
    ).reindex(query_index)
    level_count_source = pd.Series(
        np.isfinite(clean_residual).astype(np.int32), index=shifted_index
    ).reindex(query_index)
    level_started = perf_counter()

    level_candidate = _rolling_median(
        level_source, f"{level_window_hours:g}h"
    )
    # Causal 84-day p99 cap of previously observed Level candidates. A hard
    # configured ceiling remains in force; when history is not yet sufficient,
    # the hard ceiling is used until the rolling evidence becomes available.
    level_candidate_abs = pd.Series(
        np.where(
            seasonal_reference_freeze_active,
            np.nan,
            np.abs(level_candidate),
        ),
        index=utc_index,
    )
    historical_level_cap = level_candidate_abs.rolling(
        "84D", min_periods=minimum_level_samples, closed="left"
    ).quantile(0.99).to_numpy(dtype=np.float64)
    level_absolute_cap = np.where(
        np.isfinite(historical_level_cap),
        np.minimum(
            max_level_abs_log,
            np.maximum(adaptation_scale_floor, historical_level_cap),
        ),
        max_level_abs_log,
    )
    # This is the live rolling support count at each timestamp. Do not carry
    # an older qualified count forward: after a long gap, a single resumed
    # sample must not inherit the pre-gap sample count.
    level_count = (
        level_count_source.rolling(
            f"{level_window_hours:g}h", min_periods=1, closed="both"
        ).sum().reindex(utc_index).fillna(0).to_numpy(dtype=np.int32)
    )

    # Bound both total correction and per-sample movement. Level is frozen when
    # the *current* window does not contain enough qualified samples; that
    # preserves the last estimate without pretending its evidence is fresh.
    level = np.full(n, np.nan, dtype=np.float64)
    level_rate_limited = np.zeros(n, dtype=bool)
    last_level_update_timestamp_ms = np.full(n, np.nan, dtype=np.float64)
    level_staleness_ms = np.full(n, np.nan, dtype=np.float64)
    previous_level = np.nan
    previous_level_update_timestamp_ms = np.nan
    clipped_level_count = 0
    level_staleness_limit_ms = int(
        max(level_window_hours, 1.0 / 6.0) * 3_600_000
    )
    for index, candidate in enumerate(level_candidate):
        enough_current_samples = int(level_count[index]) >= minimum_level_samples
        if (
            seasonal_reference_freeze_active[index]
            or not np.isfinite(candidate)
            or not enough_current_samples
        ):
            level[index] = previous_level
            if np.isfinite(previous_level_update_timestamp_ms):
                last_level_update_timestamp_ms[index] = previous_level_update_timestamp_ms
                level_staleness_ms[index] = max(
                    0.0,
                    float(timestamps[index]) - previous_level_update_timestamp_ms,
                )
            continue
        absolute_limit = float(level_absolute_cap[index])
        bounded = float(np.clip(candidate, -absolute_limit, absolute_limit))
        if np.isfinite(previous_level):
            delta = bounded - previous_level
            limited_delta = float(np.clip(
                delta,
                -max_level_step_log_per_sample,
                max_level_step_log_per_sample,
            ))
            if abs(limited_delta - delta) > 1e-12:
                clipped_level_count += 1
                level_rate_limited[index] = True
            bounded = previous_level + limited_delta
        level[index] = bounded
        previous_level = bounded
        previous_level_update_timestamp_ms = float(timestamps[index])
        last_level_update_timestamp_ms[index] = previous_level_update_timestamp_ms
        level_staleness_ms[index] = 0.0
    level_compute_seconds = perf_counter() - level_started

    level_is_fresh = (
        np.isfinite(level)
        & (level_count >= minimum_level_samples)
        & np.isfinite(level_staleness_ms)
        & (level_staleness_ms <= level_staleness_limit_ms)
    )
    # Keep the last estimate in "level" for auditability, but do not apply
    # an expired/frozen estimate to a new forecast. With stale support the
    # provisional Expected is the seasonal Base (zero adaptive correction).
    level_applied = np.where(level_is_fresh, level, 0.0)
    expected_log1p = np.maximum(0.0, base + level_applied)
    with np.errstate(over="ignore", invalid="ignore"):
        expected_raw = np.expm1(expected_log1p)
    forecast_error = x - expected_log1p
    forecast_error_valid = (
        np.isfinite(forecast_error)
        & qualified_reference
        & level_is_fresh
    )

    # This project is synchronizing real telemetry, not filtering trades.
    # Every finite, past-only forecast error with a valid seasonal reference
    # and fresh Level contributes to empirical calibration. Extreme values are
    # retained in the sample and naturally influence only the empirical tails;
    # no extra residual-sigma rule silently drops observed measurements.
    calibration_limit = np.maximum(
        0.08, winsor_clip_scale * adaptation_scale
    )
    calibration_inlier = forecast_error_valid.copy()
    calibration_retained_tail = (
        calibration_inlier & (np.abs(forecast_error) > calibration_limit)
    )
    calibration_errors = np.where(
        calibration_inlier, forecast_error, np.nan
    )

    # Calendar buckets follow the project's explicit Tehran timezone contract;
    # UTC remains the clock for causal elapsed-time rolling windows.
    tehran_index = utc_index.tz_convert("Asia/Tehran")
    minute_of_day = (
        tehran_index.hour.to_numpy(dtype=np.int16) * 60
        + tehran_index.minute.to_numpy(dtype=np.int16)
    )
    half_hour_bin = (minute_of_day // 30).astype(np.int16)
    weekday = tehran_index.day_of_week.to_numpy(dtype=np.int8)
    # Widen before multiplication: int8 overflows for weekdays 3..6 and
    # aliases distinct weekday/half-hour buckets, corrupting calibration pools.
    primary_bucket = weekday.astype(np.int16) * 48 + half_hour_bin
    secondary_bucket = half_hour_bin

    # Local volatility baseline: same Tehran half-hour bin, strictly prior
    # 14-day median of the one-hour robust scale. A minimum of 30 historical
    # scale observations is required; until then the multiplier remains 1.
    band_volatility_reference_scale = np.full(n, np.nan, dtype=np.float64)
    volatility_low = np.full(n, np.nan)
    volatility_high = np.full(n, np.nan)
    for bucket in np.unique(secondary_bucket):
        indexes = np.flatnonzero(secondary_bucket == bucket)
        scale_series = pd.Series(
            short_volatility_scale[indexes], index=utc_index[indexes]
        )
        rolling = scale_series.rolling("14D", min_periods=30, closed="left")
        band_volatility_reference_scale[indexes] = rolling.median().to_numpy()
        volatility_low[indexes] = rolling.quantile(.05).to_numpy()
        volatility_high[indexes] = rolling.quantile(.95).to_numpy()
    band_volatility_multiplier = adaptive_multiplier(
        short_volatility_scale, band_volatility_reference_scale,
        volatility_low, volatility_high, adaptation_scale_floor, volatility_cap)

    calibration_started = perf_counter()

    def grouped_rolling_count(
        mask: np.ndarray, buckets: np.ndarray, window: str
    ) -> np.ndarray:
        output = np.zeros(n, dtype=np.float64)
        numeric = mask.astype(np.float64)
        for bucket in np.unique(buckets):
            indexes = np.flatnonzero(buckets == bucket)
            sample = pd.Series(numeric[indexes], index=utc_index[indexes])
            output[indexes] = sample.rolling(
                window, min_periods=1, closed="left"
            ).sum().fillna(0).to_numpy(dtype=np.float64)
        return output

    primary_window = f"{calibration_primary_days:g}D"
    secondary_window = f"{calibration_fallback_days:g}D"
    quantiles = {
        "q025": 0.025,
        "q10": 0.10,
        "q25": 0.25,
        "q75": 0.75,
        "q90": 0.90,
        "q975": 0.975,
    }
    primary_count = grouped_rolling_count(
        calibration_inlier, primary_bucket, primary_window
    )
    secondary_count = grouped_rolling_count(
        calibration_inlier, secondary_bucket, secondary_window
    )
    global_count = pd.Series(
        calibration_inlier.astype(np.int32), index=utc_index
    ).rolling(
        secondary_window, min_periods=1, closed="left"
    ).sum().fillna(0).to_numpy(dtype=np.float64)

    # Conservative block-based effective sample size: weekly blocks for the
    # seasonal tier, daily blocks for the local tier, and 30-minute blocks globally.
    primary_ess = np.minimum(primary_count, calibration_primary_days / 7.0)
    secondary_ess = np.minimum(secondary_count, calibration_fallback_days)
    global_ess = global_count / 15.0
    primary_ok = primary_count >= calibration_min_primary_samples
    secondary_ok = secondary_count >= calibration_min_secondary_samples
    global_ok = global_count >= calibration_min_global_samples

    primary_weight = np.where(
        primary_ok, primary_ess / (primary_ess + 8.0), 0.0
    )
    secondary_weight = np.where(
        secondary_ok, secondary_ess / (secondary_ess + 14.0), 0.0
    )
    global_weight = np.where(
        global_ok, global_ess / (global_ess + 80.0), 0.0
    )
    total_weight = primary_weight + secondary_weight + global_weight
    primary_weight = np.divide(
        primary_weight, total_weight,
        out=np.zeros(n, dtype=np.float64), where=total_weight > 0,
    )
    secondary_weight = np.divide(
        secondary_weight, total_weight,
        out=np.zeros(n, dtype=np.float64), where=total_weight > 0,
    )
    global_weight = np.divide(
        global_weight, total_weight,
        out=np.zeros(n, dtype=np.float64), where=total_weight > 0,
    )

    # Build a pooled weighted empirical distribution, rather than averaging
    # tier quantile values (which can erase opposing tails). Every active tier
    # contributes its normalized hierarchical mass; samples within that tier
    # share the tier's mass equally. The large global tier is deterministically
    # and evenly thinned to a bounded 512-point temporal sample for runtime.
    calibrated_quantiles: dict[str, np.ndarray] = {
        name: np.full(n, np.nan, dtype=np.float64) for name in quantiles
    }
    global_sample_limit = 512
    primary_history: dict[int, Any] = {}
    secondary_history: dict[int, Any] = {}
    global_history_timestamps: list[int] = []
    global_history_errors: list[float] = []
    global_history_head = 0
    primary_window_ms = int(calibration_primary_days * DAY_MS)
    secondary_window_ms = int(calibration_fallback_days * DAY_MS)

    from collections import deque

    for index in range(n):
        timestamp = int(timestamps[index])
        primary_cutoff = timestamp - primary_window_ms
        secondary_cutoff = timestamp - secondary_window_ms

        while (
            global_history_head < len(global_history_timestamps)
            and global_history_timestamps[global_history_head] < secondary_cutoff
        ):
            global_history_head += 1

        primary_bucket_id = int(primary_bucket[index])
        secondary_bucket_id = int(secondary_bucket[index])
        primary_values_history = primary_history.setdefault(
            primary_bucket_id, deque()
        )
        secondary_values_history = secondary_history.setdefault(
            secondary_bucket_id, deque()
        )
        while (
            primary_values_history
            and primary_values_history[0][0] < primary_cutoff
        ):
            primary_values_history.popleft()
        while (
            secondary_values_history
            and secondary_values_history[0][0] < secondary_cutoff
        ):
            secondary_values_history.popleft()

        # A live dashboard normally needs calibrated bands only for its
        # visible window. The preceding fallback-calibration horizon is still
        # evaluated in full so current 14-day coverage diagnostics remain
        # exact. Avoid sorting/allocating the three empirical tiers for the
        # older warm-up rows; their errors are still appended below and remain
        # available to every later causal quantile calculation.
        emit_quantiles = (
            calibration_output_start_ms is None
            or timestamp >= calibration_output_start_ms
        )
        if emit_quantiles:
            pool_values: list[np.ndarray] = []
            pool_weights: list[np.ndarray] = []

            if primary_weight[index] > 0 and primary_values_history:
                values_tier = np.fromiter(
                    (item[1] for item in primary_values_history),
                    dtype=np.float64,
                )
                pool_values.append(values_tier)
                pool_weights.append(np.full(
                    len(values_tier),
                    float(primary_weight[index]) / len(values_tier),
                    dtype=np.float64,
                ))

            if secondary_weight[index] > 0 and secondary_values_history:
                values_tier = np.fromiter(
                    (item[1] for item in secondary_values_history),
                    dtype=np.float64,
                )
                pool_values.append(values_tier)
                pool_weights.append(np.full(
                    len(values_tier),
                    float(secondary_weight[index]) / len(values_tier),
                    dtype=np.float64,
                ))

            global_available = len(global_history_timestamps) - global_history_head
            if global_weight[index] > 0 and global_available > 0:
                if global_available <= global_sample_limit:
                    selected_positions = range(
                        global_history_head, len(global_history_errors)
                    )
                else:
                    selected_positions = np.linspace(
                        global_history_head,
                        len(global_history_errors) - 1,
                        global_sample_limit,
                        dtype=np.int64,
                    )
                values_tier = np.fromiter(
                    (global_history_errors[position] for position in selected_positions),
                    dtype=np.float64,
                )
                if values_tier.size:
                    pool_values.append(values_tier)
                    pool_weights.append(np.full(
                        len(values_tier),
                        float(global_weight[index]) / len(values_tier),
                        dtype=np.float64,
                    ))

            if pool_values:
                pooled_values = np.concatenate(pool_values)
                pooled_weights = np.concatenate(pool_weights)
                pooled = _weighted_empirical_quantiles(
                    pooled_values, pooled_weights, quantiles
                )
                for name, value in pooled.items():
                    calibrated_quantiles[name][index] = value

        # Closed-left semantics: add the current calibration error only after
        # evaluating this timestamp, so it can never calibrate its own band.
        if calibration_inlier[index]:
            error_value = float(forecast_error[index])
            global_history_timestamps.append(timestamp)
            global_history_errors.append(error_value)
            primary_values_history.append((timestamp, error_value))
            secondary_values_history.append((timestamp, error_value))

        # Bound retained global history memory while preserving the active tail.
        if global_history_head >= 4096:
            del global_history_timestamps[:global_history_head]
            del global_history_errors[:global_history_head]
            global_history_head = 0

    calibrated_quantiles_available = np.isfinite(
        calibrated_quantiles["q025"]
    )
    total_weight = np.where(
        calibrated_quantiles_available, total_weight, 0.0
    )

    # Adapt all empirical interval tails to recent local volatility. The
    # multiplier is causal, time-of-day matched, bounded, and shared by the
    # 50/80/95 intervals so interval ordering and S95 parity remain exact.
    for quantile_name in quantiles:
        calibrated_quantiles[quantile_name] = (
            calibrated_quantiles[quantile_name] * band_volatility_multiplier
        )

    # A small independent log-space width floor prevents zero-width intervals
    # on flat/quantized series. It is not derived from ReferenceSigma.
    calibration_width_floor_log = float(calibration_width_floor_log)
    calibrated_quantiles["q025"] = np.minimum(
        calibrated_quantiles["q025"], -calibration_width_floor_log
    )
    calibrated_quantiles["q10"] = np.minimum(
        calibrated_quantiles["q10"], -0.65 * calibration_width_floor_log
    )
    calibrated_quantiles["q25"] = np.minimum(
        calibrated_quantiles["q25"], -0.25 * calibration_width_floor_log
    )
    calibrated_quantiles["q75"] = np.maximum(
        calibrated_quantiles["q75"], 0.25 * calibration_width_floor_log
    )
    calibrated_quantiles["q90"] = np.maximum(
        calibrated_quantiles["q90"], 0.65 * calibration_width_floor_log
    )
    calibrated_quantiles["q975"] = np.maximum(
        calibrated_quantiles["q975"], calibration_width_floor_log
    )

    calibration_effective_n = (
        primary_weight * primary_ess
        + secondary_weight * secondary_ess
        + global_weight * global_ess
    )
    calibration_sample_count = global_count.astype(np.int32)
    calibration_source = np.full(n, "unavailable", dtype=object)
    calibration_source[global_ok] = "global_14d"
    calibration_source[secondary_ok] = "time_of_day_14d"
    calibration_source[primary_ok] = "weekday_time_56d"
    active_tiers = (
        (primary_weight > 0).astype(np.int8)
        + (secondary_weight > 0).astype(np.int8)
        + (global_weight > 0).astype(np.int8)
    )
    calibration_source[active_tiers > 1] = "hierarchical_blend"
    calibration_compute_seconds = perf_counter() - calibration_started

    lower_log50 = expected_log1p + calibrated_quantiles["q25"]
    upper_log50 = expected_log1p + calibrated_quantiles["q75"]
    lower_log80 = expected_log1p + calibrated_quantiles["q10"]
    upper_log80 = expected_log1p + calibrated_quantiles["q90"]
    lower_log95 = expected_log1p + calibrated_quantiles["q025"]
    upper_log95 = expected_log1p + calibrated_quantiles["q975"]
    with np.errstate(over="ignore", invalid="ignore"):
        lower50 = np.maximum(0.0, np.expm1(lower_log50))
        upper50 = np.expm1(upper_log50)
        lower80 = np.maximum(0.0, np.expm1(lower_log80))
        upper80 = np.expm1(upper_log80)
        lower95 = np.maximum(0.0, np.expm1(lower_log95))
        upper95 = np.expm1(upper_log95)

    finite_bands = (
        np.isfinite(lower50) & np.isfinite(upper50)
        & np.isfinite(lower80) & np.isfinite(upper80)
        & np.isfinite(lower95) & np.isfinite(upper95)
        & (lower50 <= upper50) & (lower80 <= upper80)
        & (lower95 <= upper95)
    )
    has_reference = (
        np.isfinite(base)
        & (
            active_baseline_mask
            | (
                (reference_count >= minimum_reference_samples)
                & (reference_week_count >= minimum_reference_weeks)
            )
        )
    )
    has_level = has_reference & level_is_fresh
    calibrated = (
        has_level & finite_bands & (total_weight > 0)
        & (calibration_effective_n >= calibration_min_effective_samples)
    )

    # Signed Normalized 95% Band Score, using the applicable asymmetric side.
    positive_width = np.abs(calibrated_quantiles["q975"])
    negative_width = np.abs(calibrated_quantiles["q025"])
    positive_score = np.divide(
        forecast_error, positive_width,
        out=np.full(n, np.nan, dtype=np.float64),
        where=np.isfinite(positive_width) & (positive_width > 1e-9),
    )
    negative_score = np.divide(
        forecast_error, negative_width,
        out=np.full(n, np.nan, dtype=np.float64),
        where=np.isfinite(negative_width) & (negative_width > 1e-9),
    )
    s95 = np.where(forecast_error >= 0, positive_score, negative_score)
    outside_95 = calibrated & (
        (forecast_error < calibrated_quantiles["q025"])
        | (forecast_error > calibrated_quantiles["q975"])
    )
    # Keep the statistical band decision and reported S95 untouched. A small
    # operational margin prevents a 1-2% boundary miss from creating a delayed
    # persistence alert; independent Seasonal Reference breaks remain evidence.
    alert_outside_95 = outside_95 & (
        np.isfinite(s95) & (np.abs(s95) >= alert_s95_margin)
    )
    anomaly_evidence = alert_outside_95 | seasonal_reference_break
    anomaly_status = np.full(n, "NONE", dtype=object)
    anomaly_direction = np.full(n, "NONE", dtype=object)
    critical_score_streak_values = np.zeros(n, dtype=np.int16)
    excursion_count = np.zeros(n, dtype=np.int16)
    excursion_duration_ms = np.zeros(n, dtype=np.int64)
    warning_start_ms = np.zeros(n, dtype=np.int64)
    current_streak = 0
    current_start_ms = 0
    current_direction = "NONE"
    critical_score_streak = 0
    previous_timestamp = None
    for index, timestamp in enumerate(timestamps):
        if previous_timestamp is not None and (
            timestamp - previous_timestamp > GRID_INTERVAL_MS * 1.5
        ):
            current_streak = 0
            critical_score_streak = 0
            current_start_ms = 0
            current_direction = "NONE"
        previous_timestamp = int(timestamp)
        if not anomaly_evidence[index]:
            current_streak = 0
            critical_score_streak = 0
            current_start_ms = 0
            current_direction = "NONE"
            continue
        direction_signal = (
            forecast_error[index]
            if alert_outside_95[index] and np.isfinite(forecast_error[index])
            else residual[index]
        )
        point_direction = "UP" if direction_signal >= 0 else "DOWN"
        if current_streak > 0 and point_direction != current_direction:
            # A direction reversal is a new excursion, not a continuation of
            # the previous warning/critical persistence streak.
            current_streak = 0
            critical_score_streak = 0
            current_start_ms = 0
            current_direction = "NONE"
        if current_streak == 0:
            current_start_ms = int(timestamp)
            current_direction = point_direction
        current_streak += 1
        score_value = s95[index] if alert_outside_95[index] else float("nan")
        if np.isfinite(score_value) and abs(float(score_value)) > alert_critical_score:
            critical_score_streak += 1
        else:
            critical_score_streak = 0
        excursion_count[index] = min(current_streak, np.iinfo(np.int16).max)
        excursion_duration_ms[index] = max(0, int(timestamp) - current_start_ms)
        warning_start_ms[index] = current_start_ms
        anomaly_direction[index] = current_direction
        critical_score_streak_values[index] = min(
            critical_score_streak, np.iinfo(np.int16).max
        )
        if (
            critical_score_streak >= alert_critical_score_streak
            or current_streak >= alert_critical_streak
        ):
            anomaly_status[index] = "CRITICAL"
        elif current_streak >= alert_warning_streak:
            anomaly_status[index] = "WARNING"

    # Feed-integrity signals stay separate from value anomaly severity.
    # A missing interval is not a zero; a one-hour exact flatline is explicitly
    # visible and reduces confidence without being misreported as a traffic drop.
    data_quality_status = np.full(n, "OK", dtype=object)
    timestamp_gap_ms = np.zeros(n, dtype=np.int64)
    flatline_duration_ms = np.zeros(n, dtype=np.int64)
    flatline_start_ms = int(timestamps[0]) if n else 0
    flatline_transitions = 0
    flatline_start_ms_values = np.full(n, flatline_start_ms, dtype=np.int64)
    flatline_transition_values = np.zeros(n, dtype=np.int32)
    for index in range(1, n):
        elapsed = int(timestamps[index] - timestamps[index - 1])
        if elapsed > int(GRID_INTERVAL_MS * 1.5):
            data_quality_status[index] = "DATA_GAP"
            timestamp_gap_ms[index] = elapsed - GRID_INTERVAL_MS
            flatline_transitions = 0
            flatline_start_ms = int(timestamps[index])
            flatline_start_ms_values[index] = flatline_start_ms
            flatline_transition_values[index] = flatline_transitions
            continue
        if y_raw[index] == y_raw[index - 1]:
            if flatline_transitions == 0:
                flatline_start_ms = int(timestamps[index - 1])
            flatline_transitions += 1
            duration = int(timestamps[index]) - flatline_start_ms
            flatline_duration_ms[index] = max(0, duration)
            if duration >= 60 * 60 * 1000:
                data_quality_status[index] = "FLATLINE"
        else:
            flatline_transitions = 0
            flatline_start_ms = int(timestamps[index])
        flatline_start_ms_values[index] = flatline_start_ms
        flatline_transition_values[index] = flatline_transitions

    observed_6h = pd.Series(
        np.ones(n, dtype=np.float64), index=utc_index
    ).rolling(
        "6h", min_periods=1, closed="both"
    ).sum().to_numpy(dtype=np.float64)
    data_quality_score = np.minimum(1.0, observed_6h / 180.0) * np.minimum(
        1.0, reference_count.astype(np.float64) / 42.0
    )
    data_quality_score *= np.where(
        data_quality_status == "OK", 1.0,
        np.where(data_quality_status == "DATA_GAP", 0.65, 0.40),
    )
    # Score empirical 95% coverage using only completed points strictly before
    # the current timestamp. A point must never grade the band that judged it.
    calibration_evaluated = calibrated.astype(np.float64)
    calibration_hit = (calibrated & ~outside_95).astype(np.float64)
    calibration_evaluated_14d = pd.Series(
        calibration_evaluated, index=utc_index
    ).rolling("14D", min_periods=1, closed="left").sum().to_numpy(dtype=np.float64)
    calibration_hits_14d = pd.Series(
        calibration_hit, index=utc_index
    ).rolling("14D", min_periods=1, closed="left").sum().to_numpy(dtype=np.float64)
    calibration_coverage95_14d = np.divide(
        calibration_hits_14d,
        calibration_evaluated_14d,
        out=np.full(n, np.nan, dtype=np.float64),
        where=calibration_evaluated_14d >= 30,
    )
    calibration_coverage_quality = np.where(
        np.isfinite(calibration_coverage95_14d),
        np.clip(1.0 - np.abs(calibration_coverage95_14d - 0.95) / 0.20, 0.0, 1.0),
        0.0,
    )
    calibration_quality_score = (
        np.minimum(1.0, calibration_effective_n / 60.0)
        * calibration_coverage_quality
    )
    # Band width and expected value must be measured in the same raw units.
    # A one-unit floor keeps the ratio finite near zero without mixing log space.
    width95_relative = np.divide(
        upper95 - lower95,
        np.maximum(expected_raw, 1.0),
        out=np.full(n, np.nan, dtype=np.float64),
        where=(
            np.isfinite(upper95)
            & np.isfinite(lower95)
            & np.isfinite(expected_raw)
        ),
    )
    band_efficiency_score = np.where(
        np.isfinite(width95_relative),
        1.0 / (1.0 + np.maximum(width95_relative, 0.0)),
        0.0,
    )
    level_step = np.abs(np.diff(level, prepend=np.nan))
    level_step_ratio = np.divide(
        level_step, max_level_step_log_per_sample,
        out=np.zeros(n, dtype=np.float64),
        where=np.isfinite(level_step),
    )
    # Use a causal, time-local rate-limit share instead of a whole-series
    # clipped count, which would leak future model behaviour into past points.
    level_rate_limited_fraction_24h = pd.Series(
        level_rate_limited.astype(np.float64), index=utc_index
    ).rolling("24h", min_periods=1, closed="both").mean().to_numpy(dtype=np.float64)
    model_stability_score = np.clip(
        1.0 - np.minimum(
            1.0,
            np.nan_to_num(level_step_ratio, nan=0.0) * 0.15
            + level_rate_limited_fraction_24h * 0.35,
        ),
        0.0, 1.0,
    )
    confidence_score = (
        0.25 * data_quality_score
        + 0.35 * calibration_quality_score
        + 0.15 * band_efficiency_score
        + 0.25 * model_stability_score
    )
    confidence = np.full(n, "LOW", dtype=object)
    confidence[(confidence_score >= 0.60) & calibrated] = "MEDIUM"
    confidence[
        (confidence_score >= 0.80)
        & calibrated
        & (calibration_effective_n >= 60)
        & (calibration_evaluated_14d >= 30)
        & (calibration_coverage95_14d >= 0.90)
        & (calibration_coverage95_14d <= 0.99)
        & (data_quality_score >= 0.95)
        & (model_stability_score >= 0.75)
    ] = "HIGH"

    status = np.full(n, "INSUFFICIENT_REFERENCE", dtype=object)
    status[has_reference] = "INSUFFICIENT_LEVEL"
    status[has_level] = "CALIBRATION_WARMUP"
    status[calibrated] = "READY"

    # Calendar keys carried explicitly in the artifact so every row is directly
    # addressable by (series, weekday_index, slot_index) and the
    # weekday/seasonal separation (Friday 09:30 vs Saturday 09:30) is verifiable
    # downstream without reconstructing local time.
    tehran_for_keys = utc_index.tz_convert("Asia/Tehran")
    py_weekday = tehran_for_keys.day_of_week.to_numpy(dtype=np.int64)
    weekday_index = np.take(_WEEKDAY_INDEX_BY_PYTHON, py_weekday).astype(np.int64)
    _hour = tehran_for_keys.hour.to_numpy(dtype=np.int64)
    _minute = tehran_for_keys.minute.to_numpy(dtype=np.int64)
    slot_index = ((_hour * 60 + _minute - 1) // 2).astype(np.int64)

    result = pd.DataFrame({
        "series_id": str(ordered["series_id"].iloc[0]) if "series_id" in ordered.columns else "",
        "timestamp_ms": timestamps,
        "weekday_index": weekday_index,
        "slot_index": slot_index,
        "value_raw": y_raw,
        "active_baseline_log1p": active_baseline_log1p,
        "active_baseline_sigma_log": active_baseline_sigma_log,
        "active_baseline_count": active_baseline_count,
        "active_baseline_ready": active_baseline_mask,
        "value_log1p": x,
        "base": base,
        "reference_count": reference_count,
        "reference_week_count": reference_week_count,
        "reference_sigma": reference_sigma,
        "sigma": reference_sigma,
        "adaptation_scale": adaptation_scale,
        "short_volatility_scale": short_volatility_scale,
        "band_volatility_reference_scale": band_volatility_reference_scale,
        "band_volatility_multiplier": band_volatility_multiplier,
        "local_trend": local_trend.reindex(shifted_index).to_numpy(dtype=np.float64),
        "detrended_residual": detrended.reindex(shifted_index).to_numpy(dtype=np.float64),
        "residual": residual,
        "prior_level": prior_level,
        "first_winsorized": first_winsorized,
        "preliminary_level": preliminary_level,
        "clean_residual": clean_residual,
        "level_candidate": level_candidate,
        "level_is_fresh": level_is_fresh,
        "forecast_error_valid": forecast_error_valid,
        "calibration_inlier": calibration_inlier,
        "has_reference": has_reference,
        "has_level": has_level,
        "calibrated": calibrated,
        "outside_95": outside_95,
        "alert_outside_95": alert_outside_95,
        "anomaly_evidence": anomaly_evidence,
        "seasonal_base_source": seasonal_base_source,
        "active_baseline_sample_count": active_baseline_count,
        "level": level,
        "level_applied": level_applied,
        "level_sample_count": level_count,
        "last_level_update_timestamp_ms": last_level_update_timestamp_ms,
        "level_staleness_ms": level_staleness_ms,
        "level_winsorized": np.isfinite(clean_residual) & (
            np.abs(clean_residual - residual) > 1e-12
        ),
        "level_absolute_cap_log": level_absolute_cap,
        "level_rate_limited": level_rate_limited,
        "expected": expected_raw,
        "expected_log1p": expected_log1p,
        "forecast_error": forecast_error,
        "s95": s95,
        "seasonal_reference_score": seasonal_reference_score,
        "seasonal_reference_break": seasonal_reference_break,
        "seasonal_reference_freeze_active": seasonal_reference_freeze_active,
        "seasonal_reference_freeze_release_count": seasonal_reference_freeze_release_count,
        "calibration_q025": calibrated_quantiles["q025"],
        "calibration_q10": calibrated_quantiles["q10"],
        "calibration_q25": calibrated_quantiles["q25"],
        "calibration_q75": calibrated_quantiles["q75"],
        "calibration_q90": calibrated_quantiles["q90"],
        "calibration_q975": calibrated_quantiles["q975"],
        "calibration_source": calibration_source,
        "calibration_effective_n": calibration_effective_n,
        "calibration_primary_count": primary_count.astype(np.int32),
        "calibration_secondary_count": secondary_count.astype(np.int32),
        "calibration_sample_count": calibration_sample_count,
        "calibration_evaluated_14d": calibration_evaluated_14d,
        "calibration_hits_14d": calibration_hits_14d,
        "lower_50": lower50,
        "upper_50": upper50,
        "lower_80": lower80,
        "upper_80": upper80,
        "lower_95": lower95,
        "upper_95": upper95,
        "anomaly_status": anomaly_status,
        "anomaly_direction": anomaly_direction,
        "data_quality_status": data_quality_status,
        "timestamp_gap_ms": timestamp_gap_ms,
        "flatline_duration_ms": flatline_duration_ms,
        "flatline_start_ms": flatline_start_ms_values,
        "flatline_transitions": flatline_transition_values,
        "anomaly_streak": excursion_count,
        "excursion_count": excursion_count,
        "excursion_duration_ms": excursion_duration_ms,
        "warning_start_ms": warning_start_ms,
        "critical_score_streak": critical_score_streak_values,
        "confidence_score": confidence_score,
        "confidence": confidence,
        "data_quality_score": data_quality_score,
        "calibration_quality_score": calibration_quality_score,
        "calibration_coverage95_14d": calibration_coverage95_14d,
        "calibration_coverage_sample_count_14d": np.nan_to_num(
            calibration_evaluated_14d, nan=0.0, posinf=0.0, neginf=0.0
        ).astype(np.int32),
        "band_efficiency_score": band_efficiency_score,
        "model_stability_score": model_stability_score,
        "level_rate_limited_fraction_24h": level_rate_limited_fraction_24h,
        "status": status,
    })

    finite_reference_sigma = reference_sigma[np.isfinite(reference_sigma)]
    diagnostics = {
        "rows_input": int(n),
        "rows_with_reference": int(has_reference.sum()),
        "active_core_baseline_points": int(active_baseline_mask.sum()),
        "active_core_baseline_sample_count_median": (
            float(np.nanmedian(active_baseline_count[active_baseline_mask]))
            if np.any(active_baseline_mask) else None
        ),
        "seasonal_base_source_counts": {
            str(key): int(value)
            for key, value in zip(*np.unique(seasonal_base_source, return_counts=True))
        },
        "stale_level_points": int(np.count_nonzero(
            np.isfinite(level) & ~level_is_fresh
        )),
        "rows_with_level": int(has_level.sum()),
        "seasonal_reference_break_points": int(seasonal_reference_break.sum()),
        "seasonal_reference_freeze_points": int(seasonal_reference_freeze_active.sum()),
        "rows_ready": int((status == "READY").sum()),
        "rows_calibration_warmup": int((status == "CALIBRATION_WARMUP").sum()),
        "rows_insufficient_reference": int((status == "INSUFFICIENT_REFERENCE").sum()),
        "rows_insufficient_level": int((status == "INSUFFICIENT_LEVEL").sum()),
        "level_candidates": int(level_admission_mask.sum()),
        "level_admission_rejected": int(
            np.count_nonzero(valid_residual & qualified_reference)
            - np.count_nonzero(level_admission_mask)
        ),
        "calibration_tail_observations_retained": int(calibration_retained_tail.sum()),
        "calibration_valid_observations_used": int(calibration_inlier.sum()),
        "level_winsorized": int(np.isfinite(clean_residual).sum()),
        "level_samples_clipped": int(np.count_nonzero(
            np.isfinite(clean_residual) & (
                np.abs(clean_residual - residual) > 1e-12
            )
        )),
        "level_rate_limited_steps": int(clipped_level_count),
        "level_absolute_cap_median_log": float(np.nanmedian(level_absolute_cap)),
        "level_absolute_cap_p99_log": float(np.nanquantile(level_absolute_cap, 0.99)),
        "prior_level_available": int(np.isfinite(prior_level).sum()),
        "adaptation_scale_median": float(np.nanmedian(adaptation_scale)),
        "short_volatility_scale_median": (
            float(np.nanmedian(short_volatility_scale))
            if np.isfinite(short_volatility_scale).any() else None
        ),
        "band_volatility_reference_scale_median": (
            float(np.nanmedian(band_volatility_reference_scale))
            if np.isfinite(band_volatility_reference_scale).any() else None
        ),
        "band_volatility_multiplier_median": float(np.median(band_volatility_multiplier)),
        "band_volatility_multiplier_min": float(np.min(band_volatility_multiplier)),
        "band_volatility_multiplier_max": float(np.max(band_volatility_multiplier)),
        "reference_sigma_median": (
            float(np.median(finite_reference_sigma))
            if finite_reference_sigma.size else None
        ),
        "reference_count_min": int(reference_count[reference_count > 0].min()) if np.any(reference_count > 0) else 0,
        "reference_count_median": float(np.median(reference_count[reference_count > 0])) if np.any(reference_count > 0) else 0.0,
        "reference_count_max": int(reference_count.max()) if n else 0,
        "reference_week_count_min": int(reference_week_count.min()) if n else 0,
        "reference_week_count_median": float(np.median(reference_week_count)) if n else 0.0,
        "minimum_reference_samples": minimum_reference_samples,
        "minimum_reference_weeks": minimum_reference_weeks,
        "minimum_level_samples": minimum_level_samples,
        "series_id": series_id,
        "level_profile_source": level_profile_source,
        "effective_level_parameters": {
            "window_hours": level_window_hours,
            "exclusion_hours": level_exclusion_hours,
            "minimum_samples": minimum_level_samples,
            "max_absolute_log_correction": max_level_abs_log,
            "historical_p99_window_days": 84,
            "max_step_log_per_sample": max_level_step_log_per_sample,
            "admission_sigma_limit": level_admission_sigma_limit,
            "admission_sigma_floor_log": (
                level_admission_sigma_floor_log
                if level_admission_sigma_limit is not None else None
            ),
            "winsorization_passes": level_winsorization_passes,
            "winsor_radius_floor_log": level_winsor_radius_floor_log,
        },
        "level_sample_count_median": float(np.median(level_count[level_count > 0])) if np.any(level_count > 0) else 0.0,
        "level_sample_count_current_median": float(np.median(level_count)),
        "level_staleness_ms_median": (
            float(np.nanmedian(level_staleness_ms))
            if np.isfinite(level_staleness_ms).any() else None
        ),
        "level_staleness_ms_max": (
            float(np.nanmax(level_staleness_ms))
            if np.isfinite(level_staleness_ms).any() else None
        ),
        "last_level_update_timestamp_ms": (
            int(last_level_update_timestamp_ms[np.isfinite(last_level_update_timestamp_ms)][-1])
            if np.isfinite(last_level_update_timestamp_ms).any() else None
        ),
        "level_staleness_limit_ms": level_staleness_limit_ms,
        "calibration_weighted_sample_limit": global_sample_limit,
        "calibration_quantile_method": "weighted_pooled_empirical_ecdf_global_temporal_sample_cap_512",
        "band_efficiency_formula": "1 / (1 + (upper_95_raw - lower_95_raw) / max(expected_raw, 1 raw unit))",
        "calibration_sample_count_median": float(np.median(calibration_sample_count[calibration_sample_count > 0])) if np.any(calibration_sample_count > 0) else 0.0,
        "calibration_effective_n_median": float(np.nanmedian(calibration_effective_n)),
        "calibration_coverage95_14d_median": (
            float(np.nanmedian(calibration_coverage95_14d))
            if np.isfinite(calibration_coverage95_14d).any() else None
        ),
        "calibration_coverage_sample_count_14d_median": (
            float(np.nanmedian(calibration_evaluated_14d))
            if np.isfinite(calibration_evaluated_14d).any() else 0.0
        ),
        "level_rate_limited_fraction_24h_median": float(np.nanmedian(level_rate_limited_fraction_24h)),
        "calibration_primary_count_median": float(np.median(primary_count)),
        "calibration_secondary_count_median": float(np.median(secondary_count)),
        "calibration_minimum_global_samples": calibration_min_global_samples,
        "calibration_minimum_effective_samples": calibration_min_effective_samples,
        "calibration_width_floor_log": calibration_width_floor_log,
        "calibration_quantile_method": "weighted pooled empirical inverse-CDF across eligible historical samples; global tier is systematically thinned to 512 timestamp-spaced samples",
        "band_efficiency_formula": "1 / (1 + raw 95% interval width / max(raw Expected, 1 raw unit))",
        "calibration_source_counts": {
            str(key): int(value)
            for key, value in zip(*np.unique(calibration_source, return_counts=True))
        },
        "rows_warning": int(np.count_nonzero(anomaly_status == "WARNING")),
        "rows_critical": int(np.count_nonzero(anomaly_status == "CRITICAL")),
        "rows_confidence_high": int(np.count_nonzero(confidence == "HIGH")),
        "rows_confidence_medium": int(np.count_nonzero(confidence == "MEDIUM")),
        "rows_confidence_low": int(np.count_nonzero(confidence == "LOW")),
        "rows_data_gap": int(np.count_nonzero(data_quality_status == "DATA_GAP")),
        "rows_flatline": int(np.count_nonzero(data_quality_status == "FLATLINE")),
        "series_override_applied": False,
        "level_profile_auto_selected": level_profile_source == "auto_replay",
        "minimum_global_calibration_samples": calibration_min_global_samples,
        "latest_input_timestamp_ms": int(timestamps[-1]),
        "future_samples_used": 0,
        "reference_max_samples": weeks * (2 * radius + 1),
        "reference_workers": reference_workers,
        "reference_chunk_rows": reference_chunk_rows,
        "reference_compute_seconds": round(reference_compute_seconds, 6),
        "level_compute_seconds": round(level_compute_seconds, 6),
        "calibration_compute_seconds": round(calibration_compute_seconds, 6),
        "calibration_quantiles_computed_from_timestamp_ms": (
            max(int(timestamps[0]), int(calibration_output_start_ms))
            if calibration_output_start_ms is not None else int(timestamps[0])
        ),
        "calibration_quantile_coverage_lookback_ms": int(
            calibration_fallback_days * DAY_MS
        ),
        "calibration_quantile_rows_computed": int(
            np.count_nonzero(
                timestamps >= calibration_output_start_ms
            ) if calibration_output_start_ms is not None else n
        ),
        "calibration_quantile_rows_deferred": int(
            np.count_nonzero(
                timestamps < calibration_output_start_ms
            ) if calibration_output_start_ms is not None else 0
        ),
    }
    metadata = {
        "algorithm": "causal_weekly_reference_adaptive_level_hierarchical_error_calibration_v4",
        "algorithm_version": 4,
        "algorithm_revision": ALGORITHM_REVISION,
        "level_mask_version": 6,
        "artifact_schema_version": 3,
        "expected_output_scale": "raw",
        "transform": "log1p",
        "history_weeks": weeks,
        "window_radius_slots": radius,
        "reference_max_samples": weeks * (2 * radius + 1),
        "minimum_reference_samples": minimum_reference_samples,
        "minimum_reference_weeks": minimum_reference_weeks,
        "minimum_level_samples": minimum_level_samples,
        "readiness_policy_version": 4,
        "reference_sigma_formula": "active READY or fully validated candidate Core Baseline log-scale spread when present; otherwise 1.4826 * MAD of up to 42 six-week references; descriptive only and not used to size bands",
        "seasonal_reference_score_formula": "max(abs(residual_log)/max(reference_sigma_log, floor_log), abs(residual_log)*break_sigma_limit/0.18); 0.18 log is the severe-shift guard; independent of local volatility scaling",
        "seasonal_reference_floor_log": seasonal_reference_floor_log,
        "seasonal_reference_release_sigma_limit": seasonal_reference_release_sigma_limit,
        "seasonal_reference_freeze_policy": (
            "Disabled. Seasonal Reference breaks remain independent anomaly evidence and never freeze "
            "Level or Calibration learning; isolated outliers are controlled by causal Winsorization "
            "and the robust forecast-error calibration inlier gate."
        ),
        "band_volatility_adaptation": {
            "enabled": True,
            "short_window": "prior 1h robust MAD of detrended residuals",
            "reference_window": "strictly prior 14D median in the same Tehran half-hour bin",
            "multiplier_bounds": [0.7, 3.0],
            "policy": "prior same-clock scale quantiles (5%, 95%), or explicit legacy override",
            "minimum_reference_samples": 30,
        },
        "adaptation_scale_formula": "max(1.4826 * rolling median absolute residual after local 1h median trend removal, configured per-series floor); 6h scale for winsorization, separate 1h scale for causal band-width adaptation",
        "level_admission_policy": "per-series causal residual admission and configurable 1- or 2-pass Winsorization; optional base-relative and prior-Level sigma gates; current rolling sample count and fresh update required",
        "level_winsorization_passes": level_winsorization_passes,
        "level_winsor_radius_floor_log": level_winsor_radius_floor_log,
        "level_window": f"[t-{level_window_hours + level_exclusion_hours:g}h, t-{level_exclusion_hours:g}h]",
        "level_limits": {
            "absolute_log_correction": "min(configured hard cap, causal p99 of prior 84-day Level candidates)",
            "configured_hard_cap_log": max_level_abs_log,
            "max_log_step_per_sample": max_level_step_log_per_sample,
        },
        "calibration_timezone": "Asia/Tehran",
        "calibration_window": {
            "primary": f"same Tehran weekday and 30-minute clock bin over prior {calibration_primary_days:g} days",
            "secondary": f"same 30-minute clock bin over prior {calibration_fallback_days:g} days",
            "fallback": f"global prior {calibration_fallback_days:g} days",
        },
        "calibration_quantiles": quantiles,
        "calibration_sample_policy": "strictly past-only signed forecast errors; robust adaptation-scale inlier control; empirical effective sample size estimated by conservative time blocks; independent minimum interval-width guard",
        "calibration_blending": "effective-sample weighted hierarchical shrinkage across seasonal, time-of-day, and global error distributions",
        "calibration_minimum_global_samples": calibration_min_global_samples,
        "calibration_minimum_effective_samples": calibration_min_effective_samples,
        "alert_policy": {
            "score": "signed error divided by its matching one-sided 95% empirical error width",
            "s95_alert_margin": alert_s95_margin,
            "s95_margin_policy": "The displayed statistical outside_95 flag and S95 remain raw; persistence alerts require abs(S95) >= configured margin. Seasonal Reference breaks remain independent evidence.",
            "warning": f"outside 95% band for {alert_warning_streak} consecutive samples",
            "critical": f"outside 95% band for {alert_critical_streak} samples or score > {alert_critical_score:g} for {alert_critical_score_streak} consecutive samples",
            "duration": "elapsed timestamp difference from first to current excursion point",
            "seasonal_reference_is_independent_evidence": True,
        },
        "confidence_policy": {
            "components": ["data_quality", "calibration_quality", "band_efficiency", "model_stability"],
            "high_requires_effective_n": 60,
            "high_requires_past_14d_coverage95": [0.90, 0.99],
            "high_requires_at_least_30_past_calibrated_points": True,
            "high_requires_data_quality": 0.95,
            "feed_integrity_penalties": {"DATA_GAP": 0.65, "FLATLINE": 0.40},
        },
        "effective_level_parameters": diagnostics["effective_level_parameters"],
        "diagnostics": diagnostics,
        "activation": "offline_preview_and_live_shadow_only",
    }
    return result, metadata
