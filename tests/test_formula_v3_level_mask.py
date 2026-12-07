"""Regression tests for the causal Formula V3 Level mask."""
import unittest

import numpy as np
import pandas as pd

from src.baseline_v3_model import build_formula_v3_walk_forward


class FormulaV3LevelMaskTests(unittest.TestCase):
    def test_persistent_thirty_percent_shift_is_not_learned_and_remains_visible(self):
        grid_ms = 120_000
        day_ms = 86_400_000
        total_days = 70
        count = total_days * day_ms // grid_ms
        timestamps = 60_000 + np.arange(count, dtype=np.int64) * grid_ms

        # A stable signal with a +30% regime shift during the final four days.
        values = np.full(count, 1_000.0, dtype=np.float64)
        shift_index = count - (4 * day_ms // grid_ms)
        values[shift_index:] = 1_300.0
        frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
        })
        result, metadata = build_formula_v3_walk_forward(
            frame,
            config={
                "history_weeks": 6,
                "window_radius_slots": 3,
                "minimum_reference_samples": 18,
                "minimum_reference_weeks": 4,
                "minimum_level_samples": 180,
                "sigma_floor": 0.07,
                "level_window_hours": 24,
                "level_exclusion_hours": 2,
                "calibration_days": 14,
                "minimum_calibration_coverage_ratio": 0.95,
                "reference_workers": 1,
                "reference_chunk_rows": 10_000,
            },
        )

        # A +30% step is outside the 3-sigma admission gate
        # (log(1.3) ~= 0.262 > 3*0.07). It must not retrain Level, and the
        # last qualified Level must be held so READY/Z/bands remain available.
        settled = result.iloc[-(36 * 60 // 2):]
        self.assertLess(abs(float(settled["level"].median())), 0.02)
        self.assertGreaterEqual(int(settled["level_sample_count"].median()), 180)
        self.assertTrue(settled["status"].eq("READY").all())
        self.assertGreater(float(result.iloc[-1]["z"]), 3.0)
        self.assertGreaterEqual(int(settled["calibration_sample_count"].median()), 9_576)
        self.assertLess(float(settled["m80"].median()), 1.0)
        self.assertGreater(float(result.iloc[-1]["value_raw"]), float(result.iloc[-1]["upper_80"]))
        self.assertGreater(metadata["diagnostics"]["level_mask_rejected"], 0)
        self.assertIn("abs(residual_i / sigma_i) < 3", metadata["level_mask"])
        self.assertEqual(
            metadata["level_hold_policy"],
            "hold_last_qualified_level_and_readiness_count_when_new_samples_are_out_of_band",
        )

    def test_small_in_band_level_shift_remains_adaptive(self):
        grid_ms = 120_000
        day_ms = 86_400_000
        total_days = 70
        count = total_days * day_ms // grid_ms
        timestamps = 60_000 + np.arange(count, dtype=np.int64) * grid_ms
        values = np.full(count, 1_000.0, dtype=np.float64)
        values[-(4 * day_ms // grid_ms):] = 1_050.0
        frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
        })
        result, _ = build_formula_v3_walk_forward(
            frame,
            config={
                "history_weeks": 6,
                "window_radius_slots": 3,
                "minimum_reference_samples": 18,
                "minimum_reference_weeks": 4,
                "minimum_level_samples": 180,
                "sigma_floor": 0.07,
                "level_window_hours": 24,
                "level_exclusion_hours": 2,
                "calibration_days": 14,
                "minimum_calibration_coverage_ratio": 0.95,
                "reference_workers": 1,
                "reference_chunk_rows": 10_000,
            },
        )
        settled = result.iloc[-(36 * 60 // 2):]
        self.assertGreater(float(settled["level"].median()), 0.02)
        self.assertLess(abs(float(result.iloc[-1]["z"])), 1.5)
        self.assertEqual(result.iloc[-1]["status"], "READY")

    def test_isolated_spike_does_not_become_a_persistent_level_shift(self):
        grid_ms = 120_000
        day_ms = 86_400_000
        total_days = 70
        count = total_days * day_ms // grid_ms
        timestamps = 60_000 + np.arange(count, dtype=np.int64) * grid_ms
        values = np.full(count, 1_000.0, dtype=np.float64)
        values[-1] = 5_000.0
        frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_SESSIONS",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
        })
        result, _ = build_formula_v3_walk_forward(
            frame,
            config={
                "history_weeks": 6,
                "window_radius_slots": 3,
                "minimum_reference_samples": 18,
                "minimum_reference_weeks": 4,
                "minimum_level_samples": 180,
                "sigma_floor": 0.07,
                "level_window_hours": 24,
                "level_exclusion_hours": 2,
                "calibration_days": 14,
                "minimum_calibration_coverage_ratio": 0.95,
                "reference_workers": 1,
                "reference_chunk_rows": 10_000,
            },
        )
        self.assertLess(float(result.iloc[-2]["level"]), 0.02)
        self.assertGreater(float(result.iloc[-1]["value_raw"]), float(result.iloc[-1]["upper_80"]))


if __name__ == "__main__":
    unittest.main()
