from __future__ import annotations

import unittest

from collector.extract import ExtractError, NoDataError, extract_last_point


class GrafanaResponseClassificationTests(unittest.TestCase):
    def test_empty_results_object_is_malformed_not_source_no_data(self) -> None:
        with self.assertRaises(ExtractError) as caught:
            extract_last_point({"results": {}}, ["time"], ["value"])
        self.assertNotIsInstance(caught.exception, NoDataError)
        self.assertIn("empty 'results' object", str(caught.exception))

    def test_result_block_without_frames_array_is_malformed(self) -> None:
        with self.assertRaises(ExtractError) as caught:
            extract_last_point({"results": {"A": {"status": 200}}}, ["time"], ["value"])
        self.assertNotIsInstance(caught.exception, NoDataError)
        self.assertIn("frames array", str(caught.exception))

    def test_unstructured_frame_is_extraction_error_not_source_no_data(self) -> None:
        payload = {"results": {"A": {"status": 200, "frames": [{}]}}}
        with self.assertRaises(ExtractError) as caught:
            extract_last_point(payload, ["time"], ["value"])
        self.assertNotIsInstance(caught.exception, NoDataError)
        self.assertIn("malformed structure", str(caught.exception))

    def test_structured_empty_frame_is_source_no_data(self) -> None:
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
        with self.assertRaises(NoDataError):
            extract_last_point(payload, ["time"], ["value"])


if __name__ == "__main__":
    unittest.main()
