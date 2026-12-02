"""Contracts for isolated Formula V4 experimental layers."""
from __future__ import annotations

import unittest

from dashboard_api.baseline_v4_experimental import (
    CausalReferenceVariants,
    annotate_experimental_layers,
    inject_scenario,
    run_injection_lab,
)


class FormulaV4ExperimentalTests(unittest.TestCase):
    def _point(self, index, z=0.0, actual=100.0, expected=100.0):
        return {
            "timestamp_ms": 1_700_000_000_000 + index * 120_000,
            "source_timestamp_ms": 1_700_000_000_000 + index * 120_000,
            "actual_raw": actual,
            "near_expected": expected,
            "near_z": z,
            "middle_z": z,
            "reference_z": z,
            "near_sigma": 2.0,
        }

    def test_detector_d1_and_d2_are_causal_and_review_only(self):
        points = [self._point(i, z=2.5) for i in range(2)]
        points.append(self._point(2, z=3.5, actual=104.0))
        result = annotate_experimental_layers(points)
        self.assertIn("D1", [item["id"] for item in result[2]["detectors"]])
        self.assertIn("D2", [item["id"] for item in result[2]["detectors"]])
        self.assertEqual(result[2]["detector_status"], "EXPERIMENTAL_UNCALIBRATED")
        self.assertTrue(result[2]["detector_event"])
        self.assertIsNotNone(result[2]["detector_event_id"])

    def test_detector_persistence_does_not_bridge_a_data_gap(self):
        points = [self._point(0, z=2.5), self._point(1, z=2.5), self._point(20, z=2.5)]
        result = annotate_experimental_layers(points)
        self.assertNotIn("D2", [item["id"] for item in result[-1]["detectors"]])

    def test_forecast_candidates_are_future_dated_and_compete_with_persistence(self):
        result = annotate_experimental_layers([self._point(0, z=0.0, actual=110.0, expected=100.0)])
        point = result[0]
        self.assertGreater(point["forecast_timestamp_1"], point["timestamp_ms"])
        self.assertEqual(point["forecast_persistence_1"], 110.0)
        self.assertLess(point["forecast_reversion_1"], point["forecast_persistence_1"])
        self.assertEqual(point["forecast_status"], "CANDIDATE_NOT_VALIDATED")

    def test_reference8_and_ewma_are_causal_and_use_matured_bucket_data(self):
        variants = CausalReferenceVariants()
        start = 1_700_000_000_000
        self.assertIsNone(variants.expected(start)["reference8"])
        for index in range(600):
            timestamp = start + index * 120_000
            variants.add_bucket(timestamp, float(index))
            current = variants.expected(timestamp + 10 * 60 * 1000)
            # No sample may enter either reference before the one-hour delay.
            if index < 30:
                self.assertIsNone(current["reference8"])
        ready = variants.expected(start + 21 * 60 * 60 * 1000)
        self.assertIsNotNone(ready["reference8"])
        self.assertIsNotNone(ready["reference_ewma"])
        self.assertGreaterEqual(ready["reference8_sample_count"], 8)
        stale = variants.expected(start + 24 * 60 * 60 * 1000)
        self.assertIsNone(stale["reference_ewma"])
        self.assertFalse(stale["reference_ewma_fresh"])

    def test_reference8_and_ewma_can_start_from_historical_seed_without_extra_warmup(self):
        variants = CausalReferenceVariants()
        target = 1_700_000_000_000
        # Historical completed two-minute buckets in [target-9h, target-1h].
        for index in range(12):
            variants.add_bucket(target - 60 * 60 * 1000 - index * 120_000, float(index))
        ready = variants.expected(target)
        self.assertIsNotNone(ready["reference8"])
        self.assertIsNotNone(ready["reference_ewma"])
        self.assertGreaterEqual(ready["reference8_sample_count"], 8)

    def test_injection_returns_derived_copy_and_does_not_mutate_source(self):
        source = [self._point(i) for i in range(8)]
        original = [dict(point) for point in source]
        changed = inject_scenario(
            source, kind="ramp", magnitude_pct=8, duration=4, start_index=2, seed=42
        )
        self.assertEqual(source, original)
        self.assertEqual(changed[1]["actual_raw"], 100.0)
        self.assertGreater(changed[5]["actual_raw"], changed[2]["actual_raw"])
        self.assertEqual(changed[5]["injection"]["seed"], 42)
        self.assertGreater(changed[5]["near_z"], source[5]["near_z"])

    def test_injection_lab_reports_detection_and_keeps_review_status(self):
        points = [
            {
                **self._point(index, z=0.0),
                "near_bias": 0.0,
            }
            for index in range(40)
        ]
        result = run_injection_lab(points, [{
            "kind": "step",
            "magnitude_pct": 8,
            "duration": 3,
            "start_index": 10,
            "seed": 7,
        }])
        self.assertEqual(result["scenario_count"], 1)
        self.assertEqual(result["detection_count"], 1)
        self.assertEqual(result["detection_rate"], 1.0)
        self.assertEqual(result["cases"][0]["detection_delay_samples"], 0)
        self.assertEqual(result["status"], "EXPERIMENTAL_UNCALIBRATED")

    def test_injection_rejects_invalid_scenarios(self):
        with self.assertRaises(ValueError):
            inject_scenario([self._point(0)], kind="unknown", magnitude_pct=1, duration=1, start_index=0)
        with self.assertRaises(ValueError):
            inject_scenario([self._point(0)], kind="step", magnitude_pct=1, duration=0, start_index=0)


if __name__ == "__main__":
    unittest.main()
