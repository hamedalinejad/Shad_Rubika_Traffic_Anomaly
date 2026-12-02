"""Deeply audit all four checked-in Grafana exports against the live Collector Registry.

The export's rawSql is authoritative when rawQuery=true. Query-builder state is
still inspected and reported because stale whereString/whereJsonTree values can
silently change a dashboard if somebody switches back to builder mode.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DASHBOARDS = (
    ("mci-dc", "Other-Data/grafana-mci-dcn.json", "GTPdwOL4k"),
    ("mci-wan", "Other-Data/grafana-mci-wan.json", "siRpZy14z"),
    ("rubika", "Other-Data/grafana-rubika.json", "5oujDq14k"),
    ("keyhan", "Other-Data/grafana-keyhan-users.json", "mCkqe264k"),
)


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


def _sql_itemid(sql: str) -> str | None:
    # One ItemID may appear in both branches of the approved numeric-table UNION.
    matches = list(dict.fromkeys(
        re.findall(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
    ))
    return matches[0] if len(matches) == 1 else None


def _builder_itemids(value: Any) -> list[str]:
    """Read itemid values from both query-builder text and its structured tree."""
    found: list[str] = []
    if isinstance(value, dict):
        where = value.get("whereString")
        if isinstance(where, str):
            found.extend(re.findall(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", where, re.IGNORECASE))
        props = value.get("properties")
        if isinstance(props, dict) and str(props.get("field") or "").casefold() == "itemid":
            raw = props.get("value")
            if isinstance(raw, list):
                found.extend(str(x) for x in raw if str(x).isdigit())
            elif raw is not None and str(raw).isdigit():
                found.append(str(raw))
        for child in value.values():
            found.extend(_builder_itemids(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_builder_itemids(child))
    return list(dict.fromkeys(found))


def _device_scope(sql: str) -> str | None:
    matches = re.findall(
        r"\b(?:and|where)\s+device\s*(=|like)\s*'([^']+)'",
        sql,
        re.IGNORECASE,
    )
    if not matches:
        return None
    operator, value = matches[-1]
    return f"{operator.upper()} {value}".casefold()


def _query_shape(sql: str, group: str) -> str:
    text = sql.casefold()
    if group.casefold() in {"mssql", "sqlserver"} and "waf_history" in text:
        return "waf_policy_discovery"
    if "$timeshift" in text:
        return "historical_comparison"
    if re.search(r"\border\s+by\s+value\s+desc\b", text):
        return "max_stat"
    if not re.search(r"\bclock\s*\*\s*1000\b|\bfrom_unixtime\s*\(|\bselect\s+dt\b", text):
        if re.search(r"\border\s+by\s+clock\s+desc\b", text):
            return "current_stat"
        return "non_timeseries"
    return "timeseries"


def panel_queries(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract every panel query, including raw SQL and stale query-builder metadata."""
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
        data_spec = (panel.get("data") or {}).get("spec") or {}
        transformations = data_spec.get("transformations") or []
        for query_wrapper in data_spec.get("queries") or []:
            spec = (query_wrapper or {}).get("spec") or {}
            query = spec.get("query") or {}
            query_spec = query.get("spec") or {}
            sql = str(query_spec.get("rawSql") or "")
            builder_itemids = _builder_itemids(query_spec.get("sql") or {})
            raw_itemid = _sql_itemid(sql)
            group = str(query.get("group") or "").strip().casefold()
            output.append({
                "panel_id": panel_id,
                "panel_title": str(panel.get("title") or key),
                "panel_key": str(key),
                "panel_type": str((panel.get("vizConfig") or {}).get("group") or ""),
                "ref_id": str(spec.get("refId") or ""),
                "hidden": spec.get("hidden") is True,
                "group": group,
                "datasource_uid": str(
                    (query.get("datasource") or {}).get("name")
                    or (query.get("datasource") or {}).get("uid")
                    or ""
                ).strip(),
                "dataset": str(query_spec.get("dataset") or ""),
                "table": str(query_spec.get("table") or ""),
                "raw_query": query_spec.get("rawQuery") is True,
                "raw_sql": sql,
                "itemid": raw_itemid,
                "builder_itemids": builder_itemids,
                "alias": _sql_alias(sql),
                "device_scope": _device_scope(sql),
                "shape": _query_shape(sql, group),
                "transformations": [
                    str(item.get("group") or "")
                    for item in transformations
                    if isinstance(item, dict)
                ],
                "transformation_specs": transformations,
            })
    return output


