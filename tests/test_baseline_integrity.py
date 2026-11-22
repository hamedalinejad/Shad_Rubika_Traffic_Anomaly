"""Regression tests for the versioned Baseline publication contract."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from core.features import features_from_timestamp_ms
from src.baseline import _group_stats
from src.utils import TIMEZONE_IRAN

from core.baseline_contract import build_manifest_identity, build_manifest_quality
from core.baseline_versions import (
    publish_version_from_dataframe,
    resolve_active_artifact,
    validate_version,
)


class BaselinePublicationContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    @staticmethod
    def frame(**overrides) -> pd.DataFrame:
        row = {
            "series_id": "TEST_SERIES",
            "weekday_index": 0,
            "slot_index": 0,
            "count": 3,
            "median": 100.0,
            "mad": 2.0,
            "p10": 95.0,
            "p90": 105.0,
            "status": "READY",
        }
        row.update(overrides)
        return pd.DataFrame([row])

    def publish(self, frame: pd.DataFrame, baseline_id: str):
        ready = int((frame["status"].astype(str).str.upper() == "READY").sum())
        manifest = {
            **build_manifest_identity(
                baseline_id=baseline_id,
                series_id="TEST_SERIES",
                min_samples_ready=3,
                pipeline_mode="test",
            ),
            **build_manifest_quality(
                ready_slots=ready,
                total_slots=len(frame),
                rows_in_window=int(pd.to_numeric(frame["count"]).sum()),
            ),
        }
        return publish_version_from_dataframe(
            root=self.root,
            panel_folder="test-panel",
            baseline_id=baseline_id,
            frame=frame,
            manifest=manifest,
            activate_after=False,
            expected_series_id="TEST_SERIES",
            export_current_mirror=False,
        )

    def test_group_statistics_use_median_mad_and_linear_percentiles(self) -> None:
        stats = _group_stats(pd.Series([10.0, 20.0, 30.0, 40.0]).to_numpy(), 3)
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["median"], 25.0)
        self.assertEqual(stats["mad"], 10.0)
        self.assertAlmostEqual(stats["p10"], 13.0)
        self.assertAlmostEqual(stats["p90"], 37.0)
        self.assertEqual(stats["status"], "READY")

    def test_group_readiness_requires_the_configured_sample_count(self) -> None:
        stats = _group_stats(pd.Series([10.0, 20.0]).to_numpy(), 3)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["status"], "INSUFFICIENT")

    def test_core_slot_mapping_uses_tehran_historical_dst_rules(self) -> None:
        # Iran used UTC+04:30 during April 2022, but UTC+03:30 from 2023.
        # A fixed-offset fallback on Windows shifts historical weekday/slot keys.
        before_abolition = int(
            datetime(2022, 4, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000
        )
        after_abolition = int(
            datetime(2023, 4, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000
        )
        self.assertEqual(
            features_from_timestamp_ms(before_abolition)["datetime_iran"],
            "2022-04-01 04:35:00",
        )
        self.assertEqual(
            features_from_timestamp_ms(after_abolition)["datetime_iran"],
            "2023-04-01 03:35:00",
        )
        self.assertEqual(
            datetime.fromtimestamp(before_abolition // 1000, tz=TIMEZONE_IRAN).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "2022-04-01 04:35:00",
        )

    def test_valid_version_passes_publication_validation(self) -> None:
        result = self.publish(self.frame(), "valid_001")
        self.assertTrue(result["published"], result)
        report = validate_version(
            self.root, "test-panel", "valid_001", expected_series_id="TEST_SERIES"
        )
        self.assertTrue(report["ok"], report.get("errors"))

    def test_out_of_range_weekday_is_rejected(self) -> None:
        result = self.publish(self.frame(weekday_index=7), "bad_weekday")
        self.assertFalse(result["published"])
        self.assertIn(
            "weekday_index",
            " ".join(result.get("validation", {}).get("errors", [])),
        )

    def test_out_of_range_slot_is_rejected(self) -> None:
        result = self.publish(self.frame(slot_index=720), "bad_slot")
        self.assertFalse(result["published"])
        self.assertIn(
            "slot_index",
            " ".join(result.get("validation", {}).get("errors", [])),
        )

    def test_ready_status_below_threshold_is_rejected(self) -> None:
        result = self.publish(self.frame(count=2), "bad_ready_count")
        self.assertFalse(result["published"])
        self.assertIn(
            "status is inconsistent",
            " ".join(result.get("validation", {}).get("errors", [])),
        )

    def test_insufficient_status_above_threshold_is_conservatively_allowed(self) -> None:
        result = self.publish(self.frame(status="INSUFFICIENT"), "conservative_insufficient")
        self.assertTrue(result["published"], result)
        report = validate_version(
            self.root, "test-panel", "conservative_insufficient",
            expected_series_id="TEST_SERIES",
        )
        self.assertTrue(report["ok"], report.get("errors"))

    def test_quantile_order_is_enforced_before_activation(self) -> None:
        result = self.publish(self.frame(p10=106.0), "bad_quantiles")
        self.assertFalse(result["published"])
        self.assertIn(
            "quantiles are not ordered",
            " ".join(result.get("validation", {}).get("errors", [])),
        )

    def test_present_but_invalid_pointer_never_falls_back_to_legacy_mirror(self) -> None:
        panel = self.root / "test-panel"
        panel.mkdir(parents=True)
        (panel / "baseline_current.parquet").write_bytes(b"legacy mirror must not be read")
        (panel / "active.json").write_text("{}\n", encoding="utf-8")
        result = resolve_active_artifact(
            self.root, "test-panel", expected_series_id="TEST_SERIES"
        )
        self.assertFalse(result["ok"])
        self.assertFalse(result.get("legacy", False))
        self.assertIn("active Baseline pointer", " ".join(result.get("errors", [])))

    def test_missing_pointer_with_versioned_artifacts_never_uses_legacy_mirror(self) -> None:
        panel = self.root / "versioned-panel"
        (panel / "versions" / "baseline_001").mkdir(parents=True)
        (panel / "baseline_current.parquet").write_bytes(b"stale compatibility mirror")
        result = resolve_active_artifact(self.root, "versioned-panel")
        self.assertFalse(result["ok"])
        self.assertFalse(result.get("legacy", False))
        self.assertIn("refusing legacy mirror fallback", " ".join(result.get("errors", [])))

    def test_absent_pointer_keeps_legacy_compatibility(self) -> None:
        panel = self.root / "legacy-panel"
        panel.mkdir(parents=True)
        (panel / "baseline_current.parquet").write_bytes(b"legacy")
        result = resolve_active_artifact(self.root, "legacy-panel")
        self.assertTrue(result["ok"])
        self.assertTrue(result["legacy"])


if __name__ == "__main__":
    unittest.main()
