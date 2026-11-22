"""Regression tests for the versioned Baseline publication contract."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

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

    def test_insufficient_status_above_threshold_is_rejected(self) -> None:
        result = self.publish(self.frame(status="INSUFFICIENT"), "bad_insufficient_count")
        self.assertFalse(result["published"])
        self.assertIn(
            "status is inconsistent",
            " ".join(result.get("validation", {}).get("errors", [])),
        )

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

    def test_absent_pointer_keeps_legacy_compatibility(self) -> None:
        panel = self.root / "legacy-panel"
        panel.mkdir(parents=True)
        (panel / "baseline_current.parquet").write_bytes(b"legacy")
        result = resolve_active_artifact(self.root, "legacy-panel")
        self.assertTrue(result["ok"])
        self.assertTrue(result["legacy"])


if __name__ == "__main__":
    unittest.main()