def audit_mysql_query_file(
    path: Path,
    row: dict[str, Any],
    *,
    expected_ref: str | None = None,
) -> list[str]:
    """Validate one bounded, latest-sample MySQL query used by a Collector series."""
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
    actual_itemid = _sql_itemid(sql)
    actual_alias = _sql_alias(sql)
    if datasource.get("type") != "mysql":
        issues.append(f"{path.name}: datasource.type must be mysql")
    if not expected_uid or actual_uid != expected_uid:
        issues.append(f"{path.name}: datasource UID {actual_uid!r} does not match Registry UID {expected_uid!r}")
    if query.get("rawQuery") is not True:
        issues.append(f"{path.name}: rawQuery must be true for the checked-in rawSql to be authoritative")
    if actual_itemid != expected_itemid:
        issues.append(f"{path.name}: SQL itemid {actual_itemid!r} does not match Registry itemid {expected_itemid!r}")
    if not actual_alias or actual_alias.casefold() != expected_alias.casefold():
        issues.append(f"{path.name}: SQL value alias {actual_alias!r} does not match Registry axis_name {expected_alias!r}")
    history_tables = {
        table.casefold()
        for table in re.findall(
            r"\b(?:from|join)\s+zabbix\s*\.\s*(history(?:_uint)?)\b",
            sql,
            re.IGNORECASE,
        )
    }
    if history_tables == {"history", "history_uint"}:
        if not re.search(r"\bfrom\s+zabbix\s*\.\s*items\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: value_type-aware SQL must resolve items.value_type")
        if not re.search(r"\bleft\s+join\s+zabbix\s*\.\s*history\s+as\s+h\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: value_type-aware SQL must left-join zabbix.history")
        if not re.search(r"\bleft\s+join\s+zabbix\s*\.\s*history_uint\s+as\s+hu\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: value_type-aware SQL must left-join zabbix.history_uint")
        if not re.search(r"\bi\.\s*value_type\s*=\s*0\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: float history join must be gated by value_type=0")
        if not re.search(r"\bi\.\s*value_type\s*=\s*3\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: unsigned history join must be gated by value_type=3")
        if not re.search(r"\bcoalesce\s*\(", sql, re.IGNORECASE):
            issues.append(f"{path.name}: value_type-aware SQL must coalesce the selected numeric sample")
        if not re.search(r"\border\s+by\s+time\s+desc\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: value_type-aware SQL must order latest rows by time DESC")
        if set(row.get("collector_history_tables") or []) != history_tables:
            issues.append(f"{path.name}: Registry collector_history_tables must declare history and history_uint")
    elif history_tables == {"history_uint"}:
        if not re.search(r"\border\s+by\s+clock\s+desc\b", sql, re.IGNORECASE):
            issues.append(f"{path.name}: live SQL must include ORDER BY clock DESC")
    else:
        issues.append(f"{path.name}: unsupported Zabbix history table set {sorted(history_tables)}")
    if not re.search(r"\bclock\s*\*\s*1000\b", sql, re.IGNORECASE):
        issues.append(f"{path.name}: SQL must return epoch milliseconds")
    limit_match = re.search(r"\blimit\s+(\d+)\b", sql, re.IGNORECASE)
    if not limit_match:
        issues.append(f"{path.name}: live SQL must include a finite LIMIT")
    elif not 1 <= int(limit_match.group(1)) <= 100:
        issues.append(f"{path.name}: LIMIT must be between 1 and 100")
    if query.get("format") != "table":
        issues.append(f"{path.name}: Grafana query format must be table")
    if not str(query.get("refId") or "").strip():
        issues.append(f"{path.name}: query refId is required")
    if expected_ref and not str(expected_ref).strip():
        issues.append(f"{path.name}: expected source refId cannot be empty")
    return issues


