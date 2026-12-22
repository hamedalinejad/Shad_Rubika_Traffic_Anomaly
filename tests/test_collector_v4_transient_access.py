from __future__ import annotations

import builtins
import errno
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector_v4.baseline_source_v4 import _read_only
from collector_v4.storage import GraphStore


class CollectorV4TransientAccessTests(unittest.TestCase):
    def test_snapshot_lock_retries_transient_permission_denial_on_lock_file_open(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            graph = {
                "graph_id": "test_sessions",
                "series_id": "SHAD_RUBIKA_SESSIONS",
                "display_name": "Test Sessions",
                "query_file": "test.json",
                "itemid": "test-item",
            }
            store = GraphStore(graph, root=root / "graphs", initialize=False)
            lock_path = store.root / ".snapshot.lock"
            original_open = builtins.open
            attempts = {"count": 0}

            def transient_open(file, *args, **kwargs):
                if Path(file) == lock_path and attempts["count"] < 2:
                    attempts["count"] += 1
                    raise PermissionError(errno.EACCES, "Permission denied")
                return original_open(file, *args, **kwargs)

            with patch("builtins.open", side_effect=transient_open):
                with store.data_snapshot_lock(wait_seconds=2):
                    self.assertTrue(True)

            self.assertEqual(attempts["count"], 2)

    def test_read_only_sqlite_retries_transient_permission_denial(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "sessions.sqlite"
            with sqlite3.connect(path) as conn:
                conn.execute("CREATE TABLE raw_points(timestamp_ms INTEGER PRIMARY KEY, value REAL)")
                conn.execute("INSERT INTO raw_points VALUES(1, 30_000_000)")

            original_connect = sqlite3.connect
            attempts = {"count": 0}

            def transient_connect(*args, **kwargs):
                if attempts["count"] < 2:
                    attempts["count"] += 1
                    raise PermissionError(errno.EACCES, "Permission denied")
                return original_connect(*args, **kwargs)

            with patch("collector_v4.baseline_source_v4.sqlite3.connect", side_effect=transient_connect):
                conn = _read_only(path)
                try:
                    self.assertEqual(conn.execute("SELECT value FROM raw_points WHERE timestamp_ms=1").fetchone()[0], 30_000_000)
                finally:
                    conn.rollback()
                    conn.close()

            self.assertEqual(attempts["count"], 2)

    def test_persistent_permission_error_is_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "sessions.sqlite"
            with sqlite3.connect(path):
                pass
            with patch("collector_v4.baseline_source_v4._READ_RETRY_DELAYS_SECONDS", (0.001,) * 6), patch(
                "collector_v4.baseline_source_v4.sqlite3.connect",
                side_effect=PermissionError(errno.EACCES, "Permission denied"),
            ):
                with self.assertRaises(PermissionError):
                    _read_only(path)


if __name__ == "__main__":
    unittest.main()
