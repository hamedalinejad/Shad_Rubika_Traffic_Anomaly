"""Regression coverage for raw History collection and Baseline publication safety.

Run with:
    python -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from history_collector.config import CollectorConfig
from history_collector.query_loader import PanelQueryFile
from history_collector.runner import _epochs_from_bounds, collect_panel
from history_collector.storage import (
    StorageError,
    file_sha256,
    make_output_paths,
    write_csv,
    write_metadata,
)
from src.baseline import BaselineBuilder
from src.baseline_creator import (
    _load_creator_settings,
    _resolve_collected_panel_artifact,
)
from src.panel_context import PanelContext
from src.prepare_historical import HistoricalDataPreparer


class RawCollectorImmutableReuseTests(unittest.TestCase):
    def _artifact(self, root: Path):
        start = datetime(2026, 7, 5, 0, 1, tzinfo=timezone.utc)
        end = datetime(2026, 7, 5, 0, 5, tzinfo=timezone.utc)
        query = {
            "refId": "A",
            "rawSql": "SELECT clock*1000, value FROM zabbix.history_uint",
        }
        panel_content = json.dumps({"queries": [query]}, sort_keys=True)
        panel_path = root / "panel.json"
        panel_path.write_text(panel_content, encoding="utf-8")
        panel_sha = hashlib.sha256(panel_content.encode("utf-8")).hexdigest()
        panel = PanelQueryFile(
            path=panel_path,
            definition={"queries": [query]},
            sha256=panel_sha,
        )
        cfg = CollectorConfig(
            raw={
                "output": {"overwrite_existing": False, "write_metadata": True},
                "range": {"end_inclusive": True},
                "grafana": {"base_url": "http://grafana.invalid"},
            },
            timezone=timezone.utc,
            timezone_name="UTC",
            start=start,
            end=end,
            query_dir=root,
            output_dir=root,
            panel_files=("panel.json",),
        )
        body = {"queries": [query]}
        epochs = _epochs_from_bounds(start, end, True)
        csv_path, metadata_path = make_output_paths(root, panel.name, start, end)
        rows = [
            {"timestamp_ms": 1_783_197_660_000, "value": "100", "series_name": "value"},
            {"timestamp_ms": 1_783_197_780_000, "value": "125", "series_name": "value"},
        ]
        content_sha = write_csv(csv_path, rows, timezone_obj=timezone.utc)
        sql_hashes = [
            hashlib.sha256(query["rawSql"].encode("utf-8")).hexdigest()
        ]
        metadata = {
            "schema_version": 1,
            "panel_file": panel.name,
            "panel_sha256": panel_sha,
            "panel_context": {"series_id": "TEST_SERIES"},
            "range": {
                "start_local": start.isoformat(),
                "end_local": end.isoformat(),
                "end_inclusive": True,
                "timezone": "UTC",
                "label": "configured",
            },
            "row_count": len(rows),
            "invalid_pairs_skipped": 0,
            "request_sql_sha256": sql_hashes,
            "csv_file": csv_path.name,
            "content_sha256": content_sha,
            "immutable": True,
        }
        write_metadata(metadata_path, metadata)
        return panel, cfg, body, epochs, csv_path, metadata_path

    def test_reuses_only_when_hash_query_and_range_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            panel, cfg, body, epochs, _csv, _meta = self._artifact(Path(tmp))
            result = collect_panel(
                panel,
                body,
                cfg,
                client=None,
                epochs=epochs,
                panel_info={"series_id": "TEST_SERIES"},
            )
            self.assertEqual(result["status"], "downloaded")
            self.assertTrue(result["reused_existing_file"])
            self.assertEqual(result["rows"], 2)

    def test_rejects_csv_when_query_definition_changed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            panel, cfg, body, epochs, _csv, _meta = self._artifact(Path(tmp))
            changed_body = {
                "queries": [{
                    **body["queries"][0],
                    "rawSql": body["queries"][0]["rawSql"] + " AND itemid=7",
                }]
            }
            with self.assertRaisesRegex(StorageError, "does not match"):
                collect_panel(
                    panel,
                    changed_body,
                    cfg,
                    client=None,
                    epochs=epochs,
                    panel_info={"series_id": "TEST_SERIES"},
                )

    def test_rejects_csv_without_sidecar_after_possible_interrupted_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            panel, cfg, body, epochs, _csv, metadata_path = self._artifact(Path(tmp))
            metadata_path.unlink()
            with self.assertRaisesRegex(StorageError, "sidecar is missing"):
                collect_panel(
                    panel,
                    body,
                    cfg,
                    client=None,
                    epochs=epochs,
                    panel_info={"series_id": "TEST_SERIES"},
                )


class BaselineCreatorArtifactTests(unittest.TestCase):
    def test_uses_actual_collector_path_and_verifies_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            panel_root = root / "DCN"
            panel_root.mkdir()
            csv_path = panel_root / "query__20260101__20261101.csv"
            csv_path.write_text("timestamp_ms,value\n1,2\n", encoding="utf-8")
            content_hash = file_sha256(csv_path)
            metadata_path = csv_path.with_name(csv_path.stem + ".metadata.json")
            metadata = {
                "panel_file": "query.json",
                "panel_sha256": "a" * 64,
                "panel_context": {"series_id": "DCN_TEST"},
                "range": {
                    "start_local": "2026-01-01T00:00:00+03:30",
                    "end_local": "2026-11-01T00:00:00+03:30",
                    "timezone": "Asia/Tehran",
                },
                "row_count": 1,
                "request_sql_sha256": ["b" * 64],
                "content_sha256": content_hash,
                "immutable": True,
            }
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            record = {
                "panel_file": "query.json",
                "status": "downloaded",
                "panel_file_sha256": "a" * 64,
                "content_sha256": content_hash,
                "rows": 1,
                "csv": str(csv_path),
                "metadata_file": str(metadata_path),
            }
            spec = {
                "query_file": "query.json",
                "series_id": "DCN_TEST",
                "panel_folder": "DCN",
            }
            actual_csv, actual_meta, actual = _resolve_collected_panel_artifact(
                spec, record, root
            )
            self.assertEqual(actual_csv, csv_path)
            self.assertEqual(actual_meta, metadata_path)
            self.assertEqual(actual["row_count"], 1)

    def test_rejects_artifact_from_another_panel_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            other = root / "OTHER"
            other.mkdir()
            csv_path = other / "stale.csv"
            csv_path.write_text("x", encoding="utf-8")
            record = {"status": "downloaded", "csv": str(csv_path)}
            spec = {
                "query_file": "query.json",
                "series_id": "DCN_TEST",
                "panel_folder": "DCN",
            }
            with self.assertRaisesRegex(RuntimeError, "escapes"):
                _resolve_collected_panel_artifact(spec, record, root)


class HistoricalProvenanceTests(unittest.TestCase):
    def test_large_integer_counter_conflicts_are_not_rounded_by_csv_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context = PanelContext(
                panel_key="TEST_PANEL",
                series_id="TEST_SERIES",
                raw_dir=root / "raw",
                historical_dir=root / "historical",
                baseline_dir=root / "baseline",
                reports_dir=root / "reports",
            )
            context.raw_dir.mkdir(parents=True)
            timestamp = int(
                datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc).timestamp() * 1000
            )
            value_a = 9_007_199_254_740_992
            value_b = 9_007_199_254_740_993
            file_a = context.raw_dir / "a.csv"
            file_b = context.raw_dir / "b.csv"
            file_a.write_text(
                f"timestamp_ms,value\\n{timestamp},{value_a}\\n", encoding="utf-8"
            )
            file_b.write_text(
                f"timestamp_ms,value\\n{timestamp},{value_b}\\n", encoding="utf-8"
            )

            preparer = HistoricalDataPreparer(panel=context)
            result = preparer.stage1_load_and_clean([file_a, file_b])
            self.assertEqual(len(result), 1)
            self.assertEqual(result.iloc[0]["point_source"], "conflict")
            self.assertEqual(
                preparer.conflicts[0]["values"], [value_a, value_b]
            )
            self.assertEqual(preparer.conflicts[0]["kept_value"], value_a)

    def test_conflict_marker_survives_prepare_grid_fill_and_baseline_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            context = PanelContext(
                panel_key="TEST_PANEL",
                series_id="TEST_SERIES",
                raw_dir=root / "raw",
                historical_dir=root / "historical",
                baseline_dir=root / "baseline",
                reports_dir=root / "reports",
            )
            context.raw_dir.mkdir(parents=True)
            first_ts = int(
                datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc).timestamp() * 1000
            )
            file_a = context.raw_dir / "a.csv"
            file_b = context.raw_dir / "b.csv"
            file_a.write_text(
                f"timestamp_ms,value\n{first_ts},100\n{first_ts + 120000},200\n",
                encoding="utf-8",
            )
            file_b.write_text(
                f"timestamp_ms,value\n{first_ts},101\n{first_ts + 240000},300\n",
                encoding="utf-8",
            )

            preparer = HistoricalDataPreparer(panel=context)
            preparer.run_full_pipeline(
                input_files=[file_a, file_b],
                start_date="2026-01-01",
                end_date=None,
                interactive_range=False,
            )
            self.assertEqual(preparer.conflicts[0]["kept_value"], 100.0)

            after_first_save = pd.read_parquet(context.historical_parquet())
            self.assertIn("point_source", after_first_save.columns)
            self.assertIn("conflict", set(after_first_save["point_source"]))

            preparer.fix_time_anomalies()
            after_grid_fix = pd.read_parquet(context.historical_parquet())
            self.assertIn("conflict", set(after_grid_fix["point_source"]))

            preparer.fill_gaps(method="linear", max_missing_points=2)
            after_fill = pd.read_parquet(context.historical_parquet())
            self.assertIn("conflict", set(after_fill["point_source"]))

            builder = BaselineBuilder(
                panel=context,
                window_days=None,
                min_samples=1,
            )
            builder.load_historical()
            self.assertEqual(builder.meta["rows_excluded_conflict"], 1)
            self.assertEqual(builder.meta["rows_after_source_filter"], len(after_fill) - 1)


class BaselineCreatorSettingsTests(unittest.TestCase):
    def test_rejects_boolean_window_instead_of_coercing_it_to_one_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "baseline.json").write_text(
                json.dumps({"window": {"min_days": 7}}), encoding="utf-8"
            )
            (root / "baseline_creator.json").write_text(
                json.dumps({"baseline_window_days": True}), encoding="utf-8"
            )
            with patch("src.baseline_creator.CONFIG_DIR", root):
                with self.assertRaisesRegex(RuntimeError, "must be an integer"):
                    _load_creator_settings()

    def test_rejects_malformed_start_date_instead_of_silently_defaulting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "baseline.json").write_text(
                json.dumps({"window": {"min_days": 7}}), encoding="utf-8"
            )
            (root / "baseline_creator.json").write_text(
                json.dumps({"start_date": "2026-99-99"}), encoding="utf-8"
            )
            with patch("src.baseline_creator.CONFIG_DIR", root):
                with self.assertRaisesRegex(RuntimeError, "YYYY-MM-DD"):
                    _load_creator_settings()


if __name__ == "__main__":
    unittest.main()
