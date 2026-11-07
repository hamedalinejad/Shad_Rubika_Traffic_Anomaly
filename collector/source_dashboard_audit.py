"""Validate source Grafana dashboards against Collector Registry and History selection."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.relative_to(ROOT)} must contain a JSON object")
    return value


def panel_queries(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for key, wrapped in ((dashboard.get("spec") or {}).get("elements") or {}).items():
        panel = (wrapped or {}).get("spec") or {}
        try:
            panel_id = int(panel.get("id"))
        except (TypeError, ValueError):
            match = re.search(r"panel-(\d+)", str(key))
            if not match:
                continue
            panel_id = int(match.group(1))
        for query_wrapper in ((panel.get("data") or {}).get("spec") or {}).get("queries") or []:
            spec = (query_wrapper or {}).get("spec") or {}
            query = spec.get("query") or {}
            sql = str((query.get("spec") or {}).get("rawSql") or "")
            itemid = re.search(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
            alias = re.search(r"\bvalue\s+as\s+'([^']+)'", sql, re.IGNORECASE)
            output.append({
                "panel_id": panel_id,
                "ref_id": str(spec.get("refId") or ""),
                "group": str(query.get("group") or ""),
                "itemid": itemid.group(1) if itemid else None,
                "alias": alias.group(1).strip() if alias else None,
            })
    return output



def audit_registry_query(
    row: dict[str, Any],
    source_name: str,
    query_dir: Path,
    history_files: set[str],
    issues: list[str],
    checked: dict[str, int],
) -> None:
    """Validate the actual SQL wired to each enabled source Registry entry."""
    filename = Path(str(row.get("query_file") or "")).name
    series_id = str(row.get("series_id") or filename or "unknown")
    if not filename or not (query_dir / filename).is_file():
        issues.append(f"{source_name} query file missing: {filename or series_id}")
        return
    if filename.casefold() not in history_files:
        issues.append(f"{source_name} query not selected for History Collector: {filename}")
    try:
        definition = read_json(query_dir / filename)
    except Exception as exc:
        issues.append(f"{source_name} query JSON invalid ({filename}): {type(exc).__name__}: {exc}")
        return

    queries = definition.get("queries") or []
    itemid = str(row.get("itemid") or "").strip()
    if itemid:
        candidates = [
            query for query in queries
            if str(((query or {}).get("datasource") or {}).get("type") or "").casefold() == "mysql"
        ]
        if len(candidates) != 1:
            issues.append(f"{source_name} MySQL query count must be exactly one ({filename}); found {len(candidates)}")
            return

        query = candidates[0]
        sql = str(query.get("rawSql") or "")
        datasource = query.get("datasource") or {}
        expected_uid = str(row.get("datasource_uid") or "").strip()
        actual_uid = str(datasource.get("uid") or "").strip()
        if expected_uid and actual_uid != expected_uid:
            issues.append(f"{source_name} datasource UID mismatch ({filename}): expected {expected_uid}, got {actual_uid or '(missing)'}")

        item_match = re.search(r"\\bitemid\\s*=\\s*['\"]?(\\d+)['\"]?", sql, re.IGNORECASE)
        if not item_match or item_match.group(1) != itemid:
            issues.append(f"{source_name} itemid mismatch ({filename}): Registry={itemid}, SQL={item_match.group(1) if item_match else '(missing)'}")

        expected_table = str(row.get("source_table") or "").strip()
        table_match = re.search(r"\\bFROM\\s+(?:zabbix\\s*\\.\\s*)?([A-Za-z_][A-Za-z0-9_]*)", sql, re.IGNORECASE)
        if expected_table and (not table_match or table_match.group(1).casefold() != expected_table.casefold()):
            issues.append(f"{source_name} source table mismatch ({filename}): Registry={expected_table}, SQL={table_match.group(1) if table_match else '(missing)'}")

        if not re.search(r"\\bORDER\\s+BY\\s+clock\\s+DESC\\b", sql, re.IGNORECASE):
            issues.append(f"{source_name} latest-point SQL must use ORDER BY clock DESC ({filename})")
        if not re.search(r"\\bLIMIT\\s+\\d+\\b", sql, re.IGNORECASE):
            issues.append(f"{source_name} latest-point SQL must use a finite LIMIT ({filename})")
        checked["mysql"] += 1
        return

    candidates = [
        query for query in queries
        if str(((query or {}).get("datasource") or {}).get("type") or "").casefold() == "mssql"
    ]
    if len(candidates) != 1:
        issues.append(f"{source_name} MSSQL query count must be exactly one ({filename}); found {len(candidates)}")
        return

    query = candidates[0]
    sql = re.sub(r"\\s+", " ", str(query.get("rawSql") or "")).casefold()
    datasource = query.get("datasource") or {}
    expected_uid = str(row.get("datasource_uid") or "").strip()
    actual_uid = str(datasource.get("uid") or "").strip()
    if expected_uid and actual_uid != expected_uid:
        issues.append(f"{source_name} MSSQL datasource UID mismatch ({filename}): expected {expected_uid}, got {actual_uid or '(missing)'}")

    time_column = re.sub(r"\\s+", " ", str((definition.get("history") or {}).get("time_column") or "")).casefold()
    if not time_column or time_column not in sql:
        issues.append(f"{source_name} WAF query is missing its configured history.time_column ({filename})")
    if "$__timefilter(dateadd(" in sql:
        issues.append(f"{source_name} WAF query uses the unsafe comma-containing $__timeFilter(DATEADD(...)) macro ({filename})")
    expected_filter = time_column + " between $__timefrom() and $__timeto()"
    if not time_column or expected_filter not in sql:
        issues.append(f"{source_name} WAF query must use {expected_filter} ({filename})")
    checked["mssql_waf"] += 1


def audit() -> dict[str, Any]:
    dcn = read_json(ROOT / "Other-Data" / "dashbord-dcn.json")
    wan = read_json(ROOT / "Other-Data" / "dashboard-mci-wan.json")
    registry = read_json(ROOT / "config" / "collector.json")
    history = read_json(ROOT / "history_collector" / "config.json")
    rows = [row for row in (registry.get("series") or []) if isinstance(row, dict)]
    dcn_rows = [row for row in rows if row.get("dashboard_source") == "mci-dc"]
    wan_rows = [row for row in rows if row.get("dashboard_source") == "mci-wan"]
    history_files = {
        Path(str(item)).name.casefold()
        for item in (history.get("source") or {}).get("panel_files") or []
    }
    query_dir = ROOT / str((history.get("source") or {}).get("queries_dir") or "config/queries")
    issues: list[str] = []
    checked = {"mysql": 0, "mssql_waf": 0}

    dcn_queries = panel_queries(dcn)
    dcn_itemids = {
        str(query["itemid"])
        for query in dcn_queries
        if query["itemid"] and query["group"].casefold() == "mysql"
    }
    dcn_registered = {str(row.get("itemid")) for row in dcn_rows if row.get("itemid")}
    if len((dcn.get("spec") or {}).get("elements") or {}) != 12 or len(dcn_queries) != 80 or len(dcn_itemids) != 64:
        issues.append(
            "DCN source topology changed: expected 12 panels, 80 query references and 64 unique itemids"
        )
    for itemid in sorted(dcn_itemids - dcn_registered):
        issues.append(f"DCN itemid {itemid} has no Registry mapping")
    for row in dcn_rows:
        if row.get("enabled") is not True:
            issues.append(f"DCN source series is disabled: {row.get('series_id')}")
            continue
        audit_registry_query(row, "DCN", query_dir, history_files, issues, checked)

    wan_queries = panel_queries(wan)
    wan_mysql = [
        query for query in wan_queries
        if query["group"].casefold() == "mysql" and query["itemid"]
    ]
    wan_itemids = {str(query["itemid"]) for query in wan_mysql}
    wan_registered = {
        str(row.get("itemid")) for row in wan_rows
        if row.get("itemid") and row.get("enabled") is True
    }
    waf_by_panel: dict[int, list[dict[str, Any]]] = {}
    for row in wan_rows:
        if row.get("itemid"):
            continue
        try:
            panel_id = int(row.get("dashboard_panel_id"))
        except (TypeError, ValueError):
            continue
        waf_by_panel.setdefault(panel_id, []).append(row)
    if len((wan.get("spec") or {}).get("elements") or {}) != 16 or len(wan_queries) != 66:
        issues.append("MCI-WAN source topology changed: expected 16 panels and 66 query references")
    if len(wan_itemids) != 62:
        issues.append(f"MCI-WAN unique MySQL itemid count changed: {len(wan_itemids)}")
    for itemid in sorted(wan_itemids - wan_registered):
        issues.append(f"MCI-WAN MySQL itemid {itemid} has no enabled Registry mapping")
    if len(waf_by_panel.get(35, [])) != 5:
        issues.append(
            f"MCI-WAN TDC WAF panel 35 expected 5 policy series, found {len(waf_by_panel.get(35, []))}"
        )
    if len(waf_by_panel.get(36, [])) != 7:
        issues.append(
            f"MCI-WAN BDC WAF panel 36 expected 7 policy series, found {len(waf_by_panel.get(36, []))}"
        )
    for row in wan_rows:
        if row.get("enabled") is not True:
            issues.append(f"MCI-WAN source series is disabled: {row.get('series_id')}")
            continue
        audit_registry_query(row, "MCI-WAN", query_dir, history_files, issues, checked)

    return {
        "dcn": {
            "panels": len((dcn.get("spec") or {}).get("elements") or {}),
            "query_references": len(dcn_queries),
            "unique_itemids": len(dcn_itemids),
            "registered_series": len(dcn_rows),
        },
        "mci_wan": {
            "panels": len((wan.get("spec") or {}).get("elements") or {}),
            "query_references": len(wan_queries),
            "unique_mysql_itemids": len(wan_itemids),
            "registered_series": len(wan_rows),
            "waf_policy_series": len(waf_by_panel.get(35, [])) + len(waf_by_panel.get(36, [])),
        },
        "history_query_files": len(history_files),
        "audited_mysql_queries": checked["mysql"],
        "audited_mssql_waf_queries": checked["mssql_waf"],
        "issues": issues,
    }


def main() -> int:
    try:
        result = audit()
    except Exception as exc:
        print(f"Dashboard source audit failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["issues"]:
        print("Source dashboard coverage is incomplete.", file=sys.stderr)
        return 1
    print("All DCN and MCI-WAN source panels, Registry entries and History query files are covered.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
