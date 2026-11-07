from __future__ import annotations

import unittest

from collector.extract import GrafanaQueryError
from collector.runner import _event_kind_from_error


class GrafanaQueryFailureEventTests(unittest.TestCase):
    def test_sql_execution_error_uses_query_fail_event_type(self) -> None:
        self.assertEqual(
            _event_kind_from_error(GrafanaQueryError("Incorrect syntax near ')'.")),
            "query_fail",
        )


if __name__ == "__main__":
    unittest.main()
