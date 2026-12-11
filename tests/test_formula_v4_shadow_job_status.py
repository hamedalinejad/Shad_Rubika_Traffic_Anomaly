"""Status-only polling tests for the Formula V4 dashboard worker."""
from __future__ import annotations

import hashlib
import sys
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web-dashboard"))

from dashboard_api import baseline_builder


class FormulaV4ShadowJobStatusTests(unittest.TestCase):
    SERIES_IDS = ["SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"]
    CALCULATION_ID = "a" * 64

    def _group_key(self) -> str:
        return hashlib.sha256("|".join(sorted(self.SERIES_IDS)).encode("utf-8")).hexdigest()

    def _state(self, future: Future, calculation_id: str | None = None) -> dict:
        return {
            "identity": calculation_id or self.CALCULATION_ID,
            "future": future,
            "last_completed_result": None,
            "started_at_monotonic": 0.0,
        }

    def test_processing_status_does_not_need_a_timestamp_payload(self):
        future = Future()
        state = self._state(future)
        with patch.dict(
            baseline_builder._SHADOW_BACKGROUND_JOBS,
            {self._group_key(): state},
            clear=True,
        ):
            result = baseline_builder._shadow_curves_background_status(
                self.SERIES_IDS, self.CALCULATION_ID
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["calculation_status"], "shadow_processing")
        self.assertEqual(result["calculation_id"], self.CALCULATION_ID)
        self.assertEqual(
            set(result["items"]),
            set(self.SERIES_IDS),
        )

    def test_completed_status_returns_the_cached_job_result(self):
        future = Future()
        completed = {
            "mode": "live_formula_v3",
            "items": {
                "SHAD_RUBIKA_SESSIONS": {"status": "shadow_ready", "points": []},
                "SHAD_RUBIKA_TRAFFIC": {"status": "shadow_ready", "points": []},
            },
        }
        future.set_result(completed)
        state = self._state(future)
        with patch.dict(
            baseline_builder._SHADOW_BACKGROUND_JOBS,
            {self._group_key(): state},
            clear=True,
        ):
            result = baseline_builder._shadow_curves_background_status(
                self.SERIES_IDS, self.CALCULATION_ID
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["calculation_status"], "completed")
        self.assertEqual(result["items"], completed["items"])
        self.assertIs(state["last_completed_result"], completed)

    def test_old_calculation_id_is_reported_as_superseded(self):
        future = Future()
        state = self._state(future, calculation_id="b" * 64)
        with patch.dict(
            baseline_builder._SHADOW_BACKGROUND_JOBS,
            {self._group_key(): state},
            clear=True,
        ):
            result = baseline_builder._shadow_curves_background_status(
                self.SERIES_IDS, self.CALCULATION_ID
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["calculation_status"], "superseded")
        self.assertEqual(result["current_calculation_id"], "b" * 64)


if __name__ == "__main__":
    unittest.main()
