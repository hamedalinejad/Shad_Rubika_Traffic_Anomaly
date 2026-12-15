"""Paired per-series Replay launcher tests; config apply remains all-or-nothing."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import baseline_worker


class FormulaV4ParallelReplayLauncherTests(unittest.TestCase):
    def test_runs_both_series_in_separate_children_and_keeps_pair_blocked(self):
        required = ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC")
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            run_dir.mkdir()
            snapshots = {}
            for series_id in required:
                series_dir = run_dir / "snapshots" / series_id.lower()
                series_dir.mkdir(parents=True)
                parquet_path = series_dir / "snapshot.parquet"
                parquet_path.write_bytes((series_id + "-immutable-test").encode("utf-8"))
                digest = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
                manifest_path = series_dir / "snapshot_manifest.json"
                manifest_path.write_text(json.dumps({
                    "artifact_type": "collector_v4_read_only_snapshot",
                    "series_id": series_id,
                    "snapshot_parquet_sha256": digest,
                }), encoding="utf-8")
                snapshots[series_id] = {
                    "manifest_path": str(manifest_path),
                    "parquet_path": str(parquet_path),
                }

            child_calls = []

            def fake_run(command, **_kwargs):
                self.assertNotIn("--apply", command)
                series_id = command[command.index("--series-id") + 1]
                output_arg = command[command.index("--output-dir") + 1]
                output_dir = baseline_worker.ROOT / output_arg
                output_dir.mkdir(parents=True, exist_ok=True)
                report = {
                    "history_days": 100,
                    "selection_days": 28,
                    "holdout_days": 7,
                    "series": {
                        series_id: {
                            "status": "REPLAY_COMPLETED",
                            "active_core_baseline": {
                                "status": "six_week_reference",
                                "coverage_ratio": 0.95,
                                "selection_reference_coverage_ratio": 0.95,
                                "holdout_reference_coverage_ratio": 0.95,
                            },
                            "replay_acceptance": {
                                "passed": False,
                                "failures": ["test_guardrail_block"],
                            },
                            "best_selection_candidate": 1.0,
                            "selected_profile": {
                                "level_window_hours": 1.0,
                                "level_exclusion_hours": 0.25,
                                "minimum_level_samples": 20,
                            },
                        }
                    },
                }
                (output_dir / "formula_v4_replay_test.json").write_text(
                    json.dumps(report), encoding="utf-8"
                )
                (output_dir / "formula_v4_replay_test.csv").write_text(
                    "series_id,timestamp_ms\n" + series_id + ",1\n", encoding="utf-8-sig"
                )
                child_calls.append(series_id)
                return SimpleNamespace(returncode=0, stdout="child ok", stderr="")

            with patch.object(baseline_worker.subprocess, "run", side_effect=fake_run):
                result = baseline_worker._run_formula_v4_profile_replay(
                    run_dir,
                    run_dir / "stop.request",
                    snapshots,
                )

            self.assertEqual(set(child_calls), set(required))
            self.assertEqual(result["status"], "BLOCKED")
            self.assertFalse(result["selection_applied"])
            self.assertEqual(set(result["series"]), set(required))
            self.assertTrue(result["diagnostics_file"])
            root_report = baseline_worker.ROOT / result["report_file"]
            self.assertTrue(root_report.is_file())
            merged = json.loads(root_report.read_text(encoding="utf-8"))
            self.assertFalse(merged["selection_applied"])
            self.assertIn("replay stress/data-quality guardrails did not pass", merged["apply_blocked_reasons"][0])


    def test_profiles_are_applied_only_after_both_series_children_pass(self):
        required = ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "scripts").mkdir()
            (root / "scripts" / "replay_formula_v4.py").write_text("# test entrypoint\n", encoding="utf-8")
            (root / "config" / "baseline.json").write_text(json.dumps({
                "algorithm": {"formula_v3": {"level_profiles": {}}}
            }), encoding="utf-8")
            run_dir = root / "run"
            run_dir.mkdir()
            snapshots = {}
            for series_id in required:
                series_dir = run_dir / "snapshots" / series_id.lower()
                series_dir.mkdir(parents=True)
                parquet_path = series_dir / "snapshot.parquet"
                parquet_path.write_bytes((series_id + "-immutable-test").encode("utf-8"))
                digest = hashlib.sha256(parquet_path.read_bytes()).hexdigest()
                manifest_path = series_dir / "snapshot_manifest.json"
                manifest_path.write_text(json.dumps({
                    "artifact_type": "collector_v4_read_only_snapshot",
                    "series_id": series_id,
                    "snapshot_parquet_sha256": digest,
                }), encoding="utf-8")
                snapshots[series_id] = {
                    "manifest_path": str(manifest_path),
                    "parquet_path": str(parquet_path),
                }

            def fake_run(command, **_kwargs):
                self.assertNotIn("--apply", command)
                series_id = command[command.index("--series-id") + 1]
                output_arg = command[command.index("--output-dir") + 1]
                output_dir = root / output_arg
                output_dir.mkdir(parents=True, exist_ok=True)
                profile = {
                    "level_window_hours": 2.0,
                    "level_exclusion_hours": 0.25,
                    "minimum_level_samples": 20,
                }
                report = {
                    "history_days": 100,
                    "selection_days": 28,
                    "holdout_days": 7,
                    "series": {
                        series_id: {
                            "status": "REPLAY_COMPLETED",
                            "active_core_baseline": {
                                "status": "six_week_reference",
                                "coverage_ratio": 0.95,
                                "selection_reference_coverage_ratio": 0.95,
                                "holdout_reference_coverage_ratio": 0.95,
                            },
                            "replay_acceptance": {"passed": True, "failures": []},
                            "best_selection_candidate": 2.0,
                            "selected_profile": profile,
                        }
                    },
                }
                (output_dir / "formula_v4_replay_test.json").write_text(
                    json.dumps(report), encoding="utf-8"
                )
                (output_dir / "formula_v4_replay_test.csv").write_text(
                    "series_id,timestamp_ms\n" + series_id + ",1\n", encoding="utf-8-sig"
                )
                return SimpleNamespace(returncode=0, stdout="child ok", stderr="")

            with (
                patch.object(baseline_worker, "ROOT", root),
                patch.object(baseline_worker.subprocess, "run", side_effect=fake_run),
                patch("collector_v4.baseline_source.load_v4_registry", return_value={
                    series_id: {"series_id": series_id} for series_id in required
                }),
                patch("scripts.replay_formula_v4.validate_profile_apply_readiness", return_value=[]),
            ):
                result = baseline_worker._run_formula_v4_profile_replay(
                    run_dir,
                    run_dir / "stop.request",
                    snapshots,
                )

            self.assertTrue(result["selection_applied"])
            self.assertEqual(set(result["applied_series"]), set(required))
            updated = json.loads((root / "config" / "baseline.json").read_text(encoding="utf-8"))
            profiles = updated["algorithm"]["formula_v3"]["level_profiles"]
            self.assertEqual(set(profiles), set(required))
            self.assertEqual(profiles["SHAD_RUBIKA_SESSIONS"]["level_window_hours"], 2.0)
            self.assertEqual(profiles["SHAD_RUBIKA_TRAFFIC"]["level_window_hours"], 2.0)



if __name__ == "__main__":
    unittest.main()
