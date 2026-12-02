"""CSV import contracts for V4 raw history ingestion."""
from __future__ import annotations

import unittest
from decimal import Decimal

from dashboard_api.graph_import import _read_csv, _timestamp


class FormulaV4CsvImportTests(unittest.TestCase):
    def test_microsecond_epoch_is_reduced_to_exact_milliseconds(self):
        self.assertEqual(_timestamp("1700000000123456"), 1700000000123)

    def test_conflicting_duplicate_timestamps_are_not_arbitrarily_selected(self):
        csv_text = (
            "timestamp,value\n"
            "1700000000,10\n"
            "1700000000,10\n"
            "1700000000,12\n"
            "1700000001,20\n"
        )
        points, rows, invalid, duplicates, conflicts = _read_csv(csv_text)
        self.assertEqual(rows, 4)
        self.assertEqual(invalid, 0)
        self.assertEqual(duplicates, 1)
        self.assertEqual(points, [(1700000001000, 20.0)])
        self.assertEqual(conflicts, [(1700000000000, 10.0, 12.0)])

    def test_decimal_values_keep_precision_beyond_binary_float(self):
        csv_text = (
            "timestamp,value\n"
            "1700000000,9007199254740993.125\n"
        )
        points, _rows, invalid, _duplicates, _conflicts = _read_csv(csv_text)
        self.assertEqual(invalid, 0)
        self.assertEqual(points[0][1], Decimal("9007199254740993.125"))

    def test_future_dated_csv_rows_are_rejected(self):
        csv_text = (
            "timestamp,value\n"
            "1700000000,1\n"
            "4102444800000,2\n"
        )
        points, _rows, invalid, _duplicates, _conflicts = _read_csv(csv_text)
        self.assertEqual(invalid, 1)
        self.assertEqual(points, [(1700000000000, Decimal("1"))])

    def test_conflict_only_csv_is_retained_for_conflict_logging(self):
        csv_text = "timestamp,value\n1700000000,10\n1700000000,11\n"
        points, _rows, _invalid, _duplicates, conflicts = _read_csv(csv_text)
        self.assertEqual(points, [])
        self.assertEqual(conflicts, [(1700000000000, 10.0, 11.0)])


if __name__ == "__main__":
    unittest.main()