def audit_waf_query_file(
    path: Path,
    row: dict[str, Any],
    *,
    expected_device_scope: str | None = None,
) -> list[str]:
    """Verify one per-policy MSSQL query against the source WAF panel contract."""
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
    expected_policy = str(row.get("policy_name") or row.get("axis_name") or "").strip()
    policy_match = re.search(r"\bpolicyname\s*=\s*'([^']+)'", sql, re.IGNORECASE)
    actual_policy = policy_match.group(1).strip() if policy_match else None
    if str(datasource.get("type") or "").casefold() != "mssql":
        issues.append(f"{path.name}: datasource.type must be mssql")
    if query.get("rawQuery") is not True:
        issues.append(f"{path.name}: rawQuery must be true")
    if not expected_uid or actual_uid != expected_uid:
        issues.append(f"{path.name}: datasource UID {actual_uid!r} does not match Registry UID {expected_uid!r}")
    if not actual_policy or actual_policy.casefold() != expected_policy.casefold():
        issues.append(f"{path.name}: SQL policyname {actual_policy!r} does not match Registry policy {expected_policy!r}")
    history = definition.get("history") or {}
    if history.get("filter_mode") != "grafana_from_to":
        issues.append(f"{path.name}: WAF history filter_mode must be grafana_from_to")
    if history.get("time_column") != "DATEADD(MINUTE, -210, dt)":
        issues.append(f"{path.name}: WAF history.time_column must use the canonical -210-minute expression")
    if sql.count("$__timeFrom()") != 1 or sql.count("$__timeTo()") != 1:
        issues.append(f"{path.name}: SQL must contain exactly one $__timeFrom() and one $__timeTo()")
    if "DATEADD(MINUTE, -210, dt) BETWEEN $__timeFrom() AND $__timeTo()" not in sql:
        issues.append(f"{path.name}: SQL must filter shifted dt with explicit Grafana time bounds")
    if "$__timeFilter(" in sql:
        issues.append(f"{path.name}: unsafe $__timeFilter macro must not wrap DATEADD")
    if not re.search(r"\border\s+by\s+dt\s+asc\b", sql, re.IGNORECASE):
        issues.append(f"{path.name}: WAF history must be ordered chronologically by dt ASC")
    if expected_device_scope:
        actual_scope = _device_scope(sql)
        if actual_scope != expected_device_scope.casefold():
            issues.append(
                f"{path.name}: device scope {actual_scope!r} does not match source panel scope {expected_device_scope!r}"
            )
    return issues


def _row_panel_ids(row: dict[str, Any]) -> set[int]:
    values = row.get("source_panel_ids")
    if not isinstance(values, list) or not values:
        values = [row.get("panel_id", row.get("dashboard_panel_id"))]
    out: set[int] = set()
    for value in values:
        try:
            out.add(int(value))
        except (TypeError, ValueError):
            pass
    return out


def _row_matches_mysql_query(row: dict[str, Any], query: dict[str, Any]) -> bool:
    if str(row.get("itemid") or "") != str(query.get("itemid") or ""):
        return False
    if int(query.get("panel_id") or -1) not in _row_panel_ids(row):
        return False
    expected_ref = str(row.get("source_query_ref_id") or "").strip()
    if expected_ref and expected_ref != str(query.get("ref_id") or ""):
        return False
    expected_alias = str(row.get("source_axis_alias") or row.get("axis_name") or "").strip().casefold()
    actual_alias = str(query.get("alias") or "").strip().casefold()
    if actual_alias and expected_alias and actual_alias != expected_alias:
        return False
    if not actual_alias and expected_alias:
        return str(query.get("panel_title") or "").strip().casefold() == expected_alias
    return True


def _rubika_exclusion_reason(query: dict[str, Any]) -> str | None:
    shape = query.get("shape")
    if shape == "historical_comparison":
        return "historical Timeshift comparison; not a new live source sample"
    if shape == "current_stat":
        return "single-value current/stat panel; the live time-series query is collected instead"
    if shape == "max_stat":
        return "maximum-value ranking panel; not a chronological live sample"
    return None


