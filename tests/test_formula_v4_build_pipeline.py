"""Regression tests for the coordinated Formula V4 Baseline Studio workflow."""
from __future__ import annotations

import json
import tempfile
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
        self.assertEqual(formula["history_context_days"], 100)
        self.assertEqual(policy["minimum_history_days"], 98)
        self.assertEqual(policy["minimum_evaluation_days"], 28)
        self.assertEqual(policy["holdout_days"], 7)
        self.assertEqual(baseline_worker._formula_v4_minimum_history_days(), 98)

    def _run_replay_wrapper(self, *, both_pass: bool):
        with tempfile.TemporaryDirectory() as temporary:
            run_dir = Path(temporary) / "run"
            stop_file = run_dir / "stop.request"
            captured = {}

            def fake_run(command, *, cwd, capture_output, text, encoding, errors, check):
                captured["command"] = list(command)
                self.assertEqual(Path(cwd).resolve(), ROOT.resolve())
                self.assertTrue(capture_output)
                self.assertTrue(text)
                self.assertFalse(check)

                output_dir = Path(cwd) / command[command.index("--output-dir") + 1]
                output_dir.mkdir(parents=True, exist_ok=True)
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

            with patch.object(baseline_worker.subprocess, "run", side_effect=fake_run):
                result = baseline_worker._run_formula_v4_profile_replay(run_dir, stop_file)

            command = captured["command"]
            self.assertIn("--apply", command)
            requested = [
                command[index + 1]
                for index, value in enumerate(command[:-1])
                if value == "--series-id"
            ]
            self.assertEqual(tuple(requested), REQUIRED_SERIES)
            self.assertTrue(Path(result["report_file"]).is_absolute())
            return result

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
