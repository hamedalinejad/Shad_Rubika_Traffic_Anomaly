"""Regression tests for the causal Formula V3 Level mask."""
import unittest

import numpy as np
import pandas as pd

from src.baseline_v3_model import build_formula_v3_walk_forward


class FormulaV3LevelMaskTests(unittest.TestCase):
    def test_persistent_thirty_percent_level_shift_is_learned_without_mask_lockout(self):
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

        # At +30%, the former Base-centered mask rejected every shifted
        # residual forever (log(1301/1001) ~= 0.262 > 3*0.07).
        # The causal prior-Level-centered mask must recover after its robust
        # trailing median has enough post-shift history.
        settled = result.iloc[-(36 * 60 // 2):]
        self.assertGreater(float(settled["level"].median()), 0.20)
        self.assertGreater(int(settled["level_sample_count"].median()), 500)
        self.assertGreater(int(settled["status"].eq("READY").sum()), 0)
        self.assertGreater(metadata["diagnostics"]["level_mask_accepted"], 0)
        self.assertEqual(
            metadata["level_mask"],
            "abs((residual_i - prior_causal_level_i) / sigma_i) < 3; "
            "prior Level uses unmasked trailing median [i-window-exclusion, i-exclusion]",
        )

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
