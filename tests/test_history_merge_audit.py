"""Regression tests for History merge canonical-grid coverage accounting."""
from __future__ import annotations

import unittest

from history_collector.merge import _grid_coverage_audit


class HistoryMergeCoverageTests(unittest.TestCase):
    def test_off_grid_rows_do_not_inflate_observed_slot_coverage(self):
        result = _grid_coverage_audit(
            [60_000, 76_000],
            expected_start_ms=60_000,
            expected_end_ms=180_000,
        )
        self.assertEqual(result["expected_slots"], 2)
        self.assertEqual(result["observed_grid_slots"], 1)
        self.assertEqual(result["missing_grid_slots"], 1)
        self.assertEqual(result["off_grid_rows"], 1)
        self.assertEqual(result["coverage_ratio"], 0.5)

    def test_requested_range_with_no_usable_grid_samples_reports_the_full_gap(self):
        result = _grid_coverage_audit(
            [76_000, 196_000],
            expected_start_ms=60_000,
            expected_end_ms=300_000,
        )
        self.assertEqual(result["expected_slots"], 3)
        self.assertEqual(result["observed_grid_slots"], 0)
        self.assertEqual(result["missing_grid_slots"], 3)
        self.assertEqual(result["gap_count"], 1)
        self.assertEqual(result["largest_gap_slots"], 3)
        self.assertEqual(result["gap_ranges"][0]["missing_slots"], 3)

    def test_near_grid_jitter_is_still_counted_once(self):
        result = _grid_coverage_audit(
            [60_000, 62_000, 180_000],
            expected_start_ms=60_000,
            expected_end_ms=180_000,
        )
        self.assertEqual(result["observed_grid_slots"], 2)
        self.assertEqual(result["off_grid_rows"], 0)
        self.assertEqual(result["coverage_ratio"], 1.0)


if __name__ == "__main__":
    unittest.main()
