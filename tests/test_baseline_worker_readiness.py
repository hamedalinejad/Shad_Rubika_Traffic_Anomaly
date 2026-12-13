"""Regression tests for the cancellable Collector V4 readiness wait."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import baseline_worker


class BaselineWorkerReadinessTests(unittest.TestCase):
    def test_wait_rechecks_pair_and_returns_fresh_rolling_window_when_ready(self):
        graph = {"series_id": "SHAD_RUBIKA_TRAFFIC"}
        panel = {"series_id": "SHAD_RUBIKA_TRAFFIC"}
        not_ready = {
            "ready": False,
            "recovery_state": "retry_backoff",
            "required_window_coverage_ratio": 0.97,
            "required_window_minimum_coverage_ratio": 0.98,
            "required_window_missing_slots": 2160,
            "required_window_retry_backoff_chunks": 1,
            "required_window_retry_due_chunks": 0,
            "required_window_blocked_chunks": 0,
            "collector_activity_state": "recent",
            "next_action": "Wait for the next historical retry.",
        }
        ready = {
            "ready": True,
            "recovery_state": "ready",
            "required_window_coverage_ratio": 0.99,
            "required_window_minimum_coverage_ratio": 0.98,
            "required_window_missing_slots": 720,
            "required_window_retry_backoff_chunks": 0,
            "required_window_retry_due_chunks": 0,
            "required_window_blocked_chunks": 0,
            "collector_activity_state": "recent",
            "next_action": "Source history is ready.",
        }
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            manifest = {}
            with patch(
                "collector_v4.baseline_source.read_initial_backfill_health",
                side_effect=[not_ready, not_ready, not_ready, ready],
            ) as health_check, patch.object(
                baseline_worker, "_emit"
            ) as emit, patch.object(
                baseline_worker.time, "sleep"
            ) as sleep:
                result, lower_ms, upper_ms, effective_days = baseline_worker._wait_for_collector_v4_readiness(
                    expected_panels=[panel],
                    registry={"SHAD_RUBIKA_TRAFFIC": graph},
                    project_root=temp_path,
                    history_context_days=100,
                    minimum_source_coverage=0.98,
                    manifest=manifest,
                    manifest_path=temp_path / "manifest.json",
                    progress_path=temp_path / "progress.json",
                    stop_file=temp_path / "stop.request",
                    poll_interval_seconds=15,
                )

            self.assertTrue(result["SHAD_RUBIKA_TRAFFIC"]["ready"])
            self.assertEqual(health_check.call_count, 4)
            self.assertEqual(emit.call_count, 1)
            self.assertEqual(emit.call_args.kwargs["stage"], "waiting_for_initial_backfill")
            self.assertEqual(sleep.call_count, 15)
            self.assertEqual(effective_days, 91)
            self.assertEqual(upper_ms - lower_ms, 91 * 86_400_000)
            self.assertEqual(manifest["readiness_check_count"], 2)
            self.assertIn("readiness_wait_completed_at_utc", manifest)
            self.assertNotIn("waiting_reason", manifest)

    def test_wait_is_cancellable_before_next_readiness_check(self):
        graph = {"series_id": "SHAD_RUBIKA_TRAFFIC"}
        panel = {"series_id": "SHAD_RUBIKA_TRAFFIC"}
        not_ready = {
            "ready": False,
            "recovery_state": "collector_stale",
            "required_window_coverage_ratio": 0.90,
            "required_window_minimum_coverage_ratio": 0.98,
            "required_window_missing_slots": 7200,
            "required_window_retry_backoff_chunks": 0,
            "required_window_retry_due_chunks": 0,
            "required_window_blocked_chunks": 0,
            "collector_activity_state": "stale",
            "next_action": "Start Collector V4.",
        }
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            stop_file = temp_path / "stop.request"

            def request_stop(_seconds):
                stop_file.write_text("stop", encoding="ascii")

            with patch(
                "collector_v4.baseline_source.read_initial_backfill_health",
                return_value=not_ready,
            ), patch.object(
                baseline_worker, "_emit"
            ), patch.object(
                baseline_worker.time, "sleep", side_effect=request_stop
            ):
                with self.assertRaises(KeyboardInterrupt):
                    baseline_worker._wait_for_collector_v4_readiness(
                        expected_panels=[panel],
                        registry={"SHAD_RUBIKA_TRAFFIC": graph},
                        project_root=temp_path,
                        history_context_days=100,
                        minimum_source_coverage=0.98,
                        manifest={},
                        manifest_path=temp_path / "manifest.json",
                        progress_path=temp_path / "progress.json",
                        stop_file=stop_file,
                        poll_interval_seconds=15,
                    )


if __name__ == "__main__":
    unittest.main()
