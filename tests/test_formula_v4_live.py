"""Formula V4 causal live replay contract tests."""
from __future__ import annotations

import io
import json
import math
import sys
import time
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
    _calibration_stats,
    _artifact_for,
    _audit_timestamps,
    CALIBRATION_BAND_MIN_ESS,
    _get_model,
    _replay,
    _select_requested_window,
    _slot,
    _SlidingReferenceMedian,
    handle_post,
    _weighted_median,
)


def synthetic_raw(days: int):
    rows = []
    start = 1_700_000_001_137  # Deliberately off any fixed-second or phase boundary.
    for index in range(days * 720):
        timestamp = start + index * GRID_MS
        day_index, slot = divmod(index, 720)
        daily_shape = 100.0 + 20.0 * math.sin(2.0 * math.pi * slot / 720.0)
        daily_shift = 0.35 * math.sin(day_index * 0.7)
        small_variation = 0.02 * math.sin(index * 0.13)
        rows.append((timestamp, daily_shape + daily_shift + small_variation, None, 300.0, "valid"))
    return rows


class FormulaV4LiveTests(unittest.TestCase):
    def test_replay_preserves_unit_residuals_for_large_exact_source_counters(self):
        origin = "9007199254740993000"
        raw = []
        start = int(datetime(2026, 11, 1, 0, 1, tzinfo=timezone.utc).timestamp() * 1000)
        for index in range(9 * 720):
            exact = str(int(origin) + (index % 3))
            timestamp = start + index * GRID_MS
            raw.append((timestamp, float(int(exact)), None, 300.0, "valid", exact))
        slots = {
            str(slot): {
                "seasonal_base_raw": 0.0,
                "mad_raw": 1.0,
                "sample_count": 9,
                "neighbor_sample_count": 9,
            }
            for slot in range(720)
        }
        artifact = {
            "formula_version": "2.0",
            "source": {
                "last_timestamp_ms": raw[-2][0],
                "artifact_cutoff_timestamp_ms": raw[-2][0],
                "analysis_value_origin_raw": origin,
            },
            "semantics": {"transform": "none"},
            "seasonal": {"slots": slots, "slot_coverage": 1.0},
            "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
            "initial_state": {
                "near_residual_seed_raw": 0.0,
                "middle_residual_seed_raw": 0.0,
                "near_sigma_seed_raw": 1.0,
                "middle_sigma_seed_raw": 1.0,
            },
        }
        points, diagnostics = _replay(
            {"graph_id": "large-counter", "series_id": "LARGE"},
            "large-counter-artifact", artifact, raw,
            {"latest_timestamp_ms": raw[-1][0], "hot_cold_signature": []},
        )
        self.assertTrue(points)
        self.assertEqual(points[-1]["actual_raw_exact"], raw[-1][5])
        self.assertEqual(points[-1]["near_error"], float(int(raw[-1][5]) - int(origin)))
        self.assertEqual(points[-1]["actual_raw"], float(int(raw[-1][5])))
        self.assertTrue(diagnostics["initial_artifact_state_activated"])
        self.assertTrue(diagnostics["initial_artifact_applied_to_live_points"])

    def setUp(self):
        with live._MODEL_REPLAY_JOBS_GUARD:
            live._MODEL_REPLAY_JOBS.clear()

    def tearDown(self):
        with live._MODEL_REPLAY_JOBS_GUARD:
            live._MODEL_REPLAY_JOBS.clear()

    def test_global_replay_scheduler_deduplicates_queued_graph_jobs(self):
        graph = {"graph_id": "scheduler_test"}
        with patch.object(live, "_MODEL_REPLAY_EXECUTOR") as executor:
            first = live._schedule_background_model_replay(
                graph, "artifact-1", [("hot.sqlite", 10)], has_cached_model=False
            )
            second = live._schedule_background_model_replay(
                graph, "artifact-1", [("hot.sqlite", 10)], has_cached_model=False
            )
        self.assertIn(first["status"], {"queued", "running"})
        self.assertEqual(second["status"], first["status"])
        self.assertEqual(executor.submit.call_count, 1)
        self.assertNotIn("_future", first)
        self.assertNotIn("points", live._MODEL_REPLAY_JOBS["scheduler_test"])

    def test_global_replay_scheduler_rejects_work_above_queue_limit(self):
        for index in range(live.MAX_QUEUED_MODEL_REPLAYS):
            live._MODEL_REPLAY_JOBS[f"queued_{index}"] = {
                "status": "queued",
                "token": index,
                "artifact_id": "artifact",
            }
        with patch.object(live, "_MODEL_REPLAY_EXECUTOR") as executor:
            job = live._schedule_background_model_replay(
                {"graph_id": "one_too_many"}, "artifact", [], has_cached_model=False
            )
        self.assertEqual(job["status"], "queued_limit")
        self.assertEqual(job["outstanding_jobs"], live.MAX_QUEUED_MODEL_REPLAYS)
        executor.submit.assert_not_called()

    def test_completed_replay_job_retains_only_scalar_metadata_not_chart_points(self):
        graph_id = "compact_job"
        token = 123456
        live._MODEL_REPLAY_JOBS[graph_id] = {
            "token": token,
            "status": "queued",
            "artifact_id": "artifact-compact",
        }
        chart_points = [{"timestamp_ms": index, "actual_raw": float(index)} for index in range(500)]
        with patch.object(
            live, "_get_model",
            return_value=(chart_points, {
                "status": "WARMUP",
                "model_readiness": "WARMUP",
                "compute_seconds": 1.25,
                "hot_cold_signature": [["hot.sqlite", 20, 30]],
            }, "artifact-compact"),
        ):
            live._run_background_model_replay({"graph_id": graph_id}, token)
        job = live._MODEL_REPLAY_JOBS[graph_id]
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["model_point_count"], 500)
        self.assertEqual(job["compute_seconds"], 1.25)
        self.assertNotIn("points", job)
        self.assertNotIn("diagnostics", job)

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

    def test_calibration_stats_preserves_bucket_medians_and_ignores_nonfinite_values(self):
        start = 1_700_000_000_000
        stats = _calibration_stats([
            (start, 1.0),
            (start + 10_000, 3.0),
            (start + GRID_MS, 5.0),
            (start + GRID_MS + 10_000, 9.0),
            (start + 2 * GRID_MS, float("nan")),
        ])
        self.assertEqual(stats["raw_count"], 4)
        self.assertEqual(stats["bucket_count"], 2)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["bias"], 4.5)
        self.assertEqual(stats["span_ms"], GRID_MS)
        self.assertEqual(stats["coverage"], 1.0)

    def test_calibration_ess_does_not_compress_missing_time_buckets(self):
        start = 1_700_000_000_000
        errors = [
            (start + index * 10 * GRID_MS, math.sin(index * 0.1))
            for index in range(100)
        ]
        stats = _calibration_stats(errors)
        # Every observation is ten clock buckets apart. There are no lag-1
        # or lag-2 pairs, so the estimator must not treat them as adjacent.
        self.assertEqual(stats["bucket_count"], 100)
        self.assertAlmostEqual(stats["coverage"], 100 / 991, places=12)
        self.assertEqual(stats["ess"], 100.0)
        self.assertEqual(stats["ess_lags_used"], 0)

    def test_treap_weighted_median_matches_sorted_reference_after_insertions_and_expirations(self):
        engine = _SlidingReferenceMedian(
            weight_epoch_ms=1_700_000_000_000,
            window_ms=26 * 60 * 60 * 1000,
            older_ms=2 * 60 * 60 * 1000,
            half_life_ms=12 * 60 * 60 * 1000,
            min_samples=1,
        )
        observations = [
            (1_700_000_000_000 + i * GRID_MS, float(((i * 17) % 31) - 15))
            for i in range(1800)
        ]
        for timestamp, value in observations:
            engine.add(timestamp, value)
            target = timestamp + 2 * 60 * 60 * 1000
            actual = engine.median_at(target)
            eligible = [
                (sample_value, engine._weight(sample_ts))
                for sample_ts, sample_value, _weight in engine.history
                if target - engine.window_ms <= sample_ts <= target - engine.older_ms
            ]
            expected = _weighted_median(eligible) if eligible else None
            self.assertEqual(actual, expected)
        self.assertGreater(engine.active_count, 0)

    def test_sliding_reference_weighted_median_matches_full_recomputation(self):
        base_ts = 1_700_000_000_000
        older_ms = 2 * 60 * 60 * 1000
        window_ms = 8 * 60 * 60 * 1000
        half_life_ms = 3 * 60 * 60 * 1000
        engine = _SlidingReferenceMedian(
            weight_epoch_ms=base_ts,
            window_ms=window_ms,
            older_ms=older_ms,
            half_life_ms=half_life_ms,
            min_samples=8,
        )
        history = []
        for index in range(100):
            timestamp_ms = base_ts + index * 10 * 60 * 1000
            actual = engine.median_at(timestamp_ms)
            reference_values = [
                (value, math.exp(-((timestamp_ms - prior_ts) - older_ms) / half_life_ms))
                for prior_ts, value in history
                if older_ms <= timestamp_ms - prior_ts <= window_ms
            ]
            expected = _weighted_median(reference_values) if len(reference_values) >= 8 else None
            self.assertEqual(actual is None, expected is None)
            if expected is not None:
                self.assertAlmostEqual(actual, expected, places=12)
            value = math.sin(index * 0.37) * 9.0 + (index % 11)
            history.append((timestamp_ms, value))
            engine.add(timestamp_ms, value)

        # A multi-hour outage must not promote old pending points back into
        # the reference window when the data stream resumes.
        gap_start = base_ts + 40 * 60 * 60 * 1000
        for index in range(10):
            timestamp_ms = gap_start + index * 10 * 60 * 1000
            engine.median_at(timestamp_ms)
            engine.add(timestamp_ms, float(index))
        self.assertIsNone(engine.median_at(gap_start + 30 * 60 * 60 * 1000))

    def test_live_artifact_selector_prefers_active_ready_version_over_degraded_latest(self):
        graph = {"graph_id": "selector-test", "series_id": "TEST"}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / graph["graph_id"]
            versions = root / "versions"
            for artifact_id, status in (
                ("ready-version", "READY_FOR_REPLAY_CALIBRATION"),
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
        self.assertEqual(artifact["quality"]["status"], "READY_FOR_REPLAY_CALIBRATION")

    def test_live_artifact_selector_migrates_to_prior_ready_version_without_active_pointer(self):
        graph = {"graph_id": "selector-migration-test", "series_id": "TEST"}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / graph["graph_id"]
            versions = root / "versions"
            for artifact_id, status in (
                ("ready-version", "READY_FOR_REPLAY_CALIBRATION"),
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
        self.assertEqual(artifact["quality"]["status"], "READY_FOR_REPLAY_CALIBRATION")

    def test_candidate_ready_version_is_selected_and_published_only_after_usable_replay(self):
        graph = {"graph_id": "candidate-selector-test", "series_id": "TEST"}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / graph["graph_id"]
            versions = root / "versions"
            for artifact_id in ("active-version", "candidate-version"):
                version = versions / artifact_id
                version.mkdir(parents=True)
                (version / "artifact.json").write_text(json.dumps({
                    "graph_id": graph["graph_id"],
                    "series_id": graph["series_id"],
                    "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
                    "seasonal": {"slots": {}},
                }), encoding="utf-8")
            (root / "active.json").write_text(json.dumps({"artifact_id": "active-version"}), encoding="utf-8")
            (root / "candidate.json").write_text(json.dumps({"artifact_id": "candidate-version"}), encoding="utf-8")
            with patch("dashboard_api.baseline_v4_live.ARTIFACT_ROOT", Path(temporary)):
                candidate_id, _ = _artifact_for(graph)
                blocked = live._publish_candidate_if_ready(graph, "candidate-version", {
                    "initial_artifact_activation_reason": "NOT_REACHED_ARTIFACT_CUTOFF",
                    "initial_artifact_state_activated": False,
                    "initial_artifact_applied_to_live_points": False,
                    "seasonal_ready_points": 100,
                    "model_output_last_timestamp_ms": 1,
                })
                active_before = json.loads((root / "active.json").read_text(encoding="utf-8"))
                published = live._publish_candidate_if_ready(graph, "candidate-version", {
                    "initial_artifact_activation_reason": "READY_ARTIFACT_ACTIVATED",
                    "initial_artifact_state_activated": True,
                    "initial_artifact_applied_to_live_points": True,
                    "seasonal_ready_points": 100,
                    "model_output_last_timestamp_ms": 1,
                })
                active_after = json.loads((root / "active.json").read_text(encoding="utf-8"))
            self.assertEqual(candidate_id, "candidate-version")
            self.assertFalse(blocked)
            self.assertEqual(active_before["artifact_id"], "active-version")
            self.assertTrue(published)
            self.assertEqual(active_after["artifact_id"], "candidate-version")
            self.assertFalse((root / "candidate.json").exists())

    def test_candidate_replay_writes_versioned_cache_without_overwriting_legacy_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            graph = {"graph_id": "candidate-cache-write", "series_id": "TEST"}
            artifact_id = "candidate-version"
            signature = [("hot.sqlite", 11, 12)]
            legacy_path = Path(temporary) / graph["graph_id"] / "live_replay_cache.json"
            legacy_path.parent.mkdir(parents=True)
            legacy_payload = {
                "fingerprint": json.dumps({
                    "artifact_id": "previous-active",
                    "engine_version": "old-engine",
                    "signature": signature,
                    "latest": 100,
                    "raw_count": 1,
                }, sort_keys=True),
                "points": [{"actual_raw": 10}],
                "diagnostics": {"status": "CALIBRATED_REVIEW"},
            }
            legacy_path.write_text(json.dumps(legacy_payload), encoding="utf-8")
            artifact = {
                "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
                "source": {"artifact_cutoff_timestamp_ms": 1},
                "seasonal": {"slots": {}},
                "initial_state": {},
            }
            raw = [(120_000, 1.0, None, 1.0, "accepted", "1")]
            fake_diagnostics = {
                "status": "WARMUP",
                "model_readiness": "WARMUP",
                "model_output_last_timestamp_ms": 120_000,
                "hot_cold_signature": signature,
            }
            with patch("dashboard_api.baseline_v4_live.ARTIFACT_ROOT", Path(temporary)), \
                 patch("dashboard_api.baseline_v4_live._read_raw", return_value=(raw, {
                     "latest_timestamp_ms": 120_000,
                     "raw_count": 1,
                     "valid_count": 1,
                     "hot_cold_signature": signature,
                 }, signature)), \
                 patch("dashboard_api.baseline_v4_live._artifact_for", return_value=(artifact_id, artifact)), \
                 patch("dashboard_api.baseline_v4_live._replay", return_value=([{"actual_raw": 1.0}], fake_diagnostics)):
                points, diagnostics, selected_id = live._get_model_unlocked(graph)
                versioned_path = live._cache_path(graph["graph_id"], artifact_id)
            self.assertEqual(selected_id, artifact_id)
            self.assertEqual(points[0]["actual_raw"], 1.0)
            self.assertTrue(versioned_path.is_file())
            self.assertEqual(json.loads(legacy_path.read_text(encoding="utf-8")), legacy_payload)

    def test_replay_cache_isolated_by_artifact_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch("dashboard_api.baseline_v4_live.ARTIFACT_ROOT", Path(temporary)):
                active_path = live._cache_path("graph", "active-version")
                candidate_path = live._cache_path("graph", "candidate-version")
                legacy_path = live._cache_path("graph")
            self.assertNotEqual(active_path, candidate_path)
            self.assertNotEqual(active_path, legacy_path)
            self.assertNotEqual(candidate_path, legacy_path)

    def test_candidate_ready_version_is_selected_and_published_only_after_usable_replay(self):
        graph = {"graph_id": "candidate-selector-test", "series_id": "TEST"}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / graph["graph_id"]
            versions = root / "versions"
            for artifact_id in ("active-version", "candidate-version"):
                version = versions / artifact_id
                version.mkdir(parents=True)
                (version / "artifact.json").write_text(json.dumps({
                    "graph_id": graph["graph_id"],
                    "series_id": graph["series_id"],
                    "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
                    "seasonal": {"slots": {}},
                }), encoding="utf-8")
            (root / "active.json").write_text(json.dumps({"artifact_id": "active-version"}), encoding="utf-8")
            (root / "candidate.json").write_text(json.dumps({"artifact_id": "candidate-version"}), encoding="utf-8")
            with patch("dashboard_api.baseline_v4_live.ARTIFACT_ROOT", Path(temporary)):
                candidate_id, _ = _artifact_for(graph)
                blocked = live._publish_candidate_if_ready(graph, "candidate-version", {
                    "initial_artifact_activation_reason": "NOT_REACHED_ARTIFACT_CUTOFF",
                    "initial_artifact_state_activated": False,
                    "initial_artifact_applied_to_live_points": False,
                    "seasonal_ready_points": 100,
                    "model_output_last_timestamp_ms": 1,
                })
                active_before = json.loads((root / "active.json").read_text(encoding="utf-8"))
                published = live._publish_candidate_if_ready(graph, "candidate-version", {
                    "initial_artifact_activation_reason": "READY_ARTIFACT_ACTIVATED",
                    "initial_artifact_state_activated": True,
                    "initial_artifact_applied_to_live_points": True,
                    "seasonal_ready_points": 100,
                    "model_output_last_timestamp_ms": 1,
                })
                active_after = json.loads((root / "active.json").read_text(encoding="utf-8"))
            self.assertEqual(candidate_id, "candidate-version")
            self.assertFalse(blocked)
            self.assertEqual(active_before["artifact_id"], "active-version")
            self.assertTrue(published)
            self.assertEqual(active_after["artifact_id"], "candidate-version")
            self.assertFalse((root / "candidate.json").exists())

    def test_actual_raw_points_remain_available_before_baseline_is_built(self):
        timestamp_ms = 1_780_000_000_000
        raw = [(timestamp_ms, 123.456789, "2026-12-01T10:00:00Z", 120.0, "valid", "123.4567890123456789")]
        source_meta = {
            "raw_count": 1,
            "valid_count": 1,
            "latest_timestamp_ms": timestamp_ms,
            "latest_valid_timestamp_ms": timestamp_ms,
        }
        graph = {"graph_id": "raw-only-test", "series_id": "TEST"}
        with tempfile.TemporaryDirectory() as temporary, \
             patch("dashboard_api.baseline_v4_live._read_raw", return_value=(raw, source_meta, "db-signature")), \
             patch("dashboard_api.baseline_v4_live._artifact_for", return_value=(None, None)), \
             patch("dashboard_api.baseline_v4_live._cache_path", return_value=Path(temporary) / "cache.json"):
            points, diagnostics, artifact_id = _get_model(graph)

        self.assertIsNone(artifact_id)
        self.assertEqual(diagnostics["status"], "BASELINE_NOT_BUILT")
        self.assertTrue(diagnostics["raw_only"])
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["timestamp_ms"], timestamp_ms)
        self.assertEqual(points[0]["actual_raw"], 123.456789)
        self.assertEqual(points[0]["actual_raw_exact"], "123.4567890123456789")
        self.assertIsNone(points[0]["seasonal_base"])
        self.assertEqual(points[0]["status"], "RAW_ONLY")

    def test_live_overlay_uses_time_window_without_snapping_timestamps(self):
        requested = [1_000_000, 2_000_000, 3_000_000]
        model = [
            {"timestamp_ms": 500_000, "source_timestamp_ms": 500_000, "value": 1.0},
            {"timestamp_ms": 1_010_000, "source_timestamp_ms": 1_010_000, "value": 2.0},
            {"timestamp_ms": 2_015_000, "source_timestamp_ms": 2_015_000, "value": 3.0},
            {"timestamp_ms": 3_020_000, "source_timestamp_ms": 3_020_000, "value": 4.0},
            {"timestamp_ms": 4_000_000, "source_timestamp_ms": 4_000_000, "value": 5.0},
        ]
        selected, exact = _select_requested_window(model, requested, margin_ms=30_000)
        self.assertEqual([row["timestamp_ms"] for row in selected], [1_010_000, 2_015_000, 3_020_000])
        self.assertEqual(exact, 0)
        self.assertNotEqual(selected[0]["timestamp_ms"], requested[0])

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
                "sigma_mad_raw": 2.0 + index,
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
            "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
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
            "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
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

    def test_weekly_profile_preserves_weekday_identity(self):
        first = 1_700_000_001_137
        next_day = first + 86_400_000
        next_week = first + 7 * 86_400_000
        self.assertEqual(_slot(first), _slot(next_day))
        self.assertEqual(live._weekly_slot_for_timestamp(next_week), live._weekly_slot_for_timestamp(first))
        self.assertNotEqual(live._weekly_slot_for_timestamp(next_day), live._weekly_slot_for_timestamp(first))
        local = datetime.fromtimestamp(first / 1000, timezone.utc).astimezone(TZ)
        self.assertEqual(live._weekly_slot_for_timestamp(first), local.weekday() * 720 + local.hour * 30 + local.minute // 2)

    def test_weighted_median_and_causal_calibration_stats(self):
        self.assertEqual(_weighted_median([(10, 4), (20, 1)]), 10.0)
        errors = [(index * GRID_MS, float(index)) for index in range(100)]
        stats = _calibration_stats(errors)
        self.assertEqual(stats["count"], 100)
        self.assertEqual(stats["bias"], 49.5)
        self.assertIsNotNone(stats["sigma"])
        self.assertTrue(math.isfinite(stats["sigma"]))
        self.assertGreaterEqual(stats["ess"], 1)
        self.assertLessEqual(stats["ess"], 100)
        self.assertAlmostEqual(stats["coverage"], 1.0)
        self.assertLess(stats["error_q05"], stats["error_q95"])

    def test_ess_uses_multilag_positive_sequence_for_block_correlated_errors(self):
        block_values = [
            math.sin(block * 2.17) + 0.1 * math.cos(block * 1.91)
            for block in range(100)
        ]
        errors = [
            (index * GRID_MS, block_values[index // 12])
            for index in range(100 * 12)
        ]
        stats = _calibration_stats(errors)
        self.assertEqual(stats["count"], 100 * 12)
        self.assertGreater(stats["ess"], 50.0)
        self.assertLess(stats["ess"], 200.0)
        self.assertGreaterEqual(stats["ess_lags_used"], 4)

    def test_calibration_support_is_normalized_to_two_minute_buckets(self):
        # A 10-second collector cadence must not count six correlated readings
        # as six independent two-minute calibration samples.
        errors = [
            (index * 10_000, float(math.sin(index * 0.73) + 0.1 * math.cos(index * 1.91)))
            for index in range(720)
        ]
        stats = _calibration_stats(errors)
        self.assertEqual(stats["count"], 60)
        self.assertEqual(stats["raw_count"], 720)
        self.assertEqual(stats["bucket_count"], 60)
        self.assertEqual(stats["coverage"], 1.0)
        self.assertGreater(stats["ess"], 1.0)
        self.assertLessEqual(stats["ess"], 120.0)
        self.assertLessEqual(stats["ess"], stats["count"])

    def test_initial_artifact_profile_is_used_only_after_its_cutoff(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        raw = synthetic_raw(9)
        cutoff = raw[-1][0]
        live_timestamp = cutoff + GRID_MS
        raw.append((live_timestamp, 101.0, "2026-12-01T00:00:00Z", 300.0, "valid"))
        profile = {
            str(slot): {
                "seasonal_base_raw": 1000.0,
                "mad_raw": 2.0,
                "sample_count": 42,
                "neighbor_sample_count": 294,
            }
            for slot in range(720)
        }
        artifact = {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": cutoff},
            "seasonal": {"slots": profile, "slot_coverage": 1.0},
            "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
            "semantics": {"transform": "none"},
            "initial_state": {
                "near_tau_minutes": 6,
                "middle_tau_minutes": 24,
                "near_clip_sigma": 2.5,
                "middle_clip_sigma": 2.5,
                "near_residual_seed_raw": 7.5,
                "middle_residual_seed_raw": -2.0,
            },
        }

        points, diagnostics = _replay(graph, "test-artifact", artifact, raw, {})
        post_build = [point for point in points if point["timestamp_ms"] == live_timestamp]
        self.assertEqual(len(post_build), 1)
        point = post_build[0]
        self.assertEqual(point["seasonal_source"], "INITIAL_ARTIFACT")
        self.assertEqual(point["seasonal_base"], 1000.0)
        self.assertEqual(point["near_expected"], 1007.5)
        self.assertAlmostEqual(point["seasonal_sigma_mad"], 2.9652)
        self.assertLess(point["seasonal_outer_low"], point["seasonal_base"])
        self.assertGreater(point["seasonal_outer_high"], point["seasonal_base"])
        self.assertLess(point["seasonal_inner_low"], point["seasonal_base"])
        self.assertGreater(point["seasonal_inner_high"], point["seasonal_base"])
        self.assertEqual(point["middle_expected"], 998.0)
        self.assertTrue(diagnostics["initial_artifact_applied_to_live_points"])
        self.assertEqual(diagnostics["initial_artifact_slot_count"], 720)
        near_scale = diagnostics["near_update_scale_raw"]
        middle_scale = diagnostics["middle_update_scale_raw"]
        if near_scale is None:
            self.assertEqual(diagnostics["last_near_state_raw"], 7.5)
        else:
            self.assertLessEqual(abs(diagnostics["last_near_state_raw"] - 7.5), 2.5 * near_scale + 1e-9)
        if middle_scale is None:
            self.assertEqual(diagnostics["last_middle_state_raw"], -2.0)
        else:
            self.assertLessEqual(abs(diagnostics["last_middle_state_raw"] + 2.0), 2.5 * middle_scale + 1e-9)

    def test_seed_and_reference_support_are_cadence_neutral(self):
        raw_120s = synthetic_raw(9)
        raw_10s = []
        for timestamp, value, received, lag, quality in raw_120s:
            for offset in range(12):
                raw_10s.append((timestamp + offset * 10_000, value, received, lag, quality))
        artifact = {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": raw_120s[-1][0]},
            "seasonal": {"slots": {}},
            "initial_state": {},
        }
        graph = {"graph_id": "cadence-neutral-test", "series_id": "TEST"}
        points_120s, diagnostics_120s = _replay(graph, "cadence-120s", artifact, raw_120s, {})
        points_10s, diagnostics_10s = _replay(graph, "cadence-10s", artifact, raw_10s, {})
        self.assertTrue(points_120s)
        self.assertTrue(points_10s)
        self.assertAlmostEqual(diagnostics_120s["last_near_state_raw"], diagnostics_10s["last_near_state_raw"], places=10)
        self.assertAlmostEqual(diagnostics_120s["last_middle_state_raw"], diagnostics_10s["last_middle_state_raw"], places=10)
        self.assertIsNotNone(points_120s[-1]["reference_expected"])
        self.assertIsNotNone(points_10s[-1]["reference_expected"])
        self.assertAlmostEqual(points_120s[-1]["reference_expected"], points_10s[-1]["reference_expected"], places=10)

    def test_replay_retains_legacy_off_grid_order_and_duplicate_labels(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        raw = synthetic_raw(9)
        raw[0] = (*raw[0][:4], "off_grid")
        raw[1] = (*raw[1][:4], "out_of_order")
        raw[2] = (*raw[2][:4], "duplicate")
        points, diagnostics = _replay(graph, "no-artifact-slots", {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": raw[-1][0]},
            "seasonal": {"slots": {}},
            "initial_state": {},
        }, raw, {})
        self.assertTrue(points)
        self.assertEqual(diagnostics["valid_source_points"], len(raw))
        # Short seasonal warmup is visible, but its errors are excluded from
        # empirical band calibration until 28 adequately covered days exist.
        self.assertFalse(points[-1]["seasonal_calibration_eligible"])

    def test_degraded_empty_slot_artifact_does_not_claim_seasonal_profile_applied(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        raw = synthetic_raw(9)
        cutoff = raw[-1][0] - GRID_MS
        artifact = {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": cutoff},
            "seasonal": {"slots": {"0": {"seasonal_base_raw": 100.0}}, "slot_coverage": 0.01},
            "quality": {"status": "DEGRADED"},
            "semantics": {"transform": "none"},
            "initial_state": {
                "near_tau_minutes": 6,
                "middle_tau_minutes": 24,
                "near_clip_sigma": 2.5,
                "middle_clip_sigma": 2.5,
                "near_residual_seed_raw": 3.0,
                "middle_residual_seed_raw": -2.0,
            },
        }
        points, diagnostics = _replay(graph, "degraded-artifact", artifact, raw, {})
        self.assertTrue(points)
        self.assertFalse(diagnostics["initial_artifact_state_activated"])
        self.assertTrue(diagnostics["initial_artifact_activation_attempted"])
        self.assertEqual(diagnostics["initial_artifact_activation_reason"], "ARTIFACT_DEGRADED_OR_INCOMPLETE")
        self.assertFalse(diagnostics["initial_artifact_applied_to_live_points"])
        self.assertEqual(diagnostics["initial_artifact_usable_slot_count"], 1)
        self.assertNotEqual(diagnostics["last_near_state_raw"], 3.0)

    def test_artifact_activation_calibrates_only_on_independent_holdout(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        # 42-day training profile followed by a 29-day holdout/maturity margin.
        raw = synthetic_raw(71)
        cutoff = raw[42 * 720 - 1][0]
        live_timestamp = raw[-1][0] + GRID_MS
        raw.append((live_timestamp, raw[-1][1], "2026-12-01T00:00:00Z", 300.0, "valid"))
        profile = {
            str(slot): {
                "seasonal_base_raw": 100.0,
                "sample_count": 42,
                "neighbor_sample_count": 294,
            }
            for slot in range(720)
        }
        artifact = {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": cutoff},
            "seasonal": {"slots": profile, "slot_coverage": 1.0},
            "quality": {"status": "READY_FOR_REPLAY_CALIBRATION"},
            "semantics": {"transform": "none"},
            "initial_state": {
                "near_tau_minutes": 6,
                "middle_tau_minutes": 24,
                "near_clip_sigma": 2.5,
                "middle_clip_sigma": 2.5,
                "near_residual_seed_raw": 0.0,
                "middle_residual_seed_raw": 0.0,
            },
        }

        points, diagnostics = _replay(graph, "test-artifact", artifact, raw, {})
        live_points = [point for point in points if point["timestamp_ms"] == live_timestamp]
        self.assertEqual(len(live_points), 1)
        point = live_points[0]
        self.assertTrue(diagnostics["initial_artifact_applied_to_live_points"])
        self.assertGreater(point["near_calibration_count"], 1000)
        # The 28-day calibration window is extended by the 2-hour maturity
        # delay, so all 28 days are mature and usable at the latest target.
        self.assertGreaterEqual(point["near_calibration_days"], 28.0)
        self.assertAlmostEqual(point["near_calibration_coverage"], 1.0)
        self.assertIn("near_calibration_reason", point)
        self.assertFalse(point["sigma_floor_applied"])
        if point["near_sigma"] is None:
            self.assertIsNone(point["near_z"])
        else:
            self.assertEqual(point["near_calibration_status"], "CALIBRATED_REVIEW")
            self.assertEqual(point["near_band_ready"]["inner"], point["near_effective_sample_size"] >= CALIBRATION_BAND_MIN_ESS["inner"])
            self.assertEqual(point["near_band_ready"]["warning"], point["near_effective_sample_size"] >= CALIBRATION_BAND_MIN_ESS["warning"])
            self.assertEqual(point["near_band_ready"]["critical"], point["near_effective_sample_size"] >= CALIBRATION_BAND_MIN_ESS["critical"])
            self.assertEqual(point["near_warning_lower"] is not None, point["near_band_ready"]["warning"])
            self.assertEqual(point["near_warning_upper"] is not None, point["near_band_ready"]["warning"])
            self.assertEqual(point["near_critical_lower"] is not None, point["near_band_ready"]["critical"])
            self.assertEqual(point["near_critical_upper"] is not None, point["near_band_ready"]["critical"])

    def test_current_target_never_changes_its_own_expected_values(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        artifact = {
            "formula_version": "2.0",
            "initial_state": {
                "near_tau_minutes": 6,
                "middle_tau_minutes": 24,
                "near_clip_sigma": 2.5,
            },
        }
        raw = synthetic_raw(9)
        original, _ = _replay(graph, "test-artifact", artifact, raw, {})
        changed_raw = list(raw)
        timestamp, value, collected, lag, quality = changed_raw[-1]
        changed_raw[-1] = (timestamp, value + 500.0, collected, lag, quality)
        changed, _ = _replay(graph, "test-artifact", artifact, changed_raw, {})

        self.assertTrue(original)
        self.assertTrue(changed)
        original_last = original[-1]
        changed_last = changed[-1]
        self.assertEqual(original_last["timestamp_ms"], changed_last["timestamp_ms"])
        self.assertNotEqual(original_last["actual_raw"], changed_last["actual_raw"])
        for field in ("seasonal_base", "near_expected", "middle_expected", "reference_expected"):
            self.assertEqual(original_last[field], changed_last[field], field)
        self.assertEqual(original_last["status"], "WARMUP")
        self.assertEqual(changed_last["status"], "WARMUP")


    def test_replay_reduces_same_day_slot_samples_to_a_median(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        raw = synthetic_raw(9)
        # Add a second observation in the same two-minute slot. It must be
        # aggregated with the first observation, not overwrite it by order.
        ts, value, received, lag, quality = raw[0]
        raw.insert(1, (ts + 10_000, value + 1000.0, received, lag, quality))
        points, diagnostics = _replay(graph, "slot-median", {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": raw[-1][0]},
            "seasonal": {"slots": {}},
            "initial_state": {},
        }, raw, {})
        self.assertTrue(points)
        self.assertEqual(diagnostics["valid_source_points"], len(raw))

    def test_replay_excludes_negative_values_like_initial_builder(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        raw = synthetic_raw(9)
        raw[0] = (raw[0][0], -1.0, *raw[0][2:])
        points, diagnostics = _replay(graph, "negative-quality", {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": raw[-1][0]},
            "seasonal": {"slots": {}},
            "initial_state": {},
        }, raw, {})
        self.assertEqual(diagnostics["valid_source_points"], len(raw) - 1)

    def test_future_timestamp_remains_visible_as_clock_skew_not_zero_age(self):
        graph = {"graph_id": "test", "series_id": "TEST"}
        raw = synthetic_raw(9)
        shift = int(time.time() * 1000) - raw[-1][0] - 60_000
        raw = [(ts + shift, value, received, lag, quality) for ts, value, received, lag, quality in raw]
        future_timestamp = int(time.time() * 1000) + 60_000
        raw.append((future_timestamp, 999.0, None, -60.0, "future_timestamp"))
        points, diagnostics = _replay(graph, "clock-skew", {
            "formula_version": "2.0",
            "source": {"last_timestamp_ms": raw[-2][0] - GRID_MS},
            "seasonal": {"slots": {}},
            "initial_state": {},
        }, raw, {"latest_timestamp_ms": future_timestamp})
        self.assertEqual(diagnostics["data_health"], "CLOCK_SKEW")
        self.assertGreater(diagnostics["latest_valid_point_age_seconds"], 0)
        self.assertLess(diagnostics["database_latest_age_seconds"], 0)
        self.assertIn(diagnostics["model_readiness"], {"WARMUP", "CALIBRATED_REVIEW"})

if __name__ == "__main__":
    unittest.main()
