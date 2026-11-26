"""Regression coverage for the robust weighted Baseline v2 estimator."""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from src.baseline_model import build_weighted_seasonal_baseline


class BaselineV2ModelTests(unittest.TestCase):
    def test_weekly_weighted_mad_baseline_is_ready_and_bounds_contain_center(self) -> None:
        # Seven Saturday recurrences give at least six usable historical cycles
        # for a target slot. Each recurrence contributes the local ±30-minute
        # neighborhood; one extreme point must not dominate the weighted median.
        start = pd.Timestamp("2026-01-03 02:01:00", tz="Asia/Tehran")
        target_slot = 60
        samples: list[dict[str, object]] = []
        cycle_levels = [100.0, 102.0, 101.0, 99.0, 100.0, 103.0, 101.0]
        for cycle, level in enumerate(cycle_levels):
            anchor = start + pd.Timedelta(days=7 * cycle)
            for offset in range(-15, 16):
                ts = anchor + pd.Timedelta(minutes=2 * offset)
                value = level + (offset % 5) * 0.25
                if cycle == 6 and offset == 0:
                    value = 10000.0  # isolated contamination
                local = ts
                weekday_index = (int(local.weekday()) + 2) % 7
                slot_index = (int(local.hour) * 60 + int(local.minute) - 1) // 2
                samples.append({
                    "series_id": "TEST_V2",
                    "baseline_slot_timestamp_ms": int(ts.tz_convert("UTC").value // 1_000_000),
                    "weekday_index": weekday_index,
                    "slot_index": slot_index,
                    "value": value,
                })
        frame = pd.DataFrame(samples).sort_values("baseline_slot_timestamp_ms")
        model, meta = build_weighted_seasonal_baseline(
            frame,
            config={
                "seasonality": "weekly",
                "weekly_cycles": 6,
                "daily_cycles": 14,
                "window_radius_minutes": 30,
                "recency_lambda": 0.25,
                "transform": "log1p",
                "sigma_floor": 0.02,
                "display_band_sigma": 3,
                "minimum_points_per_cycle": 5,
            },
            min_samples_ready=3,
        )
        saturday_slot = model.loc[
            (model["weekday_index"] == 0) & (model["slot_index"] == target_slot)
        ].iloc[0]
        self.assertEqual(meta["selected_period"], "weekly")
        self.assertEqual(meta["value_transform"], "log1p")
        self.assertGreaterEqual(int(saturday_slot["cycle_count"]), 3)
        self.assertEqual(saturday_slot["status"], "READY")
        self.assertLess(float(saturday_slot["median"]), 150.0)
        self.assertLessEqual(float(saturday_slot["lower_bound"]), float(saturday_slot["median"]))
        self.assertGreaterEqual(float(saturday_slot["upper_bound"]), float(saturday_slot["median"]))
        self.assertTrue(np.isfinite(float(saturday_slot["sigma"])))
        self.assertGreater(float(saturday_slot["sigma"]), 0.0)


if __name__ == "__main__":
    unittest.main()
