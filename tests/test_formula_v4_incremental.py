"""Incremental Formula V4 equivalence and checkpoint invalidation tests."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web-dashboard"))

from src.baseline_v3_model import build_formula_v3_walk_forward
from src.formula_v4_incremental import append_formula_v4_points
from dashboard_api.web_dashboard_live_formula_v3 import (
    _checkpoint_prefix_is_unchanged,
    _read_checkpoint,
    _write_checkpoint,
)


GRID_MS = 120_000
DAY_MS = 86_400_000


def _config() -> dict:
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
        "calibration_min_global_samples": 100,
        "calibration_min_effective_samples": 5,
        "calibration_width_floor_log": 0.01,
        "reference_workers": 1,
        "reference_chunk_rows": 10_000,
    }


def _observations(days: int = 30) -> pd.DataFrame:
    count = days * DAY_MS // GRID_MS
    timestamps = 60_000 + np.arange(count, dtype=np.int64) * GRID_MS
    values = 1_000.0 + 7.0 * np.sin(np.arange(count) / 31.0)
    frame = pd.DataFrame({
        "series_id": "SHAD_RUBIKA_SESSIONS",
        "baseline_slot_timestamp_ms": timestamps,
        "value": values,
        "active_baseline_log1p": np.log1p(1_000.0),
        "active_baseline_sigma_log": 0.08,
        "active_baseline_count": 150,
        "active_baseline_ready": True,
        "active_baseline_source": "validated_candidate_baseline",
    })
    return frame


class FormulaV4IncrementalTests(unittest.TestCase):
    def test_append_only_result_matches_full_walk_forward(self):
        complete = _observations()
        split = len(complete) - 6
        initial = complete.iloc[:split].reset_index(drop=True)
        appended = complete.iloc[split:].reset_index(drop=True)
        config = _config()

        checkpoint, _ = build_formula_v3_walk_forward(
            initial, config=config
        )
        incremental = append_formula_v4_points(
            checkpoint,
            appended,
            config=config,
            series_id="SHAD_RUBIKA_SESSIONS",
        )
        batch, _ = build_formula_v3_walk_forward(
            complete, config=config
        )

        fields = [
            "base", "reference_count", "reference_week_count",
            "sigma", "adaptation_scale", "local_trend",
            "detrended_residual", "residual", "prior_level",
            "first_winsorized", "preliminary_level", "clean_residual",
            "level_candidate", "level", "level_applied",
            "level_sample_count", "last_level_update_timestamp_ms",
            "level_staleness_ms", "expected", "expected_log1p",
            "forecast_error", "calibration_q025", "calibration_q10",
            "calibration_q25", "calibration_q75", "calibration_q90",
            "calibration_q975", "calibration_effective_n", "s95",
            "lower_50", "upper_50", "lower_80", "upper_80",
            "lower_95", "upper_95", "calibration_coverage95_14d",
            "data_quality_score", "calibration_quality_score",
            "band_efficiency_score", "model_stability_score",
            "confidence_score", "level_rate_limited_fraction_24h",
        ]
        expected = batch.iloc[split:].reset_index(drop=True)
        actual = incremental.reset_index(drop=True)
        self.assertEqual(len(actual), len(expected))
        for field in fields:
            with self.subTest(field=field):
                np.testing.assert_allclose(
                    pd.to_numeric(actual[field], errors="coerce").to_numpy(dtype=float),
                    pd.to_numeric(expected[field], errors="coerce").to_numpy(dtype=float),
                    rtol=1e-8,
                    atol=1e-8,
                    equal_nan=True,
                )
        for field in (
            "status", "anomaly_status", "anomaly_direction",
            "confidence", "data_quality_status", "calibration_source",
            "seasonal_base_source",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    actual[field].astype(str).tolist(),
                    expected[field].astype(str).tolist(),
                )

    def test_checkpoint_is_durable_and_invalidated_by_source_or_config_revision(self):
        frame = pd.DataFrame({
            "timestamp_ms": [60_000, 180_000, 300_000],
            "value_raw": [100.0, 101.0, 102.0],
            "calibrated": [False, True, True],
            "level": [0.0, 0.01, 0.02],
        })
        diagnostics = {
            "calculation_mode": "full_rebuild",
            "latest_input_timestamp_ms": 300_000,
        }
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / "formula_v4_checkpoint.sqlite"
            _write_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-1", frame, diagnostics,
            )
            restored = _read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-1",
            )
            self.assertIsNotNone(restored)
            restored_frame, restored_diagnostics = restored
            pd.testing.assert_frame_equal(
                restored_frame, frame, check_dtype=False
            )
            self.assertEqual(
                restored_diagnostics["calculation_mode"], "full_rebuild"
            )
            self.assertIsNone(_read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "changed-config",
                "collector-revision-1",
            ))
            self.assertIsNone(_read_checkpoint(
                cache, "SHAD_RUBIKA_SESSIONS", "config-signature",
                "collector-revision-2",
            ))

    def test_checkpoint_accepts_pure_append_and_rejects_edits_deletions_and_late_rows(self):
        complete = _observations(days=2)
        checkpoint_rows = complete.iloc[:-2].copy()
        checkpoint = pd.DataFrame({
            "timestamp_ms": checkpoint_rows["baseline_slot_timestamp_ms"].to_numpy(),
            "value_raw": checkpoint_rows["value"].to_numpy(),
        })
        ok, new_rows, count = _checkpoint_prefix_is_unchanged(
            checkpoint, complete
        )
        self.assertTrue(ok)
        self.assertEqual(count, 2)
        self.assertEqual(len(new_rows), 2)

        edited = complete.copy()
        edited.loc[10, "value"] += 2.0
        ok, _, _ = _checkpoint_prefix_is_unchanged(checkpoint, edited)
        self.assertFalse(ok)

        deleted = complete.drop(index=10).reset_index(drop=True)
        ok, _, _ = _checkpoint_prefix_is_unchanged(checkpoint, deleted)
        self.assertFalse(ok)

        late_checkpoint = checkpoint.drop(index=11).reset_index(drop=True)
        ok, _, _ = _checkpoint_prefix_is_unchanged(late_checkpoint, complete)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
