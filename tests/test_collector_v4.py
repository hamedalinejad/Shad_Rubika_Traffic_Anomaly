"""Offline contracts for the isolated Formula V4 collector."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector_v4 import collector
from collector_v4.storage import GraphStore


class FormulaV4CollectorTests(unittest.TestCase):
    def test_fetch_preserves_duplicate_timestamps_for_conflict_detection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            query_path = root / "query.json"
            query_path.write_text(json.dumps({
                "from": "now-15m",
                "to": "now",
                "queries": [{
                    "rawSql": "SELECT clock*1000 FROM zabbix.history_uint WHERE itemid = '1'",
                    "datasource": {"type": "mysql", "uid": "test"},
                }],
            }), encoding="utf-8")
            graph = {
                "graph_id": "test_graph",
                "query_file": "query.json",
                "itemid": "1",
                "value_alias": "test-value",
            }

            class FakeClient:
                def query(self, _body):
                    return {"results": {"A": {"frames": []}}}

            with patch.object(collector, "ROOT", root), patch.object(
                collector, "extract_points",
                side_effect=[[(1000, 1.0), (1000, 2.0)], [(2000, 3.0)]],
            ):
                points = collector._fetch(FakeClient(), graph, 0, 172800000, 1)

            self.assertEqual(points, [(1000, 1.0), (1000, 2.0), (2000, 3.0)])

    def test_storage_marks_off_grid_and_checks_cold_duplicates(self):
        graph = {
            "graph_id": "test_graph",
            "display_name": "Test",
            "series_id": "TEST",
            "query_file": "unused.json",
            "itemid": "1",
        }
        with tempfile.TemporaryDirectory() as temp:
            store = GraphStore(graph, root=Path(temp), hot_days=100)
            on_grid = 1_700_000_040_000
            off_grid = on_grid + 60_000
            inserted, conflicts = store.insert_points(
                [(on_grid, 10.0), (on_grid, 10.0), (on_grid, 11.0), (off_grid, 12.0)],
                "query-hash",
                120_000,
                60_000,
            )
            self.assertEqual(inserted, 2)
            self.assertEqual(conflicts, 1)

            with sqlite3.connect(store.hot_path) as conn:
                statuses = dict(conn.execute(
                    "SELECT timestamp_ms, grid_status FROM raw_points"
                ))
                self.assertEqual(statuses[on_grid], "on_grid")
                self.assertEqual(statuses[off_grid], "off_grid")

            store.move_expired(now_ms=on_grid + 200 * 86_400_000)
            inserted_again, conflicts_again = store.insert_points(
                [(on_grid, 99.0)], "new-query-hash", 120_000, 60_000
            )
            self.assertEqual(inserted_again, 0)
            self.assertEqual(conflicts_again, 1)
            with sqlite3.connect(store.cold_path) as conn:
                stored = conn.execute(
                    "SELECT value FROM raw_points WHERE timestamp_ms=?", (on_grid,)
                ).fetchone()
            self.assertEqual(stored[0], 10.0)


if __name__ == "__main__":
    unittest.main()
