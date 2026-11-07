from __future__ import annotations

import sys
import unittest
from pathlib import Path

WEB_ROOT = Path(__file__).resolve().parents[1] / "web-dashboard"
if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from dashboard_api.collector_services import (  # noqa: E402
    _series_age_thresholds,
    _series_freshness_state,
)


class CollectorStatusFreshnessTests(unittest.TestCase):
    def test_global_schedule_defaults_are_used_and_series_values_override(self) -> None:
        expected, warn, stale = _series_age_thresholds(
            {
                "expected_lag_seconds": 300,
                "retry_lag_tolerance_seconds": 90,
                "stale_slack_seconds": 120,
                "stale_error_slack_seconds": 300,
            },
            {
                "schedule": {"stale_slack_seconds": 240},
                "expected_lag_seconds": 360,
            },
            120,
        )
        self.assertEqual(expected, 360)
        self.assertEqual(warn, 600)
        self.assertEqual(stale, 660)

    def test_default_thresholds_match_series_schedule_defaults(self) -> None:
        self.assertEqual(_series_age_thresholds(None, None, 120), (300, 420, 600))

    def test_fresh_delayed_stale_future_and_never_seen_are_distinct(self) -> None:
        self.assertEqual(_series_freshness_state(None, 100, 200), "never_seen")
        self.assertEqual(_series_freshness_state(-1, 100, 200), "future")
        self.assertEqual(_series_freshness_state(100, 100, 200), "fresh")
        self.assertEqual(_series_freshness_state(101, 100, 200), "delayed")
        self.assertEqual(_series_freshness_state(200, 100, 200), "delayed")
        self.assertEqual(_series_freshness_state(201, 100, 200), "stale")

    def test_invalid_age_is_unknown_not_fresh(self) -> None:
        self.assertEqual(_series_freshness_state(float("nan"), 100, 200), "unknown")
        self.assertEqual(_series_freshness_state("invalid", 100, 200), "unknown")


if __name__ == "__main__":
    unittest.main()
