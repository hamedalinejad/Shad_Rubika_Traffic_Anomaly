"""Read-only Collector V4 source snapshot quality and timestamp contracts."""
from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from collector_v4.storage import GraphStore
from collector_v4.baseline_source import (
    _read_only, create_graph_snapshot, read_graph_points, read_graph_revision_token,
)

GRAPH = {
    "graph_id": "test_graph",
    "display_name": "Test",
    "series_id": "TEST",
    "query_file": "unused.json",
    "itemid": "1",
}


class CollectorV4BaselineSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temp.name)
        self.store = GraphStore(
            GRAPH, root=self.project_root / "data" / "graphs", hot_days=100
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_snapshot_retries_a_transient_permission_denial(self):
        with patch(
            "collector_v4.baseline_source._read_graph_points_once",
            side_effect=[PermissionError(13, "Permission denied"), ([], {"snapshot": "ok"})],
        ) as read_once:
            rows, audit = read_graph_points(
                GRAPH, project_root=self.project_root, now_ms=int(time.time() * 1000)
            )
        self.assertEqual(rows, [])
        self.assertEqual(audit, {"snapshot": "ok"})
        self.assertEqual(read_once.call_count, 2)

    def test_read_only_retries_a_transient_permission_denial(self):
        real_connect = sqlite3.connect
        calls = 0

        def connect_with_one_transient_denial(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError(13, "Permission denied")
            return real_connect(*args, **kwargs)

        with patch(
            "collector_v4.baseline_source.sqlite3.connect",
            side_effect=connect_with_one_transient_denial,
        ):
            connection = _read_only(self.store.hot_path)
        try:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM raw_points").fetchone()[0],
                0,
            )
            self.assertEqual(calls, 2)
        finally:
            connection.close()

    def test_odd_minute_delayed_samples_and_historical_backfill_are_eligible(self):
        now_ms = int(time.time() * 1000)
        base = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000 + 4_000
        backfill_ts = base - 10 * 86_400_000
        stale_ts = base - 86_400_000
        future_ts = now_ms + 300_000
        conflict_ts = base + 120_000

        self.store.insert_points(
            [(base, "100.25"), (conflict_ts, "200.5")],
            "test-query",
            max_source_lag_seconds=1800,
        )
        self.store.insert_points(
            [(backfill_ts, "90.5")],
            "test-query",
            historical_backfill=True,
        )
        self.store.insert_points(
            [(stale_ts, "80.5")],
            "test-query",
            max_source_lag_seconds=1,
        )
        self.store.insert_points(
            [(future_ts, "70.5")],
            "test-query",
            future_tolerance_seconds=0,
        )
        self.store.insert_points(
            [(conflict_ts, "201.5")],
            "different-query",
        )

        with sqlite3.connect(self.store.hot_path) as conn:
            revision_before = conn.execute(
                "SELECT revision FROM raw_data_revision WHERE id=1"
            ).fetchone()[0]

        rows, audit = read_graph_points(GRAPH, project_root=self.project_root, now_ms=now_ms)
        by_ts = {row["timestamp_ms"]: row for row in rows}

        self.assertIn(base, by_ts)
        self.assertIn(backfill_ts, by_ts)
        self.assertEqual(by_ts[base]["timestamp_ms"], base)  # exact source ms retained
        self.assertEqual(by_ts[base]["value_raw"], "100.25")  # exact source text retained
        self.assertEqual(by_ts[base]["baseline_slot_offset_ms"], 4_000)
        self.assertEqual(by_ts[backfill_ts]["source_quality"], "historical_backfill")
        self.assertNotIn(stale_ts, by_ts)
        self.assertNotIn(future_ts, by_ts)
        self.assertNotIn(conflict_ts, by_ts)
        self.assertEqual(audit["rows_excluded_by_reason"]["stale"], 1)
        self.assertEqual(audit["rows_excluded_by_reason"]["future_timestamp"], 1)
        self.assertEqual(audit["rows_excluded_by_reason"]["conflict"], 1)

        with sqlite3.connect(self.store.hot_path) as conn:
            revision_after = conn.execute(
                "SELECT revision FROM raw_data_revision WHERE id=1"
            ).fetchone()[0]
        self.assertEqual(revision_before, revision_after)

    def test_revision_token_is_stable_and_changes_with_raw_telemetry(self):
        first = read_graph_revision_token(GRAPH, project_root=self.project_root)
        repeated = read_graph_revision_token(GRAPH, project_root=self.project_root)
        self.assertIsNotNone(first)
        self.assertEqual(first, repeated)

        now_ms = int(time.time() * 1000)
        ts = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000
        self.store.insert_points([(ts, "123.5")], "revision-test")
        after_insert = read_graph_revision_token(GRAPH, project_root=self.project_root)
        self.assertNotEqual(first, after_insert)

        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE raw_points SET value=?, value_raw=? WHERE timestamp_ms=?",
                (124.5, "124.5", ts),
            )
            conn.commit()
        after_update = read_graph_revision_token(GRAPH, project_root=self.project_root)
        self.assertNotEqual(after_insert, after_update)

    def test_hot_cold_overlap_with_different_values_is_excluded_as_conflict(self):
        now_ms = int(time.time() * 1000)
        ts = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000
        self.store.insert_points([(ts, "10")], "test-query")
        with sqlite3.connect(self.store.cold_path) as conn:
            conn.execute(
                "INSERT INTO raw_points(timestamp_ms,value,collected_at_utc,source_lag_seconds,grid_status,query_hash,value_raw) "
                "VALUES(?,?,?,?,?,?,?)",
                (ts, 11.0, "test", 0.0, "accepted", "test-query", "11"),
            )
            conn.commit()

        rows, audit = read_graph_points(GRAPH, project_root=self.project_root, now_ms=now_ms)
        self.assertNotIn(ts, {row["timestamp_ms"] for row in rows})
        self.assertEqual(audit["cross_store_value_mismatches"], 1)
        self.assertEqual(audit["rows_excluded_by_reason"]["conflict"], 1)

    def test_read_only_store_does_not_create_graph_directory(self):
        graph_root = self.project_root / "read-only-graphs"
        store = GraphStore(GRAPH, root=graph_root, initialize=False)
        self.assertFalse(store.root.exists())

    def test_snapshot_lock_uses_writable_fallback_when_primary_lock_is_denied(self):
        store = GraphStore(
            GRAPH, root=self.project_root / "fallback-graphs", initialize=False
        )
        primary, fallback = store._lock_paths(".snapshot.lock")
        real_open = open

        def deny_primary(path, mode="r", *args, **kwargs):
            if Path(path) == primary:
                raise PermissionError(13, "Permission denied", str(primary))
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=deny_primary):
            with store.data_snapshot_lock(wait_seconds=1):
                self.assertTrue(fallback.is_file())
        self.assertFalse(primary.exists())

    def test_snapshot_builder_raises_history_policy_error_not_name_error(self):
        config_dir = self.project_root / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "baseline.json").write_text(
            '{"algorithm":{"formula_v3":{"level_profile_policy":{"minimum_history_days":98},'
            '"minimum_source_coverage_ratio":0.98}}}',
            encoding="utf-8",
        )
        registry_dir = self.project_root / "collector_v4"
        registry_dir.mkdir(parents=True, exist_ok=True)
        (registry_dir / "registry.json").write_text('{"graphs":[]}', encoding="utf-8")
        with patch(
            "collector_v4.baseline_source.load_v4_registry",
            return_value={"TEST": GRAPH},
        ):
            with self.assertRaisesRegex(RuntimeError, "at least 98 days"):
                create_graph_snapshot(
                    "TEST", self.project_root / "snapshots",
                    project_root=self.project_root,
                    lower_ms=1_000,
                    upper_ms=2_000,
                )

    def test_hot_cold_insert_and_read_survive_denied_primary_snapshot_lock(self):
        primary, fallback = self.store._lock_paths(".snapshot.lock")
        real_open = open

        def deny_primary(path, mode="r", *args, **kwargs):
            if Path(path) == primary:
                raise PermissionError(13, "Permission denied", str(primary))
            return real_open(path, mode, *args, **kwargs)

        now_ms = int(time.time() * 1000)
        timestamp = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000
        with patch("builtins.open", side_effect=deny_primary):
            inserted = self.store.insert_points([(timestamp, "123.5")], "query")
            rows, _audit = read_graph_points(
                GRAPH, project_root=self.project_root, now_ms=now_ms
            )
        self.assertEqual(inserted["inserted"], 1)
        self.assertIn(timestamp, {row["timestamp_ms"] for row in rows})
        self.assertTrue(fallback.is_file())


if __name__ == "__main__":
    unittest.main()
