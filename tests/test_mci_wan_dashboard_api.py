from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

WEB_ROOT = Path(__file__).resolve().parents[1] / "web-dashboard"
if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from dashboard_api import phase_d_api


def mysql_query(itemid: str, alias: str) -> dict:
    return {
        "spec": {
            "refId": "A",
            "query": {
                "group": "mysql",
                "datasource": {"name": "32DK0lc4z"},
                "spec": {
                    "rawSql": f"SELECT clock*1000, value AS '{alias}' FROM zabbix.history_uint WHERE itemid = '{itemid}'"
                },
            },
        }
    }


def mssql_query(ref_id: str) -> dict:
    return {
        "spec": {
            "refId": ref_id,
            "query": {
                "group": "mssql",
                "datasource": {"name": "7xyVBsZSk"},
                "spec": {"rawSql": "SELECT dt, policyname, count FROM WAF_history"},
            },
        }
    }


class MciWanDashboardTests(unittest.TestCase):
    def test_mysql_duplicate_itemid_and_waf_policy_series_are_rendered(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Other-Data").mkdir()
            (root / "config").mkdir()
            db_path = root / "data" / "collector" / "bus.sqlite"
            db_path.parent.mkdir(parents=True)
            dashboard = {
                "apiVersion": "dashboard.grafana.app/v2",
                "kind": "Dashboard",
                "metadata": {"name": "mci-wan", "uid": "wan-test"},
                "spec": {
                    "title": "MCI-WAN",
                    "elements": {
                        "panel-13": {
                            "kind": "Panel",
                            "spec": {
                                "id": 13,
                                "title": "MCI Router",
                                "vizConfig": {"group": "timeseries"},
                                "data": {"spec": {"queries": [mysql_query("123", "Receive-IG"), mysql_query("123", "RX")]}},
                            },
                        },
                        "panel-35": {
                            "kind": "Panel",
                            "spec": {
                                "id": 35,
                                "title": "TDC WAF Top Policies",
                                "vizConfig": {"group": "timeseries"},
                                "data": {"spec": {"queries": [mssql_query("A")]}},
                            },
                        },
                    },
                },
            }
            (root / "Other-Data" / "dashboard-mci-wan.json").write_text(
                json.dumps(dashboard), encoding="utf-8"
            )
            registry = {
                "bus": {"sqlite_path": "data/collector/bus.sqlite"},
                "series": [
                    {
                        "series_id": "MCI_WAN_123_RX",
                        "enabled": True,
                        "dashboard_source": "mci-wan",
                        "itemid": "123",
                        "axis_name": "Receive-IG",
                        "bus_table": "points_mciwan_123",
                    },
                    {
                        "series_id": "MCI_TDC_WAF_POLICY_A",
                        "enabled": True,
                        "dashboard_source": "mci-wan",
                        "dashboard_panel_id": 35,
                        "axis_name": "Policy-A",
                        "bus_table": "points_waf_a",
                    },
                ],
            }
            (root / "config" / "collector.json").write_text(json.dumps(registry), encoding="utf-8")
            with sqlite3.connect(db_path) as conn:
                for table, sid, value in (
                    ("points_mciwan_123", "MCI_WAN_123_RX", 14),
                    ("points_waf_a", "MCI_TDC_WAF_POLICY_A", 9),
                ):
                    conn.execute(
                        f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, series_id TEXT, source_timestamp_ms INTEGER, timestamp_ms INTEGER, value REAL, value_raw REAL, grid_status TEXT)"
                    )
                    conn.execute(
                        f"INSERT INTO {table} (series_id, source_timestamp_ms, timestamp_ms, value, value_raw, grid_status) VALUES (?, ?, ?, ?, ?, ?)",
                        (sid, 1794000000000, 1794000000000, value, value, "on_grid"),
                    )
            with patch.object(phase_d_api, "ROOT", root):
                result = phase_d_api.api_mci_wan_dashboard(limit=10)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["panel_count"], 2)
        self.assertEqual(result["raw_query_count"], 3)
        self.assertEqual(result["unique_series_count"], 2)
        first = result["panels"][0]["series"]
        self.assertEqual(len(first), 2)
        self.assertEqual(first[0]["series_id"], first[1]["series_id"])
        self.assertEqual([item["label"] for item in first], ["Receive-IG", "RX"])
        self.assertEqual(result["panels"][1]["series"][0]["status"], "ready")
        self.assertEqual(result["panels"][1]["series"][0]["label"], "Policy-A")


if __name__ == "__main__":
    unittest.main()