def audit_panel_transformations(
    name: str,
    dashboard: dict[str, Any],
    warnings: list[str],
) -> list[str]:
    """Inspect Grafana field conversions and calculated fields, not just SQL refs."""
    findings: list[str] = []
    for key, wrapped in ((dashboard.get("spec") or {}).get("elements") or {}).items():
        panel = (wrapped or {}).get("spec") or {}
        try:
            panel_id = int(panel.get("id"))
        except (TypeError, ValueError):
            continue
        title = str(panel.get("title") or key)
        data_spec = (panel.get("data") or {}).get("spec") or {}
        query_specs = [
            ((wrapper or {}).get("spec") or {}).get("query") or {}
            for wrapper in data_spec.get("queries") or []
        ]
        sql_by_alias: dict[str, list[str]] = defaultdict(list)
        itemids_by_alias: dict[str, set[str]] = defaultdict(set)
        all_sql: list[str] = []
        for query in query_specs:
            query_spec = query.get("spec") or {}
            sql = str(query_spec.get("rawSql") or "")
            all_sql.append(sql)
            alias = _sql_alias(sql)
            itemid = _sql_itemid(sql)
            if alias:
                sql_by_alias[alias.casefold()].append(sql)
                if itemid:
                    itemids_by_alias[alias.casefold()].add(itemid)

        for transform in data_spec.get("transformations") or []:
            if not isinstance(transform, dict):
                continue
            group = str(transform.get("group") or "")
            options = ((transform.get("spec") or {}).get("options") or {})
            if group == "convertFieldType":
                for conversion in options.get("conversions") or []:
                    if not isinstance(conversion, dict):
                        continue
                    target = str(conversion.get("targetField") or "").strip()
                    date_format = str(conversion.get("dateFormat") or "").strip()
                    if not target:
                        message = (
                            f"{name} panel {panel_id} ({title}) has convertFieldType with an empty targetField"
                        )
                        findings.append(message)
                        warnings.append(message)
                        continue
                    if target.casefold() == "clock*1000":
                        projections = []
                        for sql in all_sql:
                            match = re.search(r"\bSELECT\b(.*?)\bFROM\b", sql, re.IGNORECASE | re.DOTALL)
                            if match:
                                projections.append(match.group(1))
                        if not any(re.search(r"\bclock\s*\*\s*1000\b", projection, re.IGNORECASE) for projection in projections):
                            if not any("$timeshift" in sql.casefold() for sql in all_sql):
                                message = (
                                    f"{name} panel {panel_id} ({title}) converts clock*1000, "
                                    "but no source query SELECTs that field"
                                )
                                findings.append(message)
                                warnings.append(message)
                    if "from_unixtime" in target.casefold() and date_format:
                        sql_formats = [
                            match.group(1)
                            for sql in all_sql
                            for match in re.finditer(
                                r"FROM_UNIXTIME\s*\(\s*clock\s*,\s*'([^']+)'",
                                sql,
                                re.IGNORECASE,
                            )
                        ]
                        for sql_format in sql_formats:
                            incompatible = (
                                ("%y" in sql_format.casefold() and "YYYY" in date_format)
                                or ("%h" in sql_format.casefold() and "HH" in date_format)
                                or (" - " in sql_format and " - " not in date_format)
                            )
                            if incompatible:
                                message = (
                                    f"{name} panel {panel_id} ({title}) date conversion mismatch: "
                                    f"MySQL FROM_UNIXTIME format={sql_format!r}, Grafana dateFormat={date_format!r}"
                                )
                                findings.append(message)
                                warnings.append(message)
                                break
            elif group == "calculateField":
                reduce = options.get("reduce") or {}
                included = [
                    str(value).strip().casefold()
                    for value in reduce.get("include") or []
                    if str(value).strip()
                ]
                if not included:
                    continue
                duplicates = {
                    alias: sorted(values)
                    for alias, values in itemids_by_alias.items()
                    if alias in included and len(values) == 1
                }
                id_to_aliases: dict[str, list[str]] = defaultdict(list)
                for alias in included:
                    for itemid in itemids_by_alias.get(alias, set()):
                        id_to_aliases[itemid].append(alias)
                repeated = {
                    itemid: aliases for itemid, aliases in id_to_aliases.items()
                    if len(aliases) > 1
                }
                if repeated:
                    message = (
                        f"{name} panel {panel_id} ({title}) calculateField includes duplicate source ItemID(s) "
                        f"{repeated}; the reduceRow sum double-counts those inputs"
                    )
                    findings.append(message)
                    warnings.append(message)
                else:
                    message = (
                        f"{name} panel {panel_id} ({title}) calculates a derived sum from "
                        f"{len(included)} raw fields; Collector stores the raw inputs, not a separate derived series"
                    )
                    findings.append(message)
                    warnings.append(message)
    return findings


