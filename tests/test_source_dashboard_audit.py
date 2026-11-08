from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from collector.source_dashboard_audit import audit_mysql_query_file, audit_waf_query_file


class SourceDashboardQueryAuditTests(unittest.TestCase):
    def test_mysql_query_must_match_registry_identity_and_have_bounded_latest_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "query.json"
            row = {"itemid": "819593", "axis_name": "Receive-IG", "datasource_uid": "32DK0lc4z"}
            path.write_text(json.dumps({
                "queries": [{
                    "datasource": {"type": "mysql", "uid": "32DK0lc4z"},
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
                    "rawSql": "SELECT clock*1000, value AS 'Other' FROM zabbix.history_uint WHERE itemid='123'",
                }]
            }), encoding="utf-8")
            issues = audit_mysql_query_file(path, row)
            self.assertTrue(any("itemid" in issue for issue in issues))
            self.assertTrue(any("alias" in issue for issue in issues))
            self.assertTrue(any("LIMIT" in issue for issue in issues))
            self.assertTrue(any("ORDER BY" in issue for issue in issues))

    def test_waf_query_must_use_explicit_time_bounds_on_shifted_datetime(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "waf.json"
            row = {"axis_name": "GS1_mci", "datasource_uid": "7xyVBsZSk"}
            path.write_text(json.dumps({
                "history": {
                    "filter_mode": "grafana_from_to",
                    "time_column": "DATEADD(MINUTE, -210, dt)",
                },
                "queries": [{
                    "datasource": {"type": "mssql", "uid": "7xyVBsZSk"},
                    "rawSql": (
                        "SELECT dt, [count] FROM WAF_history WHERE policyname='GS1_mci' "
                        "AND DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo()"
                    ),
                }],
            }), encoding="utf-8")
            self.assertEqual(audit_waf_query_file(path, row), [])


if __name__ == "__main__":
    unittest.main()
