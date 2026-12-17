"""Read-only Collector V4 source snapshot quality and timestamp contracts."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

import pandas as pd

from collector_v4.storage import GraphStore
from collector_v4.baseline_source import (
    create_graph_snapshot,
    read_graph_points,
    read_graph_revision_token,
    read_graph_storage_summary,
    read_initial_backfill_health,
    read_paired_model_window_health,
    _initial_backfill_chunk_ranges,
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

    def test_initial_backfill_health_reports_unresolved_sessions_chunks(self):
        now_ms = int(time.time() * 1000)
        start_ms = now_ms - 10 * 86_400_000
        end_ms = now_ms
        ranges = _initial_backfill_chunk_ranges(start_ms, end_ms, 5)
        self.store.metadata_path.write_text(
            json.dumps({
                "initial_collection": {
                    "status": "partial_history",
                    "requested_from_ms": start_ms,
                    "requested_to_ms": end_ms,
                    "chunk_days": 5,
                },
                "last_collection_status": "partial_history",
            }),
            encoding="utf-8",
        )
        for index, (chunk_start, chunk_end) in enumerate(ranges):
            self.store.record_chunk(
                chunk_start, chunk_end,
                "success" if index == 0 else "blocked",
                historical_backfill=True, attempts=1,
                error=None if index == 0 else "Grafana HTTP 401",
            )

        health = read_initial_backfill_health(GRAPH, project_root=self.project_root)

        self.assertFalse(health["ready"])
        self.assertEqual(health["expected_initial_chunks"], len(ranges))
        self.assertEqual(health["successful_initial_chunks"], 1)
        self.assertEqual(health["unresolved_initial_chunk_count"], len(ranges) - 1)
        self.assertEqual(health["blocked_initial_chunks"], len(ranges) - 1)
        self.assertIn("Grafana HTTP 401", health["unresolved_initial_chunks"][0]["last_error"])

    def test_initial_backfill_health_accepts_only_complete_exact_chunk_ledger(self):
        now_ms = int(time.time() * 1000)
        start_ms = now_ms - 10 * 86_400_000
        end_ms = now_ms
        ranges = _initial_backfill_chunk_ranges(start_ms, end_ms, 5)
        self.store.metadata_path.write_text(
            json.dumps({
                "initial_collection": {
                    "status": "success",
                    "requested_from_ms": start_ms,
                    "requested_to_ms": end_ms,
                    "chunk_days": 5,
                },
                "last_collection_status": "success",
            }),
            encoding="utf-8",
        )
        for chunk_start, chunk_end in ranges:
            self.store.record_chunk(
                chunk_start, chunk_end, "success",
                historical_backfill=True, attempts=1,
            )

        health = read_initial_backfill_health(GRAPH, project_root=self.project_root)

        self.assertTrue(health["ready"])
        self.assertTrue(health["initial_chunk_ledger_complete"])
        self.assertEqual(health["unresolved_initial_chunk_count"], 0)

    def test_window_readiness_reports_raw_rows_excluded_by_quality_and_conflicts(self):
        now_ms = int(time.time() * 1000)
        lower_ms = now_ms - 2 * 86_400_000
        upper_ms = now_ms
        first_slot = lower_ms + ((60_000 - lower_ms) % 120_000)
        timestamps = [first_slot, first_slot + 120_000, first_slot + 240_000]
        self.store.insert_points(
            [(timestamp, 100.0 + index) for index, timestamp in enumerate(timestamps)],
            "quality-audit-test",
            historical_backfill=True,
        )
        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE raw_points SET grid_status='invalid' WHERE timestamp_ms=?",
                (timestamps[1],),
            )
            conn.execute(
                """INSERT INTO conflicts(
                    timestamp_ms,old_value,new_value,observed_at_utc,old_value_raw,new_value_raw
                ) VALUES(?,?,?,?,?,?)""",
                (timestamps[2], 102.0, 103.0, "2026-12-13T00:00:00Z", "102", "103"),
            )
            conn.commit()

        self.store.metadata_path.write_text(
            json.dumps({
                "initial_collection": {
                    "status": "partial_history",
                    "requested_from_ms": lower_ms,
                    "requested_to_ms": upper_ms,
                    "chunk_days": 5,
                },
                "last_collection_status": "partial_history",
            }),
            encoding="utf-8",
        )
        for start, end in _initial_backfill_chunk_ranges(lower_ms, upper_ms, 5):
            self.store.record_chunk(
                start, end, "partial", historical_backfill=True, attempts=1,
            )

        health = read_initial_backfill_health(
            GRAPH,
            project_root=self.project_root,
            required_from_ms=lower_ms,
            required_to_ms=upper_ms,
            minimum_coverage_ratio=0.98,
        )

        self.assertEqual(health["required_window_raw_timestamp_count"], 3)
        self.assertEqual(health["required_window_eligible_timestamp_count"], 1)
        self.assertEqual(health["required_window_excluded_quality_counts"]["invalid"], 1)
        self.assertEqual(health["required_window_excluded_quality_counts"]["conflict"], 1)
        self.assertEqual(health["required_window_conflict_timestamp_count"], 1)

    def test_current_model_window_can_be_ready_when_old_initial_chunks_are_unresolved(self):
        now_ms = int(time.time() * 1000)
        lower_ms = now_ms - 2 * 86_400_000
        upper_ms = now_ms
        first_slot = lower_ms + ((60_000 - lower_ms) % 120_000)
        points = [
            (timestamp, 100.0)
            for timestamp in range(first_slot, upper_ms + 1, 120_000)
        ]
        self.store.insert_points(points, "rolling-window-test", historical_backfill=True)

        original_start = lower_ms - 5 * 86_400_000
        self.store.metadata_path.write_text(
            json.dumps({
                "initial_collection": {
                    "status": "partial_history",
                    "requested_from_ms": original_start,
                    "requested_to_ms": upper_ms,
                    "chunk_days": 5,
                },
                "last_collection_status": "partial_history",
            }),
            encoding="utf-8",
        )
        ranges = _initial_backfill_chunk_ranges(original_start, upper_ms, 5)
        for start, end in ranges:
            self.store.record_chunk(
                start, end, "partial", historical_backfill=True,
                attempts=16, stats={"expected_points": 3600, "missing_points": 120},
            )

        health = read_initial_backfill_health(
            GRAPH,
            project_root=self.project_root,
            required_from_ms=lower_ms,
            required_to_ms=upper_ms,
            minimum_coverage_ratio=0.98,
        )

        self.assertTrue(health["ready"])
        self.assertEqual(health["readiness_basis"], "current_requested_model_window")
        self.assertEqual(health["initial_collection_status"], "partial_history")
        self.assertFalse(health["initial_chunk_ledger_complete"])
        self.assertEqual(health["required_window_coverage_ratio"], 1.0)

        _rows, audit = read_graph_points(
            GRAPH,
            project_root=self.project_root,
            lower_ms=lower_ms,
            upper_ms=upper_ms,
            now_ms=now_ms,
        )
        collection_health = audit["collection_health"]
        # Regression: these fields were previously populated only inside the
        # invalid-metadata exception branch, making a valid snapshot look ledger-incomplete.
        self.assertIn("initial_chunk_ledger_complete", collection_health)
        self.assertFalse(collection_health["initial_chunk_ledger_complete"])
        self.assertEqual(collection_health["initial_chunk_status_counts"]["partial"], len(ranges))

    def test_current_model_window_below_98_percent_remains_blocked(self):
        now_ms = int(time.time() * 1000)
        lower_ms = now_ms - 2 * 86_400_000
        upper_ms = now_ms
        first_slot = lower_ms + ((60_000 - lower_ms) % 120_000)
        points = [
            (timestamp, 100.0)
            for index, timestamp in enumerate(range(first_slot, upper_ms + 1, 120_000))
            if index % 20 != 0  # 5% missing: must remain below the 98% guard.
        ]
        self.store.insert_points(points, "rolling-window-incomplete-test", historical_backfill=True)
        self.store.metadata_path.write_text(
            json.dumps({
                "initial_collection": {
                    "status": "partial_history",
                    "requested_from_ms": lower_ms - 5 * 86_400_000,
                    "requested_to_ms": upper_ms,
                    "chunk_days": 5,
                },
                "last_collection_status": "partial_history",
            }),
            encoding="utf-8",
        )
        for start, end in _initial_backfill_chunk_ranges(
            lower_ms - 5 * 86_400_000, upper_ms, 5
        ):
            self.store.record_chunk(start, end, "partial", historical_backfill=True, attempts=16)

        health = read_initial_backfill_health(
            GRAPH,
            project_root=self.project_root,
            required_from_ms=lower_ms,
            required_to_ms=upper_ms,
            minimum_coverage_ratio=0.98,
        )

        self.assertFalse(health["ready"])
        self.assertLess(health["required_window_coverage_ratio"], 0.98)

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
        # Delayed/stale observations remain valid historical telemetry; feed
        # freshness is diagnosed separately from model eligibility.
        self.assertIn(stale_ts, by_ts)
        self.assertEqual(by_ts[stale_ts]["source_quality"], "stale")
        self.assertNotIn(future_ts, by_ts)
        self.assertNotIn(conflict_ts, by_ts)
        self.assertEqual(audit["rows_included_by_quality"]["stale"], 1)
        self.assertEqual(audit["rows_excluded_by_reason"]["future_timestamp"], 1)
        self.assertEqual(audit["rows_excluded_by_reason"]["conflict"], 1)

        with sqlite3.connect(self.store.hot_path) as conn:
            revision_after = conn.execute(
                "SELECT revision FROM raw_data_revision WHERE id=1"
            ).fetchone()[0]
        self.assertEqual(revision_before, revision_after)

    def test_corrupt_metadata_does_not_crash_read_only_source_snapshot(self):
        now_ms = int(time.time() * 1000)
        timestamp = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000
        self.store.insert_points([(timestamp, "123.5")], "metadata-corruption-test")
        self.store.metadata_path.write_text("{broken", encoding="utf-8")

        rows, audit = read_graph_points(
            GRAPH, project_root=self.project_root,
            lower_ms=timestamp - 120_000, upper_ms=timestamp + 120_000,
            now_ms=now_ms,
        )

        self.assertIn(timestamp, {row["timestamp_ms"] for row in rows})
        self.assertFalse(audit["collection_health"]["metadata_available"])

    def test_non_object_metadata_is_treated_as_unavailable_not_crash(self):
        now_ms = int(time.time() * 1000)
        timestamp = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000
        self.store.insert_points([(timestamp, "123.5")], "metadata-shape-test")
        self.store.metadata_path.write_text("[]", encoding="utf-8")

        rows, audit = read_graph_points(
            GRAPH, project_root=self.project_root,
            lower_ms=timestamp - 120_000, upper_ms=timestamp + 120_000,
            now_ms=now_ms,
        )

        self.assertIn(timestamp, {row["timestamp_ms"] for row in rows})
        self.assertFalse(audit["collection_health"]["metadata_available"])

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

    def test_storage_summary_tracks_append_counts_and_revision_counters(self):
        before = read_graph_storage_summary(GRAPH, project_root=self.project_root)
        self.assertIsNotNone(before)
        self.assertEqual(before["total_raw_points"], 0)

        now_ms = int(time.time() * 1000)
        first = (((now_ms - 600_000 - 60_000) // 120_000) * 120_000) + 60_000
        second = first + 120_000
        self.store.insert_points([(first, "100.0"), (second, "101.0")], "summary-test")
        after = read_graph_storage_summary(GRAPH, project_root=self.project_root)
        self.assertIsNotNone(after)
        self.assertEqual(after["total_raw_points"] - before["total_raw_points"], 2)
        self.assertEqual(after["first_timestamp_ms"], first)
        self.assertEqual(after["last_timestamp_ms"], second)
        self.assertEqual(
            sum(after["db_revisions"].values()) - sum(before["db_revisions"].values()),
            2,
        )

        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE raw_points SET value=?, value_raw=? WHERE timestamp_ms=?",
                (102.0, "102.0", second),
            )
            conn.commit()
        updated = read_graph_storage_summary(GRAPH, project_root=self.project_root)
        self.assertEqual(updated["total_raw_points"], after["total_raw_points"])
        self.assertEqual(
            sum(updated["db_revisions"].values()) - sum(after["db_revisions"].values()),
            1,
        )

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

    def test_paired_model_window_prefers_100_days_but_falls_back_to_91_for_both_graphs(self):
        graphs = {
            "SHAD_RUBIKA_SESSIONS": {**GRAPH, "series_id": "SHAD_RUBIKA_SESSIONS"},
            "SHAD_RUBIKA_TRAFFIC": {**GRAPH, "series_id": "SHAD_RUBIKA_TRAFFIC"},
        }
        calls = []

        def fake_health(graph, *, project_root, required_from_ms, required_to_ms, minimum_coverage_ratio):
            days = round((required_to_ms - required_from_ms) / 86_400_000)
            calls.append((graph["series_id"], days))
            ready = days == 91
            return {
                "ready": ready,
                "metadata_available": True,
                "collection_ledger_available": True,
                "required_window_coverage_ratio": 0.995 if ready else 0.91,
                "required_window_missing_slots": 300 if ready else 6480,
                "required_window_span_ready": ready,
            }

        upper_ms = 2_000_000_000_000
        with patch("collector_v4.baseline_source.read_initial_backfill_health", side_effect=fake_health):
            readiness, lower_ms, returned_upper_ms, effective_days = read_paired_model_window_health(
                graphs,
                project_root=self.project_root,
                target_days=100,
                minimum_days=91,
                minimum_coverage_ratio=0.98,
                upper_ms=upper_ms,
            )

        self.assertEqual(effective_days, 91)
        self.assertEqual(returned_upper_ms, upper_ms)
        self.assertEqual(lower_ms, upper_ms - 91 * 86_400_000)
        self.assertTrue(all(item["ready"] for item in readiness.values()))
        self.assertTrue(all(item["window_fallback_used"] for item in readiness.values()))
        self.assertEqual(
            calls,
            [
                ("SHAD_RUBIKA_SESSIONS", 100),
                ("SHAD_RUBIKA_TRAFFIC", 100),
                ("SHAD_RUBIKA_SESSIONS", 91),
                ("SHAD_RUBIKA_TRAFFIC", 91),
            ],
        )

    def test_paired_model_window_reads_hot_and_cold_and_accepts_918_percent_for_replay(self):
        """The 98% Collector recovery target must not block a replay-valid Baseline."""
        from collector_v4.baseline_source import DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO

        now_ms = int(time.time() * 1000)
        lower_ms = now_ms - 100 * 86_400_000
        first_slot = lower_ms + ((60_000 - lower_ms) % 120_000)
        last_slot = ((now_ms - 60_000) // 120_000) * 120_000 + 60_000
        slots = list(range(first_slot, last_slot + 1, 120_000))
        missing_count = round(len(slots) * 0.0815)
        missing_ranges = (
            set(range(10_000, 13_600))
            | set(range(30_000, 30_000 + missing_count - 3_600))
        )
        observed_slots = [
            timestamp for index, timestamp in enumerate(slots)
            if index not in missing_ranges
        ]
        graphs = {}
        for series_id, graph_id in (
            ("SHAD_RUBIKA_TRAFFIC", "shad_rubika_traffic"),
            ("SHAD_RUBIKA_SESSIONS", "shad_rubika_sessions"),
        ):
            graph = {
                **GRAPH,
                "series_id": series_id,
                "graph_id": graph_id,
                "display_name": series_id,
            }
            graphs[series_id] = graph
            store = GraphStore(
                graph, root=self.project_root / "data" / "graphs", hot_days=100
            )
            split_ms = now_ms - 70 * 86_400_000
            cold_rows = [
                (timestamp, 100.0, "2026-12-15T00:00:00Z", 0.0,
                 "historical_backfill", "test-query", "100")
                for timestamp in observed_slots if timestamp < split_ms
            ]
            hot_rows = [
                (timestamp, 100.0, "2026-12-15T00:00:00Z", 0.0,
                 "historical_backfill", "test-query", "100")
                for timestamp in observed_slots if timestamp >= split_ms
            ]
            for path, rows in ((store.cold_path, cold_rows), (store.hot_path, hot_rows)):
                with sqlite3.connect(path) as conn:
                    conn.executemany(
                        "INSERT INTO raw_points(timestamp_ms,value,collected_at_utc,"
                        "source_lag_seconds,grid_status,query_hash,value_raw) "
                        "VALUES(?,?,?,?,?,?,?)",
                        rows,
                    )
            store.metadata_path.write_text(
                json.dumps({
                    "initial_collection": {
                        "status": "partial_history",
                        "requested_from_ms": lower_ms,
                        "requested_to_ms": now_ms,
                        "chunk_days": 5,
                    },
                    "last_collection_status": "partial_history",
                    "last_collection_attempt_utc": "2026-12-15T03:56:00Z",
                }),
                encoding="utf-8",
            )

        self.assertEqual(DEFAULT_FORMULA_V4_MIN_SOURCE_COVERAGE_RATIO, 0.90)
        (self.project_root / "collector_v4").mkdir(parents=True, exist_ok=True)
        (self.project_root / "config").mkdir(parents=True, exist_ok=True)
        (self.project_root / "collector_v4" / "registry.json").write_text(
            json.dumps({
                "max_source_lag_seconds": 1800,
                "graphs": list(graphs.values()),
            }),
            encoding="utf-8",
        )
        (self.project_root / "config" / "baseline.json").write_text(
            json.dumps({
                "algorithm": {
                    "formula_v3": {
                        "minimum_source_coverage_ratio": 0.90,
                        "history_weeks": 6,
                        "calibration_fallback_days": 14,
                        "level_profile_policy": {
                            "minimum_history_days": 91,
                            "minimum_evaluation_days": 28,
                            "holdout_days": 7,
                        },
                    }
                }
            }),
            encoding="utf-8",
        )
        health, window_start, window_end, effective_days = read_paired_model_window_health(
            graphs,
            project_root=self.project_root,
            target_days=100,
            minimum_days=91,
            minimum_coverage_ratio=0.90,
            upper_ms=now_ms,
        )

        self.assertEqual(effective_days, 100)
        self.assertEqual(window_end - window_start, 100 * 86_400_000)
        for series_id, graph in graphs.items():
            item = health[series_id]
            self.assertTrue(item["ready"], item)
            self.assertGreaterEqual(item["required_window_coverage_ratio"], 0.90)
            self.assertLess(item["required_window_coverage_ratio"], 0.98)
            store_audit = item["required_window_database_audit"]
            self.assertGreater(store_audit["cold"]["raw_rows"], 0)
            self.assertGreater(store_audit["hot"]["raw_rows"], 0)
            rows, audit = read_graph_points(
                graph,
                project_root=self.project_root,
                lower_ms=window_start,
                upper_ms=window_end,
                now_ms=now_ms,
            )
            self.assertEqual(len(rows), len(observed_slots))
            self.assertTrue(any("cold" in path for path in audit["rows_read_by_database"]))
            self.assertTrue(any("hot" in path for path in audit["rows_read_by_database"]))
            with patch.object(
                pd.DataFrame,
                "to_parquet",
                autospec=True,
                side_effect=lambda frame, path, index=False: Path(path).write_bytes(b"test parquet"),
            ):
                snapshot = create_graph_snapshot(
                    series_id,
                    self.project_root / "snapshots",
                    project_root=self.project_root,
                    lower_ms=window_start,
                    upper_ms=window_end,
                )
            self.assertTrue(snapshot["parquet_path"].is_file())
            self.assertGreaterEqual(
                snapshot["manifest"]["requested_window_slot_coverage_ratio"], 0.90
            )
            self.assertEqual(snapshot["manifest"]["snapshot_rows"], len(observed_slots))

    def test_paired_model_window_never_accepts_91_days_when_one_graph_fails_coverage(self):
        graphs = {
            "SHAD_RUBIKA_SESSIONS": {**GRAPH, "series_id": "SHAD_RUBIKA_SESSIONS"},
            "SHAD_RUBIKA_TRAFFIC": {**GRAPH, "series_id": "SHAD_RUBIKA_TRAFFIC"},
        }

        def fake_health(graph, *, project_root, required_from_ms, required_to_ms, minimum_coverage_ratio):
            days = round((required_to_ms - required_from_ms) / 86_400_000)
            ready = days == 91 and graph["series_id"] == "SHAD_RUBIKA_SESSIONS"
            return {
                "ready": ready,
                "metadata_available": True,
                "collection_ledger_available": True,
                "required_window_coverage_ratio": 0.995 if ready else 0.91,
                "required_window_missing_slots": 300 if ready else 6480,
                "required_window_span_ready": ready,
            }

        with patch("collector_v4.baseline_source.read_initial_backfill_health", side_effect=fake_health):
            readiness, _lower_ms, _upper_ms, effective_days = read_paired_model_window_health(
                graphs,
                project_root=self.project_root,
                target_days=100,
                minimum_days=91,
                minimum_coverage_ratio=0.98,
                upper_ms=2_000_000_000_000,
            )

        self.assertEqual(effective_days, 91)
        self.assertFalse(all(item["ready"] for item in readiness.values()))
        self.assertTrue(readiness["SHAD_RUBIKA_SESSIONS"]["ready"])
        self.assertFalse(readiness["SHAD_RUBIKA_TRAFFIC"]["ready"])

    def test_snapshot_builder_raises_history_policy_error_not_name_error(self):
        config_dir = self.project_root / "config"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "baseline.json").write_text(
            '{"algorithm":{"formula_v3":{"level_profile_policy":{"minimum_history_days":91},'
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
            with self.assertRaisesRegex(RuntimeError, "at least 91 days"):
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
