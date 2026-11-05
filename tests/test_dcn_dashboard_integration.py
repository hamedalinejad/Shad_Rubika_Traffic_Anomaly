from __future__ import annotations
import json
import re
from pathlib import Path

from scripts.sync_dcn_dashboard import (
    DASHBOARD_PATH, EXPECTED_RAW_QUERIES, EXPECTED_UNIQUE_SERIES,
    read_json, build_plan, extract_dcn_targets,
)
from collector.config_loader import validate_collector_registry
from history_collector.config import load_config as load_history_config
from history_collector.query_loader import discover_panel_files, load_panel_query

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
    assert all(Path(x["query_file"]).name in history["source"]["panel_files"] for x in items)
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
        if not relative.startswith("config/queries/"):
            continue
        path = ROOT / relative
        assert path.is_file(), f"Missing generated query: {relative}"
        assert json.loads(path.read_text(encoding="utf-8")) == json.loads(expected), relative


def test_committed_registry_and_history_include_all_dcn_series():
    outputs, _ = build_plan()
    expected_registry = json.loads(outputs["config/collector.json"])
    expected_history = json.loads(outputs["history_collector/config.json"])
    actual_registry = json.loads((ROOT / "config/collector.json").read_text(encoding="utf-8"))
    actual_history = json.loads((ROOT / "history_collector/config.json").read_text(encoding="utf-8"))
    expected = {x["series_id"]: x for x in expected_registry["series"] if x.get("dashboard_source") == "mci-dc"}
    actual = {x["series_id"]: x for x in actual_registry["series"] if x.get("dashboard_source") == "mci-dc"}
    assert len(actual_registry["series"]) == 106
    assert sum(1 for x in actual_registry["series"] if x.get("enabled")) == 94
    assert set(actual) == set(expected)
    fields = (
        "enabled", "endpoint", "source", "query_file", "time_field_names",
        "value_field_names", "dashboard_uid", "dashboard_url", "panel_id",
        "itemid", "panel_title", "axis_name", "bus_table", "priority",
        "baseline_folder", "datasource_uid", "source_dataset", "source_table",
        "source_query_ref_id", "source_query_key", "source_panel_ids",
        "source_panel_titles",
    )
    for series_id, expected_item in expected.items():
        for field in fields:
            assert actual[series_id].get(field) == expected_item.get(field), f"{series_id}.{field}"
    expected_files = {Path(x["query_file"]).name for x in expected.values()}
    actual_files = set(actual_history["source"]["panel_files"])
    assert len(actual_files) == 94
    assert expected_files.issubset(actual_files)
    for filename in expected_files:
        assert actual_history["output"]["panel_subdirectories"][filename] == "DCN"
    assert actual_history["version"] == expected_history["version"] == 3



def test_live_and_history_runtime_loaders_accept_all_dcn_assets():
    registry = json.loads((ROOT / "config/collector.json").read_text(encoding="utf-8"))
    validate_collector_registry(registry)

    history_config = load_history_config(ROOT / "history_collector/config.json")
    selected = discover_panel_files(history_config)
    assert len(selected) == 94

    dcn_files = [path for path in selected if path.name.startswith("dcn_")]
    assert len(dcn_files) == 64
    for path in dcn_files:
        panel = load_panel_query(path)
        assert panel.name == path.name
        assert len(panel.definition["queries"]) == 1
        assert panel.definition["queries"][0]["datasource"]["uid"] == "32DK0lc4z"
