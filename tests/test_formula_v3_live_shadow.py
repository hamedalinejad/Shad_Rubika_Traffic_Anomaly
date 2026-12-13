"""Focused contract tests for the Formula V4 live Shadow helpers."""
import csv
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.web_dashboard_live_formula_v3 import (
    _build_frozen_reference_points,
    _core_baseline_panel_map,
    _cache_connection,
    _historical_artifact_rows,
    _latest_ready_artifact_anchor,
    _normalise_observations,
    _read_cached,
    _safe_point,
    _write_cached,
    _slot,
    build_live_formula_v3_shadow,
)


class FormulaV3LiveShadowTests(unittest.TestCase):
    def test_core_baseline_panel_map_uses_collector_config_when_v4_graph_omits_mapping(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            config_dir = project_root / "config"
            config_dir.mkdir()
            (config_dir / "collector.json").write_text(json.dumps({
                "series": [
                    {"series_id": "SHAD_RUBIKA_TRAFFIC", "baseline_folder": "shad_traffic"},
                    {"series_id": "SHAD_RUBIKA_SESSIONS", "baseline_folder": "shad_sessions"},
                ]
            }), encoding="utf-8")
            v4_registry = {
                "SHAD_RUBIKA_TRAFFIC": {"graph_id": "shad_rubika_traffic"},
                "SHAD_RUBIKA_SESSIONS": {"graph_id": "shad_rubika_sessions"},
            }
            self.assertEqual(
                _core_baseline_panel_map(
                    project_root, v4_registry,
                    ["SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"],
                ),
                {
                    "SHAD_RUBIKA_TRAFFIC": "shad_traffic",
                    "SHAD_RUBIKA_SESSIONS": "shad_sessions",
                },
            )

    def test_two_minute_grid_phase_is_preserved(self):
        self.assertEqual(_slot(60_000), 60_000)
        self.assertEqual(_slot(180_000), 180_000)
        self.assertEqual(_slot(120_000), 60_000)
        self.assertEqual(_slot(240_000), 180_000)

    def test_interpolated_and_conflicting_rows_are_skipped_and_valid_slot_duplicates_dedupe(self):
        frame = _normalise_observations([
            {"source_ts": 60_000, "raw_value": 10, "grid_status": "unknown"},
            {"source_ts": 180_000, "raw_value": 11, "grid_status": "interpolated"},
            {"source_ts": 180_001, "raw_value": 12, "grid_status": "unknown"},
            {"source_ts": 180_002, "raw_value": 13, "grid_status": "unknown"},
            {"source_ts": 300_000, "raw_value": 14, "grid_status": "unknown"},
            {"source_ts": 420_000, "raw_value": 15, "grid_status": "conflict"},
        ])
        self.assertEqual(frame["baseline_slot_timestamp_ms"].tolist(), [60_000, 180_000, 300_000])
        self.assertEqual(frame["value"].tolist(), [10.0, 13.0, 14.0])

    def test_frozen_historical_reference_projects_saved_v4_error_quantiles_onto_live_data(self):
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
                    "calibration_q025": None,
                    "calibration_q10": None,
                    "calibration_q25": None,
                    "calibration_q75": None,
                    "calibration_q90": None,
                    "calibration_q975": None,
                })

        # The latest READY historical row supplies the fixed Level and quantiles.
        anchor_timestamp = live_timestamp - 60 * grid_ms
        artifact_rows.append({
            "source_ts": anchor_timestamp,
            "raw_value": 105.0,
            "grid_status": "unknown",
            "artifact_status": "READY",
            "level": 0.08,
            "calibration_q025": -0.10,
            "calibration_q10": -0.05,
            "calibration_q25": -0.02,
            "calibration_q75": 0.02,
            "calibration_q90": 0.05,
            "calibration_q975": 0.10,
            "calibration_effective_n": 64,
            "calibration_source": "weekday_time_56d",
            "level_sample_count": 700,
            "calibration_sample_count": 9_800,
        })

        # An interpolated candidate must not be used to calculate the weekly Base.
        artifact_rows[0]["grid_status"] = "interpolated"

        anchor = _latest_ready_artifact_anchor(artifact_rows)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["timestamp_ms"], anchor_timestamp)
        self.assertEqual(anchor["level"], 0.08)
        self.assertEqual(anchor["q025"], -0.10)
        self.assertEqual(anchor["q975"], 0.10)

        live_rows = [{
            "source_ts": live_timestamp,
            "raw_value": 130.0,
            "grid_status": "unknown",
        }]
        points, metadata = _build_frozen_reference_points(
            [live_timestamp],
            artifact_rows,
            live_rows,
            {},
            anchor,
        )

        self.assertEqual(metadata["mode"], "frozen_historical_v4_test_only")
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
        self.assertEqual(point["calibration_q025"], -0.10)
        self.assertEqual(point["calibration_q975"], 0.10)
        self.assertEqual(point["calibration_effective_n"], 64)
        self.assertEqual(point["anchor_timestamp_ms"], anchor_timestamp)
        self.assertNotEqual(point["status"], "READY")

    def test_frozen_historical_reference_requires_ready_artifact_anchor(self):
        points, metadata = _build_frozen_reference_points(
            [60_000],
            [{"source_ts": 1, "raw_value": 10.0, "grid_status": "unknown"}],
            [],
            {},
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
                    "timestamp_ms", "value_raw", "level",
                    "calibration_q025", "calibration_q10", "calibration_q25",
                    "calibration_q75", "calibration_q90", "calibration_q975",
                    "calibration_effective_n", "calibration_source",
                    "level_sample_count", "calibration_sample_count", "status",
                ])
                writer.writeheader()
                writer.writerow({
                    "timestamp_ms": 60_000, "value_raw": 100,
                    "level": 0.02,
                    "calibration_q025": -0.10, "calibration_q10": -0.05,
                    "calibration_q25": -0.02, "calibration_q75": 0.02,
                    "calibration_q90": 0.05, "calibration_q975": 0.10,
                    "calibration_effective_n": 62, "calibration_source": "weekday_time_56d",
                    "level_sample_count": 700, "calibration_sample_count": 9800,
                    "status": "CALIBRATION_WARMUP",
                })
                writer.writerow({
                    "timestamp_ms": 180_000, "value_raw": 110,
                    "level": 0.08,
                    "calibration_q025": -0.12, "calibration_q10": -0.06,
                    "calibration_q25": -0.025, "calibration_q75": 0.025,
                    "calibration_q90": 0.06, "calibration_q975": 0.12,
                    "calibration_effective_n": 64, "calibration_source": "hierarchical_blend",
                    "level_sample_count": 720, "calibration_sample_count": 9800,
                    "status": "READY",
                })

            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            # This is the Windows-style relative path persisted by BaselineWorker.
            worker_path = str(artifact.relative_to(project_root)).replace("/", "\\")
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
            self.assertEqual(source, "saved_formula_v4_artifact:" + digest)
            self.assertEqual(relative_path, str(artifact.relative_to(project_root)))
            anchor = _latest_ready_artifact_anchor(rows)
            self.assertIsNotNone(anchor)
            self.assertEqual(anchor["timestamp_ms"], 180_000)
            self.assertEqual(anchor["level"], 0.08)
            self.assertEqual(anchor["q025"], -0.12)
            self.assertEqual(anchor["q975"], 0.12)
            self.assertEqual(anchor["calibration_effective_n"], 64)

    def test_live_shadow_reads_only_collector_v4_hot_cold_stores(self):
        from collector_v4.storage import GraphStore

        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            (project_root / "config").mkdir()
            (project_root / "collector_v4").mkdir()
            (project_root / "data").mkdir()

            grid_ms = 120_000
            week_ms = 7 * 86_400_000
            live_timestamp = 80 * week_ms + 60_000
            graphs = [
                {
                    "graph_id": "shad_rubika_sessions",
                    "display_name": "Shad/Rubika Sessions",
                    "series_id": "SHAD_RUBIKA_SESSIONS",
                    "query_file": "config/queries/shad_sessions_query.json",
                    "itemid": "771818",
                },
                {
                    "graph_id": "shad_rubika_traffic",
                    "display_name": "Shad/Rubika Traffic",
                    "series_id": "SHAD_RUBIKA_TRAFFIC",
                    "query_file": "config/queries/shad_traffic_query.json",
                    "itemid": "771910",
                },
            ]
            (project_root / "collector_v4" / "registry.json").write_text(
                json.dumps({"graphs": graphs}), encoding="utf-8"
            )
            (project_root / "config" / "baseline.json").write_text(json.dumps({
                "algorithm": {"formula_v3": {
                    "enabled": True,
                    "history_weeks": 6,
                    "window_radius_slots": 3,
                    "level_window_hours": 2,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 60,
                    "calibration_primary_days": 56,
                    "calibration_fallback_days": 14,
                    "calibration_min_primary_samples": 4,
                    "calibration_min_secondary_samples": 7,
                    "calibration_min_global_samples": 500,
                    "calibration_min_effective_samples": 5,
                    "calibration_width_floor_log": 0.01,
                    "preview_only": True,
                    "reference_workers": 1,
                    "reference_chunk_rows": 1000,
                }},
            }), encoding="utf-8")

            for graph in graphs:
                store = GraphStore(graph, root=project_root / "data" / "graphs")
                with sqlite3.connect(str(store.hot_path)) as connection:
                    connection.execute(
                        """
                        INSERT INTO raw_points(
                            timestamp_ms, value, value_raw, collected_at_utc,
                            source_lag_seconds, grid_status, query_hash
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            live_timestamp,
                            130.0,
                            "130",
                            "2026-12-01T00:00:00Z",
                            0.0,
                            "historical_backfill",
                            "v4-test",
                        ),
                    )

            with patch(
                "dashboard_api.web_dashboard_live_formula_v3.read_graph_revision_token",
                side_effect=PermissionError(13, "Permission denied"),
            ):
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
                    self.assertEqual(result["source"], "collector_v4_sqlite_recomputed")
                    self.assertIn(
                        "PermissionError",
                        result["collector_v4_source_audit"]["revision_preflight_error"],
                    )
                    self.assertEqual(result["historical_context_rows"], 1)
                    self.assertEqual(result["collector_v4_rows"], 1)
                    self.assertEqual(result["frozen_reference_meta"]["status"], "unavailable")
                    self.assertEqual(len(result["points"]), 1)
                    point = result["points"][0]
                    self.assertEqual(point["timestamp_ms"], live_timestamp)
                    self.assertNotEqual(point["status"], "READY")

            # A second refresh with unchanged Collector revisions must not scan
            # the 100-day causal history again; the revision token is the cache gate.
            with patch(
                "dashboard_api.web_dashboard_live_formula_v3.read_graph_points",
                side_effect=AssertionError("cache preflight should bypass full history read"),
            ):
                cached_results = build_live_formula_v3_shadow(
                    {
                        "SHAD_RUBIKA_SESSIONS": [live_timestamp],
                        "SHAD_RUBIKA_TRAFFIC": [live_timestamp],
                    },
                    project_root,
                )
            for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
                with self.subTest(cached_series_id=series_id):
                    cached = cached_results[series_id]
                    self.assertEqual(cached["source"], "collector_v4_revision_cache")
                    self.assertTrue(cached["formula_v3"]["diagnostics"]["cache_preflight_hit"])
                    self.assertEqual(cached["points"][0]["timestamp_ms"], live_timestamp)

            # A genuine append changes the raw SQLite revision. The engine must
            # verify the old canonical prefix, then evaluate only this new row.
            appended_timestamp = live_timestamp + grid_ms
            for graph in graphs:
                store = GraphStore(graph, root=project_root / "data" / "graphs")
                with sqlite3.connect(str(store.hot_path)) as connection:
                    connection.execute(
                        """
                        INSERT INTO raw_points(
                            timestamp_ms, value, value_raw, collected_at_utc,
                            source_lag_seconds, grid_status, query_hash
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            appended_timestamp,
                            131.0,
                            "131",
                            "2026-12-01T00:02:00Z",
                            0.0,
                            "historical_backfill",
                            "v4-test",
                        ),
                    )

            incremental_results = build_live_formula_v3_shadow(
                {
                    "SHAD_RUBIKA_SESSIONS": [live_timestamp, appended_timestamp],
                    "SHAD_RUBIKA_TRAFFIC": [live_timestamp, appended_timestamp],
                },
                project_root,
            )
            for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
                with self.subTest(incremental_series_id=series_id):
                    incremental = incremental_results[series_id]
                    diagnostics = incremental["formula_v3"]["diagnostics"]
                    self.assertEqual(
                        incremental["source"], "collector_v4_incremental_checkpoint"
                    )
                    self.assertEqual(diagnostics["calculation_mode"], "incremental_append")
                    self.assertEqual(diagnostics["incremental_recomputed_points"], 1)
                    self.assertEqual(len(incremental["points"]), 2)
                    self.assertEqual(
                        incremental["points"][-1]["timestamp_ms"], appended_timestamp
                    )

    def test_frozen_reference_does_not_claim_live_validation_without_exact_v4_value(self):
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
            "q025": -0.10,
            "q10": -0.05,
            "q25": -0.02,
            "q75": 0.02,
            "q90": 0.05,
            "q975": 0.10,
            "calibration_effective_n": 64,
            "calibration_source": "weekday_time_56d",
            "level_sample_count": 700,
            "calibration_sample_count": 9800,
        }
        points, metadata = _build_frozen_reference_points(
            [live_timestamp], artifact_rows, [], {}, anchor
        )
        self.assertEqual(metadata["status"], "live_value_missing")
        self.assertEqual(metadata["live_matched_points"], 0)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["status"], "FROZEN_LIVE_VALUE_MISSING")


    def test_live_cache_migrates_diagnostics_and_round_trips_calibration_quantiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache_path = Path(temporary) / "formula_v3_live_cache.sqlite"
            with sqlite3.connect(str(cache_path)) as connection:
                connection.execute(
                    """
                    CREATE TABLE formula_v3_live_cache (
                        series_id TEXT PRIMARY KEY,
                        fingerprint TEXT NOT NULL,
                        points_json TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    )
                    """
                )

            timestamp = 60_000
            fingerprint = "test-fingerprint"
            point = {
                "timestamp_ms": timestamp,
                "status": "READY",
                "lower_95": 98.0,
                "upper_95": 122.0,
                "s95": 0.91,
                "calibration_q025": -0.10,
                "calibration_q10": -0.06,
                "calibration_q25": -0.02,
                "calibration_q75": 0.02,
                "calibration_q90": 0.06,
                "calibration_q975": 0.10,
                "calibration_effective_n": 64,
                "calibration_source": "weekday_time_56d",
                "confidence": "MEDIUM",
                "anomaly_status": "NONE",
                "anomaly_direction": "NONE",
                "reference_count": 42,
                "reference_week_count": 6,
                "level_sample_count": 700,
                "calibration_sample_count": 9_800,
            }
            diagnostics = {
                "rows_input": 60_383,
                "reference_count_median": 41.5,
                "level_sample_count_median": 702.0,
                "calibration_sample_count_median": 9_900.0,
                "reference_compute_seconds": 0.45,
            }

            _write_cached(
                cache_path,
                "SHAD_RUBIKA_TRAFFIC",
                fingerprint,
                [point],
                diagnostics,
            )
            cached = _read_cached(
                cache_path,
                "SHAD_RUBIKA_TRAFFIC",
                fingerprint,
                [timestamp],
            )

            self.assertIsNotNone(cached)
            cached_points, cached_diagnostics = cached
            self.assertEqual(cached_points[0]["s95"], 0.91)
            self.assertEqual(cached_points[0]["calibration_q025"], -0.10)
            self.assertEqual(cached_points[0]["calibration_q975"], 0.10)
            self.assertEqual(cached_points[0]["confidence"], "MEDIUM")
            self.assertEqual(cached_diagnostics["rows_input"], 60_383)
            self.assertEqual(cached_diagnostics["reference_count_median"], 41.5)

            with _cache_connection(cache_path) as connection:
                columns = {
                    str(row[1])
                    for row in connection.execute("PRAGMA table_info(formula_v3_live_cache)")
                }
            self.assertIn("diagnostics_json", columns)

    def test_safe_point_preserves_point_in_time_calibration_diagnostics(self):
        source = {
            "timestamp_ms": 60_000,
            "expected": 120.0,
            "lower_50": 110.0,
            "upper_50": 130.0,
            "lower_80": 100.0,
            "upper_80": 140.0,
            "lower_95": 95.0,
            "upper_95": 150.0,
            "s95": -1.2,
            "base": 4.0,
            "level": 0.1,
            "sigma": 0.07,
            "reference_sigma": 0.07,
            "adaptation_scale": 0.025,
            "residual": 0.12,
            "clean_residual": 0.1,
            "forecast_error": -0.08,
            "expected_log1p": 4.1,
            "value_log1p": 4.15,
            "calibration_q025": -0.10,
            "calibration_q10": -0.06,
            "calibration_q25": -0.02,
            "calibration_q75": 0.02,
            "calibration_q90": 0.06,
            "calibration_q975": 0.10,
            "calibration_effective_n": 64,
            "calibration_source": "weekday_time_56d",
            "confidence_score": 0.72,
            "confidence": "MEDIUM",
            "anomaly_status": "WARNING",
            "anomaly_direction": "DOWN",
            "excursion_count": 3,
            "excursion_duration_ms": 240_000,
            "warning_start_ms": 60_000,
            "level_winsorized": True,
            "reference_count": 42,
            "reference_week_count": 6,
            "level_sample_count": 700,
            "calibration_sample_count": 10_000,
            "benchmark_last_week": 118.0,
            "status": "READY",
        }
        point = _safe_point(source)
        self.assertEqual(point["s95"], -1.2)
        self.assertEqual(point["calibration_q025"], -0.10)
        self.assertEqual(point["calibration_q975"], 0.10)
        self.assertEqual(point["confidence"], "MEDIUM")
        self.assertEqual(point["anomaly_status"], "WARNING")
        self.assertTrue(point["level_winsorized"])
        self.assertEqual(point["reference_week_count"], 6)
        self.assertEqual(point["calibration_sample_count"], 10_000)
        self.assertEqual(point["benchmark_last_week"], 118.0)




if __name__ == "__main__":
    unittest.main()
