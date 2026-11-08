from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from history_collector.config import load_config
from history_collector.query_loader import (
    QueryConfigurationError,
    build_request_body,
    discover_panel_files,
    load_panel_query,
)


class MssqlHistoryMacroTests(unittest.TestCase):
    def _load_panel(self, history: dict, raw_sql: str):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        queries = root / "queries"
        queries.mkdir()
        definition = {
            "from": "now-15m",
            "to": "now",
            "history": history,
            "queries": [{
                "refId": "A",
                "datasource": {"type": "mssql", "uid": "7xyVBsZSk"},
                "rawSql": raw_sql,
                "format": "table",
                "rawQuery": True,
                "maxDataPoints": 50,
            }],
        }
        (queries / "waf.json").write_text(json.dumps(definition), encoding="utf-8")
        config = {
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
        config_path.write_text(json.dumps(config), encoding="utf-8")
        cfg = load_config(config_path)
        panel = load_panel_query(discover_panel_files(cfg)[0])
        return temp, panel

    def test_mssql_dateadd_range_uses_explicit_grafana_time_bounds(self) -> None:
        sql = (
            "SELECT CAST(DATEDIFF(SECOND, '1970-01-01', DATEADD(MINUTE, -210, dt)) AS BIGINT) * 1000 "
            "AS [clock*1000], [count] AS [value] FROM WAF_history WHERE policyname = 'P1' "
            "AND DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo() ORDER BY dt ASC"
        )
        temp, panel = self._load_panel(
            {"filter_mode": "grafana_time_bounds", "time_column": "DATEADD(MINUTE, -210, dt)"},
            sql,
        )
        with temp:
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
        sent_sql = body["queries"][0]["rawSql"]
        self.assertIn("DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo()", sent_sql)
        self.assertNotIn("$__timeFilter(", sent_sql)
        self.assertNotIn("clock >=", sent_sql.lower())

    def test_legacy_timefilter_accepts_a_simple_column(self) -> None:
        temp, panel = self._load_panel(
            {"filter_mode": "grafana_macro", "time_column": "dt"},
            "SELECT DATEDIFF(SECOND, '1970-01-01', dt) * 1000 AS [clock*1000], "
            "[count] AS [value] FROM WAF_history WHERE $__timeFilter(dt)",
        )
        with temp:
            body = build_request_body(
                panel, 1767223800000, 1767310200000, 1767222000, 1767308400, 120, 10000
            )
        self.assertIn("$__timeFilter(dt)", body["queries"][0]["rawSql"])

    def test_legacy_timefilter_rejects_function_expression_with_commas(self) -> None:
        temp = tempfile.TemporaryDirectory()
        with temp:
            root = Path(temp.name)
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
                        "SELECT dt AS [clock*1000], [count] AS [value] FROM WAF_history "
                        "WHERE $__timeFilter(DATEADD(MINUTE, -210, dt))"
                    ),
                }],
            }
            path = queries / "broken.json"
            path.write_text(json.dumps(definition), encoding="utf-8")
            with self.assertRaisesRegex(QueryConfigurationError, "unsafe.*timeFilter"):
                load_panel_query(path)


if __name__ == "__main__":
    unittest.main()
