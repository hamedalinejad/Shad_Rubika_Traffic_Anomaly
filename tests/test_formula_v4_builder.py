"""Formula V4 initial-artifact builder contracts."""
from __future__ import annotations

import json
import math
import sqlite3
import tempfile
import unittest
import time
from io import BytesIO
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from unittest.mock import patch

from dashboard_api import baseline_v4
from dashboard_api.baseline_v4_common import decimal_offset_number


class FormulaV4BuilderTests(unittest.TestCase):
    def test_decimal_centering_preserves_unit_differences_above_binary64_integer_precision(self):
        origin = "9007199254740993000"
        self.assertEqual(float(int(origin)), float(int(origin) + 1))
        self.assertEqual(decimal_offset_number(origin, origin), 0.0)
        self.assertEqual(decimal_offset_number("9007199254740993001", origin), 1.0)
        self.assertEqual(decimal_offset_number("9007199254740993002", origin), 2.0)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.graph_id = "test_graph"
        self.graph = {
            "graph_id": self.graph_id,
            "series_id": "TEST_SERIES",
            "display_name": "Test graph",
            "query_file": "unused.json",
            "itemid": "1",
        }
        registry = self.root / "registry.json"
        registry.write_text(json.dumps({"graphs": [self.graph]}), encoding="utf-8")
        self.base = self.root / "data" / "graphs" / self.graph_id
        hot = self.base / "hot" / f"{self.graph_id}_hot.sqlite"
        hot.parent.mkdir(parents=True)
        with sqlite3.connect(hot) as conn:
            conn.execute(
                """CREATE TABLE raw_points(
                    timestamp_ms INTEGER PRIMARY KEY, value REAL NOT NULL,
                    collected_at_utc TEXT, source_lag_seconds REAL,
                    grid_status TEXT, query_hash TEXT
                )"""
            )
            conn.execute(
                """CREATE TABLE conflicts(
                    timestamp_ms INTEGER, old_value REAL, new_value REAL,
                    observed_at_utc TEXT
                )"""
            )
            start = int(datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc).timestamp() * 1000)
            rows = []
            for day in range(10):
                for slot in range(720):
                    ts = start + (day * 720 + slot) * 120_000
                    rows.append((ts, 100.0 + slot / 10.0, "2026-01-10T00:00:00Z", 300.0, "unknown", "test"))
            conn.executemany("INSERT INTO raw_points VALUES(?,?,?,?,?,?)", rows)
            # Only genuinely invalid/stale samples are excluded. Legacy
            # off-grid/order/duplicate labels must not erase canonical values.
            for excluded_index, quality in enumerate(("stale", "off_grid", "duplicate", "out_of_order")):
                conn.execute(
                    "UPDATE raw_points SET grid_status=? WHERE timestamp_ms=?",
                    (quality, rows[excluded_index][0]),
                )
        self.output = self.root / "artifacts"
        self.patches = [
            patch.object(baseline_v4, "ROOT", self.root),
            patch.object(baseline_v4, "REGISTRY", registry),
            patch.object(baseline_v4, "OUTPUT", self.output),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_build_endpoint_queues_background_job_and_exposes_completion(self):
        baseline_v4._BUILD_JOBS.clear()
        baseline_v4._ACTIVE_BUILD_JOB_ID = None

        class Handler:
            def __init__(self, body=b""):
                self.headers = {"Content-Length": str(len(body))}
                self.rfile = BytesIO(body)
                self.status = None
                self.payload = None

            def send_json(self, status, payload):
                self.status = status
                self.payload = payload

        body = json.dumps({"graph_ids": [self.graph_id], "min_points": 100}).encode("utf-8")
        handler = Handler(body)
        handled = baseline_v4.handle_post(
            handler, "/api/baseline-v4/build", urlparse("/api/baseline-v4/build")
        )
        self.assertTrue(handled)
        self.assertEqual(handler.status, 202)
        job_id = handler.payload["job"]["job_id"]
        self.assertEqual(handler.payload["job"]["status"], "queued")

        deadline = time.monotonic() + 3.0
        job = None
        while time.monotonic() < deadline:
            status_handler = Handler()
            baseline_v4.handle_get(
                status_handler,
                "/api/baseline-v4/build-jobs/" + job_id,
                urlparse("/api/baseline-v4/build-jobs/" + job_id),
            )
            job = status_handler.payload["job"]
            if job["status"] in baseline_v4._TERMINAL_BUILD_STATUSES:
                break
            time.sleep(0.01)
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "succeeded", job)
        self.assertEqual(job["results"][0]["graph_id"], self.graph_id)

    def test_runs_endpoint_parses_graph_id_query(self):
        class Handler:
            def __init__(self):
                self.status = None
                self.payload = None

            def send_json(self, status, payload):
                self.status = status
                self.payload = payload

        handler = Handler()
        handled = baseline_v4.handle_get(
            handler,
            "/api/baseline-v4/runs",
            urlparse("/api/baseline-v4/runs?graph_id=test_graph"),
        )
        self.assertTrue(handled)
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.payload, {"runs": [], "active_artifact_id": None})

    def test_builder_preserves_exact_large_source_values_from_value_raw(self):
        origin = 9007199254740993000
        database = self.base / "hot" / f"{self.graph_id}_hot.sqlite"
        with sqlite3.connect(database) as conn:
            conn.execute("ALTER TABLE raw_points ADD COLUMN value_raw TEXT")
            rows = conn.execute("SELECT timestamp_ms,value FROM raw_points ORDER BY timestamp_ms").fetchall()
            conn.executemany(
                "UPDATE raw_points SET value_raw=? WHERE timestamp_ms=?",
                [(str(origin + int(float(value))), int(timestamp)) for timestamp, value in rows],
            )
        result = baseline_v4.build_one(self.graph_id, min_points=1000)
        artifact_path = self.output / self.graph_id / "versions" / result["artifact_id"] / "artifact.json"
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        exact_origin = int(artifact["source"]["analysis_value_origin_raw"])
        self.assertGreater(exact_origin, origin)
        self.assertEqual(artifact["source"]["analysis_value_space"], "decimal_offset_from_history_median")
        self.assertTrue(all(
            math.isfinite(float(slot["seasonal_base_raw"]))
            for slot in artifact["seasonal"]["slots"].values()
        ))

    def test_minimum_slot_support_counts_distinct_local_days(self):
        result = baseline_v4.build_one(self.graph_id, min_points=100)
        artifact_path = (
            self.output / self.graph_id / "versions" /
            result["artifact_id"] / "artifact.json"
        )
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        self.assertEqual(artifact["seasonal"]["slot_count"], 720)
        self.assertEqual(artifact["seasonal"]["min_distinct_days_per_slot"], 8)
        self.assertTrue(all(
            slot["sample_count"] >= 8
            for slot in artifact["seasonal"]["slots"].values()
        ))
        self.assertEqual(artifact["quality"]["status"], "DEGRADED")
        self.assertEqual(artifact["source"]["raw_point_count"], 7200)
        self.assertEqual(artifact["source"]["valid_point_count"], 7200 - 1)
        self.assertEqual(artifact["source"]["quality_breakdown"]["history_quality_excluded_points"], 1)
        self.assertEqual(artifact["source"]["query_hashes"], ["test"])
        self.assertEqual(len(artifact["source"]["registry_hash"]), 64)
        self.assertEqual(len(artifact["source"]["snapshot_hash"]), 64)
        self.assertEqual(artifact["source"]["builder_engine_version"], "formula-v4-weekly-exact-slot-mad-36d-recent-level-7d-static-v11")
        self.assertTrue(any("Less than 43 days" in reason for reason in artifact["quality"]["reasons"]))

    def test_ready_artifact_uses_36_day_shape_and_7_day_level_anchor(self):
        start = int((datetime.now(timezone.utc) - timedelta(days=72, minutes=58)).timestamp() * 1000)
        rows = []
        for day in range(72):
            for slot in range(720):
                ts = start + (day * 720 + slot) * 120_000
                rows.append((ts, 100.0 + slot / 10.0, "2026-03-12T00:00:00Z", 300.0, "unknown", "test"))
        with sqlite3.connect(self.base / "hot" / f"{self.graph_id}_hot.sqlite") as conn:
            conn.execute("DELETE FROM raw_points")
            conn.executemany("INSERT INTO raw_points VALUES(?,?,?,?,?,?)", rows)

        result = baseline_v4.build_one(self.graph_id, min_points=1000)
        artifact_path = self.output / self.graph_id / "versions" / result["artifact_id"] / "artifact.json"
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        source = artifact["source"]
        seasonal = artifact["seasonal"]
        self.assertEqual(result["status"], "READY")
        self.assertAlmostEqual(source["seasonal_training_days_used"], 36.0, delta=0.02)
        self.assertAlmostEqual(source["validation_days_used"], 7.08, delta=0.1)
        self.assertGreaterEqual(source["seasonal_training_valid_points"], 36 * 720)
        self.assertLessEqual(source["seasonal_training_valid_points"], 36 * 720 + 4)
        self.assertGreaterEqual(source["validation_valid_points"], 7 * 720 - 2)
        self.assertLessEqual(source["validation_valid_points"], 7 * 720 + 64)
        self.assertEqual(seasonal["history_days"], 36)
        self.assertEqual(seasonal["validation_days"], 7)
        self.assertEqual(source["artifact_cutoff_timestamp_ms"], source["validation_window_start_ms"])
        self.assertGreaterEqual(seasonal["daily_level_anchor_days_used"], 4)
        self.assertLessEqual(seasonal["daily_level_anchor_days_used"], 7)
        active = json.loads((self.output / self.graph_id / "active.json").read_text(encoding="utf-8"))
        self.assertEqual(active["artifact_id"], result["artifact_id"])
        self.assertEqual(active["status"], "READY")
        self.assertFalse((self.output / self.graph_id / "candidate.json").exists())

    def test_degraded_build_preserves_previous_active_pointer(self):
        graph_root = self.output / self.graph_id
        graph_root.mkdir(parents=True, exist_ok=True)
        active_pointer = graph_root / "active.json"
        previous_active = {"artifact_id": "previous-ready-artifact", "status": "READY_FOR_REPLAY_CALIBRATION"}
        active_pointer.write_text(json.dumps(previous_active), encoding="utf-8")

        result = baseline_v4.build_one(self.graph_id, min_points=100)
        latest = json.loads((graph_root / "latest.json").read_text(encoding="utf-8"))
        active = json.loads(active_pointer.read_text(encoding="utf-8"))

        self.assertEqual(result["status"], "DEGRADED")
        self.assertEqual(latest["artifact_id"], result["artifact_id"])
        self.assertEqual(active, previous_active)

    def test_conflicts_are_counted_in_valid_ratio_and_quality_breakdown(self):
        conflict_ts = int(datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc).timestamp() * 1000) + 10 * 120_000
        with sqlite3.connect(self.base / "hot" / f"{self.graph_id}_hot.sqlite") as conn:
            conn.execute(
                "INSERT INTO conflicts VALUES(?,?,?,?)",
                (conflict_ts, 100.0, 101.0, "2026-01-10T00:00:01Z"),
            )
        result = baseline_v4.build_one(self.graph_id, min_points=100)
        artifact_path = (
            self.output / self.graph_id / "versions" /
            result["artifact_id"] / "artifact.json"
        )
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        quality = artifact["source"]["quality_breakdown"]
        self.assertEqual(quality["history_conflicted_timestamps_excluded"], 1)
        self.assertEqual(quality["history_raw_points"], 7200)
        self.assertEqual(quality["history_valid_points"], 7198)
        self.assertAlmostEqual(artifact["source"]["valid_ratio"], 7198 / 7200, places=6)

    def test_seed_uses_prior_day_references_and_remains_finite(self):
        result = baseline_v4.build_one(self.graph_id, min_points=100)
        artifact_path = (
            self.output / self.graph_id / "versions" /
            result["artifact_id"] / "artifact.json"
        )
        artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
        seed = artifact["initial_state"]["near_residual_seed_raw"]
        self.assertIsNotNone(seed)
        self.assertTrue(abs(float(seed)) < 1000.0)


if __name__ == "__main__":
    unittest.main()
