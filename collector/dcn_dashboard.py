#!/usr/bin/env python3
"""Collector-owned DCN dashboard asset generator and consistency validator."""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_PATH = ROOT / "Other-Data" / "grafana-mci-dcn.json"
REGISTRY_PATH = ROOT / "config" / "collector.json"
HISTORY_CONFIG_PATH = ROOT / "history_collector" / "config.json"
DATASOURCE_UID = "32DK0lc4z"


class SyncError(ValueError):
    pass


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SyncError(f"Cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SyncError(f"Expected JSON object in {path}")
    return value


def render_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").casefold()).strip("_")


def extract_dcn_targets(dashboard: dict[str, Any]) -> dict[str, Any]:
    if dashboard.get("apiVersion") != "dashboard.grafana.app/v2" or dashboard.get("kind") != "Dashboard":
        raise SyncError("Expected dashboard.grafana.app/v2 Dashboard export")
    metadata, spec = dashboard.get("metadata") or {}, dashboard.get("spec") or {}
    name, title = str(metadata.get("name") or "").strip(), str(spec.get("title") or "").strip()
    if not name or not title:
        raise SyncError("Dashboard metadata.name/spec.title missing")
    panels = []
    elements = spec.get("elements") or {}
    if not isinstance(elements, dict):
        raise SyncError("Dashboard spec.elements must be an object")
    for element_name, wrapper in elements.items():
        panel = (wrapper or {}).get("spec") or {}
        panel_id = panel.get("id")
        if panel_id is None:
            match = re.search(r"panel-(\d+)", str(element_name))
            panel_id = int(match.group(1)) if match else None
        try:
            panel_id = int(panel_id)
        except (TypeError, ValueError):
            raise SyncError(f"Invalid panel ID: {element_name}")
        queries = ((panel.get("data") or {}).get("spec") or {}).get("queries") or []
        if queries:
            panels.append({"id": panel_id, "title": str(panel.get("title") or element_name), "queries": queries})
    panels.sort(key=lambda item: item["id"])

    raw = []
    for panel in panels:
        for wrapper in panel["queries"]:
            query = (wrapper or {}).get("spec") or {}
            data_query = query.get("query") or {}
            data = data_query.get("spec") or {}
            datasource = data_query.get("datasource") or {}
            uid = str(datasource.get("name") or datasource.get("uid") or "").strip()
            dataset = str(data.get("dataset") or "")
            table = str(data.get("table") or "")
            sql = str(data.get("rawSql") or "").strip()
            if data_query.get("group") != "mysql" or uid != DATASOURCE_UID:
                raise SyncError(f"Unsupported datasource in panel {panel['id']}: {uid!r}")
            if dataset != "zabbix" or table != "history_uint":
                raise SyncError(f"Unsupported dataset/table in panel {panel['id']}")
            if not re.match(r"^SELECT\b", sql, re.IGNORECASE) or re.search(r";\s*\S", sql):
                raise SyncError(f"Unsafe or multi-statement SQL in panel {panel['id']}")
            item = re.search(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
            alias = re.search(r"\bvalue\s+AS\s+'([^']+)'", sql, re.IGNORECASE)
            if not item or not alias or not re.search(r"\bclock\b", sql, re.IGNORECASE):
                raise SyncError(f"Missing itemid, clock or value alias in panel {panel['id']}")
            value_alias = alias.group(1).strip()
            if not value_alias or not slug(value_alias):
                raise SyncError(f"Invalid value alias in panel {panel['id']}")
            raw.append({
                "uid": uid, "dataset": dataset, "table": table, "itemid": item.group(1),
                "alias": value_alias, "panel_id": panel["id"], "panel_title": panel["title"],
                "ref_id": str(query.get("refId") or "A"),
            })

    unique: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for item in raw:
        key = (item["uid"], item["dataset"], item["table"], item["itemid"], item["alias"])
        if key not in unique:
            unique[key] = {**item, "source_panel_ids": [], "source_panel_titles": []}
        target = unique[key]
        if item["panel_id"] not in target["source_panel_ids"]:
            target["source_panel_ids"].append(item["panel_id"])
        if item["panel_title"] not in target["source_panel_titles"]:
            target["source_panel_titles"].append(item["panel_title"])
    records = sorted(unique.values(), key=lambda x: (x["panel_id"], int(x["itemid"]), x["alias"].casefold()))
    return {
        "records": records, "raw_count": len(raw), "panel_count": len(panels),
        "dashboard_name": name, "dashboard_title": title,
        "dashboard_resource_uid": str(metadata.get("uid") or ""),
    }


def build_plan() -> tuple[dict[str, str], dict[str, Any]]:
    dashboard, registry, history = read_json(DASHBOARD_PATH), read_json(REGISTRY_PATH), read_json(HISTORY_CONFIG_PATH)
    parsed = extract_dcn_targets(dashboard)
    if parsed["panel_count"] <= 0 or parsed["raw_count"] <= 0 or not parsed["records"]:
        raise SyncError(
            "The source dashboard contains no supported time-series targets; "
            "refusing to replace the existing DCN Registry with an empty topology."
        )
    if parsed["raw_count"] < len(parsed["records"]):
        raise SyncError(
            f"Invalid dashboard topology: {parsed['raw_count']} query references produced "
            f"{len(parsed['records'])} unique series."
        )
    outputs, generated, filenames = {}, [], []
    dashboard_slug = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", parsed["dashboard_title"].casefold())).strip("-")
    for target in parsed["records"]:
        alias_slug = slug(target["alias"])
        stem = f"dcn_{target['itemid']}_{alias_slug}"
        filename, query_path = f"{stem}.json", f"config/queries/{stem}.json"
        value_type_aware = str(target["itemid"]) in {"819522", "819553"}
        if value_type_aware:
            # Resolve Zabbix value_type first, then join only the applicable
            # numeric history table. The derived table also lets History Collector
            # inject unambiguous outer clock bounds.
            safe_alias = str(target["alias"]).replace("`", "``")
            sql = (
                f"SELECT q.clock*1000 AS time, q.value AS `{safe_alias}` "
                "FROM ("
                "SELECT COALESCE(h.clock, hu.clock) AS clock, "
                "COALESCE(h.value, hu.value) AS value "
                "FROM zabbix.items AS i "
                "LEFT JOIN zabbix.history AS h "
                "ON h.itemid = i.itemid AND i.value_type = 0 "
                "LEFT JOIN zabbix.history_uint AS hu "
                "ON hu.itemid = i.itemid AND i.value_type = 3 "
                f"WHERE i.itemid = '{target['itemid']}'"
                ") AS q ORDER BY time DESC LIMIT 10"
            )
            query_ref_id = str(target.get("ref_id") or "A")
            query_from = "now-15m"
        else:
            safe_alias = str(target["alias"]).replace("`", "``")
            sql = (
                f"SELECT clock*1000 AS time, value AS `{safe_alias}` "
                f"FROM zabbix.history_uint WHERE itemid = '{target['itemid']}' "
                "ORDER BY clock DESC LIMIT 10"
            )
            query_ref_id = "A"
            query_from = "now-15m"
        outputs[query_path] = render_json({
            "from": query_from, "to": "now",
            "queries": [{
                "refId": query_ref_id, "datasource": {"type": "mysql", "uid": target["uid"]},
                "rawSql": sql, "format": "table", "rawQuery": True,
                "maxDataPoints": 50, "intervalMs": 120000,
            }],
        })
        filenames.append(filename)
        generated.append({
            "series_id": f"DCN_{target['itemid']}_{alias_slug.upper()}",
            "enabled": True, "endpoint": "main", "source": "grafana_ds_query", "query_file": query_path,
            "time_field_names": ["time", "clock*1000", "timestamp_ms", "Time"],
            "value_field_names": [target["alias"], "value", "Value"],
            "dashboard_uid": parsed["dashboard_name"],
            "dashboard_url": f"http://172.21.19.40:3000/d/{parsed['dashboard_name']}/{dashboard_slug}",
            "panel_id": target["panel_id"], "itemid": target["itemid"],
            "note": f"MCI-DC {target['table']} itemid {target['itemid']}; alias={target['alias']}; source panels={','.join(map(str, target['source_panel_ids']))}",
            "panel_title": " / ".join(target["source_panel_titles"]), "axis_name": target["alias"],
            "bus_table": f"points_{stem}", "priority": 90, "baseline_folder": stem,
            "dashboard_source": "mci-dc", "dashboard_resource_uid": parsed["dashboard_resource_uid"],
            "datasource_uid": target["uid"], "source_dataset": target["dataset"], "source_table": target["table"],
            **({"collector_history_tables": ["history", "history_uint"]} if value_type_aware else {}),
            "source_query_ref_id": target["ref_id"],
            "source_query_key": f"{target['uid']}:{target['dataset']}.{target['table']}:{target['itemid']}:{target['alias']}",
            "source_panel_ids": target["source_panel_ids"], "source_panel_titles": target["source_panel_titles"],
        })

    old_generated = [x for x in registry.get("series", []) if x.get("dashboard_source") == "mci-dc"]
    existing = [x for x in registry.get("series", []) if x.get("dashboard_source") != "mci-dc"]
    ids = {str(x.get("series_id")) for x in existing}
    tables = {str(x.get("bus_table") or "").casefold() for x in existing}
    folders = {str(x.get("baseline_folder") or "") for x in existing}
    for item in generated:
        if item["series_id"] in ids or item["bus_table"].casefold() in tables or item["baseline_folder"] in folders:
            raise SyncError(f"Registry identity collision for {item['series_id']}")
        ids.add(item["series_id"])
        tables.add(item["bus_table"].casefold())
        folders.add(item["baseline_folder"])

    new_registry = json.loads(json.dumps(registry))
    active_before = sum(1 for x in existing if x.get("enabled"))
    new_registry["version"] = "3.9"
    new_registry["description"] = (
        f"Production collector registry: {active_before + len(generated)} enabled "
        f"({active_before} existing + {len(generated)} MCI-DC). DCN files derive from "
        "Other-Data/dashbord-dcn.json; targets run at low priority to protect existing NOC intake."
    )
    new_registry["series"] = existing + generated
    outputs["config/collector.json"] = render_json(new_registry)

    new_history = json.loads(json.dumps(history))
    old_generated_files = {
        Path(str(item.get("query_file") or "")).name.casefold()
        for item in old_generated
        if item.get("query_file")
    }
    old_files = [
        name for name in new_history["source"]["panel_files"]
        if Path(name).name.casefold() not in old_generated_files
    ]
    old_count = len(old_files)
    new_history["version"] = 3
    new_history["description"] = (
        f"Historical collector selection: {old_count} existing query files plus {len(filenames)} DCN files; "
        "the configured source date range is preserved."
    )
    new_history["source"]["panel_files"] = list(dict.fromkeys(old_files + filenames))
    subdirs = new_history.setdefault("output", {}).setdefault("panel_subdirectories", {})
    if not isinstance(subdirs, dict):
        raise SyncError("output.panel_subdirectories must be an object")
    for filename in filenames:
        subdirs[filename] = "DCN"
    new_history["_note_dcn"] = (
        "MCI-DC targets come from Other-Data/dashbord-dcn.json. The 16 identical itemid+alias targets "
        "duplicated across panels 11 and 12 are collected once."
    )
    outputs["history_collector/config.json"] = render_json(new_history)

    active_query_paths = {
        str(item.get("query_file") or "").replace("\\", "/")
        for item in existing + generated
        if item.get("query_file")
    }
    stale_query_files = sorted({
        str(item.get("query_file") or "").replace("\\", "/")
        for item in old_generated
        if item.get("query_file")
        and str(item.get("query_file") or "").replace("\\", "/") not in active_query_paths
    })

    return outputs, {
        "dashboard_title": parsed["dashboard_title"], "dashboard_name": parsed["dashboard_name"],
        "dashboard_resource_uid": parsed["dashboard_resource_uid"],
        "dashboard_url": f"http://172.21.19.40:3000/d/{parsed['dashboard_name']}/{dashboard_slug}",
        "panels": parsed["panel_count"], "raw_queries": parsed["raw_count"],
        "unique_series": len(generated), "deduplicated_queries": parsed["raw_count"] - len(generated),
        "existing_registry_entries": len(existing),
        "enabled_series": sum(1 for x in new_registry["series"] if x.get("enabled")),
        "total_registry_entries": len(new_registry["series"]),
        "history_query_files": len(new_history["source"]["panel_files"]),
        "previous_generated_entries": len(old_generated),
        "stale_query_files": stale_query_files,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--write", action="store_true", help="Regenerate DCN query files and collector configs.")
    modes.add_argument("--check", action="store_true", help="Check generated assets semantically (default).")
    args = parser.parse_args(argv)
    try:
        outputs, summary = build_plan()
        drift = []
        for relative in summary.get("stale_query_files", []):
            stale_path = (ROOT / relative).resolve()
            if ROOT.resolve() not in stale_path.parents:
                raise SyncError(f"Refusing to inspect a path outside repository root: {relative!r}")
            if stale_path.exists():
                drift.append(f"{relative}:stale_generated_query")
        # Each query file must be reproducibly generated from the Grafana export.
        for relative, content in sorted(outputs.items()):
            if not relative.startswith("config/queries/"):
                continue
            path = ROOT / relative
            try:
                if json.loads(path.read_text(encoding="utf-8")) != json.loads(content):
                    drift.append(relative)
            except (OSError, json.JSONDecodeError):
                drift.append(relative)

        expected_registry = json.loads(outputs["config/collector.json"])
        actual_registry = read_json(REGISTRY_PATH)
        expected_dcn = {
            item["series_id"]: item for item in expected_registry["series"]
            if item.get("dashboard_source") == "mci-dc"
        }
        actual_dcn = {
            item["series_id"]: item for item in actual_registry.get("series", [])
            if item.get("dashboard_source") == "mci-dc"
        }
        expected_series_rows = expected_registry.get("series", [])
        actual_series_rows = actual_registry.get("series", [])
        if len(actual_series_rows) != len(expected_series_rows):
            drift.append("config/collector.json:registry_entry_count")
        if sum(1 for item in actual_series_rows if item.get("enabled") is True) != sum(
            1 for item in expected_series_rows if item.get("enabled") is True
        ):
            drift.append("config/collector.json:enabled_count")
        if set(actual_dcn) != set(expected_dcn):
            drift.append("config/collector.json:dcn_series_ids")
        compare_fields = (
            "enabled", "endpoint", "source", "query_file", "time_field_names",
            "value_field_names", "dashboard_uid", "dashboard_url", "panel_id",
            "itemid", "panel_title", "axis_name", "bus_table", "priority",
            "baseline_folder", "datasource_uid", "source_dataset", "source_table",
            "source_query_ref_id", "source_query_key", "source_panel_ids",
            "collector_history_tables",
            "source_panel_titles",
        )
        for series_id in set(actual_dcn).intersection(expected_dcn):
            actual_item, expected_item = actual_dcn[series_id], expected_dcn[series_id]
            for field in compare_fields:
                if actual_item.get(field) != expected_item.get(field):
                    drift.append(f"config/collector.json:{series_id}.{field}")

        expected_history = json.loads(outputs["history_collector/config.json"])
        actual_history = read_json(HISTORY_CONFIG_PATH)
        expected_files = {Path(item["query_file"]).name for item in expected_dcn.values()}
        expected_history_files = list(expected_history.get("source", {}).get("panel_files") or [])
        actual_history_files = list(actual_history.get("source", {}).get("panel_files") or [])
        actual_files = set(actual_history_files)
        if (
            actual_files != set(expected_history_files)
            or len(actual_history_files) != len(actual_files)
            or not expected_files.issubset(actual_files)
        ):
            drift.append("history_collector/config.json:panel_files")
        actual_subdirs = actual_history.get("output", {}).get("panel_subdirectories", {})
        for filename in expected_files:
            if actual_subdirs.get(filename) != "DCN":
                drift.append(f"history_collector/config.json:panel_subdirectories.{filename}")
        if actual_history.get("version") != expected_history.get("version"):
            drift.append("history_collector/config.json:version")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if args.write:
            for relative, content in outputs.items():
                path = (ROOT / relative).resolve()
                if ROOT.resolve() not in path.parents:
                    raise SyncError(f"Refusing to write outside repository root: {relative!r}")
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(path.name + ".tmp")
                temporary.write_text(content, encoding="utf-8")
                temporary.replace(path)
            deleted = 0
            for relative in summary.get("stale_query_files", []):
                path = (ROOT / relative).resolve()
                if ROOT.resolve() not in path.parents:
                    raise SyncError(f"Refusing to delete a path outside repository root: {relative!r}")
                if path.is_file():
                    path.unlink()
                    deleted += 1
            print(f"Wrote {len(outputs)} files; removed {deleted} stale generated query file(s).")
            return 0
        if drift:
            print("Generated DCN assets are out of sync:", file=sys.stderr)
            for item in drift:
                print(f"  - {item}", file=sys.stderr)
            print("Run: python -m collector.dcn_dashboard --write", file=sys.stderr)
            return 1
        print(f"DCN generated assets are in sync ({len(outputs)} files).")
        return 0
    except (SyncError, KeyError, TypeError, ValueError, OSError) as exc:
        print(f"DCN sync failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
