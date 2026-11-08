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
        filename = Path(str(row.get("query_file") or "")).name
        if not filename or not (query_dir / filename).is_file():
            issues.append(f"DCN query file missing: {filename or row.get('series_id')}")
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
    for row in wan_rows:
        if row.get("enabled") is not True:
            issues.append(f"MCI-WAN source series is disabled: {row.get('series_id')}")
            continue
        filename = Path(str(row.get("query_file") or "")).name
        if not filename or not (query_dir / filename).is_file():
            issues.append(f"MCI-WAN query file missing: {filename or row.get('series_id')}")
        if filename.casefold() not in history_files:
            issues.append(f"MCI-WAN query not selected for History Collector: {filename}")

    # Query health: source coverage alone is not enough if an enabled
    # Registry entry contains a broken SQL macro or an unbounded latest-point query.
    waf_rows = [
        row for row in wan_rows
        if not row.get("itemid") and int(row.get("dashboard_panel_id") or 0) in {35, 36}
    ]
    waf_valid = 0
    for row in waf_rows:
        filename = Path(str(row.get("query_file") or "")).name
        query_path = query_dir / filename
        try:
            definition = read_json(query_path)
            history_cfg = definition.get("history") or {}
            sql_values = [
                str(query.get("rawSql") or "")
                for query in definition.get("queries") or []
                if isinstance(query, dict)
            ]
            if history_cfg.get("filter_mode") != "grafana_time_bounds":
                issues.append(f"WAF query must use grafana_time_bounds: {filename}")
            if not sql_values:
                issues.append(f"WAF query has no SQL statements: {filename}")
            for sql in sql_values:
                normalized_sql = sql.casefold()
                if "$__timefilter(dateadd(" in normalized_sql:
                    issues.append(f"WAF query contains unsafe nested $__timeFilter(DATEADD(...)): {filename}")
                if "$__timefrom()" not in normalized_sql or "$__timeto()" not in normalized_sql:
                    issues.append(f"WAF query is missing explicit Grafana time bounds: {filename}")
                if "dateadd(minute, -210, dt) between $__timefrom() and $__timeto()" not in normalized_sql:
                    issues.append(f"WAF query time bounds do not match the shifted dt expression: {filename}")
            if history_cfg.get("filter_mode") == "grafana_time_bounds" and sql_values and all(
                "$__timefilter(dateadd(" not in sql.casefold()
                and "$__timefrom()" in sql.casefold()
                and "$__timeto()" in sql.casefold()
                for sql in sql_values
            ):
                waf_valid += 1
        except (OSError, ValueError, TypeError) as exc:
            issues.append(f"Cannot validate WAF query {filename}: {exc}")

    mysql_query_checks = 0
    rows_by_itemid = {
        str(row.get("itemid")): row for row in wan_rows if row.get("itemid")
    }
    for itemid, row in sorted(rows_by_itemid.items()):
        filename = Path(str(row.get("query_file") or "")).name
        try:
            definition = read_json(query_dir / filename)
            queries = definition.get("queries") or []
            if len(queries) != 1 or not isinstance(queries[0], dict):
                issues.append(f"MCI-WAN itemid {itemid} must have exactly one live query: {filename}")
                continue
            query = queries[0]
            sql = str(query.get("rawSql") or "")
            normalized_sql = sql.casefold()
            if "order by clock desc limit 10" not in normalized_sql:
                issues.append(f"MCI-WAN itemid {itemid} query must order newest-first and limit live reads to 10: {filename}")
            if not re.search(r"clock\s*\*\s*1000", normalized_sql):
                issues.append(f"MCI-WAN itemid {itemid} query must expose clock*1000 timestamp: {filename}")
            itemid_pattern = r"\bitemid\s*=\s*'?" + re.escape(itemid) + r"'?(?:\b|$)"
            if not re.search(itemid_pattern, normalized_sql):
                issues.append(f"MCI-WAN itemid predicate mismatch; expected {itemid}: {filename}")
            if "zabbix.history_uint" not in normalized_sql:
                issues.append(f"MCI-WAN itemid {itemid} query history table changed; verify Zabbix value_type: {filename}")
            alias_match = re.search(r"\bvalue\s+as\s+(?:'([^']+)'|`([^`]+)`|\[([^\]]+)\])", sql, re.IGNORECASE)
            expected_aliases = [str(value).strip() for value in row.get("value_field_names") or [] if str(value).strip()]
            actual_alias = next((value for value in alias_match.groups() if value), None) if alias_match else None
            if expected_aliases and actual_alias and actual_alias.casefold() not in {v.casefold() for v in expected_aliases}:
                issues.append(f"MCI-WAN itemid {itemid} query alias mismatch: {actual_alias!r} not in Registry aliases: {expected_aliases!r}")
            if (
                "order by clock desc limit 10" in normalized_sql
                and "zabbix.history_uint" in normalized_sql
                and re.search(r"clock\s*\*\s*1000", normalized_sql)
                and re.search(itemid_pattern, normalized_sql)
            ):
                mysql_query_checks += 1
        except (OSError, ValueError, TypeError, IndexError) as exc:
            issues.append(f"Cannot validate MCI-WAN query for itemid {itemid}: {exc}")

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
        "query_health": {
            "waf_queries_checked": len(waf_rows),
            "waf_queries_valid": waf_valid,
            "mci_wan_latest_queries_checked": len(rows_by_itemid),
            "mci_wan_latest_queries_valid": mysql_query_checks,
        },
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
