"""Offline contracts for Formula V4 ingestion, recovery and timestamp preservation."""
from __future__ import annotations

import json
import os
import threading
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from collector_v4 import collector
from collector.grafana_client import GrafanaClientError
from collector_v4.storage import GraphStore


GRAPH = {
    "graph_id": "test_graph",
    "display_name": "Test",
    "series_id": "TEST",
    "query_file": "unused.json",
    "itemid": "1",
    "value_alias": "TEST_VALUE",
}


class FormulaV4CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = GraphStore(GRAPH, root=Path(self.temp.name), hot_days=100)

    def tearDown(self):
        self.temp.cleanup()


    def test_existing_live_rows_without_initial_bounds_trigger_full_initial_backfill(self):
        graph = {**GRAPH, "query_file": "collector_v4/registry.json"}
        now_ms = int(time.time() * 1000)
        self.store.insert_points([(now_ms - 60_000, "12.5")], "existing-live-tail")
        cfg = {
            "initial_history_days": 10,
            "chunk_days": 5,
            "incremental_overlap_seconds": 900,
            "max_source_lag_seconds": 1800,
            "max_recovery_chunks_per_cycle": 2,
            "minimum_initial_history_coverage_ratio": 0.98,
        }
        captured = {}
        empty_summary = {
            "received": 0, "inserted": 0, "already_present": 0,
            "duplicates_in_batch": 0, "conflicts": 0, "invalid": 0,
            "failed_chunks": 0, "retried_chunks": 0, "retries_total": 0,
            "expected_points": 0, "missing_points": 0, "off_grid_points": 0,
        }

        def fake_fetch(_client, _graph, ranges, _cfg, _store, _query_hash, **kwargs):
            captured["ranges"] = list(ranges)
            captured["historical_ranges"] = set(kwargs.get("historical_ranges") or ())
            return dict(empty_summary)

        with patch.object(collector, "_client", return_value=object()), \
             patch.object(collector, "_fetch", side_effect=fake_fetch):
            collector._collect_graph_with_store(cfg, graph, self.store)

        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        initial = metadata["initial_collection"]
        self.assertEqual(initial["status"], "partial_history")
        self.assertLess(initial["requested_from_ms"], now_ms - 9 * 86_400_000)
        self.assertTrue(captured["historical_ranges"])
        self.assertTrue(any(end - start >= 4 * 86_400_000 for start, end in captured["historical_ranges"]))


    def test_initial_recovery_keeps_live_request_near_now_when_last_stored_point_is_old(self):
        graph = {**GRAPH, "query_file": "collector_v4/registry.json"}
        now_ms = int(time.time() * 1000)
        self.store.mark_initial_collection_started(
            now_ms - 10 * 86_400_000, now_ms, chunk_days=5
        )
        self.store.insert_points(
            [(now_ms - 5 * 86_400_000, "12.5")], "old-history-point",
            historical_backfill=True,
        )
        cfg = {
            "initial_history_days": 10, "chunk_days": 5,
            "incremental_overlap_seconds": 900, "max_source_lag_seconds": 1800,
            "max_recovery_chunks_per_cycle": 2,
            "minimum_initial_history_coverage_ratio": 0.98,
        }
        captured = {}
        empty_summary = {
            "received": 0, "inserted": 0, "already_present": 0,
            "duplicates_in_batch": 0, "conflicts": 0, "invalid": 0,
            "failed_chunks": 0, "retried_chunks": 0, "retries_total": 0,
            "expected_points": 0, "missing_points": 0, "off_grid_points": 0,
        }

        def fake_fetch(_client, _graph, ranges, _cfg, _store, _query_hash, **kwargs):
            captured["ranges"] = list(ranges)
            captured["historical_ranges"] = set(kwargs.get("historical_ranges") or ())
            return dict(empty_summary)

        with patch.object(collector, "_client", return_value=object()), \
             patch.object(collector, "_fetch", side_effect=fake_fetch):
            collector._collect_graph_with_store(cfg, graph, self.store)

        live_ranges = [
            (start, end) for start, end in captured["ranges"]
            if (start, end) not in captured["historical_ranges"]
        ]
        self.assertTrue(live_ranges)
        self.assertTrue(all(end - start <= 32 * 60_000 for start, end in live_ranges))
        self.assertTrue(captured["historical_ranges"])

    def test_legacy_bus_history_is_imported_read_only_into_v4_and_is_idempotent(self):
        project_root = Path(self.temp.name) / "legacy-project"
        (project_root / "config").mkdir(parents=True)
        (project_root / "data" / "bus").mkdir(parents=True)
        bus_path = project_root / "data" / "bus" / "points.sqlite"
        with sqlite3.connect(bus_path) as connection:
            connection.execute(
                """CREATE TABLE legacy_points(
                    id INTEGER PRIMARY KEY, series_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL, value REAL NOT NULL,
                    source_timestamp_ms INTEGER, value_raw REAL,
                    UNIQUE(series_id,timestamp_ms)
                )"""
            )
            now_ms = int(time.time() * 1000)
            older = now_ms - 2 * 86_400_000
            connection.executemany(
                "INSERT INTO legacy_points(series_id,timestamp_ms,value,source_timestamp_ms,value_raw) VALUES(?,?,?,?,?)",
                [("TEST", older, 10.5, older, 10.5), ("TEST", older + 120_000, 11.5, older + 120_000, 11.5)],
            )
        (project_root / "config" / "queries").mkdir(parents=True)
        (project_root / "config" / "queries" / "test.json").write_text(json.dumps({
            "queries": [{"datasource": {"uid": "same-datasource"}}],
        }), encoding="utf-8")
        test_graph = {**GRAPH, "query_file": "config/queries/test.json"}
        (project_root / "config" / "collector.json").write_text(json.dumps({
            "bus": {"sqlite_path": "data/bus/points.sqlite"},
            "series": [{
                "series_id": "TEST", "itemid": "1", "bus_table": "legacy_points",
                "source_dataset": "zabbix", "source_table": "history_uint",
                "datasource_uid": "same-datasource", "collection_owner": "collector_v4",
            }],
        }), encoding="utf-8")
        graph_store = GraphStore(
            GRAPH, root=project_root / "data" / "graphs", hot_days=100
        )
        result = collector._import_legacy_bus_history(
            graph_store, {"initial_history_days": 10, "chunk_days": 5},
            test_graph, project_root=project_root, batch_size=500,
        )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["imported"], 2)
        self.assertEqual(result["inserted"], 2)
        rows, _audit = __import__("collector_v4.baseline_source", fromlist=["read_graph_points"]).read_graph_points(
            test_graph, project_root=project_root, lower_ms=now_ms - 3 * 86_400_000,
            upper_ms=now_ms,
        )
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["source_quality"] == "historical_backfill" for row in rows))
        second = collector._import_legacy_bus_history(
            graph_store, {"initial_history_days": 10, "chunk_days": 5},
            test_graph, project_root=project_root, batch_size=500,
        )
        self.assertEqual(second["imported"], 2)
        self.assertEqual(second["inserted"], 2)
        with sqlite3.connect(graph_store.hot_path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_points").fetchone()[0], 2)
        self.assertTrue((project_root / "config" / "collector.json").is_file())

    def test_sqlite_connections_are_closed_after_context_exit(self):
        with self.store._connect(self.store.hot_path) as conn:
            conn.execute("SELECT 1").fetchone()
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_expected_grid_audit_reports_exact_missing_ranges_and_off_grid_samples(self):
        result = collector._expected_grid_coverage(
            60_000, 660_000,
            [(60_000, 1), (180_000, 2), (240_000, 9), (540_000, 3)],
            now_ms=660_000,
            source_lag_seconds=0,
        )
        self.assertEqual(result["expected_points"], 5)
        self.assertEqual(result["missing_points"], 2)
        self.assertEqual(result["off_grid_points"], 1)
        self.assertEqual(result["missing_ranges"], [
            {"start_ms": 300_000, "end_ms": 420_000}
        ])
        self.assertEqual(result["observed_intervals"], 3)
        self.assertEqual(result["median_interval_seconds"], 120.0)
        self.assertEqual(
            result["timestamp_phase_assessment"],
            "odd_minute_phase_with_delayed_or_off_phase_samples",
        )

    def test_expected_grid_audit_detects_leading_and_trailing_missing_slots(self):
        result = collector._expected_grid_coverage(
            60_000, 660_000,
            [(180_000, 1), (300_000, 2), (420_000, 3)],
            now_ms=660_000,
            source_lag_seconds=0,
        )
        self.assertEqual(result["expected_points"], 5)
        self.assertEqual(result["observed_grid_points"], 3)
        self.assertEqual(result["missing_points"], 2)
        self.assertEqual(result["missing_ranges"], [
            {"start_ms": 60_000, "end_ms": 60_000},
            {"start_ms": 540_000, "end_ms": 540_000},
        ])
        self.assertAlmostEqual(result["coverage_ratio"], 0.6)
        self.assertTrue(result["audit_mature"])

    def test_expected_grid_audit_marks_entirely_empty_mature_chunk_as_missing(self):
        result = collector._expected_grid_coverage(
            60_000, 660_000, [],
            now_ms=660_000,
            source_lag_seconds=0,
        )
        self.assertEqual(result["expected_points"], 5)
        self.assertEqual(result["observed_grid_points"], 0)
        self.assertEqual(result["missing_points"], 5)
        self.assertEqual(result["coverage_ratio"], 0.0)
        self.assertTrue(result["audit_mature"])

    def test_expected_grid_audit_does_not_judge_not_yet_mature_tail(self):
        result = collector._expected_grid_coverage(
            60_000, 660_000, [],
            now_ms=300_000,
            source_lag_seconds=600,
        )
        self.assertEqual(result["expected_points"], 0)
        self.assertEqual(result["missing_points"], 0)
        self.assertIsNone(result["coverage_ratio"])
        self.assertFalse(result["audit_mature"])

    def test_partial_chunk_is_recoverable_and_missing_ranges_are_persisted(self):
        stats = {
            "expected_points": 5,
            "missing_points": 2,
            "off_grid_points": 1,
            "missing_ranges": [[300_000, 420_000]],
        }
        self.store.record_chunk(60_000, 660_000, "partial", attempts=1, stats=stats)
        self.assertEqual(self.store.pending_chunks(limit=10), [(60_000, 660_000)])
        with sqlite3.connect(self.store.hot_path) as conn:
            row = conn.execute(
                "SELECT expected_points,missing_points,off_grid_points,missing_ranges_json "
                "FROM collection_chunks WHERE start_ms=?",
                (60_000,),
            ).fetchone()
        self.assertEqual(row[:3], (5, 2, 1))
        self.assertEqual(json.loads(row[3]), [[300_000, 420_000]])
        self.store.record_chunk(60_000, 660_000, "success", attempts=1, stats={
            "expected_points": 5, "missing_points": 0, "off_grid_points": 0,
        })
        self.assertEqual(self.store.pending_chunks(limit=10), [])

    def test_adaptive_recovery_releases_existing_backoff_once_without_resetting_attempts(self):
        start, end = 60_000, 660_000
        self.store.record_chunk(
            start, end, "partial", historical_backfill=True, attempts=20,
            stats={"expected_points": 100, "missing_points": 100},
            error="Stored history integrity check found missing slots.",
        )
        blocked_start, blocked_end = 700_000, 800_000
        self.store.record_chunk(
            blocked_start, blocked_end, "blocked", historical_backfill=True,
            attempts=40, error="HTTP 401: invalid credentials",
        )
        old_time = (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE collection_chunks SET updated_at_utc=? WHERE start_ms=? AND end_ms=?",
                (old_time, start, end),
            )
            conn.commit()

        released = self.store.activate_adaptive_historical_recovery(version=1)
        self.assertEqual(released, 1)
        self.assertEqual(
            self.store.pending_chunks(limit=10, historical_backfill=True),
            [(start, end)],
        )
        with sqlite3.connect(self.store.hot_path) as conn:
            attempts, status = conn.execute(
                "SELECT attempts,status FROM collection_chunks WHERE start_ms=? AND end_ms=?",
                (start, end),
            ).fetchone()
            blocked_status = conn.execute(
                "SELECT status FROM collection_chunks WHERE start_ms=? AND end_ms=?",
                (blocked_start, blocked_end),
            ).fetchone()[0]
        self.assertEqual((attempts, status), (20, "partial"))
        self.assertEqual(blocked_status, "blocked")
        self.assertEqual(self.store.activate_adaptive_historical_recovery(version=1), 0)

        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["adaptive_historical_recovery_version"], 1)
        self.assertEqual(
            metadata["adaptive_historical_recovery_requeued_chunks"][0]["original_updated_at_utc"],
            old_time,
        )

    def test_retry_backoff_keeps_exhausted_partial_chunks_automatic(self):
        start, end = 60_000, 660_000
        self.store.record_chunk(
            start, end, "partial", historical_backfill=True, attempts=16,
            stats={"expected_points": 100, "missing_points": 1},
            error="Coverage incomplete",
        )

        # A recently attempted chunk is held in backoff.
        self.assertEqual(self.store.pending_chunks(limit=10, historical_backfill=True), [])
        self.assertEqual(self.store.count_pending_chunks(historical_backfill=True), 0)

        old_time = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE collection_chunks SET updated_at_utc=? WHERE start_ms=? AND end_ms=?",
                (old_time, start, end),
            )
            conn.commit()

        # The same partial chunk becomes automatically retryable after backoff;
        # no manual --retry-exhausted command or attempt-counter reset is needed.
        self.assertEqual(
            self.store.pending_chunks(limit=10, historical_backfill=True),
            [(start, end)],
        )
        self.assertEqual(self.store.count_pending_chunks(historical_backfill=True), 1)

    def test_permanent_blocked_chunk_is_not_auto_retried(self):
        self.store.record_chunk(
            60_000, 660_000, "blocked", historical_backfill=True,
            attempts=40, error="HTTP 401: invalid credentials",
        )
        self.assertEqual(self.store.pending_chunks(limit=10), [])
        self.assertEqual(self.store.count_pending_chunks(), 0)

    def test_unchanged_integrity_reconciliation_does_not_reset_retry_backoff(self):
        start, end = 60_000, 660_000  # five canonical 120-second slots
        audit_error = (
            "Stored history integrity check found 5/5 missing "
            "two-minute source slots (coverage=0.00%, minimum=98.00%)."
        )
        self.store.record_chunk(
            start, end, "partial", historical_backfill=True, attempts=16,
            stats={"expected_points": 5, "missing_points": 5},
            error=audit_error,
        )
        old_time = (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE collection_chunks SET updated_at_utc=? WHERE start_ms=? AND end_ms=?",
                (old_time, start, end),
            )
            conn.commit()

        self.store.reconcile_initial_chunk_coverage(
            [(start, end)], interval_seconds=120, minimum_coverage_ratio=0.98
        )

        with sqlite3.connect(self.store.hot_path) as conn:
            updated_at = conn.execute(
                "SELECT updated_at_utc FROM collection_chunks WHERE start_ms=? AND end_ms=?",
                (start, end),
            ).fetchone()[0]
        self.assertEqual(updated_at, old_time)
        # 0%-coverage chunks have a longer retry delay, but the old timestamp
        # remains old enough to make this retry due.
        self.assertEqual(self.store.pending_chunks(limit=10, historical_backfill=True), [(start, end)])

    def test_initial_coverage_reconcile_preserves_fetch_diagnostics_and_counters(self):
        start, end = 60_000, 660_000
        self.store.record_chunk(
            start, end, "partial", historical_backfill=True, attempts=4,
            stats={
                "received": 3, "inserted": 3, "already_present": 0,
                "conflicts": 0, "invalid": 0, "off_grid_points": 0,
                "expected_points": 5, "missing_points": 2,
                "missing_ranges": [[420_000, 540_000]],
            },
            error="EmptyResultError: Grafana returned no frames for a 5-day range.",
        )

        incomplete = self.store.reconcile_initial_chunk_coverage(
            [(start, end)], interval_seconds=120, minimum_coverage_ratio=0.98
        )

        self.assertEqual(incomplete, [(start, end)])
        with sqlite3.connect(self.store.hot_path) as conn:
            row = conn.execute(
                """SELECT status,attempts,points_received,points_inserted,
                          expected_points,missing_points,last_error
                   FROM collection_chunks WHERE start_ms=? AND end_ms=?""",
                (start, end),
            ).fetchone()
        self.assertEqual(row[:6], ("partial", 4, 3, 3, 5, 5))
        self.assertIn("EmptyResultError: Grafana returned no frames", row[6])
        self.assertIn("Stored history integrity check found", row[6])

    def test_recursive_payload_split_persists_successful_sibling_when_other_fails(self):
        class FakeClient:
            def query(self, body):
                start, end = body["range"]
                if end - start > 60_000:
                    raise GrafanaClientError("too large", kind="payload_too_large")
                if start >= 60_000:
                    raise GrafanaClientError("temporary server error", kind="http", status=503)
                return {"range": (start, end)}

        with patch.object(
            collector, "_body",
            side_effect=lambda graph, start, end, maximum: {"range": (start, end)},
        ), patch.object(
            collector, "extract_points",
            side_effect=lambda payload, *args, **kwargs: [(payload["range"][0], 7)],
        ):
            points, retries, requests, errors = collector._fetch_chunk(
                FakeClient(), {**GRAPH, "value_alias": "TEST_VALUE"},
                0, 120_000, 2000, 0,
                minimum_split_seconds=60,
            )

        self.assertEqual(points, [(0, 7)])
        self.assertEqual(retries, 0)
        self.assertEqual(requests, 3)  # parent + both children
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0]["retryable"])

    def test_empty_historical_five_day_range_splits_into_daily_source_probes(self):
        day_ms = 86_400_000

        class RangeClient:
            def query(self, body):
                return {"range": body["range"]}

        def extract(payload, *_args, **_kwargs):
            start, end = payload["range"]
            if end - start > day_ms:
                raise collector.EmptyResultError("empty parent range")
            return [(start, 100.0)]

        with patch.object(
            collector, "_body",
            side_effect=lambda _graph, start, end, _maximum: {"range": (start, end)},
        ), patch.object(collector, "extract_points", side_effect=extract):
            points, retries, requests, errors = collector._fetch_chunk(
                RangeClient(), GRAPH, 60_000, 60_000 + 5 * day_ms,
                10_000, retries=0, split_empty_historical=True,
            )

        self.assertEqual(len(points), 5)
        self.assertEqual(requests, 6)  # one empty parent + five daily slices
        self.assertEqual(retries, 0)
        self.assertEqual(errors, [])

    def test_empty_historical_range_is_not_split_for_non_historical_fetch(self):
        day_ms = 86_400_000

        class EmptyClient:
            calls = 0

            def query(self, _body):
                self.calls += 1
                return {"results": {"A": {"frames": []}}}

        client = EmptyClient()
        with patch.object(collector, "_body", return_value={}), \
             patch.object(collector, "extract_points", side_effect=collector.EmptyResultError):
            points, retries, requests, errors = collector._fetch_chunk(
                client, GRAPH, 60_000, 60_000 + 5 * day_ms,
                10_000, retries=0, split_empty_historical=False,
            )

        self.assertEqual(points, [])
        self.assertEqual(client.calls, 1)
        self.assertEqual(requests, 1)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0]["retryable"])

    def test_permanent_grafana_auth_error_is_not_retried(self):
        class UnauthorizedClient:
            calls = 0

            def query(self, body):
                self.calls += 1
                raise GrafanaClientError("unauthorized", kind="unauthorized", status=401)

        client = UnauthorizedClient()
        with patch.object(collector, "_body", return_value={}):
            points, retries, requests, errors = collector._fetch_chunk(
                client, GRAPH, 0, 120_000, 2000, 4,
            )

        self.assertEqual(points, [])
        self.assertEqual(client.calls, 1)
        self.assertEqual(retries, 0)
        self.assertEqual(requests, 1)
        self.assertEqual(len(errors), 1)
        self.assertFalse(errors[0]["retryable"])

    def test_partial_fetch_is_persisted_and_blocked_until_manual_requeue(self):
        start, end = 1_700_000_000_000, 1_700_000_120_000
        with patch.object(
            collector, "_fetch_chunk",
            return_value=(
                [(start, 12.5)], 0, 2,
                [{"retryable": False, "message": "HTTP 401: invalid credentials"}],
            ),
        ):
            summary = collector._fetch(
                object(), GRAPH, [(start, end)],
                {"chunk_days": 5, "initial_fetch_workers": 1, "chunk_retries": 1,
                 "fallback_cadence_seconds": 10},
                self.store, "query-hash",
            )

        self.assertEqual(summary["inserted"], 1)
        self.assertEqual(summary["failed_chunks"], 1)
        with sqlite3.connect(self.store.hot_path) as conn:
            self.assertEqual(
                conn.execute("SELECT value FROM raw_points WHERE timestamp_ms=?", (start,)).fetchone(),
                (12.5,),
            )
            status = conn.execute(
                "SELECT status,attempts FROM collection_chunks WHERE start_ms=? AND end_ms=?",
                (start, end),
            ).fetchone()
        self.assertEqual(status, ("blocked", 2))
        self.assertEqual(self.store.pending_chunks(limit=10), [])
        self.assertEqual(self.store.retry_exhausted_chunks(), 1)
        self.assertEqual(self.store.pending_chunks(limit=10), [(start, end)])

    def test_batch_duplicate_count_includes_existing_timestamps(self):
        timestamp = 1_700_000_005_000
        self.store.insert_points([(timestamp, "12.5")], "query-hash")
        result = self.store.insert_points(
            [(timestamp, "12.5"), (timestamp, "12.5")], "query-hash"
        )
        self.assertEqual(result["already_present"], 2)
        self.assertEqual(result["duplicates_in_batch"], 1)
        self.assertEqual(result["conflicts"], 0)

    def test_v4_preflight_auth_failure_blocks_chunks_instead_of_retrying_each_cycle(self):
        graph = {
            **GRAPH,
            "query_file": "collector_v4/registry.json",
        }
        cfg = {
            "initial_history_days": 1,
            "chunk_days": 1,
            "incremental_overlap_seconds": 900,
            "max_recovery_chunks_per_cycle": 2,
        }
        with patch.object(
            collector, "_client",
            side_effect=GrafanaClientError("missing Grafana credentials", kind="config"),
        ):
            completed = collector._collect_graph_with_store(cfg, graph, self.store)

        self.assertFalse(completed)
        self.assertEqual(self.store.pending_chunks(limit=10), [])
        with sqlite3.connect(self.store.hot_path) as conn:
            blocked = conn.execute(
                "SELECT COUNT(*) FROM collection_chunks WHERE status='blocked'"
            ).fetchone()[0]
        self.assertGreater(blocked, 0)
        self.assertEqual(self.store.retry_exhausted_chunks(), blocked)
        self.assertGreater(len(self.store.pending_chunks(limit=10)), 0)

    def test_initial_backfill_schedules_live_tail_before_throttled_history(self):
        graph = {**GRAPH, "query_file": "collector_v4/registry.json"}
        cfg = {
            "initial_history_days": 10,
            "chunk_days": 5,
            "incremental_overlap_seconds": 900,
            "max_source_lag_seconds": 1800,
            "max_recovery_chunks_per_cycle": 2,
            "minimum_initial_history_coverage_ratio": 0.98,
        }
        captured = {}
        empty_summary = {
            "received": 0, "inserted": 0, "already_present": 0,
            "duplicates_in_batch": 0, "conflicts": 0, "invalid": 0,
            "failed_chunks": 0, "retried_chunks": 0, "retries_total": 0,
            "expected_points": 0, "missing_points": 0, "off_grid_points": 0,
        }

        def fake_fetch(_client, _graph, ranges, _cfg, _store, _query_hash, **kwargs):
            captured["ranges"] = list(ranges)
            captured["historical_ranges"] = set(kwargs.get("historical_ranges") or ())
            captured["recovery_ranges"] = set(kwargs.get("recovery_ranges") or ())
            return dict(empty_summary)

        with patch.object(collector, "_client", return_value=object()), \
             patch.object(collector, "_fetch", side_effect=fake_fetch):
            collector._collect_graph_with_store(cfg, graph, self.store)

        ranges = captured["ranges"]
        historical = captured["historical_ranges"]
        recovery = captured["recovery_ranges"]
        self.assertGreaterEqual(len(ranges), 3)
        self.assertNotIn(ranges[0], historical)
        self.assertTrue(historical)
        self.assertTrue(historical.issubset(recovery))
        self.assertEqual(ranges[0][1], max(end for _start, end in ranges))
        self.assertLess(ranges[0][1] - ranges[0][0], 60 * 60_000)

    def test_initial_error_can_be_completed_after_successful_recovery(self):
        self.store.mark_initial_collection_started(1000, 9000, chunk_days=2)
        self.store.record_chunk(
            0, 9000, "blocked", historical_backfill=True,
            attempts=0, error="missing Grafana credentials",
        )
        self.store.record_run("initial", 1000, 9000, 0, 0, "error")
        self.store.retry_exhausted_chunks()
        self.store.record_chunk(
            0, 9000, "success", historical_backfill=True, attempts=1,
            stats={"received": 4, "inserted": 4},
        )
        self.store.record_run("recovery", 1000, 9000, 4, 4, "success")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["initial_collection"]["status"], "success")
        self.assertIn("recovered_at_utc", metadata["initial_collection"])

    def test_partial_run_does_not_advance_last_successful_collection_timestamp(self):
        self.store.record_run("incremental", 1000, 2000, 1, 1, "partial")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertIsNone(metadata["last_successful_collection_utc"])
        self.assertIsNotNone(metadata["last_collection_attempt_utc"])

        self.store.record_run("incremental", 1000, 2000, 2, 2, "success")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertIsNotNone(metadata["last_successful_collection_utc"])

    def test_quality_warnings_on_a_successful_chunk_do_not_trigger_transport_retry(self):
        self.store.record_chunk(
            1000, 2000, "success", attempts=1,
            stats={"received": 4, "inserted": 2, "conflicts": 1, "invalid": 1},
        )
        self.assertEqual(self.store.pending_chunks(limit=10), [])

    def test_pending_chunk_records_preserve_historical_backfill_intent(self):
        self.store.record_chunk(
            1000, 2000, "failed", historical_backfill=True,
            attempts=1, error="timeout",
        )
        self.assertEqual(
            self.store.pending_chunk_records(limit=10),
            [(1000, 2000, True)],
        )

    def test_pending_chunk_records_can_prioritize_initial_history_only(self):
        self.store.record_chunk(
            1000, 2000, "partial", historical_backfill=False,
            attempts=1, error="incremental gap",
        )
        self.store.record_chunk(
            3000, 4000, "partial", historical_backfill=True,
            attempts=1, error="historical gap",
        )
        self.assertEqual(
            self.store.pending_chunk_records(limit=10, historical_backfill=True),
            [(3000, 4000, True)],
        )
        self.assertEqual(self.store.count_pending_chunks(), 2)
        self.assertEqual(self.store.count_pending_chunks(historical_backfill=True), 1)

    def test_initial_history_completion_ignores_unresolved_incremental_chunks(self):
        self.store.mark_initial_collection_started(60_000, 300_000, chunk_days=1)
        self.store.record_chunk(
            60_000, 300_000, "success", historical_backfill=True,
            attempts=1, stats={"received": 2},
        )
        self.store.record_chunk(
            400_000, 500_000, "partial", historical_backfill=False,
            attempts=1, error="independent incremental gap",
        )
        self.store.record_run("recovery", 400_000, 500_000, 0, 0, "partial")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["initial_collection"]["status"], "success")
        self.assertEqual(self.store.count_unresolved_chunks(), 1)
        self.assertEqual(self.store.count_unresolved_chunks(historical_backfill=True), 0)

    def test_single_range_coverage_audit_uses_slot_ordinals_not_epoch_milliseconds(self):
        points = [(60_000 + index * 120_000, 100 + index) for index in range(5)]
        self.store.insert_points(points, "query", historical_backfill=True)
        audit = self.store.audit_range_coverage(60_000, 660_000, interval_seconds=120)
        self.assertEqual(audit["expected_points"], 5)
        self.assertEqual(audit["observed_points"], 5)
        self.assertEqual(audit["missing_points"], 0)
        self.assertEqual(audit["coverage_ratio"], 1.0)

    def test_reconcile_marks_legacy_success_chunk_as_historical(self):
        points = [(60_000 + index * 120_000, 100 + index) for index in range(5)]
        self.store.insert_points(points, "query", historical_backfill=True)
        self.store.record_chunk(
            60_000, 660_000, "success", historical_backfill=False,
            attempts=1, stats={"received": 5},
        )
        incomplete = self.store.reconcile_initial_chunk_coverage(
            [(60_000, 660_000)], interval_seconds=120,
            minimum_coverage_ratio=0.98,
        )
        self.assertEqual(incomplete, [])
        self.assertEqual(
            self.store.historical_chunk_status_counts([(60_000, 660_000)]),
            {"success": 1},
        )

    def test_initial_backfill_marker_is_persisted_before_network_work(self):
        self.store.mark_initial_collection_started(1000, 5000)
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        initial = metadata["initial_collection"]
        self.assertEqual(initial["status"], "initial_backfill")
        self.assertEqual(initial["requested_from_ms"], 1000)
        self.assertEqual(initial["requested_to_ms"], 5000)

    def test_ensure_initial_backfill_chunks_restores_only_missing_ranges(self):
        self.store.record_chunk(
            1000, 2000, "success", historical_backfill=True, attempts=1
        )
        restored = self.store.ensure_initial_backfill_chunks([
            (1000, 2000), (2000, 3000), (3000, 4000),
        ])
        self.assertEqual(restored, 2)
        self.assertEqual(
            self.store.pending_chunk_records(limit=10),
            [(2000, 3000, True), (3000, 4000, True)],
        )
        # Re-running the repair is idempotent and does not reset success rows.
        self.assertEqual(
            self.store.ensure_initial_backfill_chunks([
                (1000, 2000), (2000, 3000), (3000, 4000),
            ]),
            0,
        )

    def test_initial_chunking_contract_survives_run_metadata_update(self):
        self.store.mark_initial_collection_started(1000, 9000, chunk_days=2)
        self.store.record_run("initial", 1000, 9000, 0, 0, "partial_history")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["initial_collection"]["chunk_days"], 2)

    def test_recovered_initial_quality_warnings_remain_visible_after_final_chunk(self):
        self.store.mark_initial_collection_started(1000, 9000, chunk_days=2)
        self.store.record_chunk(
            0, 9000, "success", historical_backfill=True, attempts=1,
            stats={"received": 4, "inserted": 4, "conflicts": 1},
        )
        self.store.record_run("recovery", 3000, 5000, 0, 0, "success")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(
            metadata["initial_collection"]["status"],
            "success_with_quality_warnings",
        )

    def test_batch_insert_distinguishes_new_existing_and_conflicting_points(self):
        first = self.store.insert_points(
            [(1_700_000_001_123, 10.0), (1_700_000_003_456, 20.0)],
            "query-a",
        )
        self.assertEqual(first["inserted"], 2)
        self.assertEqual(first["already_present"], 0)
        self.assertEqual(first["conflicts"], 0)

        replay = self.store.insert_points(
            [
                (1_700_000_001_123, 10.0),
                (1_700_000_003_456, 20.0),
                (1_700_000_005_789, 30.0),
            ],
            "query-a",
        )
        self.assertEqual(replay["received"], 3)
        self.assertEqual(replay["inserted"], 1)
        self.assertEqual(replay["already_present"], 2)
        self.assertEqual(replay["conflicts"], 0)

        conflict = self.store.insert_points(
            [(1_700_000_001_123, 11.0)], "query-b"
        )
        self.assertEqual(conflict["inserted"], 0)
        self.assertEqual(conflict["conflicts"], 1)

        with sqlite3.connect(self.store.hot_path) as conn:
            original = conn.execute(
                "SELECT value FROM raw_points WHERE timestamp_ms=?",
                (1_700_000_001_123,),
            ).fetchone()
            conflicts = conn.execute(
                "SELECT COUNT(*) FROM conflicts WHERE timestamp_ms=?",
                (1_700_000_001_123,),
            ).fetchone()[0]
        self.assertEqual(original[0], 10.0)
        self.assertEqual(conflicts, 1)

    def test_ingestion_classifies_fresh_stale_future_and_historical_backfill(self):
        now_ms = int(time.time() * 1000)
        self.store.insert_points([
            (now_ms - 10_000, 1.0),
            (now_ms - 3_600_000, 2.0),
            (now_ms + 600_000, 3.0),
        ], "query-hash")
        self.store.insert_points([(1_700_000_000_123, 4.0)], "query-hash", historical_backfill=True)
        with sqlite3.connect(self.store.hot_path) as conn:
            statuses = dict(conn.execute("SELECT value,grid_status FROM raw_points"))
        self.assertEqual(statuses[1.0], "accepted")
        self.assertEqual(statuses[2.0], "stale")
        self.assertEqual(statuses[3.0], "future_timestamp")
        self.assertEqual(statuses[4.0], "historical_backfill")

    def test_scheduler_rejects_single_request_slot_that_cannot_reserve_live_capacity(self):
        cfg = {
            "graphs": [GRAPH],
            "max_concurrent_graphs": 1,
            "max_concurrent_grafana_requests": 1,
        }
        with patch.object(collector, "load_registry", return_value=cfg):
            with self.assertRaisesRegex(ValueError, "must be at least 2"):
                collector.run_once()

    def test_retry_exhausted_returns_nonzero_when_graph_lock_is_busy(self):
        class BusyContext:
            def __enter__(self):
                raise RuntimeError("collector is currently using this graph")

            def __exit__(self, _exc_type, _exc, _traceback):
                return False

        class BusyStore:
            def __init__(self, *_args, **_kwargs):
                pass

            def single_instance_lock(self):
                return BusyContext()

        cfg = {"graphs": [GRAPH], "hot_days": 100}
        with patch.object(collector, "load_registry", return_value=cfg), \
             patch.object(collector, "GraphStore", BusyStore), \
             patch.object(sys, "argv", ["run_collector_v4.py", "--retry-exhausted"]):
            self.assertEqual(collector.main(), 1)

    def test_collector_loop_lock_rejects_a_second_long_running_loop(self):
        second_store = GraphStore(GRAPH, root=Path(self.temp.name), hot_days=100, initialize=False)
        with self.store.collector_loop_lock():
            with self.assertRaises(RuntimeError):
                with second_store.collector_loop_lock():
                    pass

    def test_live_requests_keep_reserved_capacity_while_recovery_is_busy(self):
        request_semaphore = threading.BoundedSemaphore(4)
        recovery_semaphore = threading.BoundedSemaphore(2)
        state_lock = threading.Lock()
        active_recovery = 0
        active_total = 0
        max_active_recovery = 0
        max_active_total = 0
        live_started = 0

        class FakeClient:
            def query(self, body):
                nonlocal active_recovery, active_total
                nonlocal max_active_recovery, max_active_total, live_started
                is_live = body[0] in {1, 2}
                with state_lock:
                    active_total += 1
                    max_active_total = max(max_active_total, active_total)
                    if is_live:
                        live_started += 1
                    else:
                        active_recovery += 1
                        max_active_recovery = max(max_active_recovery, active_recovery)
                time.sleep(0.04)
                with state_lock:
                    active_total -= 1
                    if not is_live:
                        active_recovery -= 1
                return {}

        with patch.object(collector, "_body", side_effect=lambda _graph, start, end, _max: (start, end)), \
             patch.object(collector, "extract_points", return_value=[]):
            with ThreadPoolExecutor(max_workers=6) as pool:
                recovery = [
                    pool.submit(
                        collector._fetch_chunk, FakeClient(), GRAPH, 10 + index, 20 + index,
                        2000, 0, request_semaphore=request_semaphore,
                        recovery_semaphore=recovery_semaphore,
                    )
                    for index in range(4)
                ]
                live = [
                    pool.submit(
                        collector._fetch_chunk, FakeClient(), GRAPH, index, index + 10,
                        2000, 0, request_semaphore=request_semaphore,
                    )
                    for index in (1, 2)
                ]
                for future in recovery + live:
                    future.result()

        self.assertEqual(live_started, 2)
        self.assertLessEqual(max_active_recovery, 2)
        self.assertLessEqual(max_active_total, 4)

    def test_portable_entrypoint_validates_from_another_working_directory(self):
        project_root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        completed = subprocess.run(
            [sys.executable, str(project_root / "run_collector_v4.py"), "--check"],
            cwd=self.temp.name,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + "\n" + completed.stderr)
        self.assertIn("2 graph(s) validated", completed.stdout)

    def test_production_v4_registry_and_query_templates_validate_offline(self):
        validated = collector.validate_registry()
        self.assertEqual(
            {(row["series_id"], row["itemid"]) for row in validated},
            {
                ("SHAD_RUBIKA_TRAFFIC", "771910"),
                ("SHAD_RUBIKA_SESSIONS", "771818"),
            },
        )

    def test_registry_rejects_non_numeric_itemid_before_collection(self):
        config = json.loads(collector.CONFIG.read_text(encoding="utf-8"))
        config["graphs"][0]["itemid"] = "771910 OR 1=1"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "registry.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with patch.object(collector, "CONFIG", path):
                with self.assertRaisesRegex(ValueError, "digits only"):
                    collector.load_registry()

    def test_query_template_itemid_must_match_registry_exactly(self):
        graph = {
            **GRAPH,
            "itemid": "771910",
            "query_file": "config/queries/shad_sessions_query.json",
            "value_alias": "TEST_VALUE",
        }
        with self.assertRaisesRegex(ValueError, "raw MySQL table query"):
            collector._body(graph, 0, 120_000, 2_000)

    def test_arbitrary_source_timestamps_are_preserved_without_phase_filtering(self):
        points = [(1_700_000_001_123, 1.0), (1_700_000_011_127, 2.0), (1_700_000_026_141, 3.0)]
        stats = self.store.insert_points(points, "query-hash")
        self.assertEqual(stats["inserted"], 3)
        with sqlite3.connect(self.store.hot_path) as conn:
            stored = [row[0] for row in conn.execute(
                "SELECT timestamp_ms FROM raw_points ORDER BY timestamp_ms"
            )]
        self.assertEqual(stored, [point[0] for point in points])

    def test_same_batch_duplicate_and_non_finite_values_are_reported(self):
        stats = self.store.insert_points(
            [(1_700_000_001_000, 5.0), (1_700_000_001_000, 5.0),
             (1_700_000_001_000, 6.0), (1_700_000_002_000, float("nan"))],
            "query-hash",
        )
        self.assertEqual(stats["received"], 4)
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["duplicates_in_batch"], 2)
        self.assertEqual(stats["conflicts"], 1)
        self.assertEqual(stats["invalid"], 1)

    def test_empty_multi_hour_response_is_not_treated_as_complete_history(self):
        class EmptyClient:
            def query(self, body):
                return {"results": {"A": {"frames": []}}}

        with patch.object(collector, "_body", return_value={}), \
             patch.object(collector, "extract_points", side_effect=collector.EmptyResultError), \
             patch.object(collector.time, "sleep"):
            points, retries, requests, errors = collector._fetch_chunk(
                EmptyClient(), GRAPH, 1_000, 7_201_000, 2_000, retries=1
            )
        self.assertEqual(points, [])
        self.assertEqual(retries, 1)
        self.assertEqual(requests, 2)
        self.assertTrue(errors)
        self.assertTrue(errors[0]["retryable"])
        self.assertIn("Empty successful response", errors[0]["message"])

    def test_short_empty_range_remains_a_valid_empty_window(self):
        class EmptyClient:
            def query(self, body):
                return {"results": {"A": {"frames": []}}}

        with patch.object(collector, "_body", return_value={}), \
             patch.object(collector, "extract_points", side_effect=collector.EmptyResultError), \
             patch.object(collector.time, "sleep"):
            points, retries, requests, errors = collector._fetch_chunk(
                EmptyClient(), GRAPH, 1_000, 120_000, 2_000, retries=1
            )
        self.assertEqual(points, [])
        self.assertEqual(retries, 0)
        self.assertEqual(requests, 1)
        self.assertEqual(errors, [])

    def test_empty_successful_chunk_is_not_added_to_recovery_queue(self):
        cfg = {"chunk_days": 5, "initial_fetch_workers": 1, "chunk_retries": 0, "fallback_cadence_seconds": 10}
        with patch.object(collector, "_fetch_chunk", return_value=([], 0)):
            summary = collector._fetch(
                object(), GRAPH, [(1000, 2000)], cfg, self.store, "query-hash"
            )
        self.assertEqual(summary["failed_chunks"], 0)
        self.assertEqual(summary["received"], 0)
        self.assertEqual(self.store.pending_chunks(limit=10), [])

    def test_partial_historical_chunk_requeries_daily_slices_to_fill_existing_source_gaps(self):
        day_ms = 86_400_000
        interval_ms = 120_000
        start_ms = 60_000
        end_ms = start_ms + 5 * day_ms
        expected_slots = list(range(start_ms, end_ms, interval_ms))
        missing_slots = set(expected_slots[1000:1120])
        parent_points = [(slot, float(index)) for index, slot in enumerate(expected_slots)
                         if slot not in missing_slots]
        gap_points = [(slot, 99_999.0) for slot in sorted(missing_slots)]
        calls = []

        def fake_fetch(_client, _graph, child_start, child_end, _maximum, *_args, **_kwargs):
            calls.append((child_start, child_end))
            if (child_start, child_end) == (start_ms, end_ms):
                return parent_points, 0, 1, []
            return [
                point for point in gap_points
                if child_start <= point[0] < child_end
            ], 0, 1, []

        cfg = {
            "chunk_days": 5,
            "initial_fetch_workers": 1,
            "chunk_retries": 0,
            "fallback_cadence_seconds": 120,
            "minimum_initial_history_coverage_ratio": 0.98,
        }
        with patch.object(collector, "_fetch_chunk", side_effect=fake_fetch):
            summary = collector._fetch(
                object(), GRAPH, [(start_ms, end_ms)], cfg, self.store, "query-hash",
                historical_ranges={(start_ms, end_ms)},
            )

        self.assertEqual(len(calls), 6)  # original five-day request + five daily probes
        self.assertEqual(summary["failed_chunks"], 0)
        self.assertEqual(summary["missing_points"], 0)
        self.assertEqual(summary["received"], 3600)
        with sqlite3.connect(self.store.hot_path) as conn:
            status, expected, missing = conn.execute(
                """SELECT status,expected_points,missing_points FROM collection_chunks
                   WHERE start_ms=? AND end_ms=?""",
                (start_ms, end_ms),
            ).fetchone()
        self.assertEqual(status, "success")
        self.assertEqual(expected, 3600)
        self.assertEqual(missing, 0)

    def test_historical_chunk_within_98_percent_policy_is_accepted_not_retried(self):
        start_ms, end_ms = 60_000, 12_060_000  # 100 canonical 120-second slots
        points = [
            (start_ms + index * 120_000, 1000 + index)
            for index in range(100) if index != 50
        ]
        cfg = {
            "chunk_days": 5,
            "initial_fetch_workers": 1,
            "chunk_retries": 0,
            "fallback_cadence_seconds": 120,
            "minimum_initial_history_coverage_ratio": 0.98,
        }
        with patch.object(collector, "_fetch_chunk", return_value=(points, 0)):
            summary = collector._fetch(
                object(), GRAPH, [(start_ms, end_ms)], cfg, self.store,
                "query-hash", historical_ranges={(start_ms, end_ms)},
            )
        self.assertEqual(summary["failed_chunks"], 0)
        self.assertEqual(summary["missing_points"], 1)
        self.assertEqual(self.store.pending_chunks(limit=10), [])
        with sqlite3.connect(self.store.hot_path) as conn:
            row = conn.execute(
                "SELECT status,missing_points FROM collection_chunks WHERE start_ms=? AND end_ms=?",
                (start_ms, end_ms),
            ).fetchone()
        self.assertEqual(row, ("success", 1))

    def test_initial_partial_status_does_not_close_from_incremental_only_chunk(self):
        self.store.mark_initial_collection_started(60_000, 300_000, chunk_days=1)
        self.store.record_chunk(
            60_000, 300_000, "partial", historical_backfill=True,
            attempts=1, error="historical gap",
        )
        self.store.record_chunk(
            400_000, 500_000, "success", historical_backfill=False, attempts=1,
        )
        self.store.record_run("incremental", 400_000, 500_000, 0, 0, "success")
        metadata = json.loads(self.store.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(metadata["initial_collection"]["status"], "initial_backfill")

    def test_single_instance_lock_rejects_a_second_lock_for_same_graph(self):
        with self.store.single_instance_lock():
            with self.assertRaises(RuntimeError):
                with self.store.single_instance_lock():
                    pass

    def test_ledger_retention_preserves_pending_chunks(self):
        self.store.record_chunk(1000, 2000, "failed", attempts=1, error="retry")
        self.store.record_chunk(3000, 4000, "success", attempts=1)
        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute("UPDATE collection_runs SET finished_at_utc='2000-01-01T00:00:00Z'")
            conn.execute("UPDATE collection_chunks SET updated_at_utc='2000-01-01T00:00:00Z' WHERE status='success'")
        result = self.store.prune_ledgers(30)
        self.assertGreaterEqual(result["successful_chunks_deleted"], 1)
        self.assertEqual(self.store.pending_chunks(limit=10), [(1000, 2000)])

    def test_ledger_retention_prunes_resolved_quality_chunks_and_compacts_conflict_observations(self):
        self.store.record_chunk(
            1000, 2000, "success", attempts=1,
            stats={"conflicts": 2, "invalid": 1, "missing_points": 3},
        )
        with sqlite3.connect(self.store.hot_path) as conn:
            conn.execute(
                "UPDATE collection_chunks SET updated_at_utc='2000-01-01T00:00:00Z' "
                "WHERE start_ms=1000"
            )
            conn.executemany(
                "INSERT INTO conflicts(timestamp_ms,old_value,new_value,observed_at_utc) "
                "VALUES(?,?,?,?)",
                [
                    (123456, 1.0, 2.0, "2000-01-01T00:00:00Z"),
                    (123456, 1.0, 3.0, "2000-01-02T00:00:00Z"),
                    (123456, 1.0, 4.0, "2000-01-03T00:00:00Z"),
                ],
            )

        result = self.store.prune_ledgers(30)
        self.assertEqual(result["successful_chunks_deleted"], 1)
        self.assertEqual(result["conflict_observations_compacted"], 2)
        with sqlite3.connect(self.store.hot_path) as conn:
            remaining = conn.execute(
                "SELECT COUNT(*) FROM conflicts WHERE timestamp_ms=123456"
            ).fetchone()[0]
            chunks = conn.execute(
                "SELECT COUNT(*) FROM collection_chunks WHERE start_ms=1000"
            ).fetchone()[0]
        self.assertEqual(remaining, 1)
        self.assertEqual(chunks, 0)

    def test_failed_chunk_is_durable_and_removed_from_recovery_after_success(self):
        self.store.record_chunk(1000, 2000, "failed", attempts=4, error="timeout")
        self.store.record_chunk(3000, 4000, "failed", attempts=4, error="gateway")
        self.assertEqual(
            self.store.pending_chunks(limit=10),
            [(1000, 2000), (3000, 4000)],
        )
        self.store.record_chunk(1000, 2000, "success", attempts=1, stats={
            "received": 2, "inserted": 2,
        })
        self.assertEqual(self.store.pending_chunks(limit=10), [(3000, 4000)])

    def test_exhausted_chunk_requires_explicit_manual_requeue(self):
        start, end = 60_000, 660_000
        self.store.record_chunk(start, end, "failed", attempts=12, error="repeated transport failure")
        self.assertEqual(self.store.pending_chunks(limit=10), [])
        self.assertEqual(self.store.retry_exhausted_chunks(), 1)
        self.assertEqual(self.store.pending_chunks(limit=10), [(start, end)])
        with sqlite3.connect(self.store.hot_path) as conn:
            row = conn.execute(
                "SELECT status,attempts,last_error FROM collection_chunks WHERE start_ms=?",
                (start,),
            ).fetchone()
        self.assertEqual(row[0:2], ("failed", 0))
        self.assertIn("manually re-queued", row[2])

    def test_hot_to_cold_migration_uses_multiple_verified_batches(self):
        now_ms = int(time.time() * 1000)
        old_start = now_ms - 102 * 86_400_000
        points = [(old_start + index * 120_000, str(1000 + index)) for index in range(125)]
        self.store.insert_points(points, "test-query", historical_backfill=True)
        moved = self.store.move_expired(now_ms=now_ms, refresh=False, batch_size=50)
        self.assertEqual(moved, len(points))
        with sqlite3.connect(self.store.hot_path) as hot, sqlite3.connect(self.store.cold_path) as cold:
            self.assertEqual(hot.execute("SELECT COUNT(*) FROM raw_points").fetchone()[0], 0)
            self.assertEqual(cold.execute("SELECT COUNT(*) FROM raw_points").fetchone()[0], len(points))

    def test_store_counters_follow_insert_and_hot_to_cold_migration(self):
        now_ms = int(time.time() * 1000)
        old_ts = now_ms - 200 * 86400000
        recent_ts = now_ms - 50 * 86400000
        self.store.insert_points([(old_ts, 1.0), (recent_ts, 2.0)], "query-hash", historical_backfill=True)
        with sqlite3.connect(self.store.hot_path) as conn:
            before = conn.execute("SELECT total_points,eligible_points FROM store_stats WHERE id=1").fetchone()
        self.assertEqual(before, (2, 2))
        moved = self.store.move_expired(now_ms, refresh=False)
        self.assertEqual(moved, 1)
        with sqlite3.connect(self.store.hot_path) as hot, sqlite3.connect(self.store.cold_path) as cold:
            hot_stats = hot.execute("SELECT total_points,eligible_points FROM store_stats WHERE id=1").fetchone()
            cold_stats = cold.execute("SELECT total_points,eligible_points FROM store_stats WHERE id=1").fetchone()
        self.assertEqual(hot_stats, (1, 1))
        self.assertEqual(cold_stats, (1, 1))
        self.assertEqual(self.store.refresh_metadata()["total_points"], 2)

    def test_future_timestamp_does_not_advance_collector_cursor_or_coverage(self):
        now_ms = int(time.time() * 1000)
        self.store.insert_points([
            (now_ms - 30_000, 1.0),
            (now_ms - 15_000, 2.0),
            (now_ms + 600_000, 3.0),
        ], "query-hash")
        self.assertEqual(self.store.latest_timestamp(), now_ms - 15_000)
        coverage = self.store.refresh_metadata()
        self.assertEqual(coverage["total_points"], 2)
        self.assertEqual(coverage["last_timestamp_ms"], now_ms - 15_000)

    def test_metadata_infers_actual_cadence_without_materializing_timestamp_grid(self):
        points = [
            (1_700_000_000_123, 1.0),
            (1_700_000_010_127, 2.0),
            (1_700_000_025_141, 3.0),
            (1_700_000_040_155, 4.0),
        ]
        self.store.insert_points(points, "query-hash")
        coverage = self.store.refresh_metadata()
        self.assertEqual(coverage["total_points"], 4)
        self.assertAlmostEqual(coverage["inferred_cadence_seconds"], 15.014, places=3)
        self.assertGreater(coverage["coverage_ratio"], 0.99)

    def test_chunk_ranges_align_to_odd_minute_phase_without_losing_requested_coverage(self):
        requested_start = 1_700_000_000_001
        requested_end = requested_start + 11 * 86400000
        ranges = collector._chunk_ranges(requested_start, requested_end, 5)
        self.assertEqual(len(ranges), 3)
        self.assertLessEqual(ranges[0][0], requested_start)
        self.assertEqual(ranges[-1][1], requested_end)
        self.assertTrue(all(left[1] == right[0] for left, right in zip(ranges, ranges[1:])))
        self.assertEqual((ranges[0][0] - 60_000) % 120_000, 0)
        self.assertTrue(all(end > start for start, end in ranges))

    def test_max_data_points_uses_inferred_cadence_as_a_hint(self):
        self.store.insert_points(
            [(1_700_000_000_000, 1.0), (1_700_000_015_000, 2.0)],
            "query-hash",
        )
        self.store.refresh_metadata()
        cfg = {"fallback_cadence_seconds": 10, "max_data_points_per_chunk": 1000000}
        ranges = [(0, 5 * 86400000)]
        maximum = collector._max_points_for_range(cfg, GRAPH, self.store, ranges)
        self.assertEqual(maximum, 36000)

    def test_fetch_reports_already_present_points_separately_from_new_inserts(self):
        self.store.insert_points(
            [(1_700_000_001_000, 1.0), (1_700_000_002_000, 2.0)],
            "query-hash",
        )
        cfg = {
            "chunk_days": 5,
            "initial_fetch_workers": 2,
            "chunk_retries": 1,
            "fallback_cadence_seconds": 10,
        }
        with patch.object(
            collector, "_fetch_chunk",
            return_value=(
                [(1_700_000_001_000, 1.0), (1_700_000_002_000, 2.0),
                 (1_700_000_003_000, 3.0)],
                0,
            ),
        ):
            summary = collector._fetch(
                object(), GRAPH, [(1_700_000_000_000, 1_700_000_010_000)],
                cfg, self.store, "query-hash",
            )
        self.assertEqual(summary["received"], 3)
        self.assertEqual(summary["inserted"], 1)
        self.assertEqual(summary["already_present"], 2)
        self.assertEqual(summary["conflicts"], 0)
        self.assertEqual(self.store.pending_chunks(limit=10), [])

    def test_registered_shad_sessions_query_targets_the_expected_item_and_alias(self):
        cfg = collector.load_registry()
        graph = next(
            item for item in cfg["graphs"]
            if item.get("series_id") == "SHAD_RUBIKA_SESSIONS"
        )
        self.assertEqual(graph["graph_id"], "shad_rubika_sessions")
        self.assertEqual(graph["itemid"], "771818")
        body = collector._body(graph, 1_800_000, 2_400_000, 2_000)
        query = body["queries"][0]
        sql = query["rawSql"]
        self.assertIn("itemid='771818'", sql)
        self.assertIn("AS 'Shad-Sessions'", sql)
        self.assertIn("clock*1000 AS time", sql)
        self.assertIn("clock >= 1800 AND clock < 2400", sql)


if __name__ == "__main__":
    unittest.main()
