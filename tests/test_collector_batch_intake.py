from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from collector.bus import PointBus
from collector.events import EventStore
from collector.runner import _collect_series_once


class MultiPointCollectionTests(unittest.TestCase):
    def test_collect_persists_all_rows_oldest_first_and_overlap_is_idempotent(self) -> None:
        now_ms = time.time_ns() // 1_000_000
        latest_ms = (now_ms // 120_000) * 120_000 + 60_000
        if latest_ms > now_ms:
            latest_ms -= 120_000
        timestamps = [latest_ms - (9 - index) * 120_000 for index in range(10)]
        values = [float(1_000 + index) for index in range(10)]
        payload = {"results": {"A": {"frames": [{
            "schema": {"fields": [
                {"name": "time", "type": "time"},
                {"name": "Metric", "type": "number"},
            ]},
            "data": {"values": [list(reversed(timestamps)), list(reversed(values))]},
        }]}}}

        class FakeGrafanaClient:
            endpoint_name = "main"

            def query(self, _body):
                return payload

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bus = PointBus(root / "bus.sqlite", "points_multi")
            events = EventStore(root / "events.sqlite")
            cfg = {"defaults": {
                "time_field_names": ["time"],
                "value_field_names": ["Metric"],
            }}
            series = {
                "series_id": "TEST_MULTI_POINT",
                "bus_table": "points_multi",
                "query_file": "test_multi.json",
                "time_field_names": ["time"],
                "value_field_names": ["Metric"],
                "schedule": {
                    "expected_lag_seconds": 300,
                    "stale_slack_seconds": 120,
                    "stale_error_slack_seconds": 300,
                },
            }
            _client, first = _collect_series_once(
                cfg, FakeGrafanaClient(), bus, events, series, phase_sec=60, query_body={}
            )
            self.assertEqual(first["row_count"], 10)
            self.assertEqual(first["inserted_count"], 10)
            self.assertEqual(first["duplicate_count"], 0)
            self.assertTrue(first["inserted"])

            with sqlite3.connect(bus.db_path) as conn:
                rows = conn.execute(
                    "SELECT timestamp_ms, value FROM points_multi ORDER BY id"
                ).fetchall()
            self.assertEqual([row[0] for row in rows], timestamps)
            self.assertEqual([row[1] for row in rows], values)

            _client, second = _collect_series_once(
                cfg, FakeGrafanaClient(), bus, events, series, phase_sec=60, query_body={}
            )
            self.assertEqual(second["row_count"], 10)
            self.assertEqual(second["inserted_count"], 0)
            self.assertEqual(second["duplicate_count"], 10)
            self.assertFalse(second["inserted"])
            self.assertEqual(bus.stats()["total"], 10)


if __name__ == "__main__":
    unittest.main()
