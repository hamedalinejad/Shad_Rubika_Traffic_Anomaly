"""Focused contract tests for the Formula v3 live Shadow helpers."""
import csv
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.web_dashboard_live_formula_v3 import (
    _build_frozen_reference_points,
    _historical_artifact_rows,
    _latest_ready_artifact_anchor,
    _normalise_observations,
    _slot,
    build_live_formula_v3_shadow,
)


class FormulaV3LiveShadowTests(unittest.TestCase):
    def test_two_minute_grid_phase_is_preserved(self):
        self.assertEqual(_slot(60_000), 60_000)
        self.assertEqual(_slot(180_000), 180_000)
        self.assertEqual(_slot(120_000), 60_000)
        self.assertEqual(_slot(240_000), 180_000)

    def test_conflicting_and_interpolated_observations_are_not_filled(self):
        frame = _normalise_observations([
            {"source_ts": 60_000, "raw_value": 10, "grid_status": "unknown"},
            {"source_ts": 180_000, "raw_value": 11, "grid_status": "interpolated"},
            {"source_ts": 180_001, "raw_value": 12, "grid_status": "unknown"},
            {"source_ts": 180_002, "raw_value": 13, "grid_status": "unknown"},
            {"source_ts": 300_000, "raw_value": 14, "grid_status": "unknown"},
        ])
        self.assertEqual(frame["baseline_slot_timestamp_ms"].tolist(), [60_000, 300_000])
        self.assertEqual(frame["value"].tolist(), [10.0, 14.0])

    def test_frozen_historical_reference_projects_saved_v3_parameters_onto_live_data(self):
        grid_ms = 120_000
        day_ms = 86_400_000
        week_ms = 7 * day_ms
        live_timestamp = 80 * week_ms + 60_000
        artifact_rows = []

        # Create all 42 exact seasonal reference candidates from the saved artifact.
        for week in range(1, 7):
            for offset in range(-3, 4):
                timestamp = live_timestamp - week * week_ms + offset * grid_ms
                artifact_rows.append({
                    "source_ts": timestamp,
                    "raw_value": 100.0 + week * 0.1 + offset * 0.01,
                    "grid_status": "unknown",
                    "artifact_status": "",
                    "level": None,
                    "m50": None,
                    "m80": None,
                })

        # The latest READY historical row supplies the fixed Level and quantiles.
        anchor_timestamp = live_timestamp - 60 * grid_ms
        artifact_rows.append({
            "source_ts": anchor_timestamp,
            "raw_value": 105.0,
            "grid_status": "unknown",
            "artifact_status": "READY",
            "level": 0.08,
            "m50": 0.50,
            "m80": 1.10,
            "level_sample_count": 700,
            "calibration_sample_count": 9_800,
        })

        # An interpolated candidate must not be used to calculate the weekly Base.
        artifact_rows[0]["grid_status"] = "interpolated"

        anchor = _latest_ready_artifact_anchor(artifact_rows)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["timestamp_ms"], anchor_timestamp)
        self.assertEqual(anchor["level"], 0.08)
        self.assertEqual(anchor["m50"], 0.50)
        self.assertEqual(anchor["m80"], 1.10)

        live_rows = [{
            "source_ts": live_timestamp,
            "raw_value": 130.0,
            "grid_status": "unknown",
        }]
        points, metadata = _build_frozen_reference_points(
            [live_timestamp],
            artifact_rows,
            live_rows,
            {"sigma_floor": 0.07},
            anchor,
        )

        self.assertEqual(metadata["mode"], "frozen_historical_v3_test_only")
        self.assertEqual(metadata["status"], "available")
        self.assertTrue(metadata["not_operational_ready"])
        self.assertEqual(metadata["anchor_timestamp_ms"], anchor_timestamp)
        self.assertEqual(len(points), 1)
        point = points[0]
        self.assertEqual(point["status"], "FROZEN_TEST")
        self.assertEqual(point["timestamp_ms"], live_timestamp)
        self.assertEqual(point["actual"], 130.0)
        self.assertIsNotNone(point["expected"])
        self.assertIsNotNone(point["lower_50"])
        self.assertIsNotNone(point["upper_50"])
        self.assertIsNotNone(point["lower_80"])
        self.assertIsNotNone(point["upper_80"])
        self.assertEqual(point["reference_count"], 41)
        self.assertEqual(point["level"], 0.08)
        self.assertEqual(point["m50"], 0.50)
        self.assertEqual(point["m80"], 1.10)
        self.assertEqual(point["anchor_timestamp_ms"], anchor_timestamp)
        self.assertNotEqual(point["status"], "READY")

    def test_frozen_historical_reference_requires_ready_artifact_anchor(self):
        points, metadata = _build_frozen_reference_points(
            [60_000],
            [{"source_ts": 1, "raw_value": 10.0, "grid_status": "unknown"}],
            [],
            {"sigma_floor": 0.07},
        )

        self.assertEqual(points, [])
        self.assertEqual(metadata["status"], "unavailable")
        self.assertTrue(metadata["not_operational_ready"])

    def test_historical_artifact_loader_accepts_worker_series_artifact_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            run_dir = (
                project_root / "data" / "reports" / "baseline_builder"
                / "2026-11-27" / "200951_007eb20f"
            )
            artifact_dir = project_root / "data" / "reports" / "shad_sessions"
            run_dir.mkdir(parents=True)
            artifact_dir.mkdir(parents=True)
            artifact = artifact_dir / "baseline_v3_walk_forward_9847004bca.csv"

            with artifact.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "timestamp_ms", "value_raw", "level", "m50", "m80",
                    "level_sample_count", "calibration_sample_count", "status",
                ])
                writer.writeheader()
                writer.writerow({
                    "timestamp_ms": 60_000, "value_raw": 100,
                    "level": 0.02, "m50": 0.4, "m80": 0.9,
                    "level_sample_count": 700, "calibration_sample_count": 9800,
                    "status": "CALIBRATION_WARMUP",
                })
                writer.writerow({
                    "timestamp_ms": 180_000, "value_raw": 110,
                    "level": 0.08, "m50": 0.5, "m80": 1.1,
                    "level_sample_count": 720, "calibration_sample_count": 9800,
                    "status": "READY",
                })

            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            # This is the Windows-style relative path persisted by BaselineWorker.
            worker_path = str(artifact.relative_to(project_root)).replace("/", "\\\\")
            (run_dir / "manifest.json").write_text(json.dumps({
                "status": "COMPLETED",
                "run_id": "200951_007eb20f",
                "panels": [{
                    "status": "COMPLETED",
                    "series_id": "SHAD_RUBIKA_SESSIONS",
                    "panel_folder": "shad_sessions",
                    "baseline_file": worker_path,
                    "baseline_artifact_sha256": digest,
                }],
            }), encoding="utf-8")

            rows, source, relative_path = _historical_artifact_rows(
                project_root, "SHAD_RUBIKA_SESSIONS", 300_000
            )

            self.assertEqual(len(rows), 2)
            self.assertEqual(source, "saved_formula_v3_artifact:" + digest)
            self.assertEqual(relative_path, str(artifact.relative_to(project_root)))
            anchor = _latest_ready_artifact_anchor(rows)
            self.assertIsNotNone(anchor)
            self.assertEqual(anchor["timestamp_ms"], 180_000)
            self.assertEqual(anchor["level"], 0.08)
            self.assertEqual(anchor["m50"], 0.5)
            self.assertEqual(anchor["m80"], 1.1)

    def test_live_shadow_uses_real_worker_artifact_and_series_specific_bus_table(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            reports_root = project_root / "data" / "reports"
            run_dir = reports_root / "baseline_builder" / "2026-11-27" / "200951_007eb20f"
            artifact_dir = reports_root / "shad_sessions"
            traffic_artifact_dir = reports_root / "shad_traffic"
            bus_path = project_root / "data" / "bus" / "points.sqlite"
            run_dir.mkdir(parents=True)
            artifact_dir.mkdir(parents=True)
            traffic_artifact_dir.mkdir(parents=True)
            bus_path.parent.mkdir(parents=True)

            grid_ms = 120_000
            week_ms = 7 * 86_400_000
            live_timestamp = 80 * week_ms + 60_000
            anchor_timestamp = live_timestamp - 60 * grid_ms
            artifact_rows = []

            for week in range(1, 7):
                for offset in range(-3, 4):
                    timestamp = live_timestamp - week * week_ms + offset * grid_ms
                    artifact_rows.append({
                        "timestamp_ms": timestamp,
                        "value_raw": 100.0 + week * 0.1 + offset * 0.01,
                        "level": "",
                        "m50": "",
                        "m80": "",
                        "level_sample_count": "",
                        "calibration_sample_count": "",
                        "status": "CALIBRATION_WARMUP",
                    })
            artifact_rows.append({
                "timestamp_ms": anchor_timestamp,
                "value_raw": 105.0,
                "level": 0.08,
                "m50": 0.50,
                "m80": 1.10,
                "level_sample_count": 700,
                "calibration_sample_count": 9800,
                "status": "READY",
            })

            artifact = artifact_dir / "baseline_v3_walk_forward_9847004bca.csv"
            with artifact.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(artifact_rows[0]))
                writer.writeheader()
                writer.writerows(artifact_rows)

            traffic_artifact = traffic_artifact_dir / "baseline_v3_walk_forward_01f755da4f.csv"
            traffic_artifact.write_bytes(artifact.read_bytes())
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            traffic_digest = hashlib.sha256(traffic_artifact.read_bytes()).hexdigest()
            sessions_worker_path = str(artifact.relative_to(project_root)).replace("/", "\\\\")
            traffic_worker_path = str(traffic_artifact.relative_to(project_root)).replace("/", "\\\\")
            (run_dir / "manifest.json").write_text(json.dumps({
                "status": "COMPLETED",
                "run_id": "200951_007eb20f",
                "panels": [
                    {
                        "status": "COMPLETED",
                        "series_id": "SHAD_RUBIKA_SESSIONS",
                        "panel_folder": "shad_sessions",
                        "baseline_file": sessions_worker_path,
                        "baseline_artifact_sha256": digest,
                    },
                    {
                        "status": "COMPLETED",
                        "series_id": "SHAD_RUBIKA_TRAFFIC",
                        "panel_folder": "shad_traffic",
                        "baseline_file": traffic_worker_path,
                        "baseline_artifact_sha256": traffic_digest,
                    },
                ],
            }), encoding="utf-8")

            connection = sqlite3.connect(str(bus_path))
            try:
                for table in ("points_shad_rubika_sessions", "points"):
                    connection.execute(f"""
                        CREATE TABLE {table} (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            series_id TEXT NOT NULL,
                            timestamp_ms INTEGER NOT NULL,
                            source_timestamp_ms INTEGER,
                            value REAL NOT NULL,
                            value_raw REAL,
                            grid_status TEXT
                        )
                    """)
                for table, series_id in (
                    ("points_shad_rubika_sessions", "SHAD_RUBIKA_SESSIONS"),
                    ("points", "SHAD_RUBIKA_TRAFFIC"),
                ):
                    connection.execute(f"""
                        INSERT INTO {table} (
                            series_id, timestamp_ms, source_timestamp_ms,
                            value, value_raw, grid_status
                        ) VALUES (?, ?, ?, ?, ?, ?)
                    """, (
                        series_id,
                        live_timestamp,
                        live_timestamp,
                        130.0,
                        130.0,
                        "unknown",
                    ))
                connection.commit()
            finally:
                connection.close()

            (project_root / "config").mkdir()
            (project_root / "config" / "collector.json").write_text(json.dumps({
                "bus": {"sqlite_path": "data/bus/points.sqlite", "table": "points"},
                "series": [
                    {
                        "series_id": "SHAD_RUBIKA_SESSIONS",
                        "enabled": True,
                        "bus_table": "points_shad_rubika_sessions",
                    },
                    {
                        "series_id": "SHAD_RUBIKA_TRAFFIC",
                        "enabled": True,
                        "bus_table": "points",
                    },
                ],
            }), encoding="utf-8")
            (project_root / "config" / "baseline.json").write_text(json.dumps({
                "algorithm": {"formula_v3": {
                    "enabled": True,
                    "history_weeks": 6,
                    "window_radius_slots": 3,
                    "sigma_floor": 0.07,
                    "level_window_hours": 24,
                    "level_exclusion_hours": 2,
                    "calibration_days": 14,
                    "minimum_calibration_coverage_ratio": 0.95,
                    "preview_only": True,
                    "reference_workers": 1,
                    "reference_chunk_rows": 1000,
                }},
            }), encoding="utf-8")

            results = build_live_formula_v3_shadow(
                {
                    "SHAD_RUBIKA_SESSIONS": [live_timestamp],
                    "SHAD_RUBIKA_TRAFFIC": [live_timestamp],
                },
                project_root,
            )

            for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
                with self.subTest(series_id=series_id):
                    result = results[series_id]
                    self.assertEqual(result["source"], "saved_artifact_warm_started")
                    self.assertGreater(result["historical_context_rows"], 0)
                    self.assertEqual(result["live_bus_rows"], 1)
                    self.assertEqual(result["frozen_reference_meta"]["status"], "available")
                    self.assertTrue(result["frozen_reference_meta"]["not_operational_ready"])
                    self.assertEqual(len(result["frozen_reference_points"]), 1)
                    frozen = result["frozen_reference_points"][0]
                    self.assertEqual(frozen["status"], "FROZEN_TEST")
                    self.assertEqual(frozen["timestamp_ms"], live_timestamp)
                    self.assertEqual(frozen["actual"], 130.0)
                    self.assertIsNotNone(frozen["expected"])
                    self.assertEqual(frozen["reference_count"], 42)
                    self.assertEqual(frozen["anchor_timestamp_ms"], anchor_timestamp)

    def test_frozen_reference_does_not_claim_live_validation_without_exact_bus_value(self):
        grid_ms = 120_000
        week_ms = 7 * 86_400_000
        live_timestamp = 80 * week_ms + 60_000
        artifact_rows = []
        for week in range(1, 7):
            for offset in range(-3, 4):
                artifact_rows.append({
                    "source_ts": live_timestamp - week * week_ms + offset * grid_ms,
                    "raw_value": 100.0 + week + offset * 0.01,
                    "grid_status": "unknown",
                })
        anchor = {
            "timestamp_ms": live_timestamp - 60 * grid_ms,
            "level": 0.08,
            "m50": 0.5,
            "m80": 1.1,
            "level_sample_count": 700,
            "calibration_sample_count": 9800,
        }
        points, metadata = _build_frozen_reference_points(
            [live_timestamp], artifact_rows, [], {"sigma_floor": 0.07}, anchor
        )
        self.assertEqual(metadata["status"], "live_value_missing")
        self.assertEqual(metadata["live_matched_points"], 0)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["status"], "FROZEN_LIVE_VALUE_MISSING")




if __name__ == "__main__":
    unittest.main()
