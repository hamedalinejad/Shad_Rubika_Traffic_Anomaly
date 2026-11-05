from __future__ import annotations
import json
import re
from pathlib import Path

from scripts.sync_dcn_dashboard import (
    DASHBOARD_PATH, EXPECTED_RAW_QUERIES, EXPECTED_UNIQUE_SERIES,
    read_json, build_plan, extract_dcn_targets,
)

ROOT = Path(__file__).resolve().parents[1]


def test_dcn_v2_export_and_duplicate_panels():
    parsed = extract_dcn_targets(read_json(DASHBOARD_PATH))
    assert parsed["dashboard_title"] == "MCI-DC"
    assert parsed["dashboard_name"] == "GTPdwOL4k"
    assert parsed["panel_count"] == 12
    assert parsed["raw_count"] == EXPECTED_RAW_QUERIES == 80
    assert len(parsed["records"]) == EXPECTED_UNIQUE_SERIES == 64
    duplicated = [x for x in parsed["records"] if len(x["source_panel_ids"]) > 1]
    assert len(duplicated) == 16
    assert all(x["source_panel_ids"] == [11, 12] for x in duplicated)


def test_dcn_live_history_registry_contracts():
    outputs, summary = build_plan()
    registry = json.loads(outputs["config/collector.json"])
    history = json.loads(outputs["history_collector/config.json"])
    assert summary["unique_series"] == 64
    assert summary["deduplicated_queries"] == 16
    assert summary["dashboard_url"].endswith("/d/GTPdwOL4k/mci-dc")
    assert summary["enabled_series"] == 94
    assert summary["history_query_files"] == 94
    assert len(registry["series"]) == 106
    items = [x for x in registry["series"] if x.get("dashboard_source") == "mci-dc"]
    assert len(items) == 64
    assert all(x["enabled"] is True and x["priority"] == 90 for x in items)
    assert all(x["dashboard_uid"] == "GTPdwOL4k" for x in items)
    assert all(x["query_file"] in history["source"]["panel_files"] for x in items)
    assert all(history["output"]["panel_subdirectories"][Path(x["query_file"]).name] == "DCN" for x in items)
    assert len({x["series_id"] for x in registry["series"]}) == 106
    assert len({x["bus_table"].casefold() for x in registry["series"]}) == 106
    assert len({x["baseline_folder"] for x in registry["series"]}) == 106
    for item in items:
        query_doc = json.loads(outputs[item["query_file"]])
        assert len(query_doc["queries"]) == 1
        query = query_doc["queries"][0]
        assert query["datasource"] == {"type": "mysql", "uid": "32DK0lc4z"}
        sql = query["rawSql"]
        assert re.match(r"^\s*SELECT\b", sql, re.I)
        assert "zabbix.history_uint" in sql
        assert re.search(rf"\bitemid\s*=\s*'{re.escape(item['itemid'])}'", sql, re.I)
        assert re.search(r"\bclock\*1000\s+AS\s+time\b", sql, re.I)
        assert re.search(r"\bORDER\s+BY\s+clock\s+DESC\s+LIMIT\s+10\b", sql, re.I)
        assert item["axis_name"] in item["value_field_names"]


def test_committed_generated_assets_match_generator():
    outputs, _ = build_plan()
    for relative, expected in outputs.items():
        path = ROOT / relative
        assert path.is_file(), f"Missing generated asset: {relative}"
        assert json.loads(path.read_text(encoding="utf-8")) == json.loads(expected), relative
