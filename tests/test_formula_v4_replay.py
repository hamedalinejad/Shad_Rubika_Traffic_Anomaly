"""Regression tests for Formula V4 replay event attribution and guardrails."""
import json
import gc
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from scripts import replay_formula_v4 as replay
from src.baseline_v3_model import build_formula_v3_walk_forward


class FormulaV4ReplayTests(unittest.TestCase):
    @staticmethod
    def _passing_quality_report():
        return {
            "flatline_1h": {"detected": True},
            "data_gap_5h": {
                "detected": True,
                "level_freshness_guard_passed": True,
                "confidence_reduced": True,
            },
            "duplicate_timestamp": {"detected_and_deduplicated": True},
            "timestamp_shift_60s": {"canonical_grid_restored": True},
            "stale_feed_injection": {"detected": True, "source_feed_status": "STALE"},
        }

    @staticmethod
    def _passing_stress_report():
        report = {}
        for scenario in ("persistent_up_30", "persistent_down_30"):
            report[scenario] = {
                "1h": {
                    "counterfactual_replay": True,
                    "detected": True,
                    "seasonal_reference_preserved": True,
                    "level_absorption_ratio_at_event_end": 0.5,
                    "first_warning_delay_ms": 2 * 60_000,
                    "first_critical_delay_ms": 10 * 60_000,
                    "recovery_delay_ms": 30 * 60_000,
                }
            }
        for scenario in ("spike_up_30", "spike_down_30"):
            report[scenario] = {
                "counterfactual_replay": True,
                "detected": True,
                "first_evidence_delay_ms": 0,
                "first_warning_delay_ms": None,
                "first_critical_delay_ms": None,
                "level_change_log_at_event_start": 0.0,
                "recovery_delay_ms": 2 * 60_000,
            }
        for scenario in ("ramp_up_30", "ramp_down_30"):
            report[scenario] = {
                "counterfactual_replay": True,
                "detected": True,
                "first_evidence_delay_ms": 30 * 60_000,
                "first_warning_delay_ms": 60 * 60_000,
                "recovery_delay_ms": 20 * 60_000,
            }
        return report

    def test_persistent_guardrails_run_only_for_selected_profile(self):
        prepared = pd.DataFrame({"baseline_slot_timestamp_ms": [1, 2], "value": [10.0, 11.0]})
        baseline_model = pd.DataFrame({"timestamp_ms": [1, 2]})
        selected_profile = {
            "level_window_hours": 1.0,
            "level_exclusion_hours": 0.25,
            "minimum_level_samples": 20,
        }
        with patch.object(
            replay,
            "evaluate_anomaly_scenario",
            side_effect=[{"scenario": "up"}, {"scenario": "down"}],
        ) as evaluate:
            report = replay.evaluate_selected_persistent_scenarios(
                prepared,
                {},
                "SHAD_RUBIKA_SESSIONS",
                selected_profile,
                1.0,
                baseline_model,
            )
        self.assertEqual(evaluate.call_count, 2)
        self.assertEqual(set(report), {"persistent_up_30", "persistent_down_30"})
        self.assertEqual(set(report["persistent_up_30"]), {"1h"})
        self.assertEqual(set(report["persistent_down_30"]), {"1h"})

    def test_isolated_spike_passes_without_warning_or_critical(self):
        result = replay.evaluate_replay_guardrails(
            self._passing_stress_report(),
            self._passing_quality_report(),
            1.0,
        )
        self.assertTrue(result["checks"]["spike_up_30"])
        self.assertTrue(result["checks"]["spike_down_30"])
        self.assertTrue(result["passed"])

    def test_isolated_spike_fails_if_persistence_warning_is_emitted(self):
        stress = self._passing_stress_report()
        stress["spike_up_30"]["first_warning_delay_ms"] = 0
        result = replay.evaluate_replay_guardrails(
            stress, self._passing_quality_report(), 1.0
        )
        self.assertFalse(result["checks"]["spike_up_30"])
        self.assertIn("spike_up_30", result["failures"])

    def test_stale_feed_guardrail_calls_production_freshness_function(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            config = {
                "series": [{
                    "series_id": "TEST_SERIES",
                    "schedule": {
                        "expected_lag_seconds": 30,
                        "retry_lag_tolerance_seconds": 0,
                    },
                }]
            }
            (root / "config" / "collector.json").write_text(
                json.dumps(config), encoding="utf-8"
            )
            old_timestamp = int(time.time() * 1000) - 300_000
            points = [{
                "timestamp_ms": old_timestamp,
                "data_quality_status": "OK",
                "confidence": "HIGH",
                "confidence_score": 0.95,
            }]
            diagnostics = {}

            replay._apply_feed_freshness(
                points, diagnostics, root, "TEST_SERIES", old_timestamp
            )

            self.assertEqual(diagnostics["source_feed_status"], "STALE")
            self.assertEqual(points[0]["data_quality_status"], "STALE_FEED")
            self.assertEqual(points[0]["confidence"], "LOW")
            self.assertLessEqual(points[0]["confidence_score"], 0.40)

    def test_counterfactual_captures_warning_delayed_after_single_point_spike(self):
        start = 1_700_000_000_000
        timestamps = start + np.arange(8, dtype=np.int64) * 120_000
        baseline = pd.DataFrame({
            "timestamp_ms": timestamps,
            "s95": [0.0] * 8,
            "seasonal_reference_break": [False] * 8,
            "anomaly_status": ["NONE"] * 8,
            "level": [0.0] * 8,
            "residual": [0.0] * 8,
            "seasonal_reference_score": [0.0] * 8,
            "status": ["READY"] * 8,
        })
        injected = baseline.copy()
        injected.loc[2:4, "s95"] = 2.0
        injected.loc[4, "anomaly_status"] = "WARNING"

        prepared = pd.DataFrame({
            "baseline_slot_timestamp_ms": timestamps,
            "value": np.full(8, 100.0),
        })
        profile = {
            "level_window_hours": 1.0,
            "level_exclusion_hours": 0.25,
            "minimum_level_samples": 20,
        }
        event_start = int(timestamps[2])
        event_end = event_start

        with patch.object(
            replay, "synthetic_event",
            return_value=(prepared.copy(), event_start, event_end),
        ), patch.object(
            replay, "build_formula_v3_walk_forward",
            return_value=(injected, {"diagnostics": {"rows_ready": 8}}),
        ):
            result = replay.evaluate_anomaly_scenario(
                prepared, {}, "TEST_SERIES", profile, "spike_up_30",
                baseline_model=baseline,
            )

        self.assertTrue(result["detected"])
        self.assertEqual(result["first_evidence_delay_ms"], 0)
        self.assertEqual(result["first_warning_delay_ms"], 4 * 60_000)
        self.assertIsNone(result["first_critical_delay_ms"])

    def test_metrics_include_two_hour_coverage_and_alert_time_occupancy(self):
        grid = 120_000
        bucket_start = 1_700_000_000_000
        bucket_start = (bucket_start // (2 * 60 * 60 * 1000)) * (2 * 60 * 60 * 1000)
        count = 61
        frame = pd.DataFrame({
            "timestamp_ms": bucket_start + np.arange(count, dtype=np.int64) * grid,
            "status": ["READY"] * count,
            "value_raw": [100.0] * count,
            "expected": [100.0] * count,
            "lower_50": [90.0] * count,
            "upper_50": [110.0] * count,
            "lower_80": [80.0] * count,
            "upper_80": [120.0] * count,
            "lower_95": [70.0] * count,
            "upper_95": [130.0] * count,
            "s95": [0.0] * count,
            "seasonal_reference_break": [False] * count,
            "anomaly_status": (
                ["WARNING"] * 15 + ["CRITICAL"] * 15 + ["NONE"] * 31
            ),
            "residual": [0.0] * count,
            "level": [0.0] * count,
        })

        metrics = replay.calculate_metrics(frame)

        self.assertEqual(metrics["coverage_50_2h_windows"], 1)
        self.assertEqual(metrics["coverage_80_2h_windows"], 1)
        self.assertEqual(metrics["coverage_95_2h_windows"], 1)
        self.assertEqual(metrics["coverage_95_2h_median_pct"], 100.0)
        self.assertGreater(metrics["baseline_warning_time_pct"], 0.0)
        self.assertGreater(metrics["baseline_critical_time_pct"], 0.0)
        self.assertEqual(metrics["minimum_points_per_2h_window"], 50)

        sparse = replay.calculate_metrics(frame.iloc[:20].copy())
        self.assertEqual(sparse["coverage_95_2h_windows"], 0)

    def test_profile_config_preserves_sessions_v31_admission_guard(self):
        base = {
            "level_profiles": {
                "SHAD_RUBIKA_SESSIONS": {
                    "level_admission_sigma_limit": 2.0,
                    "level_admission_sigma_floor_log": 0.07,
                    "level_winsorization_passes": 1,
                    "level_winsor_radius_floor_log": 0.07,
                    "selection_status": "single_pass_1h_pending_replay",
                }
            }
        }
        sessions = replay.profile_config(
            base, "SHAD_RUBIKA_SESSIONS", 6.0, 0.5, 90
        )["level_profiles"]["SHAD_RUBIKA_SESSIONS"]
        traffic = replay.profile_config(
            base, "SHAD_RUBIKA_TRAFFIC", 1.0, 0.25, 20
        )["level_profiles"]["SHAD_RUBIKA_TRAFFIC"]
        self.assertEqual(sessions["level_admission_sigma_limit"], 2.0)
        self.assertEqual(sessions["level_admission_sigma_floor_log"], 0.07)
        self.assertEqual(sessions["level_winsorization_passes"], 1)
        self.assertEqual(sessions["level_winsor_radius_floor_log"], 0.07)
        self.assertNotIn("level_admission_sigma_limit", traffic)
        self.assertNotIn("level_admission_sigma_floor_log", traffic)
        self.assertNotIn("level_winsorization_passes", traffic)
        self.assertNotIn("level_winsor_radius_floor_log", traffic)

    def test_one_hour_replay_candidate_matches_sessions_profile(self):
        exclusion, minimum = replay.candidate_level_profile(
            1.0, current_window=6.0, current_exclusion=0.5, current_minimum=90
        )
        self.assertEqual(exclusion, 0.25)
        self.assertEqual(minimum, 20)

    def test_replay_candidates_keep_exact_current_profile_and_one_hour_research_profile(self):
        specs = replay.candidate_profile_specs(
            (0.5, 1.0, 2.0, 4.0, 6.0),
            current_window=1.0,
            current_exclusion=0.1,
            current_minimum=15,
        )
        self.assertIn((1.0, 0.1, 15), specs)
        self.assertIn((1.0, 0.25, 20), specs)
        self.assertFalse(replay._same_profile((1.0, 0.25, 20), (1.0, 0.1, 15)))
        self.assertEqual(len(specs), len(set(specs)))

    def test_replay_uses_the_same_six_week_reference_policy_as_live_for_shad_rubika(self):
        marker = (pd.DataFrame(), {"status": "not_used"})
        with patch.object(replay, "_attach_active_core_baseline", return_value=marker) as attach:
            replay._attach_replay_baseline(pd.DataFrame(), "SHAD_RUBIKA_TRAFFIC", object())
        self.assertFalse(attach.call_args.kwargs["use_core_baseline"])
        self.assertFalse(attach.call_args.kwargs["allow_unactivated_candidate"])

    def test_replay_keeps_core_baseline_policy_for_non_shad_rubika_series(self):
        marker = (pd.DataFrame(), {"status": "active"})
        with patch.object(replay, "_attach_active_core_baseline", return_value=marker) as attach:
            replay._attach_replay_baseline(pd.DataFrame(), "OTHER_SERIES", object())
        self.assertTrue(attach.call_args.kwargs["use_core_baseline"])
        self.assertTrue(attach.call_args.kwargs["allow_unactivated_candidate"])


    def test_sessions_one_pass_keeps_spike_drop_and_persistent_shift_evidence(self):
        grid_ms = 120_000
        count = 30 * 24 * 30
        slots = np.arange(count, dtype=np.int64)
        timestamps = 60_000 + slots * grid_ms
        values = (
            1_000.0
            + 50.0 * np.sin(2.0 * np.pi * slots / (24 * 30))
            + 15.0 * np.sin(2.0 * np.pi * slots / (7 * 24 * 30))
        )
        prepared = pd.DataFrame({
            "series_id": "SHAD_RUBIKA_SESSIONS",
            "baseline_slot_timestamp_ms": timestamps,
            "value": values,
            "active_baseline_log1p": np.log1p(1_000.0),
            "active_baseline_sigma_log": 0.08,
            "active_baseline_count": 150,
            "active_baseline_ready": True,
            "active_baseline_source": "validated_candidate_baseline",
        })
        formula_config = {
            "history_weeks": 6,
            "window_radius_slots": 3,
            "minimum_reference_samples": 18,
            "minimum_reference_weeks": 4,
            "level_window_hours": 1,
            "level_exclusion_hours": 0.25,
            "minimum_level_samples": 20,
            "adaptation_scale_floor": 0.01,
            "winsor_clip_scale": 4.0,
            "max_level_abs_log": 0.80,
            "max_level_step_log_per_sample": 0.003,
            "level_profiles": {
                "SHAD_RUBIKA_SESSIONS": {
                    "level_window_hours": 1,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 20,
                    "level_admission_sigma_limit": 2.0,
                    "level_admission_sigma_floor_log": 0.07,
                    "level_winsorization_passes": 1,
                    "level_winsor_radius_floor_log": 0.07,
                }
            },
            "calibration_primary_days": 56,
            "calibration_fallback_days": 14,
            "calibration_min_primary_samples": 4,
            "calibration_min_secondary_samples": 7,
            "calibration_min_global_samples": 100,
            "calibration_min_effective_samples": 5,
            "calibration_width_floor_log": 0.01,
            "reference_workers": 1,
            "reference_chunk_rows": 10_000,
        }
        baseline_model, _ = build_formula_v3_walk_forward(
            prepared, config=formula_config
        )
        profile = {
            "level_window_hours": 1.0,
            "level_exclusion_hours": 0.25,
            "minimum_level_samples": 20,
        }

        for event in (
            "spike_up_30", "spike_down_30",
            "persistent_up_30", "persistent_down_30",
        ):
            with self.subTest(event=event):
                result = replay.evaluate_anomaly_scenario(
                    prepared,
                    formula_config,
                    "SHAD_RUBIKA_SESSIONS",
                    profile,
                    event,
                    baseline_model=baseline_model,
                )
                self.assertTrue(result["detected"], result)
                if event.startswith("spike_"):
                    self.assertIsNone(result["first_warning_delay_ms"], result)
                    self.assertIsNone(result["first_critical_delay_ms"], result)
                else:
                    self.assertTrue(result["seasonal_reference_preserved"], result)
                del result
                gc.collect()

    def test_profile_apply_requires_both_series_and_passing_baselines(self):
        def ready_result(baseline_status="candidate_not_activated", coverage=0.91):
            return {
                "status": "REPLAY_COMPLETED",
                "active_core_baseline": {
                    "status": baseline_status,
                    "coverage_ratio": coverage,
                },
                "best_selection_candidate": 1.0,
                "replay_acceptance": {"passed": True},
                "selected_profile": {
                    "level_window_hours": 1.0,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 20,
                },
            }

        required = [
            "SHAD_RUBIKA_SESSIONS",
            "SHAD_RUBIKA_TRAFFIC",
        ]
        report = {
            series_id: ready_result()
            for series_id in required
        }
        failures = replay.validate_profile_apply_readiness(
            required, set(required), report
        )
        self.assertEqual(failures, [])

        failures = replay.validate_profile_apply_readiness(
            ["SHAD_RUBIKA_SESSIONS"],
            set(required),
            report,
        )
        self.assertTrue(any("missing: SHAD_RUBIKA_TRAFFIC" in item for item in failures))

    def test_causal_six_week_reference_can_support_profile_apply_without_core_activation(self):
        required = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
        report = {
            series_id: {
                "status": "REPLAY_COMPLETED",
                "active_core_baseline": {
                    "status": "six_week_reference",
                    "reference_source": "causal_six_week_formula_v4",
                    "coverage_ratio": 0.90,
                    "selection_reference_coverage_ratio": 0.92,
                    "holdout_reference_coverage_ratio": 0.90,
                },
                "best_selection_candidate": 1.0,
                "replay_acceptance": {"passed": True},
                "selected_profile": {
                    "level_window_hours": 1.0,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 20,
                },
            }
            for series_id in required
        }
        self.assertEqual(
            replay.validate_profile_apply_readiness(required, set(required), report),
            [],
        )

    def test_causal_six_week_reference_requires_coverage_in_both_windows(self):
        required = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
        report = {
            series_id: {
                "status": "REPLAY_COMPLETED",
                "active_core_baseline": {
                    "status": "six_week_reference",
                    "coverage_ratio": 0.75,
                    "selection_reference_coverage_ratio": 0.90,
                    "holdout_reference_coverage_ratio": 0.75,
                },
                "best_selection_candidate": 1.0,
                "replay_acceptance": {"passed": True},
                "selected_profile": {
                    "level_window_hours": 1.0,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 20,
                },
            }
            for series_id in required
        }
        failures = replay.validate_profile_apply_readiness(
            required, set(required), report
        )
        self.assertTrue(any("causal six-week reference coverage must be at least 80%" in item for item in failures))
        self.assertTrue(any("both the 28-day selection and 7-day holdout windows" in item for item in failures))

    def test_replay_loads_the_exact_hash_verified_baseline_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            series_id = "SHAD_RUBIKA_TRAFFIC"
            parquet_path = root / "traffic.parquet"
            parquet_path.write_bytes(b"immutable snapshot bytes")
            parquet_hash = __import__("hashlib").sha256(parquet_path.read_bytes()).hexdigest()
            snapshot_manifest = {
                "artifact_type": "collector_v4_read_only_snapshot",
                "series_id": series_id,
                "data_version_id": "snapshot-version-1",
                "snapshot_parquet_sha256": parquet_hash,
                "snapshot_rows": 3,
            }
            manifest_path = root / "traffic.manifest.json"
            manifest_path.write_text(json.dumps(snapshot_manifest), encoding="utf-8")
            manifest_hash = __import__("hashlib").sha256(manifest_path.read_bytes()).hexdigest()
            index_path = root / "snapshot-index.json"
            index_path.write_text(json.dumps({
                "schema_version": 1,
                "series": {
                    series_id: {
                        "manifest_file": str(manifest_path),
                        "manifest_sha256": manifest_hash,
                        "parquet_file": str(parquet_path),
                        "parquet_sha256": parquet_hash,
                    }
                },
            }), encoding="utf-8")

            frame = pd.DataFrame({
                "series_id": [series_id] * 3,
                "timestamp_ms": [1_000, 2_000, 3_000],
                "value": [10.0, 20.0, 30.0],
                "source_quality": ["accepted"] * 3,
            })
            with patch.object(replay.pd, "read_parquet", return_value=frame) as read_parquet:
                loaded = replay.load_snapshot_history(
                    index_path,
                    [series_id],
                    lower_ms=2_000,
                    upper_ms=3_000,
                )

            read_parquet.assert_called_once_with(parquet_path)
            rows, audit = loaded[series_id]
            self.assertEqual([row["timestamp_ms"] for row in rows], [2_000, 3_000])
            self.assertEqual(audit["data_version_id"], "snapshot-version-1")
            self.assertTrue(audit["snapshot_reused"])

    def test_replay_rejects_a_snapshot_if_its_parquet_hash_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            series_id = "SHAD_RUBIKA_TRAFFIC"
            parquet_path = root / "traffic.parquet"
            parquet_path.write_bytes(b"original")
            original_hash = __import__("hashlib").sha256(parquet_path.read_bytes()).hexdigest()
            snapshot_manifest = {
                "artifact_type": "collector_v4_read_only_snapshot",
                "series_id": series_id,
                "data_version_id": "snapshot-version-1",
                "snapshot_parquet_sha256": original_hash,
            }
            manifest_path = root / "traffic.manifest.json"
            manifest_path.write_text(json.dumps(snapshot_manifest), encoding="utf-8")
            manifest_hash = __import__("hashlib").sha256(manifest_path.read_bytes()).hexdigest()
            index_path = root / "snapshot-index.json"
            index_path.write_text(json.dumps({
                "schema_version": 1,
                "series": {
                    series_id: {
                        "manifest_file": str(manifest_path),
                        "manifest_sha256": manifest_hash,
                        "parquet_file": str(parquet_path),
                        "parquet_sha256": original_hash,
                    }
                },
            }), encoding="utf-8")
            parquet_path.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "Parquet SHA-256 mismatch"):
                replay.load_snapshot_history(
                    index_path, [series_id], lower_ms=0, upper_ms=10_000
                )


    def test_causal_reference_fallback_is_strictly_gated_for_selection_and_holdout(self):
        timestamps = np.arange(10, dtype=np.int64) * 120_000
        model = pd.DataFrame({
            "timestamp_ms": timestamps,
            "has_reference": [True, True, True, True, True, True, True, True, True, True],
        })
        result = replay.with_causal_reference_support(
            {"status": "not_activated", "coverage_ratio": None},
            model,
            selection_start_ms=0,
            holdout_start_ms=5 * 120_000,
            latest_ms=9 * 120_000,
        )
        self.assertEqual(result["status"], "six_week_reference")
        self.assertFalse(result["core_baseline_used"])
        self.assertEqual(result["selection_reference_coverage_ratio"], 1.0)
        self.assertEqual(result["holdout_reference_coverage_ratio"], 1.0)

        weak_holdout = model.copy()
        weak_holdout.loc[5:7, "has_reference"] = False
        blocked = replay.with_causal_reference_support(
            {"status": "not_activated", "coverage_ratio": None},
            weak_holdout,
            selection_start_ms=0,
            holdout_start_ms=5 * 120_000,
            latest_ms=9 * 120_000,
        )
        self.assertEqual(blocked["status"], "not_activated")
        self.assertLess(blocked["holdout_reference_coverage_ratio"], 0.80)


    def test_profile_apply_fails_closed_on_missing_baseline_coverage_or_replay(self):
        required = [
            "SHAD_RUBIKA_SESSIONS",
            "SHAD_RUBIKA_TRAFFIC",
        ]
        def ready_result():
            return {
                "status": "REPLAY_COMPLETED",
                "active_core_baseline": {
                    "status": "not_activated",
                    "coverage_ratio": 0.32,
                },
                "best_selection_candidate": None,
                "replay_acceptance": {"passed": False},
                "selected_profile": {
                    "level_window_hours": 1.0,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 20,
                },
            }
        report = {series_id: ready_result() for series_id in required}
        failures = replay.validate_profile_apply_readiness(
            required, set(required), report
        )
        self.assertEqual(len(failures), 8)
        self.assertTrue(any("no validated Core Baseline or sufficiently supported causal six-week reference" in item for item in failures))
        self.assertTrue(any("coverage must be at least 80%" in item for item in failures))
        self.assertTrue(any("guardrails did not pass" in item for item in failures))
        self.assertTrue(any("no candidate had sufficient READY coverage" in item for item in failures))


    def test_counterfactual_does_not_attribute_natural_post_event_warning(self):
        start = 1_700_000_000_000
        timestamps = start + np.arange(6, dtype=np.int64) * 120_000
        baseline = pd.DataFrame({
            "timestamp_ms": timestamps,
            "s95": [0.0, 0.0, 0.0, 1.2, 1.2, 0.0],
            "seasonal_reference_break": [False] * 6,
            "anomaly_status": ["NONE", "NONE", "NONE", "WARNING", "WARNING", "NONE"],
            "level": [0.0] * 6,
            "residual": [0.0] * 6,
            "seasonal_reference_score": [0.0] * 6,
            "status": ["READY"] * 6,
        })
        injected = baseline.copy()
        injected.loc[2, "s95"] = 2.0

        prepared = pd.DataFrame({
            "baseline_slot_timestamp_ms": timestamps,
            "value": np.full(6, 100.0),
        })
        profile = {
            "level_window_hours": 1.0,
            "level_exclusion_hours": 0.25,
            "minimum_level_samples": 20,
        }
        event_start = int(timestamps[2])
        event_end = event_start

        with patch.object(
            replay, "synthetic_event",
            return_value=(prepared.copy(), event_start, event_end),
        ), patch.object(
            replay, "build_formula_v3_walk_forward",
            return_value=(injected, {"diagnostics": {"rows_ready": 6}}),
        ):
            result = replay.evaluate_anomaly_scenario(
                prepared, {}, "TEST_SERIES", profile, "spike_up_30",
                baseline_model=baseline,
            )

        self.assertTrue(result["counterfactual_replay"])
        self.assertTrue(result["detected"])
        self.assertEqual(result["first_evidence_delay_ms"], 0)
        # The warning already existed in the no-injection counterfactual.
        self.assertIsNone(result["first_warning_delay_ms"])
        self.assertEqual(result["baseline_natural_warning_pct_during_event"], 0.0)


if __name__ == "__main__":
    unittest.main()
