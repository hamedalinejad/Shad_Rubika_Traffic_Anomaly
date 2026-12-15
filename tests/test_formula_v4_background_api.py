"""Contract tests for non-blocking Formula V4 API calculation."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = PROJECT_ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api import baseline_builder
from dashboard_api import web_dashboard_live_formula_v3 as live_formula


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
    def test_live_formula_uses_project_shared_cross_process_lock(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = {
                "SHAD_RUBIKA_SESSIONS": {
                    "graph_id": "shad_rubika_sessions",
                    "series_id": "SHAD_RUBIKA_SESSIONS",
                }
            }
            lock = live_formula._formula_v4_live_process_lock(root, registry)
            with lock:
                lock_path = (
                    root / "data" / "graphs" / ".locks"
                    / "shad_rubika_sessions.formula-live.lock"
                )
                self.assertTrue(lock_path.is_file())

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
        series_ids = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
        group_key = hashlib.sha256("|".join(sorted(series_ids)).encode("utf-8")).hexdigest()
        identity = "a" * 64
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
            baseline_builder._SHADOW_WAITING_JOBS.pop(group_key, None)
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
            self.assertEqual(response["calculation_id"], identity)
            self.assertTrue(all(
                item["status"] == "shadow_warmup"
                for item in response["items"].values()
            ))
            submit.assert_not_called()
            self.assertNotIn(group_key, baseline_builder._SHADOW_BACKGROUND_JOBS)
            self.assertIn(group_key, baseline_builder._SHADOW_WAITING_JOBS)
        finally:
            with baseline_builder._SHADOW_BACKGROUND_LOCK:
                baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)
                baseline_builder._SHADOW_WAITING_JOBS.pop(group_key, None)

    def test_waiting_job_rechecks_readiness_and_starts_automatically(self):
        series_ids = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
        group_key = hashlib.sha256("|".join(sorted(series_ids)).encode("utf-8")).hexdigest()
        identity = "b" * 64
        payload = {
            "series_timestamps": {
                series_ids[0]: [120_000, 240_000],
                series_ids[1]: [120_000, 240_000],
            }
        }
        waiting = {
            "ok": True,
            "mode": "shadow_only",
            "items": {
                series_id: {
                    "status": "shadow_warmup",
                    "source": "collector_v4_initial_backfill_gate",
                    "reason": "Coverage is below 98%.",
                    "points": [],
                }
                for series_id in series_ids
            },
        }
        completed = {
            "ok": True,
            "mode": "shadow_only",
            "items": {
                series_id: {"status": "shadow_ready", "points": []}
                for series_id in series_ids
            },
        }
        with baseline_builder._SHADOW_BACKGROUND_LOCK:
            baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)
            baseline_builder._SHADOW_WAITING_JOBS.pop(group_key, None)
        try:
            with patch.object(
                baseline_builder,
                "_shadow_background_identity",
                return_value=(group_key, identity, series_ids),
            ), patch.object(
                baseline_builder,
                "_shadow_initial_backfill_gate",
                side_effect=[waiting, None],
            ), patch.object(
                baseline_builder,
                "_shadow_curves_payload",
                return_value=completed,
            ), patch.object(
                baseline_builder,
                "_SHADOW_BACKGROUND_EXECUTOR",
                _FakeExecutor(),
            ), patch.object(
                baseline_builder,
                "_SHADOW_READINESS_RECHECK_SECONDS",
                0.0,
            ):
                status, response = baseline_builder._shadow_curves_background(payload)
                self.assertEqual(status, 200)
                self.assertEqual(response["calculation_status"], "waiting_for_initial_backfill")
                self.assertEqual(response["calculation_id"], identity)

                status = baseline_builder._shadow_curves_background_status(
                    series_ids, identity
                )
                self.assertEqual(status["calculation_status"], "shadow_processing")
                self.assertIn(group_key, baseline_builder._SHADOW_BACKGROUND_JOBS)
                self.assertNotIn(group_key, baseline_builder._SHADOW_WAITING_JOBS)

                future = baseline_builder._SHADOW_BACKGROUND_JOBS[group_key]["future"]
                future._done = True
                status = baseline_builder._shadow_curves_background_status(
                    series_ids, identity
                )
                self.assertEqual(status["calculation_status"], "completed")
                self.assertTrue(all(
                    item["status"] == "shadow_ready"
                    for item in status["items"].values()
                ))
        finally:
            with baseline_builder._SHADOW_BACKGROUND_LOCK:
                baseline_builder._SHADOW_BACKGROUND_JOBS.pop(group_key, None)
                baseline_builder._SHADOW_WAITING_JOBS.pop(group_key, None)

    def test_stale_waiting_worker_is_closed_after_process_disappears(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "2026-12-13" / "test-run"
            run_dir.mkdir(parents=True)
            manifest = {
                "run_id": "test-run",
                "status": "waiting_for_initial_backfill",
                "stage": "waiting_for_initial_backfill",
            }
            (run_dir / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            (run_dir / "worker_identity.json").write_text(
                json.dumps({"pid": 12345, "launch_observed_at_utc": "2026-12-13T00:00:00Z"}),
                encoding="utf-8",
            )
            result = {
                "manifest": manifest,
                "run_dir": run_dir,
            }
            with patch.object(
                baseline_builder, "_iter_runs", return_value=[run_dir]
            ), patch.object(
                baseline_builder, "_read_run", return_value=result
            ), patch.object(
                baseline_builder, "_pid_alive", return_value=False
            ):
                active = baseline_builder._active_run(Path(temp))

            self.assertIsNone(active)
            saved = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "failed")
            self.assertEqual(saved["stage"], "worker_lost_while_waiting")
            self.assertIn("Start a new Baseline run", saved["fatal_error"])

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
