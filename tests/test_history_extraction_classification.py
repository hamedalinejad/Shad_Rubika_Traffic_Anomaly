from __future__ import annotations

import unittest
from datetime import timedelta, timezone
from decimal import Decimal

from history_collector.extract import (
    NoSourceDataError,
    ResponseExtractionError,
    extract_points,
)


class HistoryExtractionClassificationTests(unittest.TestCase):
    tz = timezone(timedelta(hours=3, minutes=30))

    def test_successful_empty_result_frames_are_no_source_data(self) -> None:
        with self.assertRaises(NoSourceDataError):
            extract_points({"results": {"A": {"status": 200, "frames": []}}}, self.tz)

    def test_structured_zero_row_frame_is_no_source_data(self) -> None:
        payload = {
            "results": {
                "A": {
                    "status": 200,
                    "frames": [{
                        "schema": {"fields": [
                            {"name": "clock*1000", "type": "time"},
                            {"name": "value", "type": "number"},
                        ]},
                        "data": {"values": [[], []]},
                    }],
                }
            }
        }
        with self.assertRaises(NoSourceDataError):
            extract_points(payload, self.tz)

    def test_empty_schema_and_empty_values_are_no_source_data(self) -> None:
        payload = {
            "results": {
                "A": {
                    "status": 200,
                    "frames": [{
                        "schema": {"fields": []},
                        "data": {"values": []},
                    }],
                }
            }
        }
        with self.assertRaises(NoSourceDataError):
            extract_points(payload, self.tz)

    def test_non_empty_frame_with_invalid_timestamp_is_not_empty_data(self) -> None:
        payload = {
            "results": {
                "A": {
                    "status": 200,
                    "frames": [{
                        "schema": {"fields": [
                            {"name": "clock*1000", "type": "time"},
                            {"name": "value", "type": "number"},
                        ]},
                        "data": {"values": [["not-a-time"], ["9876"]]},
                    }],
                }
            }
        }
        with self.assertRaises(ResponseExtractionError) as caught:
            extract_points(payload, self.tz)
        self.assertNotIsInstance(caught.exception, NoSourceDataError)
        self.assertIn("non-empty frames", str(caught.exception))

    def test_inconsistent_frame_column_lengths_fail_instead_of_truncating(self) -> None:
        payload = {
            "results": {
                "A": {
                    "status": 200,
                    "frames": [{
                        "schema": {"fields": [
                            {"name": "clock*1000", "type": "time"},
                            {"name": "value", "type": "number"},
                        ]},
                        "data": {"values": [[1800000000000, 1800000000120], [100]]},
                    }],
                }
            }
        }
        with self.assertRaisesRegex(ResponseExtractionError, "inconsistent row counts"):
            extract_points(payload, self.tz)

    def test_successful_frame_preserves_integer_values_as_text(self) -> None:
        payload = {
            "results": {
                "A": {
                    "status": 200,
                    "frames": [{
                        "schema": {"fields": [
                            {"name": "clock*1000", "type": "time"},
                            {"name": "value", "type": "number"},
                        ]},
                        "data": {"values": [[1800000000000], [9007199254740993]]},
                    }],
                }
            }
        }
        rows, invalid = extract_points(payload, self.tz)
        self.assertEqual(invalid, 0)
        self.assertEqual(rows[0]["value"], "9007199254740993")

    def test_missing_frames_or_failed_status_are_not_empty_data(self) -> None:
        with self.assertRaises(ResponseExtractionError):
            extract_points({"results": {"A": {"status": 200}}}, self.tz)
        with self.assertRaises(ResponseExtractionError):
            extract_points({"results": {"A": {"status": 500, "frames": []}}}, self.tz)

    def test_legacy_fields_shape_is_still_supported(self) -> None:
        payload = {
            "results": {
                "A": {
                    "status": 200,
                    "frames": [{
                        "fields": [
                            {"name": "clock*1000", "values": [1800000000000]},
                            {"name": "value", "values": [1234]},
                        ],
                    }],
                }
            }
        }
        rows, invalid = extract_points(payload, self.tz)
        self.assertEqual(invalid, 0)
        self.assertEqual(rows[0]["value"], "1234")


if __name__ == "__main__":
    unittest.main()
