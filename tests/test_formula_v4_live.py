"""Formula V4 causal live replay contract tests."""
from __future__ import annotations

import math
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web-dashboard"))

from dashboard_api.baseline_v4_live import (  # noqa: E402
    GRID_MS,
    GRID_PHASE_MS,
    TZ,
    _calibration_stats,
    _replay,
    _slot,
    _weighted_median,
)


def synthetic_raw(days: int):
    rows = []
    start = GRID_PHASE_MS + 1_700_000_000_000
    start += (GRID_PHASE_MS - start) % GRID_MS
    for index in range(days * 720):
        timestamp = start + index * GRID_MS
        day_index, slot = divmod(index, 720)
        daily_shape = 100.0 + 20.0 * math.sin(2.0 * math.pi * slot / 720.0)
        daily_shift = 0.35 * math.sin(day_index * 0.7)
        small_variation = 0.02 * math.sin(index * 0.13)
        rows.append((timestamp, daily_shape + daily_shift + small_variation, None, 300.0, "valid"))
    return rows


class FormulaV4LiveTests(unittest.TestCase):
    def test_same_clock_time_slot_ignores_weekday_identity(self):
        first = GRID_PHASE_MS + 1_700_000_000_000
        first += (GRID_PHASE_MS - first) % GRID_MS
        next_week = first + 7 * 86_400_000
        self.assertEqual(_slot(first), _slot(next_week))
        local = datetime.fromtimestamp(first / 1000, timezone.utc).astimezone(TZ)
        self.assertEqual(_slot(first), local.hour * 30 + local.minute // 2)

    def test_weighted_median_and_causal_calibration_stats(self):
        self.assertEqual(_weighted_median([(10, 4), (20, 1)]), 10.0)
        errors = [(index * GRID_MS, float(index)) for index in range(100)]
        stats = _calibration_stats(errors)
        self.assertEqual(stats["count"], 100)
        self.assertEqual(stats["bias"], 49.5)
        self.assertIsNotNone(stats["sigma"])
        self.assertTrue(math.isfinite(stats["sigma"]))
        self.assertGreaterEqual(stats["ess"], 1)
        self.assertLessEqual(stats["ess"], 100)

    def test_current_target_never_changes_its_own_expected_values(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        artifact = {
            "formula_version": "2.0",
            "initial_state": {
                "near_tau_minutes": 6,
                "middle_tau_minutes": 24,
                "near_clip_sigma": 2.5,
            },
        }
        raw = synthetic_raw(9)
        original, _ = _replay(graph, "test-artifact", artifact, raw, {})
        changed_raw = list(raw)
        timestamp, value, collected, lag, quality = changed_raw[-1]
        changed_raw[-1] = (timestamp, value + 500.0, collected, lag, quality)
        changed, _ = _replay(graph, "test-artifact", artifact, changed_raw, {})

        self.assertTrue(original)
        self.assertTrue(changed)
        original_last = original[-1]
        changed_last = changed[-1]
        self.assertEqual(original_last["timestamp_ms"], changed_last["timestamp_ms"])
        self.assertNotEqual(original_last["actual_raw"], changed_last["actual_raw"])
        for field in ("seasonal_base", "near_expected", "middle_expected", "reference_expected"):
            self.assertEqual(original_last[field], changed_last[field], field)
        self.assertEqual(original_last["status"], "WARMUP")
        self.assertEqual(changed_last["status"], "WARMUP")


if __name__ == "__main__":
    unittest.main()
