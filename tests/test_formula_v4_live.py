"""Small retained contracts for the static Formula V4 artifact overlay.

Replay-engine tests were removed with the replay engine. Existing checks for
timestamp quality, artifact selection and direct weekly-slot overlay remain.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web-dashboard"))

import dashboard_api.baseline_v4_live as live  # noqa: E402
from dashboard_api.baseline_v4_live import (  # noqa: E402
    GRID_MS,
    TZ,
    _artifact_for,
    _audit_timestamps,
    handle_post,
)


class FormulaV4StaticOverlayTests(unittest.TestCase):
        def test_timestamp_audit_separates_stored_from_model_usable_grid_coverage(self):
            start = (1_700_000_000_000 // GRID_MS) * GRID_MS + 60_000
            conflict_ts = start + 4 * GRID_MS
            rows = [
                (start + 0 * GRID_MS, 100.0, None, 300.0, "accepted", "100"),
                (start + 1 * GRID_MS, 100.0, None, 300.0, "accepted", "100"),
                (start + 2 * GRID_MS, 100.0, None, 300.0, "stale", "100"),
                (start + 3 * GRID_MS, 100.0, None, 300.0, "accepted", "100"),
                (start + 4 * GRID_MS, 100.0, None, 300.0, "accepted", "100"),
            ]
            audit = _audit_timestamps(
                rows, conflict_count=1, conflict_timestamps={conflict_ts}
            )
            self.assertEqual(audit["expected_grid_points"], 5)
            self.assertEqual(audit["stored_on_grid_points"], 5)
            self.assertEqual(audit["missing_grid_points"], 0)
            self.assertEqual(audit["model_usable_on_grid_points"], 3)
            self.assertEqual(audit["missing_model_grid_points"], 2)
            self.assertEqual(audit["storage_grid_coverage_ratio"], 1.0)
            self.assertEqual(audit["model_usable_coverage_ratio"], 0.6)
    
        def test_timestamp_audit_checks_expected_120_second_phase_without_mutating_rows(self):
            start = (1_700_000_000_000 // GRID_MS) * GRID_MS + 60_000
            rows = [
                (start + index * GRID_MS, 100.0, None, 300.0, "valid", "100")
                for index in range(12)
            ]
            audit = _audit_timestamps(rows)
            self.assertEqual(audit["expected_phase_ms"], 60_000)
            self.assertEqual(audit["off_phase_count"], 0)
            self.assertEqual(audit["gap_count"], 0)
            shifted = [
                (timestamp + 10_000, *row[1:])
                for timestamp, *row in rows
            ]
            shifted_audit = _audit_timestamps(shifted)
            self.assertEqual(shifted_audit["off_phase_count"], len(rows))
            self.assertLess(shifted_audit["phase_conformity_ratio"], 1.0)
            self.assertEqual(rows[0][0], start)
    
        def test_live_artifact_selector_prefers_active_ready_version_over_degraded_latest(self):
            graph = {"graph_id": "selector-test", "series_id": "TEST"}
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / graph["graph_id"]
                versions = root / "versions"
                for artifact_id, status in (
                    ("ready-version", "READY"),
                    ("degraded-version", "DEGRADED"),
                ):
                    version = versions / artifact_id
                    version.mkdir(parents=True)
                    (version / "artifact.json").write_text(json.dumps({
                        "graph_id": graph["graph_id"],
                        "series_id": graph["series_id"],
                        "quality": {"status": status},
                        "seasonal": {"slots": {}},
                    }), encoding="utf-8")
                (root / "active.json").write_text(json.dumps({"artifact_id": "ready-version"}), encoding="utf-8")
                (root / "latest.json").write_text(json.dumps({"artifact_id": "degraded-version"}), encoding="utf-8")
                with patch("dashboard_api.baseline_v4_live.ARTIFACT_ROOT", Path(temporary)):
                    artifact_id, artifact = _artifact_for(graph)
            self.assertEqual(artifact_id, "ready-version")
            self.assertEqual(artifact["quality"]["status"], "READY")
    
        def test_live_artifact_selector_migrates_to_prior_ready_version_without_active_pointer(self):
            graph = {"graph_id": "selector-migration-test", "series_id": "TEST"}
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / graph["graph_id"]
                versions = root / "versions"
                for artifact_id, status in (
                    ("ready-version", "READY"),
                    ("degraded-version", "DEGRADED"),
                ):
                    version = versions / artifact_id
                    version.mkdir(parents=True)
                    (version / "artifact.json").write_text(json.dumps({
                        "graph_id": graph["graph_id"],
                        "series_id": graph["series_id"],
                        "quality": {"status": status},
                        "seasonal": {"slots": {}},
                    }), encoding="utf-8")
                (root / "latest.json").write_text(json.dumps({"artifact_id": "degraded-version"}), encoding="utf-8")
                with patch("dashboard_api.baseline_v4_live.ARTIFACT_ROOT", Path(temporary)):
                    artifact_id, artifact = _artifact_for(graph)
            self.assertEqual(artifact_id, "ready-version")
            self.assertEqual(artifact["quality"]["status"], "READY")
    
        def test_live_endpoint_maps_saved_weekly_artifact_without_replay(self):
            timestamps = [1_780_000_000_000, 1_780_000_120_000]
            graph = {"graph_id": "test", "series_id": "TEST"}
            raw = [
                (timestamps[0], 123.0, "2026-12-01T10:00:00Z", 120.0, "valid", "123"),
                (timestamps[1], 127.0, "2026-12-01T10:02:00Z", 120.0, "valid", "127"),
            ]
            profile = {}
            for index, timestamp in enumerate(timestamps):
                profile[str(live._weekly_slot_for_timestamp(timestamp))] = {
                    "seasonal_base_raw": 20.0 + index * 5.0,
                    "mad_raw": 2.0 + index,
                    "sigma_mad_raw": 1.4826 * (2.0 + index),
                    "sample_count": 6,
                    "neighbor_sample_count": 42,
                }
            artifact = {
                "created_at_utc": "2026-12-01T00:00:00Z",
                "source": {
                    "analysis_value_origin_raw": "100",
                    "artifact_cutoff_timestamp_ms": timestamps[0] - 70 * 86_400_000,
                    "history_days_used": 70,
                },
                "seasonal": {
                    "weekly_slots": profile,
                    "weekly_slot_coverage": 1.0,
                },
                "quality": {"status": "READY"},
            }
            source_meta = {
                "raw_count": 2,
                "valid_count": 2,
                "latest_timestamp_ms": timestamps[-1],
                "latest_valid_timestamp_ms": timestamps[-1],
                "timestamp_audit": {"median_interval_seconds": 120.0, "gap_count": 0},
            }
            payload = json.dumps({"series_timestamps": {"TEST": timestamps}}).encode("utf-8")
    
            class Handler:
                def __init__(self):
                    self.headers = {"Content-Length": str(len(payload))}
                    self.rfile = io.BytesIO(payload)
                    self.status = None
                    self.response = None
    
                def send_json(self, status, response):
                    self.status = status
                    self.response = response
    
            handler = Handler()
            with patch("dashboard_api.baseline_v4_live._registry", return_value={"TEST": graph}), patch(
                "dashboard_api.baseline_v4_live._artifact_for", return_value=("weekly-artifact", artifact)
            ), patch(
                "dashboard_api.baseline_v4_live._read_recent_raw", return_value=(raw, source_meta)
            ):
                handled = handle_post(handler, "/api/baseline-v4/live", urlparse("/api/baseline-v4/live"))
    
            self.assertTrue(handled)
            self.assertEqual(handler.status, 200)
            self.assertFalse(handler.response["replay_required"])
            item = handler.response["items"]["TEST"]
            self.assertEqual(item["status"], "READY")
            self.assertEqual(item["artifact_id"], "weekly-artifact")
            self.assertEqual(item["matched_points"], 2)
            self.assertEqual(item["time_alignment"], "source_timestamp_weekday_slot")
            self.assertEqual([point["timestamp_ms"] for point in item["points"]], timestamps)
            self.assertEqual([point["seasonal_base"] for point in item["points"]], [120.0, 125.0])
            self.assertEqual([point["near_inner_lower"] for point in item["points"]], [118.0, 122.0])
            self.assertEqual([point["near_inner_upper"] for point in item["points"]], [122.0, 128.0])
            self.assertEqual([point["seasonal_outer_low"] for point in item["points"]], [117.0348, 120.5522])
            self.assertEqual([point["seasonal_outer_high"] for point in item["points"]], [122.9652, 129.4478])
            self.assertEqual(item["diagnostics"]["overlay_mode"], "STATIC_WEEKLY_ARTIFACT")
            self.assertEqual(item["diagnostics"]["replay_refresh_status"], "NOT_REQUIRED")
    
        def test_live_endpoint_reports_missing_weekly_profile_slot_without_replay(self):
            timestamp = 1_780_000_000_000
            graph = {"graph_id": "test", "series_id": "TEST"}
            raw = [(timestamp, 123.0, "2026-12-01T10:00:00Z", 120.0, "valid", "123")]
            missing_slot = (live._weekly_slot_for_timestamp(timestamp) + 10) % (7 * 720)
            artifact = {
                "source": {"analysis_value_origin_raw": "100"},
                "seasonal": {"weekly_slots": {str(missing_slot): {"seasonal_base_raw": 20.0, "sigma_mad_raw": 2.0}}},
                "quality": {"status": "READY"},
            }
            payload = json.dumps({"series_timestamps": {"TEST": [timestamp]}}).encode("utf-8")
    
            class Handler:
                def __init__(self):
                    self.headers = {"Content-Length": str(len(payload))}
                    self.rfile = io.BytesIO(payload)
                    self.status = None
                    self.response = None
    
                def send_json(self, status, response):
                    self.status = status
                    self.response = response
    
            handler = Handler()
            with patch("dashboard_api.baseline_v4_live._registry", return_value={"TEST": graph}), patch(
                "dashboard_api.baseline_v4_live._artifact_for", return_value=("weekly-artifact", artifact)
            ), patch(
                "dashboard_api.baseline_v4_live._read_recent_raw", return_value=(raw, {
                    "latest_valid_timestamp_ms": timestamp,
                    "timestamp_audit": {"median_interval_seconds": 120.0},
                })
            ):
                handled = handle_post(handler, "/api/baseline-v4/live", urlparse("/api/baseline-v4/live"))
    
            self.assertTrue(handled)
            self.assertEqual(handler.status, 200)
            item = handler.response["items"]["TEST"]
            self.assertEqual(item["status"], "NO_MATCHING_PROFILE_SLOT")
            self.assertEqual(item["matched_points"], 0)
            self.assertEqual(item["points"][0]["status"], "NO_PROFILE_SLOT")


if __name__ == "__main__":
    unittest.main()
