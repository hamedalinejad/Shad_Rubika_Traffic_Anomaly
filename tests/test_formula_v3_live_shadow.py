"""Focused contract tests for the Formula v3 live Shadow helpers."""
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.web_dashboard_live_formula_v3 import (
    _build_frozen_reference_points,
    _latest_ready_artifact_anchor,
    _normalise_observations,
    _slot,
)


class FormulaV3LiveShadowTests(unittest.TestCase):
    def test_two_minute_grid_phase_is_preserved(self):
        self.assertEqual(_slot(60_000), 60_000)
        self.assertEqual(_slot(180_000), 180_000)
        self.assertEqual(_slot(120_000), 60_000)
        self.assertEqual(_slot(240_000), 180_000)

    def test_conflicting_and_interpolated_observations_are_not_filled(self):
        frame = _normalise_observations([
            {"source_ts": 60_000, "raw_value": 10, "grid_status": "unknown"},
            {"source_ts": 180_000, "raw_value": 11, "grid_status": "interpolated"},
            {"source_ts": 180_001, "raw_value": 12, "grid_status": "unknown"},
            {"source_ts": 180_002, "raw_value": 13, "grid_status": "unknown"},
            {"source_ts": 300_000, "raw_value": 14, "grid_status": "unknown"},
        ])
        self.assertEqual(frame["baseline_slot_timestamp_ms"].tolist(), [60_000, 300_000])
        self.assertEqual(frame["value"].tolist(), [10.0, 14.0])

    def test_frozen_historical_reference_projects_saved_v3_parameters_onto_live_data(self):
        grid_ms = 120_000
        day_ms = 86_400_000
        week_ms = 7 * day_ms
        live_timestamp = 80 * week_ms + 60_000
        artifact_rows = []

        # Create all 42 exact seasonal reference candidates from the saved artifact.
        for week in range(1, 7):
            for offset in range(-3, 4):
                timestamp = live_timestamp - week * week_ms + offset * grid_ms
                artifact_rows.append({
                    "source_ts": timestamp,
                    "raw_value": 100.0 + week * 0.1 + offset * 0.01,
                    "grid_status": "unknown",
                    "artifact_status": "",
                    "level": None,
                    "m50": None,
                    "m80": None,
                })

        # The latest READY historical row supplies the fixed Level and quantiles.
        anchor_timestamp = live_timestamp - 60 * grid_ms
        artifact_rows.append({
            "source_ts": anchor_timestamp,
            "raw_value": 105.0,
            "grid_status": "unknown",
            "artifact_status": "READY",
            "level": 0.08,
            "m50": 0.50,
            "m80": 1.10,
            "level_sample_count": 700,
            "calibration_sample_count": 9_800,
        })

        # An interpolated candidate must not be used to calculate the weekly Base.
        artifact_rows[0]["grid_status"] = "interpolated"

        anchor = _latest_ready_artifact_anchor(artifact_rows)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["timestamp_ms"], anchor_timestamp)
        self.assertEqual(anchor["level"], 0.08)
        self.assertEqual(anchor["m50"], 0.50)
        self.assertEqual(anchor["m80"], 1.10)

        live_rows = [{
            "source_ts": live_timestamp,
            "raw_value": 130.0,
            "grid_status": "unknown",
        }]
        points, metadata = _build_frozen_reference_points(
            [live_timestamp],
            artifact_rows,
            live_rows,
            {"sigma_floor": 0.07},
            anchor,
        )

        self.assertEqual(metadata["mode"], "frozen_historical_v3_test_only")
        self.assertEqual(metadata["status"], "available")
        self.assertTrue(metadata["not_operational_ready"])
        self.assertEqual(metadata["anchor_timestamp_ms"], anchor_timestamp)
        self.assertEqual(len(points), 1)
        point = points[0]
        self.assertEqual(point["status"], "FROZEN_TEST")
        self.assertEqual(point["timestamp_ms"], live_timestamp)
        self.assertEqual(point["actual"], 130.0)
        self.assertIsNotNone(point["expected"])
        self.assertIsNotNone(point["lower_50"])
        self.assertIsNotNone(point["upper_50"])
        self.assertIsNotNone(point["lower_80"])
        self.assertIsNotNone(point["upper_80"])
        self.assertEqual(point["reference_count"], 41)
        self.assertEqual(point["level"], 0.08)
        self.assertEqual(point["m50"], 0.50)
        self.assertEqual(point["m80"], 1.10)
        self.assertEqual(point["anchor_timestamp_ms"], anchor_timestamp)
        self.assertNotEqual(point["status"], "READY")

    def test_frozen_historical_reference_requires_ready_artifact_anchor(self):
        points, metadata = _build_frozen_reference_points(
            [60_000],
            [{"source_ts": 1, "raw_value": 10.0, "grid_status": "unknown"}],
            [],
            {"sigma_floor": 0.07},
        )

        self.assertEqual(points, [])
        self.assertEqual(metadata["status"], "unavailable")
        self.assertTrue(metadata["not_operational_ready"])


if __name__ == "__main__":
    unittest.main()
