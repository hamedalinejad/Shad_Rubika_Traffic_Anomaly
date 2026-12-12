"""Schema 3 artifacts use S95, not the legacy Z-score column."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web-dashboard"
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.baseline_builder import (
    BaselineStudioError,
    _preview_payload,
    _read_shadow_artifact_tail,
)


class FormulaV4Schema3ArtifactTests(unittest.TestCase):
    def _write_csv(self, path: Path, *, include_z: bool = False) -> None:
        fields = [
            "timestamp_ms", "value_raw", "expected",
            "lower_50", "upper_50", "lower_80", "upper_80",
            "lower_95", "upper_95", "s95", "status",
        ]
        if include_z:
            fields.append("z")
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            row = {
                "timestamp_ms": 1_000,
                "value_raw": 110.0,
                "expected": 100.0,
                "lower_50": 95.0,
                "upper_50": 105.0,
                "lower_80": 90.0,
                "upper_80": 110.0,
                "lower_95": 85.0,
                "upper_95": 115.0,
                "s95": 1.25,
                "status": "READY",
            }
            if include_z:
                row["z"] = 2.0
            writer.writerow(row)

    def test_schema3_shadow_reader_accepts_s95_without_z(self):
        with tempfile.TemporaryDirectory() as temporary:
            artifact = Path(temporary) / "schema3.csv"
            self._write_csv(artifact)
            rows = _read_shadow_artifact_tail(
                artifact,
                expected_is_log1p=False,
                artifact_schema_version=3,
            )
        point = rows[1_000]
        self.assertEqual(point["s95"], 1.25)
        self.assertIsNone(point["z"])
        self.assertEqual(point["lower_95"], 85.0)
        self.assertEqual(point["upper_95"], 115.0)

    def test_schema3_baseline_studio_preview_accepts_s95_without_z(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            run_dir = root / "run"
            run_dir.mkdir()
            artifact = root / "schema3.csv"
            self._write_csv(artifact)
            manifest = {
                "panels": [{
                    "panel_folder": "shad_traffic",
                    "status": "COMPLETED",
                    "baseline_file": str(artifact),
                    "baseline_rows": 1,
                    "series_id": "SHAD_RUBIKA_TRAFFIC",
                    "formula_v3": {"artifact_schema_version": 3},
                }]
            }
            (run_dir / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            with patch(
                "dashboard_api.baseline_builder._resolve_formula_artifact",
                return_value=artifact,
            ):
                result = _preview_payload(run_dir, "shad_traffic")
        self.assertEqual(result["rows"][0]["s95"], 1.25)
        self.assertEqual(result["rows"][0]["lower_95"], 85.0)
        self.assertNotIn("z", result["rows"][0])

    def test_legacy_schema2_still_requires_z_and_cache_is_schema_aware(self):
        with tempfile.TemporaryDirectory() as temporary:
            artifact = Path(temporary) / "schema3.csv"
            self._write_csv(artifact, include_z=False)
            # First read succeeds under schema 3. A cached schema-3 parse must
            # not bypass schema-2 validation for the same path and file bytes.
            _read_shadow_artifact_tail(
                artifact, expected_is_log1p=False, artifact_schema_version=3
            )
            with self.assertRaisesRegex(BaselineStudioError, "declared chart schema"):
                _read_shadow_artifact_tail(
                    artifact,
                    expected_is_log1p=False,
                    artifact_schema_version=2,
                )


if __name__ == "__main__":
    unittest.main()
