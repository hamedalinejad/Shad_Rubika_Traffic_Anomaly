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


def _sql_alias(sql: str) -> str | None:
    pattern = re.compile(
        r"\bvalue\s+as\s+(?:'([^']+)'|\"([^\"]+)\"|\x60([^\x60]+)\x60|\[([^\]]+)\])",
        re.IGNORECASE,
    )
    match = pattern.search(sql)
    if not match:
        return None
    return next((value.strip() for value in match.groups() if value is not None), None)


def audit_mysql_query_file(path: Path, row: dict[str, Any]) -> list[str]:
    """Verify a Registry MySQL series still matches its checked-in query definition."""
    issues: list[str] = []
    try:
        definition = read_json(path)
    except Exception as exc:
        return [f"{path.name}: cannot read query definition: {type(exc).__name__}: {exc}"]
    queries = definition.get("queries")
    if not isinstance(queries, list) or len(queries) != 1 or not isinstance(queries[0], dict):
        return [f"{path.name}: expected exactly one MySQL query for one Collector series"]
    query = queries[0]
    sql = str(query.get("rawSql") or "")
    datasource = query.get("datasource") or {}
    expected_itemid = str(row.get("itemid") or "").strip()
    expected_alias = str(row.get("axis_name") or "").strip()
    expected_uid = str(row.get("datasource_uid") or "").strip()
    actual_uid = str(datasource.get("uid") or "").strip()
    item_match = re.search(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
    actual_itemid = item_match.group(1) if item_match else None
    actual_alias = _sql_alias(sql)
    if str(datasource.get("type") or "").casefold() != "mysql":
        issues.append(f"{path.name}: datasource.type must be mysql")
    if not expected_uid or actual_uid != expected_uid:
        issues.append(f"{path.name}: datasource UID {actual_uid!r} does not match Registry UID {expected_uid!r}")
    if actual_itemid != expected_itemid:
        issues.append(f"{path.name}: SQL itemid {actual_itemid!r} does not match Registry itemid {expected_itemid!r}")
    if not actual_alias or actual_alias.casefold() != expected_alias.casefold():
        issues.append(f"{path.name}: SQL value alias {actual_alias!r} does not match Registry axis_name {expected_alias!r}")
    if not re.search(r"\bfrom\s+zabbix\s*\.\s*history_uint\b", sql, re.IGNORECASE):
        issues.append(f"{path.name}: SQL must read from zabbix.history_uint")
    if not re.search(r"\border\s+by\s+clock\s+desc\b", sql, re.IGNORECASE):
        issues.append(f"{path.name}: live SQL must include ORDER BY clock DESC to select the newest Zabbix rows")
    if not re.search(r"\blimit\s+\d+\b", sql, re.IGNORECASE):
        issues.append(f"{path.name}: live SQL must include a finite LIMIT")
    return issues


def audit_waf_query_file(path: Path, row: dict[str, Any]) -> list[str]:
    """Verify one fixed WAF policy query and its Grafana time-range contract."""
    issues: list[str] = []
    try:
        definition = read_json(path)
    except Exception as exc:
        return [f"{path.name}: cannot read WAF query definition: {type(exc).__name__}: {exc}"]
    queries = definition.get("queries")
    if not isinstance(queries, list) or len(queries) != 1 or not isinstance(queries[0], dict):
        return [f"{path.name}: expected exactly one WAF query for one Collector series"]
    query = queries[0]
    sql = str(query.get("rawSql") or "")
    datasource = query.get("datasource") or {}
    expected_uid = str(row.get("datasource_uid") or "").strip()
    actual_uid = str(datasource.get("uid") or "").strip()
    expected_policy = str(row.get("axis_name") or "").strip()
    policy_match = re.search(r"\bpolicyname\s*=\s*'([^']+)'", sql, re.IGNORECASE)
    actual_policy = policy_match.group(1).strip() if policy_match else None
    if str(datasource.get("type") or "").casefold() != "mssql":
        issues.append(f"{path.name}: datasource.type must be mssql")
    if not expected_uid or actual_uid != expected_uid:
        issues.append(f"{path.name}: datasource UID {actual_uid!r} does not match Registry UID {expected_uid!r}")
    if not actual_policy or actual_policy.casefold() != expected_policy.casefold():
        issues.append(f"{path.name}: SQL policyname {actual_policy!r} does not match Registry axis_name {expected_policy!r}")
    history = definition.get("history") or {}
    if history.get("filter_mode") != "grafana_from_to":
        issues.append(f"{path.name}: WAF history filter_mode must be grafana_from_to")
    if history.get("time_column") != "DATEADD(MINUTE, -210, dt)":
        issues.append(f"{path.name}: WAF history.time_column must use the canonical -210-minute expression")
    if "DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo()" not in sql:
        issues.append(f"{path.name}: SQL must filter the shifted dt expression with explicit Grafana time bounds")
    if "$__timeFilter(" in sql:
        issues.append(f"{path.name}: unsafe $__timeFilter macro must not wrap DATEADD")
    return issues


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
                "panel_title": str(panel.get("title") or key),
                "ref_id": str(spec.get("refId") or ""),
                "group": str(query.get("group") or ""),
                "datasource_uid": str((query.get("datasource") or {}).get("name") or (query.get("datasource") or {}).get("uid") or "").strip(),
                "dataset": str((query.get("spec") or {}).get("dataset") or ""),
                "table": str((query.get("spec") or {}).get("table") or ""),
                "itemid": itemid.group(1) if itemid else None,
                "alias": alias.group(1).strip() if alias else None,
            })
    return output


