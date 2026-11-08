from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from history_collector.config import load_config
from history_collector.query_loader import build_request_body, discover_panel_files, load_panel_query


class MssqlHistoryMacroTests(unittest.TestCase):
    def test_rejects_comma_containing_column_inside_mssql_time_filter_macro(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            queries = root / "queries"
            queries.mkdir()
            definition = {
                "history": {
                    "filter_mode": "grafana_macro",
                    "time_column": "DATEADD(MINUTE, -210, dt)",
                },
                "queries": [{
                    "refId": "A",
                    "datasource": {"type": "mssql", "uid": "7xyVBsZSk"},
                    "rawSql": (
                        "SELECT clock*1000, [count] FROM WAF_history "
                        "WHERE $__timeFilter(DATEADD(MINUTE, -210, dt))"
                    ),
                }],
            }
            path = queries / "unsafe.json"
            path.write_text(json.dumps(definition), encoding="utf-8")
            from history_collector.query_loader import QueryConfigurationError
            with self.assertRaisesRegex(QueryConfigurationError, "comma-containing expression"):
                load_panel_query(path)

    def test_mssql_explicit_time_bounds_are_preserved_without_mysql_clock_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            queries = root / "queries"
            queries.mkdir()
            definition = {
                "from": "now-15m",
                "to": "now",
                "history": {
                    "filter_mode": "grafana_from_to",
                    "time_column": "DATEADD(MINUTE, -210, dt)",
                },
                "queries": [{
                    "refId": "A",
                    "datasource": {"type": "mssql", "uid": "7xyVBsZSk"},
                    "rawSql": (
                        "SELECT CAST(DATEDIFF(SECOND, '1970-01-01', "
                        "DATEADD(MINUTE, -210, dt)) AS BIGINT) * 1000 AS [clock*1000], "
                        "[count] AS [value] FROM WAF_history WHERE policyname = 'P1' "
                        "AND DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo() ORDER BY dt ASC"
                    ),
                    "format": "table",
                    "rawQuery": True,
                    "maxDataPoints": 50,
                }],
            }
            (queries / "waf.json").write_text(json.dumps(definition), encoding="utf-8")
            cfg = {
                "timezone": "Asia/Tehran",
                "range": {"start": "2026-01-01T00:00:00", "end": "2026-01-02T00:00:00"},
                "source": {"queries_dir": str(queries), "panel_files": ["waf.json"]},
                "output": {"directory": str(root / "out")},
                "grafana": {
                    "base_url": "http://127.0.0.1",
                    "username_env": "GRAFANA_USER",
                    "password_env": "GRAFANA_PASSWORD",
                },
            }
            config_path = root / "config.json"
            config_path.write_text(json.dumps(cfg), encoding="utf-8")
            config = load_config(config_path)
            panel = load_panel_query(discover_panel_files(config)[0])
            body = build_request_body(
                panel,
                start_epoch_ms=1767223800000,
                end_epoch_ms=1767310200000,
                start_epoch_seconds=1767222000,
                end_epoch_seconds=1767308400,
                expected_step_seconds=120,
                max_data_points_cap=10000,
            )
        self.assertNotIn("history", body)
        self.assertIn("DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo()", body["queries"][0]["rawSql"])
        self.assertNotIn("clock >=", body["queries"][0]["rawSql"].lower())


if __name__ == "__main__":
    unittest.main()
