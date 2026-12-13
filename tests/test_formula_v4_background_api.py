"""Contract tests for non-blocking Formula V4 API calculation."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api import baseline_builder


class _FakeFuture:
    def __init__(self, result):
        self._result = result
        self._done = False

    def done(self):
        return self._done

    def result(self, timeout=None):
        return self._result


class _FakeExecutor:
    def submit(self, function, payload):
        return _FakeFuture(function(payload))


class FormulaV4BackgroundApiTests(unittest.TestCase):
    def test_first_request_queues_and_returns_before_walk_forward_finishes(self):
        group_key = "test-formula-v4-background"
        identity = "test-revision-1"
        series_ids = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
        expected = {"ok": True, "mode": "shadow_only", "items": {}}
        payload = {
            "series_timestamps": {
                series_ids[0]: [120_000],
                series_ids[1]: [120_000],
            }
        }
        with baseline_builder._SHADOW_BACKGROUND_LOCK:
            baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)
        try:
            with patch.object(
                baseline_builder,
                "_shadow_background_identity",
                return_value=(group_key, identity, series_ids),
            ), patch.object(
                baseline_builder,
                "_shadow_initial_backfill_gate",
                return_value=None,
            ), patch.object(
                baseline_builder,
                "_shadow_curves_payload",
                return_value=expected,
            ), patch.object(
                baseline_builder,
                "_SHADOW_BACKGROUND_EXECUTOR",
                _FakeExecutor(),
            ):
                status, response = baseline_builder._shadow_curves_background(payload)
                self.assertEqual(status, 202)
                self.assertTrue(response["ok"])
                self.assertTrue(all(
                    item["status"] == "shadow_processing"
                    for item in response["items"].values()
                ))
                state = baseline_builder._SHADOW_BACKGROUND_JOBS[group_key]
                state["future"]._done = True
                status, response = baseline_builder._shadow_curves_background(payload)
                self.assertEqual(status, 200)
                self.assertIs(response, expected)
        finally:
            with baseline_builder._SHADOW_BACKGROUND_LOCK:
                baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)

    def test_incomplete_initial_backfill_blocks_expensive_shadow_job(self):
        group_key = "test-formula-v4-initial-backfill-gate"
        identity = "test-revision-incomplete"
        series_ids = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
        payload = {
            "series_timestamps": {
                series_ids[0]: [120_000],
                series_ids[1]: [120_000],
            }
        }
        waiting = {
            "ok": True,
            "mode": "shadow_only",
            "calculation_status": "waiting_for_initial_backfill",
            "items": {
                series_id: {
                    "status": "shadow_warmup",
                    "reason": "Initial Backfill is incomplete.",
                    "points": [],
                }
                for series_id in series_ids
            },
        }
        with baseline_builder._SHADOW_BACKGROUND_LOCK:
            baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)
        try:
            with patch.object(
                baseline_builder,
                "_shadow_background_identity",
                return_value=(group_key, identity, series_ids),
            ), patch.object(
                baseline_builder,
                "_shadow_initial_backfill_gate",
                return_value=waiting,
            ), patch.object(
                baseline_builder._SHADOW_BACKGROUND_EXECUTOR,
                "submit",
            ) as submit:
                status, response = baseline_builder._shadow_curves_background(payload)

            self.assertEqual(status, 200)
            self.assertEqual(response["calculation_status"], "waiting_for_initial_backfill")
            self.assertTrue(all(
                item["status"] == "shadow_warmup"
                for item in response["items"].values()
            ))
            submit.assert_not_called()
            self.assertNotIn(group_key, baseline_builder._SHADOW_BACKGROUND_JOBS)
        finally:
            with baseline_builder._SHADOW_BACKGROUND_LOCK:
                baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)

    def test_previous_revision_preview_cannot_be_ready_or_alert(self):
        completed = {
            "items": {
                "SHAD_RUBIKA_SESSIONS": {
                    "status": "shadow_ready",
                    "source": "collector_v4_sqlite",
                    "points": [{
                        "timestamp_ms": 120_000,
                        "expected": 100.0,
                        "status": "READY",
                        "anomaly_status": "WARNING",
                    }],
                }
            }
        }
        payload = {"series_timestamps": {"SHAD_RUBIKA_SESSIONS": [120_000]}}
        preview = baseline_builder._shadow_previous_revision_preview(
            completed, payload, ["SHAD_RUBIKA_SESSIONS"]
        )
        item = preview["items"]["SHAD_RUBIKA_SESSIONS"]
        self.assertEqual(item["status"], "shadow_processing")
        self.assertEqual(item["points"][0]["status"], "STALE_CACHE")
        self.assertEqual(item["points"][0]["anomaly_status"], "NO_ALERT")
        self.assertTrue(item["formula_v3"]["diagnostics"]["preview_not_ready"])


if __name__ == "__main__":
    unittest.main()