def _dashboard_summary(
    name: str,
    dashboard: dict[str, Any],
    queries: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    warnings: list[str],
    issues: list[str],
) -> dict[str, Any]:
    mysql_queries = [q for q in queries if q["group"] == "mysql" and q["itemid"]]
    waf_queries = [q for q in queries if q["shape"] == "waf_policy_discovery"]
    mapped: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for query in queries:
        if query["shape"] == "waf_policy_discovery":
            excluded.append({
                "panel_id": query["panel_id"], "ref_id": query["ref_id"],
                "reason": "aggregate top-policy discovery query; expanded into per-policy Collector series",
            })
            continue
        candidates = [row for row in rows if _row_matches_mysql_query(row, query)]
        if candidates:
            mapped.append(query)
            continue
        if name == "rubika":
            reason = _rubika_exclusion_reason(query)
            if reason:
                excluded.append({
                    "panel_id": query["panel_id"], "ref_id": query["ref_id"],
                    "reason": reason,
                })
                continue
        unresolved.append(query)

    for query in unresolved:
        message = (
            f"{name} source query has no exact Collector mapping: "
            f"panel={query['panel_id']} ref={query['ref_id']} "
            f"itemid={query['itemid']!r} alias={query['alias']!r} "
            f"shape={query['shape']}"
        )
        # A source-side duplicate identity is a warning until the authoritative
        # ItemID is confirmed; never fabricate a replacement ItemID in Collector.
        if query["itemid"] and any(
            other is not query
            and other["panel_id"] == query["panel_id"]
            and other["itemid"] == query["itemid"]
            for other in mysql_queries
        ):
            warnings.append(message + " (duplicate ItemID in same source panel; needs Grafana/Zabbix confirmation)")
        else:
            issues.append(message)

    # Query-builder metadata can be stale even though rawQuery=true means Grafana
    # executes rawSql. Surface every mismatch without confusing it with executed SQL.
    builder_mismatches = [
        q for q in queries
        if q["raw_query"] and q["itemid"]
        and q["builder_itemids"]
        and q["itemid"] not in q["builder_itemids"]
    ]
    if builder_mismatches:
        warnings.append(
            f"{name}: {len(builder_mismatches)} rawQuery=true entries have stale query-builder itemid metadata; rawSql remains execution source"
        )

    # Detect duplicate item IDs with different aliases in the same panel.
    # Timeshift comparison refs intentionally reuse the same ItemID under the
    # label "Old data"; they are not a second live measurement identity.
    by_panel_item: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for query in mysql_queries:
        if query["shape"] != "historical_comparison":
            by_panel_item[(query["panel_id"], str(query["itemid"]))].append(query)
    for (panel_id, itemid), group in by_panel_item.items():
        if len(group) > 1 and len({str(q["alias"] or "").casefold() for q in group}) > 1:
            refs = ", ".join(f"{q['ref_id']}={q['alias']}" for q in group)
            warnings.append(
                f"{name}: panel {panel_id} maps ItemID {itemid} to multiple aliases ({refs}); verify source ItemID assignment"
            )

    return {
        "uid": str((dashboard.get("metadata") or {}).get("name") or dashboard.get("uid") or ""),
        "panels": len((dashboard.get("spec") or {}).get("elements") or {}),
        "query_references": len(queries),
        "mysql_time_series_references": len(mysql_queries),
        "unique_mysql_itemids": len({str(q["itemid"]) for q in mysql_queries}),
        "registered_series": len(rows),
        "mapped_query_references": len(mapped),
        "explicitly_excluded_query_references": len(excluded),
        "unresolved_query_references": len(unresolved),
        "waf_aggregate_references": len(waf_queries),
        "builder_state_mismatches": len(builder_mismatches),
        "excluded": excluded,
        "unresolved": [
            {
                "panel_id": q["panel_id"], "panel_title": q["panel_title"],
                "ref_id": q["ref_id"], "itemid": q["itemid"],
                "alias": q["alias"], "shape": q["shape"],
            }
            for q in unresolved
        ],
    }


