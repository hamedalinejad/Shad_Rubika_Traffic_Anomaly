import json
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DASHBOARD = ROOT / "web-dashboard"
if str(DASHBOARD) not in sys.path:
    sys.path.insert(0, str(DASHBOARD))

from src.baseline_v3_model import build_formula_v3_walk_forward
from dashboard_api.web_dashboard_live_formula_v3 import _attach_active_core_baseline


class _CandidateOnlyStore:
    _formula_v4_candidate_pointers = {
        "SHAD_RUBIKA_SESSIONS": {
            "baseline_id": "candidate-1",
            "panel_folder": "shad_sessions",
        }
    }

    def active_pointer_for_series(self, _series_id):
        return None

    def manifest_for_series(self, _series_id):
        return {"min_samples_ready": 3}


class _ActiveCoreStore(_CandidateOnlyStore):
    def active_pointer_for_series(self, _series_id):
        return {"baseline_id": "active-legacy", "panel_folder": "shad_sessions"}


class FormulaV4LiveTailOptimizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = json.loads((ROOT / "config" / "baseline.json").read_text(encoding="utf-8"))
        cls.config = config["algorithm"]["formula_v3"]
        count = 22_000  # 30.5 days; includes qualified weekly references and calibration history.
        phase = 60_000
        epoch = 1_700_000_000_000
        start = epoch + ((phase - epoch) % 120_000)
        timestamps = start + np.arange(count, dtype=np.int64) * 120_000
        index = np.arange(count, dtype=np.float64)
        rng = np.random.default_rng(42)
        values = np.maximum(
            0.0,
            1_000_000.0
            + 280_000.0 * np.sin(index * 2.0 * np.pi / 720.0)
            + 35_000.0 * np.sin(index * 2.0 * np.pi / (720.0 * 7.0))
            + rng.normal(0.0, 25_000.0, count),
        )
        cls.frame = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_SESSIONS",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
        })
        cls.requested_count = 180
        cls.cutoff = int(
            timestamps[-cls.requested_count]
            - 14 * 86_400_000
            - 120_000
        )

    def test_live_tail_outputs_match_full_walk_forward_exactly(self):
        full, _ = build_formula_v3_walk_forward(
            self.frame,
            config=self.config,
        )
        optimized, metadata = build_formula_v3_walk_forward(
            self.frame,
            config=self.config,
            calibration_output_start_ms=self.cutoff,
        )
        columns = [
            "expected", "base", "lower_50", "upper_50", "lower_80", "upper_80",
            "lower_95", "upper_95", "s95", "calibration_coverage95_14d",
        ]
        pd.testing.assert_frame_equal(
            full.tail(self.requested_count)[columns].reset_index(drop=True),
            optimized.tail(self.requested_count)[columns].reset_index(drop=True),
            check_exact=False,
            rtol=1e-12,
            atol=1e-12,
        )
        self.assertEqual(
            metadata["diagnostics"]["calibration_quantile_rows_computed"],
            int(np.count_nonzero(
                self.frame["baseline_slot_timestamp_ms"].to_numpy(dtype=np.int64) >= self.cutoff
            )),
        )
        self.assertGreater(
            metadata["diagnostics"]["calibration_quantile_rows_deferred"],
            0,
        )

    def test_shad_sessions_does_not_consume_unactivated_core_candidate(self):
        frame = pd.DataFrame({
            "baseline_slot_timestamp_ms": [1_700_000_060_000],
        })
        prepared, metadata = _attach_active_core_baseline(
            frame,
            "SHAD_RUBIKA_SESSIONS",
            _CandidateOnlyStore(),
            allow_unactivated_candidate=False,
        )
        self.assertFalse(bool(prepared["active_baseline_ready"].any()))
        self.assertEqual(metadata["status"], "not_activated")
        self.assertIsNone(metadata["baseline_id"])

    def test_shad_sessions_uses_same_six_week_reference_as_studio_not_old_core(self):
        frame = pd.DataFrame({
            "baseline_slot_timestamp_ms": [1_700_000_060_000],
        })
        prepared, metadata = _attach_active_core_baseline(
            frame,
            "SHAD_RUBIKA_SESSIONS",
            _ActiveCoreStore(),
            use_core_baseline=False,
        )
        self.assertFalse(bool(prepared["active_baseline_ready"].any()))
        self.assertEqual(metadata["status"], "not_used")
        self.assertIn("six-week causal seasonal reference", metadata["reason"])


if __name__ == "__main__":
    unittest.main()
