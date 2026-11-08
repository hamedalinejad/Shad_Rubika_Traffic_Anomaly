from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from collector.source_dashboard_audit import (
    audit_mysql_query_file,
    audit_waf_query_file,
    panel_queries,
)


class SourceDashboardQueryAuditTests(unittest.TestCase):
    def test_mysql_query_must_match_registry_identity_and_have_bounded_latest_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "query.json"
            row = {"itemid": "819593", "axis_name": "Receive-IG", "datasource_uid": "32DK0lc4z"}
            path.write_text(json.dumps({
                "queries": [{
                    "refId": "A",
                    "datasource": {"type": "mysql", "uid": "32DK0lc4z"},
                    "rawQuery": True,
                    "format": "table",
                    "rawSql": (
                        "SELECT clock*1000 AS time, value AS 'Receive-IG' "
                        "FROM zabbix.history_uint WHERE itemid = '819593' "
                        "ORDER BY clock DESC LIMIT 10"
                    ),
                }]
            }), encoding="utf-8")
            self.assertEqual(audit_mysql_query_file(path, row), [])

    def test_mysql_audit_catches_itemid_alias_and_unbounded_query_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "query.json"
            row = {"itemid": "819593", "axis_name": "Receive-IG", "datasource_uid": "32DK0lc4z"}
            path.write_text(json.dumps({
                "queries": [{
                    "datasource": {"type": "mysql", "uid": "32DK0lc4z"},
                    "rawQuery": True,
                    "format": "table",
                    "rawSql": "SELECT clock*1000, value AS 'Other' FROM zabbix.history_uint WHERE itemid='123'",
                }]
            }), encoding="utf-8")
            issues = audit_mysql_query_file(path, row)
            self.assertTrue(any("itemid" in issue for issue in issues))
            self.assertTrue(any("alias" in issue for issue in issues))
            self.assertTrue(any("LIMIT" in issue for issue in issues))
            self.assertTrue(any("ORDER BY" in issue for issue in issues))

    def test_mysql_audit_rejects_non_raw_query_and_unbounded_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "query.json"
            row = {"itemid": "819593", "axis_name": "Receive-IG", "datasource_uid": "32DK0lc4z"}
            path.write_text(json.dumps({
                "queries": [{
                    "refId": "A",
                    "datasource": {"type": "mysql", "uid": "32DK0lc4z"},
                    "rawQuery": False,
                    "format": "table",
                    "rawSql": (
                        "SELECT clock*1000 AS time, value AS 'Receive-IG' "
                        "FROM zabbix.history_uint WHERE itemid='819593' "
                        "ORDER BY clock DESC LIMIT 1000"
                    ),
                }]
            }), encoding="utf-8")
            issues = audit_mysql_query_file(path, row)
            self.assertTrue(any("rawQuery" in issue for issue in issues))
            self.assertTrue(any("LIMIT" in issue for issue in issues))

    def test_waf_query_must_use_explicit_time_bounds_and_source_device_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "waf.json"
            row = {"axis_name": "GS1_mci", "policy_name": "GS1_mci", "datasource_uid": "7xyVBsZSk"}
            path.write_text(json.dumps({
                "history": {
                    "filter_mode": "grafana_from_to",
                    "time_column": "DATEADD(MINUTE, -210, dt)",
                },
                "queries": [{
                    "refId": "A",
                    "rawQuery": True,
                    "datasource": {"type": "mssql", "uid": "7xyVBsZSk"},
                    "rawSql": (
                        "SELECT CAST(DATEDIFF(SECOND, '1970-01-01', DATEADD(MINUTE, -210, dt)) "
                        "AS BIGINT) * 1000 AS [clock*1000], [count] AS [value] "
                        "FROM WAF_history WHERE policyname='GS1_mci' AND device='TDC-WAF' "
                        "AND DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo() "
                        "ORDER BY dt ASC"
                    ),
                }],
            }), encoding="utf-8")
            self.assertEqual(
                audit_waf_query_file(path, row, expected_device_scope="= TDC-WAF"),
                [],
            )

    def test_waf_audit_catches_wrong_device_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "waf.json"
            row = {"axis_name": "GS1_mci", "policy_name": "GS1_mci", "datasource_uid": "7xyVBsZSk"}
            path.write_text(json.dumps({
                "history": {
                    "filter_mode": "grafana_from_to",
                    "time_column": "DATEADD(MINUTE, -210, dt)",
                },
                "queries": [{
                    "refId": "A",
                    "rawQuery": True,
                    "datasource": {"type": "mssql", "uid": "7xyVBsZSk"},
                    "rawSql": (
                        "SELECT CAST(DATEDIFF(SECOND, '1970-01-01', DATEADD(MINUTE, -210, dt)) "
                        "AS BIGINT) * 1000 AS [clock*1000], [count] AS [value] "
                        "FROM WAF_history WHERE policyname='GS1_mci' AND device='WRONG' "
                        "AND DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo() "
                        "ORDER BY dt ASC"
                    ),
                }],
            }), encoding="utf-8")
            issues = audit_waf_query_file(path, row, expected_device_scope="= TDC-WAF")
            self.assertTrue(any("device scope" in issue for issue in issues))

    def test_source_export_raw_sql_is_authoritative_but_builder_drift_is_visible(self) -> None:
        dashboard = {
            "metadata": {"name": "mCkqe264k"},
            "spec": {
                "elements": {
                    "panel-2": {
                        "spec": {
                            "id": 2,
                            "title": "Keyhan Users",
                            "data": {
                                "spec": {
                                    "queries": [{
                                        "spec": {
                                            "refId": "A",
                                            "hidden": False,
                                            "query": {
                                                "kind": "DataQuery",
                                                "group": "mysql",
                                                "datasource": {"name": "32DK0lc4z"},
                                                "spec": {
                                                    "rawQuery": True,
                                                    "rawSql": (
                                                        "SELECT clock*1000, value AS 'Gov Master' "
                                                        "FROM zabbix.history_uint WHERE itemid='846150'"
                                                    ),
                                                    "sql": {"whereString": "itemid = '771818'"},
                                                },
                                            },
                                        }
                                    }]
                                }
                            },
                        }
                    }
                }
            },
        }
        query = panel_queries(dashboard)[0]
        self.assertEqual(query["itemid"], "846150")
        self.assertEqual(query["builder_itemids"], ["771818"])
        self.assertTrue(query["raw_query"])
        self.assertEqual(query["ref_id"], "A")


if __name__ == "__main__":
    unittest.main()
