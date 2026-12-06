"""CSV import contracts for V4 raw history ingestion."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import patch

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

    def test_import_holds_snapshot_lock_across_store_initialization_and_publish(self):
        from dashboard_api import graph_import

        events = []

        class FakeStore:
            @contextmanager
            def single_instance_lock(self, wait_seconds=0):
                events.append("writer-enter")
                try:
                    yield
                finally:
                    events.append("writer-exit")

            @contextmanager
            def data_snapshot_lock(self, wait_seconds=0):
                events.append("snapshot-enter")
                try:
                    yield
                finally:
                    events.append("snapshot-exit")

            def initialize(self):
                events.append("initialize")

        store = FakeStore()

        def fake_import(*args, **kwargs):
            events.append("import")
            self.assertIs(kwargs.get("store"), store)
            return {"status": "success"}

        with patch("collector_v4.storage.GraphStore", return_value=store), patch.object(
            graph_import, "_import_unlocked", side_effect=fake_import
        ):
            result = graph_import._import(
                {"graph_id": "test"}, {"hot_days": 100}, [(1, Decimal("1"))],
                1, 0,
            )

        self.assertEqual(result["status"], "success")
        self.assertEqual(events, [
            "writer-enter", "snapshot-enter", "initialize", "import",
            "snapshot-exit", "writer-exit",
        ])

    def test_conflict_only_csv_is_retained_for_conflict_logging(self):
        csv_text = "timestamp,value\n1700000000,10\n1700000000,11\n"
        points, _rows, _invalid, _duplicates, conflicts = _read_csv(csv_text)
        self.assertEqual(points, [])
        self.assertEqual(conflicts, [(1700000000000, 10.0, 11.0)])


if __name__ == "__main__":
    unittest.main()