def audit() -> dict[str, Any]:
    dashboards: dict[str, dict[str, Any]] = {}
    source_queries: dict[str, list[dict[str, Any]]] = {}
    issues: list[str] = []
    warnings: list[str] = []
    for name, relative_path, expected_uid in DASHBOARDS:
        dashboard = read_json(ROOT / relative_path)
        actual_uid = str((dashboard.get("metadata") or {}).get("name") or dashboard.get("uid") or "")
        if actual_uid != expected_uid:
            issues.append(f"{relative_path}: dashboard UID {actual_uid!r} != expected {expected_uid!r}")
        dashboards[name] = dashboard
        source_queries[name] = panel_queries(dashboard)

    registry = read_json(ROOT / "config" / "collector.json")
    v4_registry = read_json(ROOT / "collector_v4" / "registry.json")
    v4_series_ids = {
        str(graph.get("series_id") or "")
        for graph in (v4_registry.get("graphs") or [])
        if graph.get("series_id")
    }
    history = read_json(ROOT / "history_collector" / "config.json")
    rows = [row for row in (registry.get("series") or []) if isinstance(row, dict)]
    history_files = {
        Path(str(item)).name.casefold()
        for item in (history.get("source") or {}).get("panel_files") or []
    }
    query_dir = ROOT / str((history.get("source") or {}).get("queries_dir") or "config/queries")

    source_rows = {
        "mci-dc": [row for row in rows if row.get("dashboard_source") == "mci-dc"],
        "mci-wan": [row for row in rows if row.get("dashboard_source") == "mci-wan"],
        "rubika": [row for row in rows if row.get("dashboard_uid") == "5oujDq14k"],
        "keyhan": [row for row in rows if row.get("dashboard_uid") == "mCkqe264k"],
    }

    summaries: dict[str, Any] = {}
    for name in ("mci-dc", "mci-wan", "rubika", "keyhan"):
        summaries[name] = _dashboard_summary(
            name, dashboards[name], source_queries[name], source_rows[name],
            warnings=warnings, issues=issues,
        )
        summaries[name]["transformation_findings"] = audit_panel_transformations(
            name, dashboards[name], warnings
        )

    # Validate every Registry row's exact dashboard identity and its executable
    # Collector query file. Do not let a matching ItemID on another panel mask drift.
    query_file_count = 0
    history_selected = 0
    live_only = []
    for row in rows:
        sid = str(row.get("series_id") or "?")
        uid = str(row.get("dashboard_uid") or "")
        source_name = next((name for name, _, expected in DASHBOARDS if expected == uid), None)
        if source_name is None:
            continue
        if row.get("enabled") is not True:
            if sid in v4_series_ids:
                warnings.append(f"{sid}: intentionally disabled in the legacy Collector; Formula V4 owns this source stream")
            else:
                issues.append(f"{sid}: registered source series is disabled")
        if not row.get("datasource_uid"):
            issues.append(f"{sid}: datasource_uid is missing")
        if not row.get("datasource_type"):
            issues.append(f"{sid}: datasource_type is missing")
        filename = Path(str(row.get("query_file") or "")).name
        query_path = query_dir / filename if filename else None
        if query_path is None or not query_path.is_file():
            issues.append(f"{sid}: query file missing: {filename or '<empty>'}")
            continue
        query_file_count += 1
        if str(row.get("datasource_type") or "").casefold() == "mssql":
            panel_id = int(row.get("dashboard_panel_id") or row.get("panel_id") or 0)
            panel_queries_for_row = [
                q for q in source_queries[source_name]
                if q["panel_id"] == panel_id and q["shape"] == "waf_policy_discovery"
            ]
            if not panel_queries_for_row:
                issues.append(f"{sid}: no WAF source panel query found for panel {panel_id}")
            expected_scope = panel_queries_for_row[0]["device_scope"] if panel_queries_for_row else None
            issues.extend(audit_waf_query_file(query_path, row, expected_device_scope=expected_scope))
        else:
            issues.extend(audit_mysql_query_file(query_path, row))
            matching = [
                q for q in source_queries[source_name]
                if _row_matches_mysql_query(row, q)
            ]
            if not matching:
                issues.append(
                    f"{sid}: no exact source query match for panel(s)={sorted(_row_panel_ids(row))}, "
                    f"ref={row.get('source_query_ref_id')!r}, itemid={row.get('itemid')!r}"
                )
            else:
                source_aliases = {
                    str(q.get("alias") or "").strip()
                    for q in matching if q.get("alias")
                }
                expected_source_alias = str(row.get("source_axis_alias") or row.get("axis_name") or "").strip()
                if source_aliases and expected_source_alias and expected_source_alias not in source_aliases:
                    warnings.append(
                        f"{sid}: source dashboard alias {sorted(source_aliases)!r} differs from source identity alias {expected_source_alias!r}"
                    )
                canonical_axis = str(row.get("axis_name") or "").strip()
                preserved_source_alias = str(row.get("source_axis_alias") or "").strip()
                if preserved_source_alias and canonical_axis and preserved_source_alias.casefold() != canonical_axis.casefold():
                    warnings.append(
                        f"{sid}: source export alias {preserved_source_alias!r} differs from canonical Collector axis {canonical_axis!r}; Collector query file uses the canonical axis"
                    )

        if row.get("enabled") is True:
            if filename.casefold() in history_files:
                history_selected += 1
            else:
                live_only.append(sid)
        # A note that says retired/disabled while enabled=true is contradictory metadata.
        note_text = " ".join(
            str(row.get(key) or "")
            for key in ("note", "disabled_reason")
        ).casefold()
        if row.get("enabled") is True and re.search(r"\b(retired|disabled|not collected)\b", note_text):
            warnings.append(f"{sid}: enabled=true conflicts with retired/disabled wording in Registry notes")

    if live_only:
        issues.append(
            f"{len(live_only)} enabled Collector series are missing from History Collector selection: "
            + ", ".join(live_only)
        )

    # Explicit topology expectations protect against silently truncated exports.
    expected_topology = {
        "mci-dc": (12, 80, 64),
        "mci-wan": (16, 66, 62),
        "rubika": (29, 37, 12),
        "keyhan": (1, 12, 12),
    }
    for name, (panels, refs, unique_ids) in expected_topology.items():
        summary = summaries[name]
        if summary["panels"] != panels or summary["query_references"] != refs:
            issues.append(
                f"{name} source topology changed: expected {panels} panels/{refs} refs, "
                f"found {summary['panels']}/{summary['query_references']}"
            )
        if summary["unique_mysql_itemids"] != unique_ids:
            issues.append(
                f"{name} unique ItemID topology changed: expected {unique_ids}, "
                f"found {summary['unique_mysql_itemids']}"
            )

    # Every Registry identity must be unique at the data-source level; duplicate
    # source IDs in different panels are allowed only when explicitly listed in
    # source_panel_ids (for example the mirrored DCN panels 11 and 12).
    identity_counts = Counter(
        (
            str(row.get("dashboard_uid") or ""),
            str(row.get("datasource_uid") or ""),
            str(row.get("itemid") or ""),
            str(row.get("axis_name") or "").casefold(),
        )
        for row in rows if row.get("itemid")
    )
    for identity, count in identity_counts.items():
        if count > 1:
            issues.append(f"duplicate Registry source identity appears {count} times: {identity!r}")

    return {
        "registry_version": registry.get("version"),
        "registry_series": len(rows),
        "enabled_series": sum(1 for row in rows if row.get("enabled") is True),
        "query_files_validated": query_file_count,
        "history_query_files": len(history_files),
        "registry_series_selected_for_history": history_selected,
        "live_only_series": live_only,
        "dashboards": summaries,
        "warnings": warnings,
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
    print("All four source dashboards and their Collector query definitions were audited.")
    if result["warnings"]:
        print(f"Source audit completed with {len(result['warnings'])} warning(s); review the warning list.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
