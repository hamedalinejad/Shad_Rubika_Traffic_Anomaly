from __future__ import annotations

import unittest

from history_collector.extract import NoSourceDataError, ResponseExtractionError
from history_collector.runner import _is_empty_extraction_error


class HistoryAdaptiveErrorClassificationTests(unittest.TestCase):
    def test_only_typed_empty_source_response_triggers_adaptive_window_retry(self) -> None:
        self.assertTrue(_is_empty_extraction_error(NoSourceDataError("no rows")))
        self.assertFalse(
            _is_empty_extraction_error(
                ResponseExtractionError("Grafana returned non-empty frames but no usable timestamp/value rows")
            )
        )
        self.assertFalse(
            _is_empty_extraction_error(
                ResponseExtractionError("Grafana query result error: Incorrect syntax")
            )
        )


if __name__ == "__main__":
    unittest.main()
