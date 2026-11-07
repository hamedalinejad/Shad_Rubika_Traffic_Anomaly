from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "web-dashboard"
if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from dashboard_api import phase_d_api


def grafana_query(itemid: str, alias: str) -> dict:
    return {
        "spec": {
            "refId": "A",
            "query": {
                "group": "mysql",
                "datasource": {"name": "32DK0lc4z"},
                "spec": {
                    "dataset": "zabbix",
                    "table": "history_uint",
                    "rawSql": (
                        f"SELECT clock*1000, value AS '{alias}' "
                        f"FROM zabbix.history_uint WHERE itemid = '{itemid}'"
                    ),
                },
            },
        }
    }


class DcnDashboardApiTests(unittest.TestCase):
    def test_rebuilds_all_source_panels_and_reuses_duplicate_signal_data(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Other-Data").mkdir()
            (root / "config").mkdir()
            db_path = root / "data" / "collector" / "bus.sqlite"
            db_path.parent.mkdir(parents=True)

            dashboard = {
                "apiVersion": "dashboard.grafana.app/v2",
                "kind": "Dashboard",
                "metadata": {"name": "mci-dc"},
                "spec": {
                    "title": "MCI-DC",
                    "elements": {
                        "panel-11": {
                            "kind": "Panel",
                            "spec": {
                                "id": 11,
                                "title": "TDC - 7710_705_L2",
                                "vizConfig": {"group": "timeseries"},
                                "data": {"spec": {"queries": [grafana_query("123", "Secure-IN")]}},
                            },
                        },
                        "panel-12": {
                            "kind": "Panel",
                            "spec": {
                                "id": 12,
                                "title": "TDC - 7710_706_L2",
                                "vizConfig": {"group": "timeseries"},
                                "data": {"spec": {"queries": [grafana_query("123", "Secure-IN")]}},
                            },
                        },
                    },
                },
            }
            (root / "Other-Data" / "dashbord-dcn.json").write_text(
                json.dumps(dashboard), encoding="utf-8"
            )
            registry = {
                "bus": {"sqlite_path": "data/collector/bus.sqlite"},
                "series": [{
                    "series_id": "DCN_123_SECURE_IN",
                    "enabled": True,
                    "dashboard_source": "mci-dc",
                    "itemid": "123",
                    "axis_name": "Secure-IN",
                    "datasource_uid": "32DK0lc4z",
                    "bus_table": "points_dcn_123_secure_in",
                }],
            }
            (root / "config" / "collector.json").write_text(
                json.dumps(registry), encoding="utf-8"
            )

            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    CREATE TABLE points_dcn_123_secure_in (
                        id INTEGER PRIMARY KEY,
                        series_id TEXT,
                        source_timestamp_ms INTEGER,
                        timestamp_ms INTEGER,
                        value REAL,
                        value_raw REAL,
                        grid_status TEXT,
                        source_lag_seconds REAL
                    )
                    """
                )
                conn.executemany(
                    """
                    INSERT INTO points_dcn_123_secure_in
                    (series_id, source_timestamp_ms, timestamp_ms, value, value_raw, grid_status, source_lag_seconds)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        ("DCN_123_SECURE_IN", 1794000000000, 1794000000000, 10, 10, "on_grid", 20),
                        ("DCN_123_SECURE_IN", 1794000120000, 1794000120000, 12, 12, "on_grid", 18),
                    ],
                )

            with patch.object(phase_d_api, "ROOT", root):
                result = phase_d_api.api_dcn_dashboard(limit=10)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["panel_count"], 2)
        self.assertEqual(result["raw_query_count"], 2)
        self.assertEqual(result["unique_series_count"], 1)
        self.assertEqual(result["registry_series_count"], 1)
        self.assertEqual(result["ready_series_count"], 1)
        self.assertEqual([item["panel_id"] for item in result["panels"]], [11, 12])
        for panel in result["panels"]:
            self.assertEqual(len(panel["series"]), 1)
            self.assertEqual(panel["series"][0]["series_id"], "DCN_123_SECURE_IN")
            self.assertEqual(panel["series"][0]["status"], "ready")
            self.assertEqual([point["value"] for point in panel["series"][0]["points"]], [10.0, 12.0])


if __name__ == "__main__":
    unittest.main()
