"""Focused regression tests for Shad/Rubika downtime catch-up query construction."""
from __future__ import annotations

import unittest

from collector.runner import _build_history_recovery_query_body


class HistoryRecoveryQueryTests(unittest.TestCase):
    def setUp(self):
        self.series = {
            "series_id": "SHAD_RUBIKA_TRAFFIC",
            "itemid": "771910",
            "source_dataset": "zabbix",
            "source_table": "history_uint",
            "schedule": {"source_interval_seconds": 120},
            "history_recovery": {
                "enabled": True,
                "initial_lookback_seconds": 900,
                "overlap_seconds": 300,
                "max_data_points": 1_000_000,
                "time_column": "clock",
                "value_column": "value",
                "value_alias": "Shad-Traffic",
            },
        }
        self.body = {
            "from": "now-15m",
            "to": "now",
            "queries": [{"rawSql": "SELECT old query", "format": "table", "maxDataPoints": 50}],
        }

    def test_restart_recovery_starts_from_last_persisted_timestamp_with_overlap(self):
        latest_saved_ms = 1_700_000_000_000
        now_ms = latest_saved_ms + 5 * 60 * 60 * 1000

        recovered, window = _build_history_recovery_query_body(
            self.series, self.body, latest_saved_ms, now_ms=now_ms
        )

        self.assertEqual(window, (latest_saved_ms - 300_000, now_ms))
        sql = recovered["queries"][0]["rawSql"]
        self.assertIn("FROM `zabbix`.`history_uint`", sql)
        self.assertIn("WHERE `itemid` = 771910", sql)
        self.assertIn(f"`clock` >= {(latest_saved_ms - 300_000) // 1000}", sql)
        self.assertIn(f"`clock` < {now_ms // 1000 + 1}", sql)
        self.assertIn("ORDER BY `clock` ASC", sql)
        self.assertNotIn("LIMIT", sql.upper())
        self.assertEqual(recovered["from"], str(window[0]))
        self.assertEqual(recovered["to"], str(window[1]))
        self.assertEqual(self.body["queries"][0]["rawSql"], "SELECT old query")

    def test_first_collection_uses_configured_initial_lookback(self):
        now_ms = 1_700_000_000_000
        recovered, window = _build_history_recovery_query_body(
            self.series, self.body, None, now_ms=now_ms
        )
        self.assertEqual(window, (now_ms - 900_000, now_ms))
        self.assertEqual(recovered["queries"][0]["maxDataPoints"], 50)

    def test_unsafe_source_table_is_rejected(self):
        unsafe = dict(self.series, source_table="history_uint; DROP TABLE points")
        with self.assertRaises(ValueError):
            _build_history_recovery_query_body(
                unsafe, self.body, None, now_ms=1_700_000_000_000
            )


if __name__ == "__main__":
    unittest.main()
