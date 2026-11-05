"""Focused offline unit tests for the independent History Collector."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from history_collector.config import load_config
from history_collector.extract import ResponseExtractionError, extract_points
from history_collector.query_loader import (
    PanelQueryFile,
    QueryConfigurationError,
    build_historical_sql,
    build_request_body,
    discover_panel_files,
)
from history_collector.storage import write_csv
from history_collector.runner import _panel_output_directory, build_parser



class RunnerCliTests(unittest.TestCase):
    def test_default_cli_collects_all_valid_panels_after_duration_prompt(self) -> None:
        args = build_parser().parse_args(["--days", "90"])
        self.assertEqual(args.days, 90)
        self.assertFalse(args.confirm_panels)

    def test_per_panel_confirmation_is_an_explicit_opt_in(self) -> None:
        args = build_parser().parse_args(["--days", "30", "--confirm-panels"])
        self.assertTrue(args.confirm_panels)

    def test_configured_range_mode_does_not_require_duration_prompt(self) -> None:
        args = build_parser().parse_args(["--use-configured-range", "--yes"])
        self.assertTrue(args.use_configured_range)
        self.assertIsNone(args.days)



class PanelOutputDirectoryTests(unittest.TestCase):
    def test_panel_output_mapping_routes_into_named_subfolder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir) / "raw"
            definition = {"queries": [{
                "refId": "A",
                "datasource": {"uid": "demo"},
                "rawSql": "SELECT clock*1000, value FROM t",
            }]}
            panel = PanelQueryFile(
                Path(temporary_dir) / "shad_traffic_query.json",
                definition,
                "test",
            )
            cfg = type("Config", (), {
                "output_dir": root,
                "raw": {"output": {"panel_subdirectories": {
                    "shad_traffic_query.json": "shad_traffic"
                }}},
            })()
            self.assertEqual(
                _panel_output_directory(panel, cfg),
                root / "shad_traffic",
            )

    def test_panel_output_mapping_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            panel = PanelQueryFile(
                Path(temporary_dir) / "demo.json",
                {"queries": []},
                "test",
            )
            cfg = type("Config", (), {
                "output_dir": Path(temporary_dir) / "raw",
                "raw": {"output": {"panel_subdirectories": {
                    "demo.json": "../escape"
                }}},
            })()
            with self.assertRaises(Exception):
                _panel_output_directory(panel, cfg)



class HistoricalSqlTests(unittest.TestCase):
    def test_existing_where_is_parenthesized_and_limit_removed(self) -> None:
        sql = (
            "SELECT clock*1000 AS `clock*1000`, value AS traffic "
            "FROM zabbix.history_uint WHERE itemid = '771910' ORDER BY clock DESC LIMIT 30"
        )
        actual = build_historical_sql(sql, 1_783_197_070, 1_783_197_190)
        self.assertIn(
            "(itemid = '771910') AND (clock >= 1783197070 AND clock <= 1783197190)",
            actual,
        )
        self.assertNotIn("LIMIT", actual.upper())
        self.assertNotIn("ORDER BY", actual.upper())

    def test_existing_or_filter_cannot_bypass_date_bounds(self) -> None:
        sql = "SELECT clock*1000, value FROM zabbix.history_uint WHERE itemid = '1' OR itemid = '2'"
        actual = build_historical_sql(sql, 100, 200)
        self.assertIn(
            "WHERE (itemid = '1' OR itemid = '2') AND (clock >= 100 AND clock <= 200)",
            actual,
        )

    def test_missing_where_gets_date_bounds(self) -> None:
        sql = build_historical_sql("SELECT clock*1000, value FROM zabbix.history_uint", 100, 200)
        self.assertTrue(sql.endswith("WHERE clock >= 100 AND clock <= 200"))

    def test_non_select_multi_statement_and_file_write_queries_are_rejected(self) -> None:
        bad_queries = [
            "DELETE FROM zabbix.history_uint WHERE clock > 1",
            "SELECT clock, value FROM t; DROP TABLE t",
            "SELECT clock, value INTO OUTFILE '/tmp/out.csv' FROM t",
            "SELECT clock, value FROM t FOR UPDATE",
        ]
        for sql in bad_queries:
            with self.subTest(sql=sql):
                with self.assertRaises(QueryConfigurationError):
                    build_historical_sql(sql, 100, 200)

    def test_request_body_uses_configured_range_and_expands_datapoint_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "demo.json"
            definition = {
                "from": "now-15m",
                "to": "now",
                "queries": [{
                    "refId": "A",
                    "datasource": {"uid": "demo", "type": "mysql"},
                    "rawSql": "SELECT clock*1000, value FROM t WHERE itemid = 1 ORDER BY clock DESC LIMIT 30",
                    "maxDataPoints": 30,
                    "intervalMs": 120000,
                }],
            }
            path.write_text(json.dumps(definition), encoding="utf-8")
            panel = PanelQueryFile(
                path=path,
                definition=definition,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
            body = build_request_body(panel, 100000, 7200000, 100, 7200, 120, 10000)
            self.assertEqual(body["from"], "100000")
            self.assertEqual(body["to"], "7200000")
            self.assertGreater(body["queries"][0]["maxDataPoints"], 30)
            self.assertNotIn("LIMIT", body["queries"][0]["rawSql"].upper())


class GrafanaResponseTests(unittest.TestCase):
    def test_large_integer_value_is_preserved_without_float_rounding(self) -> None:
        large_value = 1127457335784
        payload = {
            "results": {
                "A": {
                    "frames": [{
                        "schema": {"fields": [
                            {"name": "clock*1000", "type": "time"},
                            {"name": "Shad-Traffic", "type": "number"},
                        ]},
                        "data": {"values": [
                            [1783197070000, 1783197190000],
                            [large_value, large_value + 7],
                        ]},
                    }]
                }
            }
        }
        rows, invalid = extract_points(payload, ZoneInfo("UTC"))
        self.assertEqual(invalid, 0)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["timestamp_ms"], 1783197070000)
        self.assertEqual(rows[0]["value"], str(large_value))
        self.assertEqual(rows[1]["value"], str(large_value + 7))

    def test_invalid_pairs_are_counted(self) -> None:
        payload = {"results": {"A": {"frames": [{
            "schema": {"fields": [
                {"name": "clock*1000", "type": "time"},
                {"name": "value", "type": "number"},
            ]},
            "data": {"values": [[1783197070000, 1783197190000], ["1127457335784", "bad"]]},
        }]}}}
        rows, invalid = extract_points(payload, ZoneInfo("UTC"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value"], "1127457335784")
        self.assertGreaterEqual(invalid, 1)

    def test_empty_or_invalid_result_does_not_become_empty_csv(self) -> None:
        payload = {"results": {"A": {"frames": [{
            "schema": {"fields": [
                {"name": "clock*1000", "type": "time"},
                {"name": "value", "type": "number"},
            ]},
            "data": {"values": [[None], [None]]},
        }]}}}
        with self.assertRaises(ResponseExtractionError):
            extract_points(payload, ZoneInfo("UTC"))


class ConfigAndStorageTests(unittest.TestCase):
    def test_custom_config_selects_only_named_query_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            queries = root / "queries"
            queries.mkdir()
            definition = {
                "from": "now-15m",
                "to": "now",
                "queries": [{
                    "refId": "A",
                    "datasource": {"type": "mysql", "uid": "example"},
                    "rawSql": "SELECT clock*1000, value FROM zabbix.history_uint WHERE itemid = '1'",
                }],
            }
            (queries / "example_panel.json").write_text(json.dumps(definition), encoding="utf-8")
            (queries / "unused_panel.json").write_text(json.dumps(definition), encoding="utf-8")
            config_file = root / "config.json"
            config_file.write_text(json.dumps({
                "timezone": "UTC",
                "grafana": {"base_url": "http://localhost:3000"},
                "source": {"queries_dir": str(queries), "panel_files": ["example_panel.json"]},
                "range": {
                    "start": "2026-01-01T00:00:00",
                    "end": "2026-01-02T00:00:00",
                    "end_inclusive": True,
                },
                "output": {"directory": str(root / "raw_collector")},
                "runtime": {},
            }), encoding="utf-8")
            cfg = load_config(config_file)
            self.assertEqual(cfg.panel_files, ("example_panel.json",))
            self.assertEqual([p.name for p in discover_panel_files(cfg)], ["example_panel.json"])

    def test_csv_keeps_raw_measurement_and_protects_existing_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            output = Path(temporary_dir) / "history.csv"
            rows = [{
                "timestamp_ms": 1783197070000,
                "value": "1127457335784",
                "series_name": "Shad-Traffic",
            }]
            write_csv(output, rows, timezone_obj=ZoneInfo("UTC"), overwrite=False)
            lines = output.read_text(encoding="utf-8").splitlines()
            self.assertIn("1127457335784", lines[1])
            self.assertEqual(
                lines[0],
                "timestamp_ms,value,timestamp_utc,timestamp_local,series_name",
            )
            with self.assertRaises(FileExistsError):
                write_csv(output, rows, timezone_obj=ZoneInfo("UTC"), overwrite=False)


if __name__ == "__main__":
    unittest.main()
