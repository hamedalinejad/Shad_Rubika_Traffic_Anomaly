"""Regression tests for Baseline v3 temporal and statistical contracts."""

from __future__ import annotations

import unittest

import pandas as pd

from core.features import IRAN
from src.baseline_model import build_weighted_seasonal_baseline


def _history(days: int) -> pd.DataFrame:
    first = pd.Timestamp("2026-01-03 00:01:00", tz=IRAN)
    rows = []
    for day in range(days):
        local = first + pd.Timedelta(days=day)
        weekday_index = (int(local.dayofweek) + 2) % 7
        rows.append({
            "series_id": "TEST_SERIES",
            "baseline_slot_timestamp_ms": int(local.tz_convert("UTC").value // 1_000_000),
            "weekday_index": weekday_index,
            "slot_index": 0,
            # Deliberately different weekday levels expose daily/weekly leakage.
            "value": float(100 + weekday_index * 100),
        })
    return pd.DataFrame(rows)


def _config(seasonality: str, *, daily_cycles: int = 14, weekly_cycles: int = 3) -> dict:
    return {
        "seasonality": seasonality,
        "daily_cycles": daily_cycles,
        "weekly_cycles": weekly_cycles,
        "window_radius_minutes": 0,
        "recency_lambda": 0.25,
        "sigma_floor": 0.02,
        "display_band_sigma": 3.0,
        "transform": "identity",
    }


class BaselineV3TemporalContractTests(unittest.TestCase):
    def test_daily_model_is_shared_by_time_of_day_not_shifted_by_weekday(self) -> None:
        frame = _history(21)
        result, metadata = build_weighted_seasonal_baseline(
            frame,
            config=_config("daily"),
            min_samples_ready=3,
        )
        slot_rows = result.loc[result["slot_index"] == 0].sort_values("weekday_index")
        self.assertEqual(len(slot_rows), 7)
        self.assertEqual(slot_rows["weekday_index"].tolist(), list(range(7)))
        self.assertTrue((slot_rows["status"] == "READY").all())
        self.assertEqual(slot_rows["cycle_count"].nunique(), 1)
        self.assertEqual(slot_rows["median"].nunique(), 1)
        self.assertEqual(metadata["algorithm"], "weighted_seasonal_median_mad_v3")
        self.assertEqual(
            metadata["weekday_policy"],
            "shared_intraday_curve_repeated_across_weekdays",
        )

    def test_weekly_model_keeps_each_weekday_separate(self) -> None:
        frame = _history(21)
        result, metadata = build_weighted_seasonal_baseline(
            frame,
            config=_config("weekly"),
            min_samples_ready=3,
        )
        slot_rows = result.loc[result["slot_index"] == 0].sort_values("weekday_index")
        self.assertEqual(len(slot_rows), 7)
        self.assertTrue((slot_rows["status"] == "READY").all())
        self.assertEqual(
            slot_rows["median"].tolist(),
            [float(100 + weekday * 100) for weekday in range(7)],
        )
        self.assertEqual(slot_rows["cycle_count"].tolist(), [3] * 7)
        self.assertEqual(
            metadata["weekday_policy"],
            "weekday_specific_weekly_recurrence",
        )

    def test_model_rejects_timestamps_outside_the_iran_two_minute_grid(self) -> None:
        frame = _history(21)
        frame.loc[0, "baseline_slot_timestamp_ms"] += 30_000
        with self.assertRaisesRegex(ValueError, "Iran 2-minute"):
            build_weighted_seasonal_baseline(
                frame,
                config=_config("daily"),
                min_samples_ready=3,
            )

    def test_model_rejects_stale_weekday_or_slot_assignments(self) -> None:
        frame = _history(21)
        frame.loc[0, "weekday_index"] = (int(frame.loc[0, "weekday_index"]) + 1) % 7
        with self.assertRaisesRegex(ValueError, "do not match"):
            build_weighted_seasonal_baseline(
                frame,
                config=_config("daily"),
                min_samples_ready=3,
            )

    def test_model_rejects_non_integral_cycle_settings(self) -> None:
        frame = _history(21)
        config = _config("daily")
        config["daily_cycles"] = 3.5
        with self.assertRaisesRegex(ValueError, "daily_cycles"):
            build_weighted_seasonal_baseline(
                frame,
                config=config,
                min_samples_ready=3,
            )


if __name__ == "__main__":
    unittest.main()
