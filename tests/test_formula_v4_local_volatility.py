"""Causal local-volatility adaptation must widen bands without changing quiet periods."""
from __future__ import annotations

import numpy as np
import pandas as pd

from src.baseline_v3_model import build_formula_v3_walk_forward

GRID_MS = 120_000
DAY_MS = 86_400_000


def _config() -> dict:
    return {
        "history_weeks": 6,
        "band_volatility_cap": 3.0,
        "window_radius_slots": 3,
        "minimum_reference_samples": 18,
        "minimum_reference_weeks": 4,
        "level_window_hours": 1,
        "level_exclusion_hours": 0.25,
        "minimum_level_samples": 20,
        "adaptation_scale_floor": 0.01,
        "winsor_clip_scale": 4.0,
        "max_level_abs_log": 0.80,
        "max_level_step_log_per_sample": 0.003,
        "calibration_primary_days": 56,
        "calibration_fallback_days": 14,
        "calibration_min_primary_samples": 4,
        "calibration_min_secondary_samples": 7,
        "calibration_min_global_samples": 500,
        "calibration_min_effective_samples": 5,
        "calibration_width_floor_log": 0.01,
        "reference_workers": 1,
        "reference_chunk_rows": 10_000,
        "seasonal_reference_sigma_limit": 3.0,
        "seasonal_reference_min_log_deviation": 0.05,
    }


def test_local_volatility_widens_empirical_bands_after_a_causal_warmup():
    days = 100
    count = days * DAY_MS // GRID_MS
    timestamps = 60_000 + np.arange(count, dtype=np.int64) * GRID_MS
    rng = np.random.default_rng(7)
    minute_of_day = (np.arange(count) * 2) % 1440

    # Smooth normal daily traffic profile, with a quiet log-noise regime.
    profile = 50.0 + 1_950.0 * np.maximum(
        0.0,
        np.sin(np.clip((minute_of_day - 300) / 1140, 0.0, 1.0) * np.pi / 2) ** 1.25,
    )
    log_values = np.log1p(profile) + rng.normal(0.0, 0.01, count)

    # A three-hour, higher-volatility episode on the final day. The level is
    # unchanged: only short-term dispersion increases.
    final_day = (np.arange(count) // 720) == (days - 1)
    event_clock = (minute_of_day >= 780) & (minute_of_day < 960)
    event_mask = final_day & event_clock
    log_values[event_mask] += rng.normal(0.0, 0.06, int(event_mask.sum()))
    values = np.expm1(log_values)

    frame = pd.DataFrame({
        "series_id": "SHAD_RUBIKA_TRAFFIC",
        "baseline_slot_timestamp_ms": timestamps,
        "value": values,
    })
    model, _metadata = build_formula_v3_walk_forward(
        frame,
        config=_config(),
        calibration_output_start_ms=int(timestamps[-1] - 14 * DAY_MS),
    )
    ready = model["status"].eq("READY")
    covered = (
        (model["value_raw"] >= model["lower_95"])
        & (model["value_raw"] <= model["upper_95"])
    )
    relative_width = (model["upper_95"] - model["lower_95"]) / model["expected"]

    quiet_mask = final_day & (minute_of_day >= 600) & (minute_of_day < 750) & ready.to_numpy()
    event_indexes = np.flatnonzero(event_mask)
    event_after_first_hour = event_indexes[30:]
    event_ready_indexes = event_after_first_hour[ready.iloc[event_after_first_hour].to_numpy()]

    assert int(ready.sum()) > 0
    assert float(model.loc[quiet_mask, "band_volatility_multiplier"].median()) < 1.3
    assert float(model.loc[event_ready_indexes, "band_volatility_multiplier"].median()) >= 2.5
    assert float(relative_width.iloc[event_ready_indexes].median()) > 2.0 * float(relative_width.loc[quiet_mask].median())
    assert float(covered.iloc[event_ready_indexes].mean()) >= 0.70
    assert float(model["band_volatility_multiplier"].min()) >= 0.7
    assert float(model["band_volatility_multiplier"].max()) <= 3.0
