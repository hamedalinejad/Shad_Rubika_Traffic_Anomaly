"""Bounded Windows sharing-violation retry tests for read-only Collector V4 SQLite."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector_v4 import baseline_source


class CollectorV4PermissionRetryTests(unittest.TestCase):
    def test_retries_only_transient_windows_sharing_violation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "raw.sqlite"
            real = sqlite3.connect(path)
            real.execute("CREATE TABLE raw_points(timestamp_ms INTEGER PRIMARY KEY, value REAL)")
            real.commit()
            sharing = PermissionError(13, "sharing violation")
            sharing.winerror = 32
            with (
                patch.object(baseline_source.sys, "platform", "win32"),
                patch.object(baseline_source.sqlite3, "connect", side_effect=[sharing, real]),
                patch.object(baseline_source.time, "sleep") as sleep,
            ):
                connection = baseline_source._read_only(path)
            self.assertIs(connection, real)
            sleep.assert_called_once_with(0.1)
            connection.close()

    def test_nontransient_permission_error_includes_exact_database_path(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "raw.sqlite"
            connection = sqlite3.connect(path)
            connection.close()
            denied = PermissionError(13, "access denied")
            denied.winerror = 5
            with (
                patch.object(baseline_source.sys, "platform", "win32"),
                patch.object(baseline_source.sqlite3, "connect", side_effect=denied),
            ):
                with self.assertRaises(PermissionError) as caught:
                    baseline_source._read_only(path)
            message = str(caught.exception)
            self.assertIn(str(path), message)
            self.assertIn("winerror=5", message)
            self.assertIn("attempt=1/3", message)


if __name__ == "__main__":
    unittest.main()
