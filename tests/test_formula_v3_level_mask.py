"""Formula V4 regression checks for causal Level adaptation and anomaly isolation."""
import unittest

import numpy as np
import pandas as pd

from src.baseline_v3_model import build_formula_v3_walk_forward


GRID_MS = 120_000
DAY_MS = 86_400_000


def build_frame(values, series_id):
    timestamps = 60_000 + np.arange(len(values), dtype=np.int64) * GRID_MS
    return pd.DataFrame({
        "series_id": series_id,
        "baseline_slot_timestamp_ms": timestamps,
        "value": np.asarray(values, dtype=np.float64),
    })


def formula_config():
    return {
        "history_weeks": 6,
        "window_radius_slots": 3,
        "minimum_reference_samples": 18,
        "minimum_reference_weeks": 4,
        "level_window_hours": 2,
        "level_exclusion_hours": 0.25,
        "minimum_level_samples": 30,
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
    }


class FormulaV4LevelMaskTests(unittest.TestCase):
    def test_persistent_thirty_percent_shift_is_learned_but_seasonal_break_remains_visible(self):
        total_days = 70
        count = total_days * DAY_MS // GRID_MS
        values = np.full(count, 1_000.0, dtype=np.float64)
        shift_index = count - (4 * DAY_MS // GRID_MS)
        values[shift_index:] = 1_300.0

        result, metadata = build_formula_v3_walk_forward(
            build_frame(values, "SHAD_RUBIKA_TRAFFIC"),
            config=formula_config(),
        )

        settled = result.iloc[-(6 * 60 // 2):]
        self.assertGreater(float(settled["level"].median()), 0.18)
        self.assertLess(abs(float(result.iloc[-1]["forecast_error"])), 0.02)
        self.assertTrue(settled["status"].eq("READY").all())

        # The adaptive center may learn a genuine persistent regime change,
        # but the independent seasonal reference must continue to show it.
        self.assertTrue(bool(result.iloc[-1]["seasonal_reference_break"]))
        self.assertGreater(float(result.iloc[-1]["seasonal_reference_score"]), 3.0)
        self.assertEqual(result.iloc[-1]["anomaly_status"], "CRITICAL")
        self.assertGreater(metadata["diagnostics"]["level_samples_clipped"], 0)
        self.assertGreater(metadata["diagnostics"]["level_rate_limited_steps"], 0)
        self.assertIn("calibration_coverage95_14d_median", metadata["diagnostics"])
        self.assertIn("level_rate_limited_fraction_24h_median", metadata["diagnostics"])
        self.assertIn("winsorization", metadata["level_admission_policy"].lower())
        self.assertNotIn("baseline_compatible", metadata["level_admission_policy"])
        self.assertNotIn("abs(residual_i / sigma_i)", metadata["level_admission_policy"])

    def test_small_persistent_shift_is_adapted_without_critical_seasonal_break(self):
        total_days = 70
        count = total_days * DAY_MS // GRID_MS
        values = np.full(count, 1_000.0, dtype=np.float64)
        values[-(4 * DAY_MS // GRID_MS):] = 1_050.0

        result, _ = build_formula_v3_walk_forward(
            build_frame(values, "SHAD_RUBIKA_TRAFFIC"),
            config=formula_config(),
        )

        settled = result.iloc[-(6 * 60 // 2):]
        self.assertGreater(float(settled["level"].median()), 0.025)
        self.assertLess(abs(float(result.iloc[-1]["forecast_error"])), 0.02)
        self.assertEqual(result.iloc[-1]["status"], "READY")
        self.assertNotEqual(result.iloc[-1]["anomaly_status"], "CRITICAL")

    def test_isolated_spike_is_visible_in_s95_but_does_not_retrain_level_or_trip_persistence_alert(self):
        total_days = 70
        count = total_days * DAY_MS // GRID_MS
        values = np.full(count, 1_000.0, dtype=np.float64)
        values[-1] = 5_000.0

        result, _ = build_formula_v3_walk_forward(
            build_frame(values, "SHAD_RUBIKA_SESSIONS"),
            config=formula_config(),
        )

        self.assertLess(abs(float(result.iloc[-2]["level"])), 0.02)
        self.assertGreater(float(result.iloc[-1]["s95"]), 1.0)
        self.assertGreater(float(result.iloc[-1]["value_raw"]), float(result.iloc[-1]["upper_95"]))
        # A single abnormal sample is visible immediately, but WARNING requires
        # three consecutive samples and CRITICAL requires the longer persistence
        # or three consecutive samples beyond the 1.5 score threshold.
        self.assertEqual(result.iloc[-1]["anomaly_status"], "NONE")


if __name__ == "__main__":
    unittest.main()