def audit() -> dict[str, Any]:
    dcn = read_json(ROOT / "Other-Data" / "grafana-mci-dcn.json")
    wan = read_json(ROOT / "Other-Data" / "grafana-mci-wan.json")
    rubika = read_json(ROOT / "Other-Data" / "grafana-rubika.json")
    keyhan = read_json(ROOT / "Other-Data" / "grafana-keyhan-users.json")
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
    source_dcn = {
        (str(query["itemid"]), str(query["alias"] or "").casefold()): query
        for query in dcn_queries
        if query["itemid"] and query["group"].casefold() == "mysql"
    }
    for row in dcn_rows:
        if row.get("enabled") is not True:
            issues.append(f"DCN source series is disabled: {row.get('series_id')}")
            continue
        filename = Path(str(row.get("query_file") or "")).name
        query_path = query_dir / filename if filename else None
        if query_path is None or not query_path.is_file():
            issues.append(f"DCN query file missing: {filename or row.get('series_id')}")
        else:
            issues.extend(audit_mysql_query_file(query_path, row))
        source_key = (str(row.get("itemid") or ""), str(row.get("axis_name") or "").casefold())
        source = source_dcn.get(source_key)
        if source is None:
            issues.append(f"DCN Registry identity has no matching source dashboard query: {source_key!r}")
        elif str(row.get("datasource_uid") or "") != source["datasource_uid"]:
            issues.append(f"DCN Registry datasource UID differs from source dashboard for {row.get('series_id')}")
        if filename.casefold() not in history_files:
            issues.append(f"DCN query not selected for History Collector: {filename}")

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
    source_wan = {
        (str(query["itemid"]), str(query["alias"] or "").casefold()): query
        for query in wan_mysql
        if query["itemid"]
    }
    for row in wan_rows:
        if row.get("enabled") is not True:
            issues.append(f"MCI-WAN source series is disabled: {row.get('series_id')}")
            continue
        filename = Path(str(row.get("query_file") or "")).name
        query_path = query_dir / filename if filename else None
        if query_path is None or not query_path.is_file():
            issues.append(f"MCI-WAN query file missing: {filename or row.get('series_id')}")
        elif row.get("itemid"):
            issues.extend(audit_mysql_query_file(query_path, row))
        else:
            issues.extend(audit_waf_query_file(query_path, row))
        if row.get("itemid"):
            source_key = (str(row.get("itemid") or ""), str(row.get("axis_name") or "").casefold())
            source = source_wan.get(source_key)
            if source is None:
                issues.append(f"MCI-WAN Registry identity has no matching source dashboard query: {source_key!r}")
            elif str(row.get("datasource_uid") or "") != source["datasource_uid"]:
                issues.append(f"MCI-WAN Registry datasource UID differs from source dashboard for {row.get('series_id')}")
        if filename.casefold() not in history_files:
            issues.append(f"MCI-WAN query not selected for History Collector: {filename}")

    # New Rubika regional and Keyhan dashboards are independent source exports.
    # Match the exact panel + itemid (not merely an itemid reused in other panels),
    # then verify the checked-in live query definition against the Registry row.
    additional_sources = (
        ("rubika", rubika, "5oujDq14k", "Rubika"),
        ("keyhan", keyhan, "mCkqe264k", "Keyhan"),
    )
    additional_summary: dict[str, Any] = {}
    for source_key, dashboard, expected_uid, source_label in additional_sources:
        actual_uid = str((dashboard.get("metadata") or {}).get("name") or "")
        if actual_uid != expected_uid:
            issues.append(f"{source_label} dashboard UID changed: expected {expected_uid!r}, found {actual_uid!r}")
        source_queries = panel_queries(dashboard)
        source_mysql = [
            query for query in source_queries
            if query["group"].casefold() == "mysql" and query["itemid"]
        ]
        source_rows = [
            row for row in rows
            if str(row.get("dashboard_uid") or "") == expected_uid
            and str(row.get("datasource_uid") or "").strip()
        ]
        source_by_panel_item = {
            (int(query["panel_id"]), str(query["itemid"])): query
            for query in source_mysql
        }
        for row in source_rows:
            sid = str(row.get("series_id") or "?")
            if row.get("enabled") is not True:
                issues.append(f"{source_label} source series is disabled: {sid}")
                continue
            try:
                panel_id = int(row.get("panel_id"))
            except (TypeError, ValueError):
                issues.append(f"{source_label} series {sid} has invalid/missing panel_id")
                continue
            itemid = str(row.get("itemid") or "")
            source = source_by_panel_item.get((panel_id, itemid))
            if source is None:
                issues.append(
                    f"{source_label} Registry identity has no matching source query: "
                    f"series={sid}, panel_id={panel_id}, itemid={itemid}"
                )
                continue
            expected_axis = str(row.get("axis_name") or "").strip()
            source_axis = str(source.get("alias") or source.get("panel_title") or "").strip()
            if source_axis.casefold() != expected_axis.casefold():
                issues.append(
                    f"{source_label} axis mismatch for {sid}: source={source_axis!r}, Registry={expected_axis!r}"
                )
            if str(row.get("datasource_uid") or "") != source["datasource_uid"]:
                issues.append(f"{source_label} Registry datasource UID differs from source dashboard for {sid}")
            filename = Path(str(row.get("query_file") or "")).name
            query_path = ROOT / "config" / "queries" / filename if filename else None
            if query_path is None or not query_path.is_file():
                issues.append(f"{source_label} query file missing: {filename or sid}")
            else:
                issues.extend(audit_mysql_query_file(query_path, row))
        additional_summary[source_key] = {
            "panels": len((dashboard.get("spec") or {}).get("elements") or {}),
            "query_references": len(source_queries),
            "mysql_itemids": len({str(query["itemid"]) for query in source_mysql}),
            "registered_series": len(source_rows),
        }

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
        "additional_dashboards": additional_summary,
        "history_query_files": len(history_files),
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
