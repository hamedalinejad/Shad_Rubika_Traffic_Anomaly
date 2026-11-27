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
from core.baseline_store import BaselineStore
from core.baseline_versions import (
    publish_version_from_dataframe,
    read_active,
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

    def publish(
        self,
        frame: pd.DataFrame,
        baseline_id: str,
        *,
        activate_after: bool = False,
        manifest_overrides: dict | None = None,
    ):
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
        if manifest_overrides:
            manifest.update(manifest_overrides)
        return publish_version_from_dataframe(
            root=self.root,
            panel_folder="test-panel",
            baseline_id=baseline_id,
            frame=frame,
            manifest=manifest,
            activate_after=activate_after,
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

    def test_core_slot_mapping_uses_fixed_tehran_offset_for_post_2023_data(self) -> None:
        # History data starts after 2023; Iran uses UTC+03:30 throughout this range.
        source_epoch = int(
            datetime(2023, 4, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000
        )
        expected_local = "2023-04-01 03:35:00"
        self.assertEqual(
            features_from_timestamp_ms(source_epoch)["datetime_iran"],
            expected_local,
        )
        self.assertEqual(
            datetime.fromtimestamp(
                source_epoch // 1000, tz=TIMEZONE_IRAN
            ).strftime("%Y-%m-%d %H:%M:%S"),
            expected_local,
        )

    def test_core_loads_and_hot_reloads_the_active_baseline(self) -> None:
        first = self.publish(self.frame(), "core_v001", activate_after=True)
        self.assertTrue(first["published"], first)
        self.assertTrue(first["activated"], first)

        store = BaselineStore(
            root=str(self.root),
            auto_discover=False,
            panel_map={"TEST_SERIES": "test-panel"},
        )
        store.load()
        initial = store.lookup("TEST_SERIES", 0, 0)
        self.assertIsNotNone(initial)
        self.assertEqual(initial["median"], 100.0)
        self.assertEqual(initial["status"], "READY")
        initial_signature = store.active_signature()

        second = self.publish(
            self.frame(median=200.0, p10=190.0, p90=210.0),
            "core_v002",
            activate_after=True,
        )
        self.assertTrue(second["published"], second)
        self.assertTrue(second["activated"], second)
        changed, _ = store.reload_if_active_changed(initial_signature)
        self.assertTrue(changed)
        refreshed = store.lookup("TEST_SERIES", 0, 0)
        self.assertIsNotNone(refreshed)
        self.assertEqual(refreshed["median"], 200.0)
        self.assertEqual(
            store.manifest_for_series("TEST_SERIES")["baseline_id"],
            "core_v002",
        )

    def test_failed_publication_preserves_the_previous_active_pointer(self) -> None:
        first = self.publish(self.frame(), "last_good_v001", activate_after=True)
        self.assertTrue(first["activated"], first)
        before = read_active(self.root, "test-panel")
        failed = self.publish(
            self.frame(weekday_index=9),
            "invalid_candidate_v002",
            activate_after=True,
        )
        self.assertFalse(failed["published"])
        after = read_active(self.root, "test-panel")
        self.assertEqual(before["baseline_id"], after["baseline_id"])

    def _v2_frame(self, **overrides) -> pd.DataFrame:
        fields = {
            "cycle_count": 3,
            "period_samples": 720,
            "robust_sigma": 0.1,
            "sigma_noise": 0.05,
            "sigma": 0.2,
            "lower_bound": 90.0,
            "upper_bound": 110.0,
            "value_transform": "log1p",
            "seasonality": "daily",
        }
        fields.update(overrides)
        return self.frame(**fields)

    @staticmethod
    def _v2_manifest() -> dict:
        return {
            "builder_version": "baseline_builder_v2",
            "algorithm": "weighted_seasonal_median_mad_v2",
            "algorithm_version": 2,
        }

    def test_v2_artifact_passes_model_specific_publication_validation(self) -> None:
        result = self.publish(
            self._v2_frame(),
            "valid_v2_001",
            manifest_overrides=self._v2_manifest(),
        )
        self.assertTrue(result["published"], result)
        self.assertTrue(result["validation"]["ok"], result["validation"].get("errors"))

    def test_v2_ready_status_requires_enough_independent_cycles(self) -> None:
        result = self.publish(
            self._v2_frame(cycle_count=2),
            "insufficient_v2_cycles",
            manifest_overrides=self._v2_manifest(),
        )
        self.assertFalse(result["published"])
        self.assertIn(
            "independent cycle_count",
            " ".join(result.get("validation", {}).get("errors", [])),
        )

    def test_v2_missing_model_column_returns_schema_error_not_unreadable_error(self) -> None:
        frame = self._v2_frame().drop(columns=["seasonality"])
        result = self.publish(
            frame,
            "missing_v2_seasonality",
            manifest_overrides=self._v2_manifest(),
        )
        self.assertFalse(result["published"])
        errors = " ".join(result.get("validation", {}).get("errors", []))
        self.assertIn("Baseline v2 artifact missing columns", errors)
        self.assertNotIn("artifact unreadable", errors)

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
