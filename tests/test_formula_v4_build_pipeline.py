"""Regression tests for the coordinated Formula V4 Baseline Studio workflow."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import baseline_worker


ROOT = Path(__file__).resolve().parents[1]
REQUIRED_SERIES = (
    "SHAD_RUBIKA_SESSIONS",
    "SHAD_RUBIKA_TRAFFIC",
)


class FormulaV4BuildPipelineTests(unittest.TestCase):
    def test_baseline_window_and_replay_policy_share_one_history_contract(self):
        baseline = json.loads(
            (ROOT / "config" / "baseline.json").read_text(encoding="utf-8")
        )
        creator = json.loads(
            (ROOT / "config" / "baseline_creator.json").read_text(encoding="utf-8")
        )
        formula = baseline["algorithm"]["formula_v3"]
        policy = formula["level_profile_policy"]

        self.assertEqual(baseline["window"]["default_days"], 100)
        self.assertEqual(creator["baseline_window_days"], 100)
        self.assertEqual(formula["history_context_days"], 91)
        self.assertEqual(formula["minimum_source_coverage_ratio"], 0.90)
        collector = json.loads(
            (ROOT / "collector_v4" / "registry.json").read_text(encoding="utf-8-sig")
        )
        self.assertEqual(collector["minimum_initial_history_coverage_ratio"], 0.98)
        self.assertEqual(policy["minimum_history_days"], 91)
        self.assertEqual(policy["minimum_evaluation_days"], 28)
        self.assertEqual(policy["holdout_days"], 7)
        self.assertEqual(baseline_worker._formula_v4_minimum_history_days(), 91)

    def test_replay_module_is_importable_from_the_project_root(self):
        completed = subprocess.run(
            [sys.executable, "-m", "scripts.replay_formula_v4", "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertIn("Formula V4 profile selection", completed.stdout)

    def test_replay_accepts_91_day_requested_window_with_configured_endpoint_lag(self):
        from scripts.replay_formula_v4 import _has_minimum_history_span

        day_ms = 86_400_000
        max_lag_ms = 30 * 60_000
        first_ms = max_lag_ms
        last_ms = 91 * day_ms - max_lag_ms - 120_000

        self.assertTrue(
            _has_minimum_history_span(first_ms, last_ms, 91, max_lag_ms)
        )
        self.assertFalse(
            _has_minimum_history_span(first_ms, 90 * day_ms - max_lag_ms - 120_000, 91, max_lag_ms)
        )

    def test_derived_minimum_tracks_larger_selection_and_holdout_windows(self):
        from collector_v4.baseline_source import formula_v4_minimum_history_days

        formula = {
            "history_weeks": 6,
            "calibration_fallback_days": 14,
            "level_profile_policy": {
                "minimum_evaluation_days": 29,
                "holdout_days": 7,
                "minimum_history_days": 92,
            },
        }
        self.assertEqual(formula_v4_minimum_history_days(formula), 92)

        formula["level_profile_policy"]["minimum_history_days"] = 91
        with self.assertRaisesRegex(ValueError, "92-day minimum"):
            formula_v4_minimum_history_days(formula)

    def test_formula_v4_minimum_history_policy_rejects_less_than_91_days(self):
        invalid_config = {
            "algorithm": {
                "formula_v3": {
                    "level_profile_policy": {"minimum_history_days": 90}
                }
            }
        }
        with patch.object(baseline_worker, "_read_json", return_value=invalid_config):
            with self.assertRaisesRegex(ValueError, "below the 91-day minimum"):
                baseline_worker._formula_v4_minimum_history_days()

    def test_source_coverage_floor_change_does_not_invalidate_formula_model_cache_signature(self):
        from collector_v4.baseline_source import formula_v4_model_config_sha256

        baseline = json.loads(
            (ROOT / "config" / "baseline.json").read_text(encoding="utf-8-sig")
        )
        formula = baseline["algorithm"]["formula_v3"]
        lower_floor = dict(formula, minimum_source_coverage_ratio=0.90)
        previous_floor = dict(formula, minimum_source_coverage_ratio=0.98)
        self.assertEqual(
            formula_v4_model_config_sha256(lower_floor),
            formula_v4_model_config_sha256(previous_floor),
        )

    def test_visual_checkpoint_preparation_does_not_require_alert_or_calibration_ready(self):
        """Finite seasonal curves must be usable even if alert calibration is not READY."""
        from collector_v4 import baseline_source
        dashboard_path = str(ROOT / "web-dashboard")
        if dashboard_path not in sys.path:
            sys.path.insert(0, dashboard_path)
        from dashboard_api import web_dashboard_live_formula_v3 as live_engine

        baseline = json.loads((ROOT / "config" / "baseline.json").read_text(encoding="utf-8"))
        formula_cfg = baseline["algorithm"]["formula_v3"]
        formula_hash = baseline_source.formula_v4_model_config_sha256(formula_cfg)

        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            (project / "config").mkdir(parents=True)
            (project / "data" / "baseline").mkdir(parents=True)
            (project / "config" / "baseline.json").write_text(
                json.dumps(baseline), encoding="utf-8"
            )

            now_ms = int(time.time() * 1000)
            latest_slot = ((now_ms - 60_000) // 120_000) * 120_000 + 60_000
            slots = [latest_slot - (179 - index) * 120_000 for index in range(180)]
            registry = {
                series_id: {"series_id": series_id, "graph_id": f"graph-{series_id}"}
                for series_id in REQUIRED_SERIES
            }

            def fake_read_graph_points(graph, *, project_root, lower_ms, upper_ms, now_ms):
                rows = [
                    {
                        "timestamp_ms": slot,
                        "baseline_slot_timestamp_ms": slot,
                        "value": 1_000_000.0,
                        "value_raw": 1_000_000.0,
                    }
                    for slot in slots
                ]
                return rows, {"source_feed_status": "STALE", "db_revisions": {}}

            def fake_build(requested, project_root):
                cache_path = project_root / "data" / "baseline" / "formula_v3_live_cache.sqlite"
                with live_engine._cache_connection(cache_path) as conn:
                    for series_id, timestamps in requested.items():
                        config_signature = f"config-{series_id}"
                        fingerprint = f"fingerprint-{series_id}"
                        diagnostics = {
                            "checkpoint_config_signature": config_signature,
                            "checkpoint_source_revision": "revision-1",
                            "checkpoint_model_revision": live_engine._CACHE_MODEL_REVISION,
                            "checkpoint_schema_version": live_engine._CHECKPOINT_SCHEMA_VERSION,
                            "latest_input_timestamp_ms": timestamps[-1],
                            "collector_v4_revision_token": "revision-1",
                            "formula_config_sha256": formula_hash,
                            "algorithm_revision": live_engine._FORMULA_ALGORITHM_REVISION,
                            "source_feed_status": "STALE",
                            "requested_view_feed_scope": "HISTORICAL_ONLY",
                        }
                        checkpoint_diagnostics = json.dumps(diagnostics)
                        cache_diagnostics = dict(diagnostics)
                        cache_diagnostics["live_cache_fingerprint"] = fingerprint
                        conn.execute(
                            """INSERT OR REPLACE INTO formula_v4_live_checkpoint(
                                   series_id,schema_version,model_revision,config_signature,
                                   source_revision,last_timestamp_ms,history_zlib,
                                   diagnostics_json,updated_at_utc
                               ) VALUES(?,?,?,?,?,?,?,?,?)""",
                            (
                                series_id,
                                live_engine._CHECKPOINT_SCHEMA_VERSION,
                                live_engine._CACHE_MODEL_REVISION,
                                config_signature,
                                "revision-1",
                                timestamps[-1],
                                b"test-checkpoint",
                                checkpoint_diagnostics,
                                "2026-12-12T00:00:00Z",
                            ),
                        )
                        conn.execute(
                            """INSERT OR REPLACE INTO formula_v3_live_cache(
                                   series_id,fingerprint,points_json,updated_at_utc,diagnostics_json
                               ) VALUES(?,?,?,?,?)""",
                            (
                                series_id,
                                fingerprint,
                                "[]",
                                "2026-12-12T00:00:00Z",
                                json.dumps(cache_diagnostics),
                            ),
                        )
                return {
                    series_id: {
                        "status": "shadow_partial_ready",
                        "points": [
                            {
                                "timestamp_ms": timestamp,
                                "base": 14.0,
                                "expected": 14.0,
                                "status": "INSUFFICIENT_LEVEL",
                            }
                            for timestamp in timestamps
                        ],
                        "formula_v3": {"diagnostics": {
                            "checkpoint_config_signature": f"config-{series_id}",
                            "checkpoint_source_revision": "revision-1",
                            "checkpoint_model_revision": live_engine._CACHE_MODEL_REVISION,
                            "checkpoint_schema_version": live_engine._CHECKPOINT_SCHEMA_VERSION,
                            "latest_input_timestamp_ms": timestamps[-1],
                            "collector_v4_revision_token": "revision-1",
                            "formula_config_sha256": formula_hash,
                            "algorithm_revision": live_engine._FORMULA_ALGORITHM_REVISION,
                            "source_feed_status": "STALE",
                            "requested_view_feed_scope": "HISTORICAL_ONLY",
                            "rows_with_reference": 100,
                            "rows_with_level": 80,
                            "rows_calibration_warmup": 20,
                            "rows_insufficient_reference": 10,
                            "rows_insufficient_level": 10,
                            "level_candidates": 70,
                            "level_admission_rejected": 10,
                            "calibration_effective_n_median": 4.2,
                        }},
                    }
                    for series_id, timestamps in requested.items()
                }

            with (
                patch.object(baseline_worker, "ROOT", project),
                patch.object(baseline_source, "load_v4_registry", return_value=registry),
                patch.object(baseline_source, "read_graph_points", side_effect=fake_read_graph_points),
                patch.object(baseline_source, "read_graph_revision_token", return_value="revision-1"),
                patch.object(live_engine, "build_live_formula_v3_shadow", side_effect=fake_build),
            ):
                result = baseline_worker._prepare_formula_v4_live_checkpoints()

        self.assertEqual(result["status"], "PREPARED_FOR_VISUALS")
        self.assertEqual(result["readiness_scope"], "VISUAL_BASELINE_ONLY")
        for series_id in REQUIRED_SERIES:
            self.assertEqual(result["series"][series_id]["status"], "VISUAL_READY")
            self.assertEqual(result["series"][series_id]["visual_points"], 180)
            self.assertEqual(result["series"][series_id]["ready_points"], 0)
            self.assertEqual(result["series"][series_id]["calibrated_band_points"], 0)
            self.assertEqual(result["series"][series_id]["rows_with_reference"], 100)
            self.assertEqual(result["series"][series_id]["level_admission_rejected"], 10)

    def _run_replay_wrapper(self, *, both_pass: bool):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary) / "project"
            (project_root / "scripts").mkdir(parents=True)
            (project_root / "collector_v4").mkdir(parents=True)
            (project_root / "config").mkdir(parents=True)
            (project_root / "scripts" / "replay_formula_v4.py").write_bytes(
                (ROOT / "scripts" / "replay_formula_v4.py").read_bytes()
            )
            (project_root / "collector_v4" / "registry.json").write_bytes(
                (ROOT / "collector_v4" / "registry.json").read_bytes()
            )
            (project_root / "config" / "baseline.json").write_bytes(
                (ROOT / "config" / "baseline.json").read_bytes()
            )
            run_dir = project_root / "run"
            stop_file = run_dir / "stop.request"
            snapshot_root = run_dir / "snapshots"
            snapshot_root.mkdir(parents=True)
            snapshots = {}
            for series_id in REQUIRED_SERIES:
                parquet_path = snapshot_root / f"{series_id}.parquet"
                parquet_path.write_bytes(f"immutable-{series_id}".encode("ascii"))
                parquet_hash = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
                snapshot_manifest = {
                    "artifact_type": "collector_v4_read_only_snapshot",
                    "series_id": series_id,
                    "data_version_id": f"version-{series_id}",
                    "snapshot_parquet_sha256": parquet_hash,
                    "snapshot_rows": 43200,
                }
                manifest_path = snapshot_root / f"{series_id}.manifest.json"
                manifest_path.write_text(json.dumps(snapshot_manifest), encoding="utf-8")
                snapshots[series_id] = {
                    "parquet_path": parquet_path,
                    "manifest_path": manifest_path,
                    "manifest": snapshot_manifest,
                }
            captured = {}

            def fake_run(command, *, cwd, capture_output, text, encoding, errors, check):
                captured.setdefault("commands", []).append(list(command))
                self.assertEqual(Path(cwd).resolve(), project_root.resolve())
                self.assertEqual(Path(command[1]).resolve(), (project_root / "scripts" / "replay_formula_v4.py").resolve())
                self.assertTrue(Path(command[1]).is_file())
                self.assertTrue(capture_output)
                self.assertTrue(text)
                self.assertFalse(check)

                output_dir = Path(cwd) / command[command.index("--output-dir") + 1]
                output_dir.mkdir(parents=True, exist_ok=True)
                snapshot_index_path = Path(cwd) / command[command.index("--snapshot-manifest") + 1]
                snapshot_index = json.loads(snapshot_index_path.read_text(encoding="utf-8"))
                self.assertEqual(set(snapshot_index["series"]), set(REQUIRED_SERIES))
                for series_id in REQUIRED_SERIES:
                    entry = snapshot_index["series"][series_id]
                    manifest_file = Path(entry["manifest_file"])
                    parquet_file = Path(entry["parquet_file"])
                    if not manifest_file.is_absolute():
                        manifest_file = Path(cwd) / manifest_file
                    if not parquet_file.is_absolute():
                        parquet_file = Path(cwd) / parquet_file
                    self.assertTrue(manifest_file.is_file())
                    self.assertTrue(parquet_file.is_file())
                    self.assertEqual(
                        hashlib.sha256(parquet_file.read_bytes()).hexdigest(),
                        entry["parquet_sha256"],
                    )
                series = {}
                for series_id in REQUIRED_SERIES:
                    passed = both_pass or series_id == REQUIRED_SERIES[0]
                    series[series_id] = {
                        "status": "REPLAY_COMPLETED",
                        "decision": "KEEP_CURRENT_PROFILE",
                        "selected_profile": {
                            "level_window_hours": 1.0,
                            "level_exclusion_hours": 0.25,
                            "minimum_level_samples": 20,
                            "validation_score": {
                                "selection_score_28d": 0.10,
                                "holdout_score_7d": 0.11,
                            },
                        },
                        "best_selection_candidate": {"level_window_hours": 1.0},
                        "active_core_baseline": {
                            "status": "six_week_reference",
                            "reference_source": "causal_six_week_formula_v4",
                            "coverage_ratio": 0.92,
                            "selection_reference_coverage_ratio": 0.94,
                            "holdout_reference_coverage_ratio": 0.92,
                        },
                        "replay_acceptance": {
                            "passed": passed,
                            "failures": [] if passed else ["synthetic guardrail failure"],
                        },
                    }

                report = {
                    "history_days": 100,
                    "selection_days": 28,
                    "holdout_days": 7,
                    "selection_applied": both_pass,
                    "applied_series": list(REQUIRED_SERIES) if both_pass else [REQUIRED_SERIES[0]],
                    "apply_blocked_reasons": [] if both_pass else ["one graph did not pass"],
                    "series": series,
                }
                (output_dir / "formula_v4_replay_test.json").write_text(
                    json.dumps(report), encoding="utf-8"
                )
                return SimpleNamespace(returncode=0, stdout="replay complete", stderr="")

            with patch.object(baseline_worker, "ROOT", project_root), patch.object(
                baseline_worker.subprocess, "run", side_effect=fake_run
            ):
                result = baseline_worker._run_formula_v4_profile_replay(
                    run_dir, stop_file, snapshots
                )

            commands = captured["commands"]
            self.assertEqual(len(commands), 2)
            requested = []
            for command in commands:
                # Child Replay workers are read-only; the parent applies only after paired acceptance.
                self.assertNotIn("--apply", command)
                self.assertIn("--snapshot-manifest", command)
                requested.extend(
                    command[index + 1]
                    for index, value in enumerate(command[:-1])
                    if value == "--series-id"
                )
            self.assertEqual(set(requested), set(REQUIRED_SERIES))
            self.assertTrue((project_root / result["report_file"]).is_file())
            return result

    def test_replay_wrapper_preserves_subprocess_traceback_when_report_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / "run"
            stop_file = run_dir / "stop.request"
            snapshot_root = run_dir / "snapshots"
            snapshot_root.mkdir(parents=True)
            snapshots = {}
            for series_id in REQUIRED_SERIES:
                parquet_path = snapshot_root / f"{series_id}.parquet"
                parquet_path.write_bytes(f"immutable-{series_id}".encode("ascii"))
                parquet_hash = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
                snapshot_manifest = {
                    "artifact_type": "collector_v4_read_only_snapshot",
                    "series_id": series_id,
                    "snapshot_parquet_sha256": parquet_hash,
                }
                manifest_path = snapshot_root / f"{series_id}.manifest.json"
                manifest_path.write_text(json.dumps(snapshot_manifest), encoding="utf-8")
                snapshots[series_id] = {
                    "parquet_path": parquet_path,
                    "manifest_path": manifest_path,
                }

            traceback_text = "Traceback (most recent call last):\nRuntimeError: replay fixture failure"
            with patch.object(
                baseline_worker.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=1,
                    stdout="replay started",
                    stderr=traceback_text,
                ),
            ):
                result = baseline_worker._run_formula_v4_profile_replay(
                    run_dir, stop_file, snapshots
                )

            self.assertEqual(result["status"], "ERROR")
            self.assertFalse(result["selection_applied"])
            self.assertEqual(result["process_exit_code"], 1)
            self.assertIn("RuntimeError: replay fixture failure", result["error"])
            self.assertIn("RuntimeError: replay fixture failure", result["stderr_tail"])
            diagnostics_path = Path(result["diagnostics_file"])
            self.assertTrue(diagnostics_path.is_file())
            diagnostics = json.loads(diagnostics_path.read_text(encoding="utf-8"))
            self.assertEqual(diagnostics["process_exit_code"], 1)
            self.assertIn("RuntimeError: replay fixture failure", diagnostics["stderr_tail"])
            self.assertEqual(diagnostics["launcher_strategy"], "parallel_per_series_absolute_script_path")
            self.assertEqual(diagnostics["project_root"], str(baseline_worker.ROOT))
            self.assertEqual(
                diagnostics["replay_script_path"],
                str((baseline_worker.ROOT / "scripts" / "replay_formula_v4.py").resolve()),
            )
            self.assertEqual(len(diagnostics["baseline_worker_sha256"]), 64)

    def test_replay_wrapper_applies_only_a_passing_two_graph_pair(self):
        result = self._run_replay_wrapper(both_pass=True)
        self.assertEqual(result["status"], "APPLIED")
        self.assertTrue(result["selection_applied"])
        self.assertEqual(set(result["applied_series"]), set(REQUIRED_SERIES))
        self.assertEqual(result["series"][REQUIRED_SERIES[0]]["reference_basis"], "causal_six_week_formula_v4")
        self.assertEqual(result["series"][REQUIRED_SERIES[0]]["holdout_reference_coverage_ratio"], 0.92)

    def test_replay_wrapper_blocks_a_partially_passing_pair(self):
        result = self._run_replay_wrapper(both_pass=False)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["selection_applied"])
        self.assertNotEqual(set(result["applied_series"]), set(REQUIRED_SERIES))


if __name__ == "__main__":
    unittest.main()
