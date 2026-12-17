"""PHASE D0 APIs: series, points, evaluations, baselines, rule config."""

from __future__ import annotations

import json
import hashlib
import difflib
import math
import os
import sqlite3
import re
import time
import threading
from contextlib import closing
from functools import wraps
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

def _find_project_root() -> Path:
    """Find the repository root when dashboard_api is imported from source or dist/."""
    candidates = [*Path(__file__).resolve().parents, Path.cwd(), *Path.cwd().parents]
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        if (
            (resolved / "config" / "collector.json").is_file()
            and (resolved / "config" / "core.json").is_file()
            and (resolved / "Other-Data").is_dir()
            and (resolved / "web-dashboard").is_dir()
        ):
            return resolved
    # If an asset directory is absent, still resolve the project root from its
    # canonical config + web-dashboard layout so diagnostics report the right path.
    for candidate in candidates:
        resolved = candidate.resolve()
        if (
            (resolved / "config" / "collector.json").is_file()
            and (resolved / "config" / "core.json").is_file()
            and (resolved / "web-dashboard").is_dir()
        ):
            return resolved
    return Path(__file__).resolve().parents[2]


ROOT = _find_project_root()

def _source_dashboard_path(filename: str) -> Path:
    """Resolve source exports from the repository or the packaged dashboard build."""
    candidates = (
        ROOT / "web-dashboard" / "dist" / "_server-assets" / "source-dashboards" / filename,
        ROOT / "Other-Data" / filename,
        ROOT / "web-dashboard" / "dist" / "Other-Data" / filename,
        Path(__file__).resolve().parents[1] / "source-dashboards" / filename,
    )
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])

def _canonicalize_rule_series_ids(section: Any, active_series_ids: set[str]) -> tuple[Any, list[dict[str, str]]]:
    """Repair unique near-match legacy IDs without guessing ambiguous mappings."""
    wrapped = isinstance(section, dict)
    source_rules = section.get("rules") if wrapped else section
    if not isinstance(source_rules, list):
        return section, []
    active = sorted(str(value) for value in active_series_ids)
    normalized = {re.sub(r"[^a-z0-9]", "", value.casefold()): value for value in active}
    aliases: list[dict[str, str]] = []
    def canonical(raw: Any) -> str:
        value = str(raw or "").strip()
        if value in active_series_ids:
            return value
        exact = normalized.get(re.sub(r"[^a-z0-9]", "", value.casefold()))
        if exact:
            aliases.append({"from": value, "to": exact})
            return exact
        ranked = sorted(((difflib.SequenceMatcher(None, value.casefold(), candidate.casefold()).ratio(), candidate) for candidate in active), reverse=True)
        if ranked and ranked[0][0] >= 0.94 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.04):
            aliases.append({"from": value, "to": ranked[0][1]})
            return ranked[0][1]
        return value
    result = []
    for raw_rule in source_rules:
        if not isinstance(raw_rule, dict):
            result.append(raw_rule)
            continue
        rule = dict(raw_rule)
        parameters = dict(rule.get("parameters") or {})
        by_series = parameters.get("by_series") or {}
        if isinstance(by_series, dict):
            repaired: dict[str, Any] = {}
            for raw_id, override in by_series.items():
                sid = canonical(raw_id)
                if sid in repaired:
                    raise ValueError("Multiple rule overrides resolve to the same canonical series_id=" + repr(sid))
                repaired[sid] = override
            parameters["by_series"] = repaired
        raw_ids = rule.get("series_ids")
        if isinstance(raw_ids, list):
            rule["series_ids"] = list(dict.fromkeys(canonical(value) for value in raw_ids))
        rule["parameters"] = parameters
        result.append(rule)
    return ({"rules": result} if wrapped else result), aliases

_CONFIG_WRITE_LOCK = threading.Lock()


def _serialize_config_write(function):
    """Prevent concurrent dashboard requests from losing config updates."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _CONFIG_WRITE_LOCK:
            return function(*args, **kwargs)
    return wrapped


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _positive_epoch_ms(value: Any) -> int | None:
    """Accept only exact positive integer epoch milliseconds; never truncate."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number <= 0 or number != number.to_integral_value():
        return None
    return int(number)


def _collector_series() -> list[dict[str, Any]]:
    cfg = _load_json(ROOT / "config" / "collector.json")
    v4_registry = _load_json(ROOT / "collector_v4" / "registry.json")
    v4_by_series = {
        str(graph.get("series_id") or "").strip(): graph
        for graph in (v4_registry.get("graphs") or [])
        if isinstance(graph, dict) and str(graph.get("series_id") or "").strip()
    }
    out = []
    for item in cfg.get("series") or []:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("series_id") or "").strip()
        if not sid:
            continue
        panel_title = str(item.get("panel_title") or sid).strip()
        axis_name = str(item.get("axis_name") or "").strip()
        normalize_label = lambda value: "".join(ch.lower() for ch in value if ch.isalnum())
        panel_key = normalize_label(panel_title)
        axis_key = normalize_label(axis_name)
        display_name = (
            f"{panel_title} · {axis_name}"
            if axis_name and axis_key and axis_key not in panel_key
            else panel_title
        )
        v4_graph = v4_by_series.get(sid, {})
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        poll_cfg = cfg.get("poll") if isinstance(cfg.get("poll"), dict) else {}
        source_interval = (
            schedule.get("source_interval_seconds")
            or item.get("source_interval_seconds")
            or item.get("interval_seconds")
            or poll_cfg.get("interval_seconds")
            or 120
        )
        expected_lag = schedule.get("expected_lag_seconds")
        if expected_lag is None:
            expected_lag = item.get("expected_lag_seconds")
        if expected_lag is None:
            expected_lag = (cfg.get("schedule") or {}).get("expected_lag_seconds")
        out.append({
            "series_id": sid,
            "display_name": str(item.get("display_name") or display_name or sid),
            "panel_title": panel_title,
            "axis_name": axis_name,
            "enabled": bool(item.get("enabled", True)),
            "status": "enabled" if item.get("enabled", True) else "disabled",
            "bus_table": item.get("bus_table") or item.get("table"),
            "baseline_folder": item.get("baseline_folder"),
            "interval_seconds": source_interval,
            "source_interval_seconds": source_interval,
            "expected_lag_seconds": expected_lag,
            "source_axis_alias": str(item.get("source_axis_alias") or ""),
            "semantic": str(v4_graph.get("semantic") or item.get("semantic") or ""),
            "unit": str(v4_graph.get("unit") or item.get("unit") or ""),
            "itemid": str(item.get("itemid") or ""),
            "panel_id": item.get("panel_id"),
            "dashboard_source": str(item.get("dashboard_source") or ""),
        })
    return out


def api_series() -> dict[str, Any]:
    series = _collector_series()
    return {
        "items": series,
        "count": len(series),
        "enabled_count": sum(1 for s in series if s.get("enabled")),
    }


def _resolve_config_path(raw: Any, default: str) -> Path:
    value = str(raw or default)
    path = Path(value).expanduser()
    candidate = path if path.is_absolute() else (ROOT / path)
    return Path(os.path.abspath(str(candidate)))


def _baseline_root() -> Path:
    cfg = _load_json(ROOT / "config" / "core.json")
    return _resolve_config_path((cfg.get("baseline") or {}).get("root"), "data/baseline")


def _resolve_bus_path() -> Path:
    coll = _load_json(ROOT / "config" / "collector.json")
    bus = coll.get("bus") or {}
    rel = bus.get("sqlite_path") or "data/collector/bus.sqlite"
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path


def _connect_readonly(db_path: Path, *, timeout: float = 15.0) -> sqlite3.Connection:
    """Open dashboard data stores read-only so UI traffic can never mutate them."""
    connection = sqlite3.connect(
        db_path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=timeout,
    )
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
    except Exception:
        connection.close()
        raise
    return connection



def api_dcn_dashboard(limit: int = 180) -> dict[str, Any]:
    """Render the original Grafana DCN panel topology from Collector Bus data."""
    dashboard_path = _source_dashboard_path("grafana-mci-dcn.json")
    if not dashboard_path.is_file():
        return {"status": "unavailable", "error": f"DCN source dashboard file is missing: {dashboard_path}", "panels": []}

    dashboard = _load_json(dashboard_path)
    registry = _load_json(ROOT / "config" / "collector.json")
    registry_rows = [
        row for row in (registry.get("series") or [])
        if isinstance(row, dict) and row.get("dashboard_source") == "mci-dc"
    ]
    by_identity: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in registry_rows:
        identity = (
            str(row.get("itemid") or "").strip(),
            str(row.get("axis_name") or "").strip().casefold(),
            str(row.get("datasource_uid") or "").strip(),
        )
        if all(identity):
            if identity in by_identity:
                raise ValueError(f"Duplicate DCN Registry identity: {identity!r}")
            by_identity[identity] = row

    try:
        limit = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        limit = 180

    db_path = _resolve_bus_path()
    conn: sqlite3.Connection | None = None
    if db_path.is_file():
        conn = _connect_readonly(db_path, timeout=15)

    series_cache: dict[str, dict[str, Any]] = {}

    def load_series(item: dict[str, Any] | None, itemid: str, alias: str) -> dict[str, Any]:
        if item is None:
            return {
                "series_id": None, "itemid": itemid, "label": alias,
                "enabled": False, "status": "unregistered", "reason": "no matching DCN Collector Registry entry",
                "points": [],
            }
        sid = str(item.get("series_id") or "").strip()
        if sid in series_cache:
            return series_cache[sid]
        result: dict[str, Any] = {
            "series_id": sid, "itemid": itemid, "label": alias,
            "enabled": item.get("enabled") is True, "status": "no_data", "reason": None,
            "points": [],
        }
        if item.get("enabled") is not True:
            result.update(status="disabled", reason="series is disabled in Collector Registry")
            series_cache[sid] = result
            return result
        table = str(item.get("bus_table") or "").strip()
        if conn is None:
            result.update(status="bus_unavailable", reason="Collector SQLite database is not available")
            series_cache[sid] = result
            return result
        if not table or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            result.update(status="invalid_registry", reason="invalid or missing Bus table in Collector Registry")
            series_cache[sid] = result
            return result
        try:
            columns = [str(row[1]) for row in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
            if not columns:
                result.update(status="table_missing", reason=f"Bus table {table} has not been created yet")
                series_cache[sid] = result
                return result
            column_set = set(columns)
            if "source_timestamp_ms" in column_set and "timestamp_ms" in column_set:
                ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)"
            elif "source_timestamp_ms" in column_set:
                ts_expr = "source_timestamp_ms"
            elif "timestamp_ms" in column_set:
                ts_expr = "timestamp_ms"
            else:
                result.update(status="invalid_bus_schema", reason="Bus table has no supported timestamp column")
                series_cache[sid] = result
                return result
            if "series_id" in column_set:
                rows = conn.execute(
                    f"SELECT * FROM [{table}] WHERE series_id = ? ORDER BY {ts_expr} DESC LIMIT ?",
                    (sid, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM [{table}] ORDER BY {ts_expr} DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            points = []
            for row in rows:
                data = dict(row)
                source_ts = data.get("source_timestamp_ms")
                if source_ts is None:
                    source_ts = data.get("timestamp_ms")
                timestamp_ms = _positive_epoch_ms(source_ts)
                if timestamp_ms is None:
                    continue
                raw_value = data.get("value_raw")
                if raw_value is None:
                    raw_value = data.get("value")
                if isinstance(raw_value, bool):
                    continue
                try:
                    value = float(raw_value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(value):
                    continue
                points.append({
                    "timestamp_ms": timestamp_ms,
                    "value": value,
                    "grid_status": data.get("grid_status") or "unknown",
                    "source_lag_seconds": data.get("source_lag_seconds"),
                })
            points.reverse()
            result["points"] = points
            result["status"] = "ready" if points else "no_data"
            result["reason"] = None if points else "no samples have been stored for this series yet"
        except sqlite3.Error as exc:
            result.update(status="query_error", reason=f"{type(exc).__name__}: {exc}")
        series_cache[sid] = result
        return result

    panels: list[dict[str, Any]] = []
    raw_query_count = 0
    elements = (dashboard.get("spec") or {}).get("elements") or {}
    try:
        for element_key, wrapper in elements.items():
            panel_spec = (wrapper or {}).get("spec") or {}
            query_wrappers = ((panel_spec.get("data") or {}).get("spec") or {}).get("queries") or []
            if not query_wrappers:
                continue
            try:
                panel_id = int(panel_spec.get("id"))
            except (TypeError, ValueError):
                match = re.search(r"panel-(\d+)", str(element_key))
                if not match:
                    continue
                panel_id = int(match.group(1))
            panel_series: list[dict[str, Any]] = []
            for query_wrapper in query_wrappers:
                raw_query_count += 1
                query_spec = (query_wrapper or {}).get("spec") or {}
                query = query_spec.get("query") or {}
                query_data = query.get("spec") or {}
                datasource = query.get("datasource") or {}
                datasource_uid = str(datasource.get("name") or datasource.get("uid") or "").strip()
                sql = str(query_data.get("rawSql") or "")
                item_match = re.search(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
                alias_match = re.search(r"\bvalue\s+AS\s+'([^']+)'", sql, re.IGNORECASE)
                if not item_match or not alias_match:
                    panel_series.append({
                        "series_id": None, "itemid": None, "label": "Unparsed Grafana query",
                        "enabled": False, "status": "invalid_source_query",
                        "reason": "query does not expose a supported itemid/value alias", "points": [],
                    })
                    continue
                itemid, alias = item_match.group(1), alias_match.group(1).strip()
                item = by_identity.get((itemid, alias.casefold(), datasource_uid))
                panel_series.append(load_series(item, itemid, alias))
            panels.append({
                "panel_id": panel_id,
                "title": str(panel_spec.get("title") or f"Panel {panel_id}"),
                "viz_type": str(((panel_spec.get("vizConfig") or {}).get("group") or "timeseries")),
                "series": panel_series,
            })
        panels.sort(key=lambda row: row["panel_id"])
        ready_series = [row for row in series_cache.values() if row.get("status") == "ready"]
        unique_source_count = len({
            (str(q.get("itemid") or ""), str(q.get("label") or "").casefold())
            for panel in panels for q in panel["series"] if q.get("itemid")
        })
        return {
            "status": "ok",
            "dashboard_title": str((dashboard.get("spec") or {}).get("title") or "DCN"),
            "dashboard_name": str((dashboard.get("metadata") or {}).get("name") or ""),
            "panel_count": len(panels),
            "raw_query_count": raw_query_count,
            "unique_series_count": unique_source_count,
            "registry_series_count": len(registry_rows),
            "ready_series_count": len(ready_series),
            "series_with_data_count": len(ready_series),
            "point_limit_per_series": limit,
            "panels": panels,
        }
    finally:
        if conn is not None:
            conn.close()




def api_mci_wan_dashboard(limit: int = 180) -> dict[str, Any]:
    """Reconstruct all MCI-WAN Grafana panels using the source JSON and Collector Bus."""
    dashboard_path = _source_dashboard_path("grafana-mci-wan.json")
    if not dashboard_path.is_file():
        return {"status": "unavailable", "error": f"MCI-WAN source dashboard file is missing: {dashboard_path}", "panels": []}
    dashboard = _load_json(dashboard_path)
    registry = _load_json(ROOT / "config" / "collector.json")
    registry_rows = [
        row for row in (registry.get("series") or [])
        if isinstance(row, dict) and row.get("dashboard_source") == "mci-wan"
    ]
    by_itemid: dict[str, dict[str, Any]] = {}
    waf_by_panel: dict[int, list[dict[str, Any]]] = {}
    for row in registry_rows:
        itemid = str(row.get("itemid") or "").strip()
        if itemid:
            if itemid in by_itemid:
                raise ValueError(f"Duplicate MCI-WAN Registry itemid: {itemid}")
            by_itemid[itemid] = row
        else:
            try:
                panel_id = int(row.get("dashboard_panel_id"))
            except (TypeError, ValueError):
                continue
            waf_by_panel.setdefault(panel_id, []).append(row)

    try:
        limit = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        limit = 180

    db_path = _resolve_bus_path()
    conn: sqlite3.Connection | None = None
    if db_path.is_file():
        conn = _connect_readonly(db_path, timeout=15)

    series_cache: dict[str, dict[str, Any]] = {}

    def load_row(row: dict[str, Any] | None, itemid: str | None, label: str) -> dict[str, Any]:
        if row is None:
            return {
                "series_id": None, "itemid": itemid, "label": label,
                "enabled": False, "status": "unregistered",
                "reason": "source signal has no matching MCI-WAN Collector Registry entry", "points": [],
            }
        sid = str(row.get("series_id") or "").strip()
        if sid in series_cache:
            return {**series_cache[sid], "label": label or series_cache[sid]["label"]}
        result: dict[str, Any] = {
            "series_id": sid, "itemid": itemid, "label": label or str(row.get("axis_name") or sid),
            "enabled": row.get("enabled") is True, "status": "no_data", "reason": None, "points": [],
        }
        if row.get("enabled") is not True:
            result.update(status="disabled", reason="series is disabled in Collector Registry")
            series_cache[sid] = result
            return {**result, "label": label or result["label"]}
        table = str(row.get("bus_table") or "").strip()
        if conn is None:
            result.update(status="bus_unavailable", reason="Collector SQLite database is not available")
            series_cache[sid] = result
            return {**result, "label": label or result["label"]}
        if not table or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            result.update(status="invalid_registry", reason="invalid or missing Bus table in Collector Registry")
            series_cache[sid] = result
            return {**result, "label": label or result["label"]}
        try:
            columns = [str(x[1]) for x in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
            if not columns:
                result.update(status="table_missing", reason=f"Bus table {table} has not been created yet")
                series_cache[sid] = result
                return {**result, "label": label or result["label"]}
            column_set = set(columns)
            if "source_timestamp_ms" in column_set and "timestamp_ms" in column_set:
                ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)"
            elif "source_timestamp_ms" in column_set:
                ts_expr = "source_timestamp_ms"
            elif "timestamp_ms" in column_set:
                ts_expr = "timestamp_ms"
            else:
                result.update(status="invalid_bus_schema", reason="Bus table has no supported timestamp column")
                series_cache[sid] = result
                return {**result, "label": label or result["label"]}
            if "series_id" in column_set:
                rows = conn.execute(
                    f"SELECT * FROM [{table}] WHERE series_id = ? ORDER BY {ts_expr} DESC LIMIT ?",
                    (sid, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM [{table}] ORDER BY {ts_expr} DESC LIMIT ?", (limit,)
                ).fetchall()
            points = []
            for raw in rows:
                data = dict(raw)
                timestamp_value = data.get("source_timestamp_ms")
                if timestamp_value is None:
                    timestamp_value = data.get("timestamp_ms")
                timestamp_ms = _positive_epoch_ms(timestamp_value)
                if timestamp_ms is None:
                    continue
                value_raw = data.get("value_raw")
                if value_raw is None:
                    value_raw = data.get("value")
                if isinstance(value_raw, bool):
                    continue
                try:
                    value = float(value_raw)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(value):
                    continue
                points.append({
                    "timestamp_ms": timestamp_ms,
                    "value": value,
                    "grid_status": data.get("grid_status") or "unknown",
                    "source_lag_seconds": data.get("source_lag_seconds"),
                })
            points.reverse()
            result["points"] = points
            result["status"] = "ready" if points else "no_data"
            result["reason"] = None if points else "no samples have been stored for this series yet"
        except sqlite3.Error as exc:
            result.update(status="query_error", reason=f"{type(exc).__name__}: {exc}")
        series_cache[sid] = result
        return {**result, "label": label or result["label"]}

    panels: list[dict[str, Any]] = []
    raw_query_count = 0
    try:
        elements = (dashboard.get("spec") or {}).get("elements") or {}
        for element_key, wrapper in elements.items():
            panel_spec = (wrapper or {}).get("spec") or {}
            query_wrappers = ((panel_spec.get("data") or {}).get("spec") or {}).get("queries") or []
            if not query_wrappers:
                continue
            try:
                panel_id = int(panel_spec.get("id"))
            except (TypeError, ValueError):
                match = re.search(r"panel-(\d+)", str(element_key))
                if not match:
                    continue
                panel_id = int(match.group(1))
            panel_series: list[dict[str, Any]] = []
            for query_wrapper in query_wrappers:
                raw_query_count += 1
                query_spec = (query_wrapper or {}).get("spec") or {}
                query = query_spec.get("query") or {}
                query_data = query.get("spec") or {}
                sql = str(query_data.get("rawSql") or "")
                if str(query.get("group") or "").casefold() == "mysql":
                    item_match = re.search(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
                    alias_match = re.search(r"\bvalue\s+as\s+'([^']+)'", sql, re.IGNORECASE)
                    alias = alias_match.group(1).strip() if alias_match else ""
                    itemid = item_match.group(1) if item_match else ""
                    series_item = load_row(
                        by_itemid.get(itemid),
                        itemid or None,
                        alias or itemid,
                        panel_unit,
                    )
                    # Preserve the exported Grafana reduction semantics:
                    # MAX stat panels use the highest sample in the selected
                    # window, while Current/Gauge panels show the latest point.
                    if re.search(r"\bORDER\s+BY\s+value\s+DESC\b", sql, re.IGNORECASE):
                        series_item = {**series_item, "display_mode": "max"}
                    panel_series.append(series_item)
            # WAF queries dynamically choose top policies in Grafana. The Registry's
            # explicitly configured policy series are the line identities in this UI.
            if panel_id in {35, 36}:
                for row in sorted(waf_by_panel.get(panel_id, []), key=lambda x: str(x.get("axis_name") or "").casefold()):
                    panel_series.append(load_row(row, None, str(row.get("axis_name") or row.get("series_id"))))
            panels.append({
                "panel_id": panel_id,
                "title": str(panel_spec.get("title") or f"Panel {panel_id}"),
                "viz_type": str(((panel_spec.get("vizConfig") or {}).get("group") or "timeseries")),
                "series": panel_series,
            })
        panels.sort(key=lambda x: x["panel_id"])
        return {
            "status": "ok",
            "dashboard_title": str((dashboard.get("spec") or {}).get("title") or "MCI-WAN"),
            "dashboard_name": str((dashboard.get("metadata") or {}).get("name") or ""),
            "panel_count": len(panels),
            "raw_query_count": raw_query_count,
            "unique_series_count": len(series_cache),
            "registry_series_count": len(registry_rows),
            "ready_series_count": sum(1 for x in series_cache.values() if x.get("status") == "ready"),
            "point_limit_per_series": limit,
            "panels": panels,
        }
    finally:
        if conn is not None:
            conn.close()


def api_points(series_id: str, limit: int = 200) -> dict[str, Any]:
    sid = str(series_id or "").strip()
    series = {s["series_id"]: s for s in _collector_series()}
    if sid not in series:
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "unknown_series"}
    meta = series[sid]
    if not meta.get("enabled", True):
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "series_disabled"}

    # Shad/Rubika Traffic and Sessions are served from the same authoritative
    # Collector V4 Hot/Cold SQLite stores used by Baseline and Live Formula.
    # Do not silently fall back to the legacy Collector Bus if V4 is missing.
    if sid in {"SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"}:
        try:
            from collector_v4.baseline_source import load_v4_registry, read_graph_points
            graph = load_v4_registry(ROOT).get(sid)
            if graph is None:
                raise RuntimeError(f"{sid} is missing from Collector V4 Registry.")
            limit = max(1, min(int(limit), 5000))
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            rows, audit = read_graph_points(
                graph,
                project_root=ROOT,
                lower_ms=now_ms - 14 * 86_400_000,
                upper_ms=now_ms + 120_000,
                now_ms=now_ms,
            )
            items = []
            for row in rows[-limit:]:
                items.append({
                    "series_id": sid,
                    "source_timestamp_ms": int(row["timestamp_ms"]),
                    "baseline_slot_timestamp_ms": int(row["baseline_slot_timestamp_ms"]),
                    "baseline_slot_offset_ms": int(row["baseline_slot_offset_ms"]),
                    "value": float(row["value"]),
                    "grid_status": str(row.get("source_quality") or "unknown"),
                    "collected_at_utc": row.get("collected_at_utc"),
                    "source_lag_seconds": row.get("source_lag_seconds"),
                    "id": int(row["timestamp_ms"]),
                })
            return {
                "series_id": sid,
                "items": items,
                "status": "ok" if items else "no_data",
                "count": len(items),
                "source": "collector_v4_hot_cold_sqlite",
                "source_audit": audit,
            }
        except Exception as exc:
            return {
                "series_id": sid,
                "items": [],
                "status": "unavailable",
                "reason": f"collector_v4_sqlite_unavailable: {type(exc).__name__}: {exc}",
                "source": "collector_v4_hot_cold_sqlite",
            }

    table = str(meta.get("bus_table") or "").strip()
    if not table or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "invalid_registry_table"}
    db = _resolve_bus_path()
    if not db.is_file():
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": "bus_unavailable"}
    limit = max(1, min(int(limit), 5000))
    conn = _connect_readonly(db, timeout=15)
    try:
        # Prefer source_timestamp_ms when present, but fail clearly for a
        # missing table or a Bus schema without a supported timestamp column.
        cols = [str(r[1]) for r in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
        if not cols:
            return {"series_id": sid, "items": [], "status": "unavailable", "reason": "bus_table_missing"}
        if {"source_timestamp_ms", "timestamp_ms"}.issubset(set(cols)):
            ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)"
        elif "source_timestamp_ms" in cols:
            ts_expr = "source_timestamp_ms"
        elif "timestamp_ms" in cols:
            ts_expr = "timestamp_ms"
        else:
            return {"series_id": sid, "items": [], "status": "unavailable", "reason": "invalid_bus_schema"}
        # Optional series_id filter
        if "series_id" in cols:
            rows = conn.execute(
                f"SELECT * FROM [{table}] WHERE series_id = ? ORDER BY {ts_expr} DESC LIMIT ?",
                (sid, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT * FROM [{table}] ORDER BY {ts_expr} DESC LIMIT ?",
                (limit,),
            ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            source_ts = d.get("source_timestamp_ms")
            if source_ts is None:
                source_ts = d.get("timestamp_ms")
            raw_ts_int = _positive_epoch_ms(source_ts)
            if raw_ts_int is None:
                continue
            raw_value = d.get("value_raw")
            if raw_value is None:
                raw_value = d.get("value")
            if isinstance(raw_value, bool):
                continue
            try:
                value_number = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(value_number):
                continue
            baseline_slot_ts = None
            baseline_slot_offset_ms = None
            slot_offset = (raw_ts_int - 60000) % 120000
            signed_offset = slot_offset if slot_offset <= 60000 else slot_offset - 120000
            baseline_slot_ts = raw_ts_int - signed_offset
            baseline_slot_offset_ms = abs(signed_offset)
            raw_lag = d.get("source_lag_seconds")
            try:
                lag_number = float(raw_lag) if raw_lag is not None else None
            except (TypeError, ValueError, OverflowError):
                lag_number = None
            if lag_number is not None and not math.isfinite(lag_number):
                lag_number = None
            items.append({
                "series_id": sid,
                "source_timestamp_ms": raw_ts_int,
                "baseline_slot_timestamp_ms": baseline_slot_ts,
                "baseline_slot_offset_ms": baseline_slot_offset_ms,
                "value": value_number,
                "grid_status": d.get("grid_status") or "unknown",
                "collected_at_utc": d.get("collected_at_utc"),
                "source_lag_seconds": lag_number,
                "id": d.get("id"),
            })
        items.reverse()  # chronological
        return {"series_id": sid, "items": items, "status": "ok", "count": len(items)}
    except Exception as exc:
        return {"series_id": sid, "items": [], "status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        conn.close()


def _detections_db() -> Path:
    core = _load_json(ROOT / "config" / "core.json")
    stores = core.get("stores") or {}
    rel = stores.get("evaluations_sqlite") or stores.get("detections_sqlite") or "data/core/detections.sqlite"
    path = Path(rel)
    if not path.is_absolute():
        path = ROOT / path
    return path


def api_evaluations(
    *,
    series_id: str | None = None,
    from_ms: int | None = None,
    to_ms: int | None = None,
    rule_id: str | None = None,
    result: str | None = None,
    cursor: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    db = _detections_db()
    if not db.is_file():
        return {"items": [], "next_cursor": None, "status": "unavailable"}
    limit = max(1, min(int(limit), 500))
    conn = _connect_readonly(db, timeout=15)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "evaluations" not in tables:
            return {"items": [], "next_cursor": None, "status": "empty"}
        where = ["1=1"]
        params: list[Any] = []
        if series_id:
            where.append("series_id = ?")
            params.append(series_id)
        if from_ms is not None:
            where.append("source_timestamp_ms >= ?")
            params.append(int(from_ms))
        if to_ms is not None:
            where.append("source_timestamp_ms <= ?")
            params.append(int(to_ms))
        if rule_id:
            where.append("rule_id = ?")
            params.append(rule_id)
        if result:
            where.append("result = ?")
            params.append(str(result).upper())
        if cursor is not None:
            where.append("evaluation_id < ?")
            params.append(int(cursor))
        sql = (
            f"SELECT * FROM evaluations WHERE {' AND '.join(where)} "
            f"ORDER BY evaluation_id DESC LIMIT ?"
        )
        params.append(limit + 1)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = int(rows[limit - 1]["evaluation_id"])
            rows = rows[:limit]
        return {"items": rows, "next_cursor": next_cursor, "status": "ok"}
    except Exception as exc:
        return {"items": [], "next_cursor": None, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        conn.close()


def _process_is_alive(pid: Any) -> bool:
    try:
        value = int(pid)
        if value <= 0:
            return False
        os.kill(value, 0)
        return True
    except (TypeError, ValueError, OverflowError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno != getattr(__import__("errno"), "ESRCH", 3)


def _parse_utc_age_seconds(value: Any, now: datetime | None = None) -> float | None:
    if not value:
        return None
    try:
        text = str(value).strip()
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        return round(max(0.0, (current - parsed.astimezone(timezone.utc)).total_seconds()), 1)
    except (TypeError, ValueError, OverflowError):
        return None


def _normalized_path(value: Any) -> str:
    # Lexical normalization avoids filesystem access for Windows/network paths.
    return os.path.normcase(os.path.abspath(os.path.expanduser(str(value))))


def _core_runtime_payload(core_cfg: dict[str, Any], series: list[dict[str, Any]]) -> dict[str, Any]:
    """Expose actual Core process liveness and config-vs-opened resource drift."""
    runtime_path = _resolve_config_path(
        (core_cfg.get("baseline") or {}).get("runtime_status_path"),
        "data/reports/core/baseline_runtime_status.json",
    )
    try:
        payload = json.loads(runtime_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("runtime status must be a JSON object")
    except FileNotFoundError:
        payload = None
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        return {
            "status": "invalid",
            "available": False,
            "runtime_status_path": str(runtime_path),
            "error": f"Cannot read Core runtime status: {exc}",
            "restart_required": False,
            "resource_mismatches": [],
            "opened_resources": {},
        }

    if payload is None:
        return {
            "status": "unavailable",
            "available": False,
            "runtime_status_path": str(runtime_path),
            "error": "Core has not published its runtime status file.",
            "restart_required": False,
            "resource_mismatches": [],
            "opened_resources": {},
        }

    pid = payload.get("pid")
    process_alive = _process_is_alive(pid)
    age = _parse_utc_age_seconds(payload.get("updated_at_utc"))
    worker_cfg = core_cfg.get("worker") or {}
    try:
        poll_seconds = max(1, int(worker_cfg.get("poll_seconds") or 30))
    except (TypeError, ValueError, OverflowError):
        poll_seconds = 30
    stale_after = max(300, poll_seconds * 10)
    if not process_alive:
        status = "stopped"
        explanation = "The last Core runtime file belongs to a process that is no longer running."
    elif age is not None and age > stale_after:
        status = "heartbeat_stale"
        explanation = "The Core process exists, but its runtime status has not been refreshed recently; it may be busy or stalled."
    else:
        status = "running"
        explanation = "The Core worker process is running and its runtime status is recent."

    opened = payload.get("opened_resources")
    opened = opened if isinstance(opened, dict) else {}
    stores = core_cfg.get("stores") or {}
    expected = {
        "bus.sqlite_path": str(_resolve_bus_path()),
        "stores.evaluations_sqlite": str(_resolve_config_path(
            stores.get("evaluations_sqlite") or stores.get("detections_sqlite"),
            "data/core/detections.sqlite",
        )),
        "stores.core_state_sqlite": str(_resolve_config_path(
            stores.get("alerts_sqlite"),
            "data/core/alerts.sqlite",
        )),
    }
    mismatches: list[dict[str, str]] = []
    for resource, current_path in expected.items():
        opened_path = opened.get(resource)
        if opened_path and _normalized_path(opened_path) != _normalized_path(current_path):
            mismatches.append({
                "resource": resource,
                "opened": str(opened_path),
                "configured": str(current_path),
            })

    collector_config_path = ROOT / "config" / "collector.json"
    try:
        current_registry_revision = hashlib.sha256(collector_config_path.read_bytes()).hexdigest()
    except OSError:
        current_registry_revision = None
    loaded_registry_revision = payload.get("collector_registry_revision")
    if not loaded_registry_revision:
        mismatches.append({
            "resource": "collector_registry_revision",
            "opened": "not recorded by this Core process",
            "configured": current_registry_revision or "unavailable",
        })
    elif current_registry_revision and str(loaded_registry_revision) != current_registry_revision:
        mismatches.append({
            "resource": "collector_registry_revision",
            "opened": str(loaded_registry_revision),
            "configured": current_registry_revision,
        })

    expected_tables = sorted({
        str(item.get("bus_table"))
        for item in series
        if item.get("enabled") and item.get("bus_table")
    })
    opened_tables = opened.get("bus.tables")
    if isinstance(opened_tables, list) and sorted(str(value) for value in opened_tables) != expected_tables:
        mismatches.append({
            "resource": "bus.tables",
            "opened": ", ".join(sorted(str(value) for value in opened_tables)),
            "configured": ", ".join(expected_tables),
        })

    return {
        "status": status,
        "available": True,
        "process_alive": process_alive,
        "pid": int(pid) if isinstance(pid, (int, str)) and str(pid).isdigit() else None,
        "phase": str(payload.get("phase") or "unknown"),
        "worker_started_at_utc": payload.get("worker_started_at_utc"),
        "updated_at_utc": payload.get("updated_at_utc"),
        "heartbeat_age_seconds": age,
        "heartbeat_stale_after_seconds": stale_after,
        "config_revision": payload.get("config_revision"),
        "pending_config_revision": payload.get("pending_config_revision"),
        "config_reload_status": payload.get("config_reload_status", "unknown"),
        "config_reload_error": payload.get("config_reload_error"),
        "restart_required_resources": payload.get("restart_required_resources", []),
        "opened_resources": opened,
        "resource_mismatches": mismatches,
        "restart_required": bool(mismatches or payload.get("restart_required_resources")),

        "runtime_status_path": str(runtime_path),
        "explanation": explanation,
        "baseline": {
            "load_errors": payload.get("load_errors", 0),
            "indexed_series_count": payload.get("indexed_series_count", 0),
            "indexed_slots_total": payload.get("indexed_slots_total", 0),
        },
    }


def _core_processing_ledger(core_cfg: dict[str, Any]) -> dict[str, Any]:
    stores = core_cfg.get("stores") or {}
    db_path = _resolve_config_path(stores.get("alerts_sqlite"), "data/core/alerts.sqlite")
    result: dict[str, Any] = {
        "available": db_path.is_file(),
        "database": str(db_path),
        "total": 0,
        "retrying": 0,
        "quarantined": 0,
        "recovered": 0,
        "recent_quarantined": [],
        "schema_present": False,
        "error": None,
    }
    if not result["available"]:
        return result
    try:
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=1.5)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            tables = {
                str(row[0]) for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "core_processing_failures" not in tables:
                result["available"] = True
                result["schema_present"] = False
                return result
            result["schema_present"] = True
            counts = connection.execute(
                "SELECT upper(status) AS status, COUNT(*) AS count FROM core_processing_failures GROUP BY upper(status)"
            ).fetchall()
            for row in counts:
                status_name = str(row["status"] or "").lower()
                result[status_name] = int(row["count"] or 0)
                result["total"] += int(row["count"] or 0)
            rows = connection.execute(
                """SELECT bus_table, bus_id, series_id, attempts, last_seen_utc, last_error
                   FROM core_processing_failures
                   WHERE upper(status) = 'QUARANTINED'
                   ORDER BY last_seen_utc DESC, id DESC LIMIT 12"""
            ).fetchall()
            result["recent_quarantined"] = [dict(row) for row in rows]
    except (sqlite3.Error, OSError) as exc:
        result["available"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def api_monitor_status() -> dict[str, Any]:
    """Service/series health with isolated diagnostics; one bad SQLite/path cannot break the page."""
    from core.system_status import SeriesHealthTracker, effective_status_params

    diagnostics: list[dict[str, str]] = []
    try:
        series = _collector_series()
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        diagnostics.append({"stage": "collector_registry", "error": f"{type(exc).__name__}: {exc}"})
        series = []
    tracker = SeriesHealthTracker()
    try:
        db = _resolve_bus_path()
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        diagnostics.append({"stage": "bus_config", "error": f"{type(exc).__name__}: {exc}"})
        db = ROOT / "data" / "bus" / "points.sqlite"
    db_available = False
    try:
        db_available = db.is_file()
    except OSError as exc:
        diagnostics.append({"stage": "bus_file_check", "error": f"{type(exc).__name__}: {exc}"})

    if db_available:
        conn = None
        try:
            conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            stats_tables = {
                str(row[0]) for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name IN ('collector_bus_stats', 'collector_bus_stats_state')"
                ).fetchall()
            }
            stats_ready = {
                "collector_bus_stats", "collector_bus_stats_state"
            }.issubset(stats_tables)
            initialized_stats_tables = set()
            if stats_ready:
                initialized_stats_tables = {
                    str(row[0]) for row in conn.execute(
                        "SELECT table_name FROM collector_bus_stats_state"
                    ).fetchall()
                }
            for item in series:
                if not item.get("enabled"):
                    continue
                sid = str(item.get("series_id") or "")
                table = str(item.get("bus_table") or "")
                if not table or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
                    diagnostics.append({"stage": "bus_series_schema", "series_id": sid, "error": "invalid_or_missing_bus_table"})
                    continue
                try:
                    columns = [str(row[1]) for row in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
                    if not columns:
                        diagnostics.append({"stage": "bus_series_schema", "series_id": sid, "error": f"table_missing:{table}"})
                        continue
                    column_set = set(columns)
                    if "source_timestamp_ms" in column_set and "timestamp_ms" in column_set:
                        ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)"
                    elif "source_timestamp_ms" in column_set:
                        ts_expr = "source_timestamp_ms"
                    elif "timestamp_ms" in column_set:
                        ts_expr = "timestamp_ms"
                    else:
                        diagnostics.append({"stage": "bus_series_schema", "series_id": sid, "error": "timestamp_column_missing"})
                        continue
                    # Read pending count and latest source timestamp in one SQLite
                    # statement. Each scalar subquery can use its own matching index.
                    # This avoids two Python/SQLite round-trips for every enabled series.
                    params: list[Any] = []
                    if "series_id" in column_set:
                        latest_filter = " WHERE series_id = ?"
                        latest_params: list[Any] = [sid]
                    else:
                        latest_filter = ""
                        latest_params = []

                    if (
                        stats_ready
                        and table in initialized_stats_tables
                        and "series_id" in column_set
                    ):
                        # Counter values are committed atomically with Bus writes.
                        pending_sql = (
                            "(SELECT COALESCE((SELECT pending FROM collector_bus_stats "
                            "WHERE table_name = ? AND series_id = ?), 0))"
                        )
                        params.extend([table, sid])
                    elif "processed" in column_set:
                        pending_filter = " WHERE processed = 0"
                        pending_params: list[Any] = []
                        if "series_id" in column_set:
                            pending_filter += " AND series_id = ?"
                            pending_params.append(sid)
                        pending_sql = (
                            f"(SELECT COUNT(*) FROM [{table}]{pending_filter})"
                        )
                        params.extend(pending_params)
                    else:
                        pending_sql = "NULL"

                    latest_sql = (
                        f"(SELECT {ts_expr} FROM [{table}]{latest_filter} "
                        f"ORDER BY {ts_expr} DESC LIMIT 1)"
                    )
                    params.extend(latest_params)
                    row = conn.execute(
                        f"SELECT {pending_sql} AS pending, {latest_sql} AS ts",
                        params,
                    ).fetchone()
                    if row is not None and row["pending"] is not None:
                        item["_pending_bus_rows"] = int(row["pending"] or 0)
                    if row and row["ts"] is not None:
                        timestamp = _positive_epoch_ms(row["ts"])
                        if timestamp is not None:
                            tracker.observe(sid, timestamp)
                except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
                    diagnostics.append({"stage": "bus_series_query", "series_id": sid, "error": f"{type(exc).__name__}: {exc}"})
        except (sqlite3.Error, OSError) as exc:
            diagnostics.append({"stage": "bus_connection", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if conn is not None:
                try:
                    conn.close()
                except (sqlite3.Error, OSError) as exc:
                    diagnostics.append({"stage": "bus_close", "error": f"{type(exc).__name__}: {exc}"})

    try:
        core_cfg = _load_json(ROOT / "config" / "core.json")
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        diagnostics.append({"stage": "core_config", "error": f"{type(exc).__name__}: {exc}"})
        core_cfg = {}
    now_ms = int(time.time() * 1000)
    try:
        core_runtime = _core_runtime_payload(core_cfg, series)
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        diagnostics.append({"stage": "core_runtime", "error": f"{type(exc).__name__}: {exc}"})
        core_runtime = {"status": "unknown", "available": False, "restart_required": False, "resource_mismatches": [], "error": str(exc)}
    monitoring_started_at_ms = None
    started_age = _parse_utc_age_seconds(core_runtime.get("worker_started_at_utc"))
    if started_age is not None:
        monitoring_started_at_ms = now_ms - int(started_age * 1000)
    processing_ledger = _core_processing_ledger(core_cfg) if core_cfg else {
        "available": False, "error": "Core configuration unavailable", "total": 0,
        "retrying": 0, "quarantined": 0, "recovered": 0, "recent_quarantined": [],
    }

    health_rows = []
    for item in series:
        if not item.get("enabled"):
            continue
        sid = str(item["series_id"])
        try:
            interval = max(1, int(item.get("interval_seconds") or 120))
            params = effective_status_params(
                core_cfg, sid,
                registry_expected_lag=item.get("expected_lag_seconds"),
                interval_seconds=interval,
            )
            health = tracker.health_for(
                sid, core_cfg,
                registry_expected_lag=item.get("expected_lag_seconds"),
                interval_seconds=interval,
                now_ms=now_ms,
                monitoring_started_at_ms=monitoring_started_at_ms,
            )
            health_rows.append({
                "series_id": sid, "display_name": item.get("display_name") or sid,
                "state": health.get("state"), "missed_slots": health.get("missed_slots"),
                "raw_age_seconds": health.get("raw_age_seconds"),
                "effective_age_seconds": health.get("effective_age_seconds"),
                "pending_bus_rows": item.get("_pending_bus_rows"), "params": params,
            })
        except (ValueError, TypeError, OverflowError) as exc:
            diagnostics.append({"stage": "series_health", "series_id": sid, "error": f"{type(exc).__name__}: {exc}"})

    try:
        bus_exists = db.is_file()
    except OSError:
        bus_exists = False
    try:
        detections_exists = _detections_db().is_file()
    except OSError:
        detections_exists = False
    return {
        "ts_unix": time.time(),
        "services": {
            "dashboard_api": "up", "bus_sqlite": bus_exists,
            "detections_sqlite": detections_exists,
            "core_worker": core_runtime.get("status", "unknown"),
            "core_restart_required": bool(core_runtime.get("restart_required")),
        },
        "core_runtime": core_runtime, "processing_ledger": processing_ledger,
        "series_health": health_rows, "series_health_count": len(health_rows),
        "diagnostics": diagnostics, "diagnostic_count": len(diagnostics),
    }



def api_baseline_curves(payload: dict[str, Any]) -> dict[str, Any]:
    """Return active Baseline medians aligned to the requested live timestamps.

    The active.json pointer and artifact validation are delegated to the same
    BaselineStore used by Core decisions. No latest-version guessing or
    baseline_current.parquet fallback is performed here.
    """
    requested = payload.get("series_timestamps")
    if not isinstance(requested, dict):
        raise ValueError("series_timestamps must be an object keyed by series_id")
    if len(requested) > 250:
        raise ValueError("at most 250 series may be requested per dashboard refresh")

    registry = {
        row["series_id"]: row
        for row in _collector_series()
        if row.get("series_id") and row.get("baseline_folder")
    }
    panel_map: dict[str, str] = {}
    normalized_timestamps: dict[str, list[int]] = {}
    total_requested_timestamps = 0
    for raw_sid, raw_timestamps in requested.items():
        sid = str(raw_sid or "").strip()
        if not sid or sid not in registry:
            continue
        if not isinstance(raw_timestamps, list):
            raise ValueError(f"timestamps for {sid} must be an array")
        if len(raw_timestamps) > 10000:
            raise ValueError(f"at most 10,000 timestamps may be requested for {sid}")
        total_requested_timestamps += len(raw_timestamps)
        if total_requested_timestamps > 50000:
            raise ValueError("at most 50,000 timestamps may be requested per dashboard refresh")
        values = []
        seen: set[int] = set()
        for raw_timestamp in raw_timestamps:
            timestamp = _positive_epoch_ms(raw_timestamp)
            if timestamp is None:
                continue
            if timestamp not in seen:
                values.append(timestamp)
                seen.add(timestamp)
        normalized_timestamps[sid] = sorted(values)
        folder = str(registry[sid]["baseline_folder"]).replace(
            "data/baseline/", ""
        ).strip("/").split("/")[-1]
        panel_map[sid] = folder

    if not panel_map:
        return {"items": {}, "count": 0}

    from core.baseline_store import BaselineStore
    from core.features import features_from_nearest_grid_timestamp_ms

    store = BaselineStore(root=str(_baseline_root()), panel_map=panel_map)
    store.load()
    items: dict[str, Any] = {}
    for sid, timestamps in normalized_timestamps.items():
        pointer = store.active_pointer_for_series(sid)
        manifest = store.manifest_for_series(sid)
        if not pointer or not manifest:
            items[sid] = {
                "status": "unavailable",
                "reason": "no_valid_active_baseline",
                "baseline_id": None,
                "points": [],
            }
            continue

        points = []
        for timestamp in timestamps:
            try:
                features = features_from_nearest_grid_timestamp_ms(timestamp)
                row = store.lookup(
                    sid,
                    features["weekday_index"],
                    features["slot_index"],
                )
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            if not row or str(row.get("status") or "").upper() != "READY":
                continue
            median = row.get("median")
            try:
                value = float(median)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(value):
                continue
            def finite_quantile(field: str) -> float | None:
                try:
                    number = float(row.get(field))
                except (TypeError, ValueError, OverflowError):
                    return None
                return number if math.isfinite(number) else None

            # Baseline v2 exposes a robust weighted-MAD envelope. Legacy
            # v1 artifacts remain visually usable through their descriptive P10/P90.
            low_value = finite_quantile("lower_bound")
            high_value = finite_quantile("upper_bound")
            envelope_type = "robust_3sigma" if low_value is not None and high_value is not None else "legacy_p10_p90"
            if low_value is None or high_value is None:
                low_value = finite_quantile("p10")
                high_value = finite_quantile("p90")
            inner_low_value = finite_quantile("p25")
            inner_high_value = finite_quantile("p75")
            # Quantile envelopes are only exposed when their ordering is valid.
            # p10/p90 form the outer 80% envelope; p25/p75 form the inner 50%.
            # Validate each envelope independently against the median. A malformed
            # outer envelope must not suppress a valid inner envelope (or vice versa).
            if (
                low_value is not None and high_value is not None
                and not (low_value <= value <= high_value)
            ):
                low_value, high_value = None, None
            if (
                inner_low_value is not None and inner_high_value is not None
                and not (inner_low_value <= value <= inner_high_value)
            ):
                inner_low_value, inner_high_value = None, None
            # When both are available, require the inner envelope to be nested
            # inside the outer envelope. Keep the outer band if only the inner
            # envelope is malformed.
            if (
                low_value is not None and high_value is not None
                and inner_low_value is not None and inner_high_value is not None
                and not (low_value <= inner_low_value <= inner_high_value <= high_value)
            ):
                inner_low_value, inner_high_value = None, None
            points.append({
                "timestamp_ms": timestamp,
                "value": value,
                "low_value": low_value,
                "high_value": high_value,
                "inner_low_value": inner_low_value,
                "inner_high_value": inner_high_value,
                "sigma": finite_quantile("sigma"),
                "cycle_count": finite_quantile("cycle_count"),
                "band_type": envelope_type,
                "slot_timestamp_ms": features["baseline_slot_timestamp_ms"],
                "slot_offset_ms": features["baseline_slot_offset_ms"],
            })

        items[sid] = {
            "status": "active" if points else "active_no_ready_slots",
            "reason": None if points else "no_ready_baseline_slots_in_requested_window",
            "baseline_id": str(pointer.get("baseline_id") or manifest.get("baseline_id") or ""),
            "created_at_utc": manifest.get("created_at_utc"),
            "points": points,
        }

    return {"items": items, "count": len(items)}

def api_baselines(series_id: str | None = None) -> dict[str, Any]:
    from core.baseline_versions import read_active, manifest_path

    series = _collector_series()
    root = _baseline_root()
    items = []
    for s in series:
        if series_id and s["series_id"] != series_id:
            continue
        folder = s.get("baseline_folder")
        if not folder:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": "no_baseline_folder"})
            continue
        panel_folder = str(folder).replace("data/baseline/", "").strip("/").split("/")[-1]
        try:
            active = read_active(root, panel_folder)
        except Exception as exc:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": str(exc), "panel_folder": panel_folder})
            continue
        if not active:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": "no_active_pointer", "panel_folder": panel_folder})
            continue
        bid = str(active.get("baseline_id") or "")
        man_path = manifest_path(root, panel_folder, bid)
        manifest = None
        if man_path.is_file():
            try:
                manifest = json.loads(man_path.read_text(encoding="utf-8"))
            except Exception as exc:
                items.append({"series_id": s["series_id"], "status": "unavailable", "reason": f"manifest_read:{exc}", "active": active})
                continue
        else:
            items.append({"series_id": s["series_id"], "status": "unavailable", "reason": "manifest_missing", "active": active})
            continue
        items.append({
            "series_id": s["series_id"],
            "status": "active",
            "active": active,
            "manifest": manifest,
            "panel_folder": panel_folder,
        })
    return {"items": items, "count": len(items)}


def api_baseline_build(payload: dict[str, Any]) -> dict[str, Any]:
    """The HTTP endpoint does not run a background build; never claim acceptance."""
    series_id = str(payload.get("series_id") or "").strip()
    series = {s["series_id"]: s for s in _collector_series()}
    if series_id not in series:
        return {"ok": False, "error": "unknown_series", "status": 400}
    return {
        "ok": False,
        "error": "baseline_studio_required",
        "status": 410,
        "series_id": series_id,
        "note": "Synchronous Baseline builds are retired. Use the Baseline Studio web page or the asynchronous /api/baselines/builder/start workflow.",
    }


def api_baseline_activate(payload: dict[str, Any]) -> dict[str, Any]:
    series_id = str(payload.get("series_id") or "").strip()
    baseline_id = str(payload.get("baseline_id") or "").strip()
    if not series_id or not baseline_id:
        return {"ok": False, "error": "series_id and baseline_id required"}
    series = {s["series_id"]: s for s in _collector_series()}
    if series_id not in series:
        return {"ok": False, "error": "unknown_series"}
    folder = series[series_id].get("baseline_folder") or series_id.lower()
    try:
        from core.baseline_versions import activate
        root = _baseline_root()
        panel_folder = str(folder).replace("data/baseline/", "").strip("/").split("/")[-1]
        result = activate(root, panel_folder, baseline_id, expected_series_id=series_id)
        return {"ok": True, "series_id": series_id, "result": result}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def api_rule_config_get() -> dict[str, Any]:
    import hashlib
    path = ROOT / "config" / "core.json"
    raw = path.read_bytes()
    cfg = json.loads(raw.decode("utf-8"))
    rules = cfg.get("rules")
    registry = _load_json(ROOT / "config" / "collector.json")
    # Disabled rows remain registered so their saved per-Series overrides
    # survive temporary deactivation and can be reused on re-enable.
    registered = {
        str(item.get("series_id")) for item in (registry.get("series") or [])
        if isinstance(item, dict) and item.get("series_id")
    }
    rules, aliases = _canonicalize_rule_series_ids(rules, registered)
    revision = hashlib.sha256(raw).hexdigest()
    return {"rules": rules, "revision": revision, "path": str(path.relative_to(ROOT)), "series_id_aliases": aliases}


@_serialize_config_write
def api_rule_config_post(payload: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    import os
    import tempfile

    path = ROOT / "config" / "core.json"
    raw = path.read_bytes()
    current_rev = hashlib.sha256(raw).hexdigest()
    expected = str(payload.get("expected_revision") or "").strip()
    if not expected:
        return {"ok": False, "error": "expected_revision_required", "status": 400}
    if expected != current_rev:
        return {
            "ok": False,
            "error": "revision_mismatch",
            "status": 409,
            "current_revision": current_rev,
        }
    new_rules = payload.get("rules")
    if new_rules is None:
        return {"ok": False, "error": "rules_required", "status": 400}
    # validate via core config_rules
    try:
        from core.rules.config_rules import validate_rules_section
        from collector.config_loader import load_collector_config
        coll = load_collector_config()
        # Rule overrides are scoped to registered Series, including currently
        # disabled ones. Their settings are dormant until that Series is enabled.
        registered = {
            str(item["series_id"])
            for item in (coll.get("series") or [])
            if isinstance(item, dict) and item.get("series_id")
        }
        if not registered:
            raise ValueError("Collector Registry has no registered series; Rule configuration cannot be validated.")
        new_rules, _ = _canonicalize_rule_series_ids(new_rules, registered)
        normalized = validate_rules_section(new_rules, active_series_ids=registered)
    except Exception as exc:
        return {"ok": False, "error": f"validation_failed: {exc}", "status": 400}

    cfg = json.loads(raw.decode("utf-8"))

    # EvaluationStore is idempotent on (series, source timestamp, rule ID,
    # rule version). A semantic Rule change must therefore advance its version;
    # otherwise a retried Bus point could collide with and preserve an
    # evaluation made under the previous thresholds.
    try:
        previous_rules = validate_rules_section(
            cfg.get("rules"),
            active_series_ids=registered,
        )
        previous_by_id = {
            str(rule.get("rule_id")): rule
            for rule in previous_rules
            if isinstance(rule, dict)
        }
        for rule in normalized:
            rule_id = str(rule.get("rule_id") or "")
            previous = previous_by_id.get(rule_id)
            if not previous:
                continue
            semantic_fields = ("enabled", "series_ids", "parameters")
            changed = any(rule.get(field) != previous.get(field) for field in semantic_fields)
            previous_version = int(previous.get("rule_version") or 1)
            requested_version = int(rule.get("rule_version") or 1)
            rule["rule_version"] = (
                max(requested_version, previous_version + 1)
                if changed
                else max(requested_version, previous_version)
            )
    except Exception as exc:
        return {"ok": False, "error": f"previous_rule_version_check_failed: {exc}", "status": 409}

    cfg["rules"] = {"rules": normalized}
    text = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    # atomic replace
    fd, tmp = tempfile.mkstemp(prefix="core-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    new_rev = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"ok": True, "revision": new_rev, "rules": {"rules": normalized}}


def api_source_dashboard(
    source: str,
    limit: int = 180,
    from_ms: int | None = None,
    to_ms: int | None = None,
    *,
    follow_latest: bool = False,
    window_hours: float = 24.0,
) -> dict[str, Any]:
    """Reconstruct source dashboards; Shad/Rubika V4 series use the authoritative Hot/Cold stores."""
    definitions = {
        "keyhan-users": ("grafana-keyhan-users.json", "Keyhan Users"),
        "shad-rubika": ("grafana-rubika.json", "Shad / Rubika"),
        "rubika": ("grafana-rubika.json", "Shad / Rubika"),
        "shad": ("grafana-rubika.json", "Shad / Rubika"),
    }
    if source not in definitions:
        return {"status": "unavailable", "error": "unknown_dashboard_source", "panels": []}
    filename, fallback_title = definitions[source]
    dashboard_path = _source_dashboard_path(filename)
    if not dashboard_path.is_file():
        searched = [str(path) for path in (ROOT / "web-dashboard" / "dist" / "_server-assets" / "source-dashboards" / filename, ROOT / "Other-Data" / filename, Path(__file__).resolve().parents[1] / "source-dashboards" / filename)]
        return {"status": "unavailable", "error": f"Source Grafana dashboard asset is missing: {filename}. Rebuild web-dashboard so copy-server.cjs packages it. Searched: " + " | ".join(searched), "panels": []}
    dashboard = _load_json(dashboard_path)
    registry = _load_json(ROOT / "config" / "collector.json")
    registry_source = "rubika" if source in {"shad-rubika", "shad", "rubika"} else source
    registry_rows = [
        row for row in (registry.get("series") or [])
        if isinstance(row, dict)
        and row.get("dashboard_source") == registry_source
    ]
    by_itemid: dict[str, dict[str, Any]] = {}
    for row in registry_rows:
        itemid = str(row.get("itemid") or "").strip()
        if not itemid:
            continue
        if itemid in by_itemid:
            raise ValueError(f"Duplicate {source} Registry itemid: {itemid}")
        by_itemid[itemid] = row

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    is_shad_rubika = source in {"shad-rubika", "shad", "rubika"}
    v4_registry: dict[str, dict[str, Any]] = {}
    latest_data_by_series: dict[str, int | None] = {}
    latest_data_errors: dict[str, str] = {}
    latest_raw_by_series: dict[str, int | None] = {}
    latest_raw_quality_by_series: dict[str, str | None] = {}
    latest_raw_errors: dict[str, str] = {}
    latest_data_timestamp_ms: int | None = None
    latest_raw_data_timestamp_ms: int | None = None
    if is_shad_rubika:
        # The dashboard follows the newest eligible Collector V4 source
        # timestamp, not the wall-clock time or the time this process started.
        # This keeps the requested 24-hour default visible after downtime/restarts.
        try:
            from collector_v4.baseline_source import (
                load_v4_registry,
                latest_eligible_timestamp_ms,
                latest_raw_point_metadata,
            )
            v4_registry = load_v4_registry(ROOT)
            for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
                graph = v4_registry.get(series_id)
                if graph is None:
                    latest_data_by_series[series_id] = None
                    continue
                try:
                    latest_data_by_series[series_id] = latest_eligible_timestamp_ms(
                        graph, project_root=ROOT, now_ms=now_ms
                    )
                except Exception as exc:
                    latest_data_by_series[series_id] = None
                    latest_data_errors[series_id] = f"{type(exc).__name__}: {exc}"
                try:
                    raw_meta = latest_raw_point_metadata(graph, project_root=ROOT, now_ms=now_ms)
                    latest_raw_by_series[series_id] = raw_meta.get("timestamp_ms")
                    latest_raw_quality_by_series[series_id] = raw_meta.get("quality")
                except Exception as exc:
                    latest_raw_by_series[series_id] = None
                    latest_raw_quality_by_series[series_id] = None
                    latest_raw_errors[series_id] = f"{type(exc).__name__}: {exc}"
            available_latest = [
                value for value in latest_data_by_series.values()
                if isinstance(value, int) and value > 0
            ]
            latest_data_timestamp_ms = max(available_latest) if available_latest else None
            available_raw = [
                value for value in latest_raw_by_series.values()
                if isinstance(value, int) and value > 0
            ]
            latest_raw_data_timestamp_ms = max(available_raw) if available_raw else None
        except Exception as exc:
            latest_data_errors["registry"] = f"{type(exc).__name__}: {exc}"

        try:
            if follow_latest:
                if from_ms is not None or to_ms is not None:
                    return {"status": "error", "error": "follow_latest cannot be combined with explicit from_ms/to_ms", "panels": []}
                selected_hours = float(window_hours)
                if not math.isfinite(selected_hours) or not 0.25 <= selected_hours <= 168:
                    return {"status": "error", "error": "window_hours must be between 0.25 and 168", "panels": []}
                duration_ms = int(round(selected_hours * 60 * 60 * 1000))
                to_ms = latest_data_timestamp_ms if latest_data_timestamp_ms is not None else now_ms
                from_ms = to_ms - duration_ms
            else:
                from_ms = int(from_ms) if from_ms is not None else now_ms - 24 * 60 * 60 * 1000
                to_ms = int(to_ms) if to_ms is not None else now_ms
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "error": "from_ms, to_ms and window_hours must be valid time values", "panels": []}
        if from_ms <= 0 or to_ms <= from_ms or to_ms > now_ms + 120_000:
            return {"status": "error", "error": "invalid Shad/Rubika time range", "panels": []}
        if to_ms - from_ms > 7 * 86_400_000:
            return {"status": "error", "error": "A single Shad/Rubika chart window cannot exceed 7 days; navigate through adjacent windows.", "panels": []}

    previous_data_by_series: dict[str, int | None] = {}
    previous_data_errors: dict[str, str] = {}
    previous_data_timestamp_ms: int | None = None
    if is_shad_rubika and v4_registry:
        from collector_v4.baseline_source import latest_eligible_timestamp_ms
        for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
            graph = v4_registry.get(series_id)
            if graph is None:
                previous_data_by_series[series_id] = None
                continue
            try:
                previous_data_by_series[series_id] = latest_eligible_timestamp_ms(
                    graph,
                    project_root=ROOT,
                    now_ms=now_ms,
                    before_ms=int(from_ms),
                )
            except Exception as exc:
                previous_data_by_series[series_id] = None
                previous_data_errors[series_id] = f"{type(exc).__name__}: {exc}"
        previous_candidates = [
            value for value in previous_data_by_series.values()
            if isinstance(value, int) and value > 0
        ]
        previous_data_timestamp_ms = max(previous_candidates) if previous_candidates else None

    try:
        limit = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        limit = 180
    db_path = _resolve_bus_path()
    conn: sqlite3.Connection | None = None
    bus_error: str | None = None
    if db_path.is_file():
        try:
            conn = _connect_readonly(db_path, timeout=15)
        except Exception as exc:
            # A legacy Bus failure must not block the two authoritative V4
            # Shad/Rubika signals. Non-V4 signals will report their own status.
            bus_error = f"{type(exc).__name__}: {exc}"
    cache: dict[str, dict[str, Any]] = {}

    def load_row(
        itemid: str,
        query_alias: str,
        panel_title: str,
        source_unit: str | None = None,
    ) -> dict[str, Any]:
        row = by_itemid.get(itemid)
        if row is None:
            return {
                "series_id": None, "itemid": itemid or None,
                "label": query_alias or panel_title, "enabled": False,
                "status": "unregistered", "reason": "source signal has no matching Collector Registry entry",
                "points": [],
            }
        sid = str(row.get("series_id") or "").strip()
        label = query_alias or str(row.get("axis_name") or panel_title or sid)
        if sid in cache:
            return {
                **cache[sid],
                "label": label,
                "unit": cache[sid].get("unit") or source_unit or None,
            }
        result: dict[str, Any] = {
            "series_id": sid, "itemid": itemid, "label": label,
            "enabled": row.get("enabled") is True, "status": "no_data",
            "reason": None, "points": [], "source": "collector_bus",
            "semantic": row.get("semantic") or ("traffic_rate" if source_unit == "bps" else None),
            "unit": row.get("unit") or source_unit or None,
        }
        if row.get("enabled") is not True:
            result.update(status="disabled", reason="series is disabled in Collector Registry")
            cache[sid] = result
            return result
        if is_shad_rubika and sid in {"SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS"}:
            try:
                from collector_v4.baseline_source import read_graph_points
                graph = v4_registry.get(sid)
                if graph is None:
                    raise RuntimeError(f"{sid} is missing from Collector V4 Registry.")
                # V4 owns the authoritative semantics and display units for
                # these two signals. The legacy dashboard Registry omits unit,
                # which previously rendered raw bps/count integers in the UI.
                result["semantic"] = graph.get("semantic") or result.get("semantic")
                result["unit"] = graph.get("unit") or result.get("unit")
                v4_rows, source_audit = read_graph_points(
                    graph, project_root=ROOT, lower_ms=from_ms, upper_ms=to_ms, now_ms=now_ms,
                )
                # Formula V3 consumes one latest valid observation per canonical
                # two-minute slot. Plot the exact same observation set; otherwise
                # duplicate/off-grid source rows could be shown against a repeated
                # model prediction and distort chart counts and validation.
                latest_by_slot: dict[int, dict[str, Any]] = {}
                for point in v4_rows:
                    slot_ms = int(point["baseline_slot_timestamp_ms"])
                    previous = latest_by_slot.get(slot_ms)
                    if previous is None or int(point["timestamp_ms"]) >= int(previous["timestamp_ms"]):
                        latest_by_slot[slot_ms] = point
                display_rows = sorted(latest_by_slot.values(), key=lambda point: int(point["timestamp_ms"]))
                display_audit = {
                    **source_audit,
                    "dashboard_points_after_slot_dedupe": len(display_rows),
                    "dashboard_same_slot_rows_collapsed": max(0, len(v4_rows) - len(display_rows)),
                    "dashboard_model_input_alignment": "latest_valid_observation_per_canonical_2m_slot",
                }
                result.update(
                    points=[{
                        "timestamp_ms": int(point["timestamp_ms"]),
                        "baseline_slot_timestamp_ms": int(point["baseline_slot_timestamp_ms"]),
                        "baseline_slot_offset_ms": int(point["baseline_slot_offset_ms"]),
                        "value": float(point["value"]),
                        "grid_status": str(point.get("source_quality") or "unknown"),
                        "source_lag_seconds": point.get("source_lag_seconds"),
                    } for point in display_rows],
                    status="ready" if display_rows else "no_data",
                    reason=None if display_rows else "No eligible Collector V4 samples exist in the selected time window.",
                    source="collector_v4_hot_cold_sqlite",
                    source_audit=display_audit,
                )
            except Exception as exc:
                result.update(status="source_unavailable", reason=f"Collector V4 read failed: {type(exc).__name__}: {exc}", source="collector_v4_hot_cold_sqlite")
            cache[sid] = result
            return result
        table = str(row.get("bus_table") or "").strip()
        if conn is None:
            result.update(status="bus_unavailable", reason=bus_error or "Collector SQLite database is not available")
            cache[sid] = result
            return result
        if not table or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            result.update(status="invalid_registry", reason="invalid or missing Bus table in Collector Registry")
            cache[sid] = result
            return result
        try:
            columns = [str(col[1]) for col in conn.execute(f"PRAGMA table_info([{table}])").fetchall()]
            if not columns:
                result.update(status="table_missing", reason=f"Bus table {table} has not been created yet")
                cache[sid] = result
                return result
            colset = set(columns)
            if "source_timestamp_ms" in colset and "timestamp_ms" in colset:
                ts_expr = "COALESCE(source_timestamp_ms, timestamp_ms)"
            elif "source_timestamp_ms" in colset:
                ts_expr = "source_timestamp_ms"
            elif "timestamp_ms" in colset:
                ts_expr = "timestamp_ms"
            else:
                result.update(status="invalid_bus_schema", reason="Bus table has no supported timestamp column")
                cache[sid] = result
                return result
            filters: list[str] = []
            query_params: list[Any] = []
            if "series_id" in colset:
                filters.append("series_id = ?")
                query_params.append(sid)

            # The two primary V4 signals already use the selected window above.
            # The remaining Shad/Rubika signals still live in the legacy Bus;
            # they must obey exactly the same from/to range rather than silently
            # returning only the latest UI limit (typically 180 rows / six hours).
            query_limit = limit
            source_interval_seconds = None
            if is_shad_rubika:
                filters.extend([f"{ts_expr} >= ?", f"{ts_expr} <= ?"])
                query_params.extend([int(from_ms), int(to_ms)])
                schedule = row.get("schedule") if isinstance(row.get("schedule"), dict) else {}
                poll_cfg = registry.get("poll") if isinstance(registry.get("poll"), dict) else {}
                try:
                    source_interval_seconds = max(1, int(
                        schedule.get(
                            "source_interval_seconds",
                            row.get("source_interval_seconds", row.get("interval_seconds", poll_cfg.get("interval_seconds", 120))),
                        ) or 120
                    ))
                except (TypeError, ValueError, OverflowError):
                    source_interval_seconds = 120
                expected_range_points = int(math.ceil(
                    max(0, int(to_ms) - int(from_ms)) / (source_interval_seconds * 1000)
                )) + 3
                # A Shad/Rubika window is capped at seven days above. 10,000
                # safely holds the full two-minute grid plus jitter/duplicates.
                query_limit = min(10_000, max(1, expected_range_points))
            where_sql = " WHERE " + " AND ".join(filters) if filters else ""
            query_params.append(query_limit)
            rows = conn.execute(
                f"SELECT * FROM [{table}]{where_sql} ORDER BY {ts_expr} DESC LIMIT ?",
                query_params,
            ).fetchall()
            points = []
            invalid_rows = 0
            for raw in rows:
                data = dict(raw)
                timestamp = data.get("source_timestamp_ms")
                if timestamp is None:
                    timestamp = data.get("timestamp_ms")
                timestamp_ms = _positive_epoch_ms(timestamp)
                raw_value = data.get("value_raw")
                if raw_value is None:
                    raw_value = data.get("value")
                if timestamp_ms is None or isinstance(raw_value, bool):
                    invalid_rows += 1
                    continue
                try:
                    value = float(raw_value)
                except (TypeError, ValueError, OverflowError):
                    invalid_rows += 1
                    continue
                if not math.isfinite(value):
                    invalid_rows += 1
                    continue
                points.append({
                    "timestamp_ms": timestamp_ms, "value": value,
                    "grid_status": data.get("grid_status") or "unknown",
                    "source_lag_seconds": data.get("source_lag_seconds"),
                })
            points.reverse()
            result.update(points=points, status="ready" if points else "no_data",
                          reason=None if points else "no samples have been stored for this series yet")
            if is_shad_rubika:
                def nearest_slot(timestamp_value: int) -> tuple[int, int]:
                    remainder = (int(timestamp_value) - 60_000) % 120_000
                    signed = remainder if remainder <= 60_000 else remainder - 120_000
                    return int(timestamp_value) - signed, abs(int(signed))

                requested_first_slot, _ = nearest_slot(int(from_ms))
                requested_last_slot, _ = nearest_slot(int(to_ms))
                expected_slots = (
                    max(0, (requested_last_slot - requested_first_slot) // 120_000 + 1)
                    if requested_last_slot >= requested_first_slot else 0
                )
                observed_slots: set[int] = set()
                offsets: list[int] = []
                source_timestamps: list[int] = []
                source_lags: list[float] = []
                for point in points:
                    slot, offset = nearest_slot(int(point["timestamp_ms"]))
                    if requested_first_slot <= slot <= requested_last_slot:
                        observed_slots.add(slot)
                        offsets.append(offset)
                        source_timestamps.append(int(point["timestamp_ms"]))
                    lag = point.get("source_lag_seconds")
                    if isinstance(lag, (int, float)) and math.isfinite(float(lag)):
                        source_lags.append(float(lag))
                ordered_slots = sorted(observed_slots)
                slot_intervals = [
                    (right - left) / 1000.0
                    for left, right in zip(ordered_slots, ordered_slots[1:])
                    if right > left
                ]
                ordered_offsets = sorted(offsets)
                def percentile(values: list[float], quantile: float) -> float | None:
                    if not values:
                        return None
                    position = (len(values) - 1) * quantile
                    lower, upper = math.floor(position), math.ceil(position)
                    return float(values[lower] + (values[upper] - values[lower]) * (position - lower))
                observed_count = len(observed_slots)
                missing_count = max(0, expected_slots - observed_count)
                first_source = min(source_timestamps) if source_timestamps else None
                last_source = max(source_timestamps) if source_timestamps else None
                result["source_audit"] = {
                    "source_type": "legacy_collector_bus",
                    "rows_included": len(points),
                    "rows_returned": len(rows),
                    "rows_invalid": invalid_rows,
                    "source_interval_seconds": source_interval_seconds,
                    "query_row_limit": query_limit,
                    "requested_window_start_ms": int(from_ms),
                    "requested_window_end_ms": int(to_ms),
                    "requested_window_expected_two_minute_slots": expected_slots,
                    "requested_window_observed_two_minute_slots": observed_count,
                    "requested_window_missing_two_minute_slots": missing_count,
                    "requested_window_slot_coverage_ratio": (
                        round(min(1.0, observed_count / expected_slots), 6) if expected_slots else 0.0
                    ),
                    "source_timestamp_min_ms": first_source,
                    "source_timestamp_max_ms": last_source,
                    "expected_two_minute_slots": (
                        max(1, (ordered_slots[-1] - ordered_slots[0]) // 120_000 + 1)
                        if len(ordered_slots) > 1 else len(ordered_slots)
                    ),
                    "observed_two_minute_slots": len(ordered_slots),
                    "slot_coverage_ratio": (
                        round(len(ordered_slots) / max(1, (ordered_slots[-1] - ordered_slots[0]) // 120_000 + 1), 6)
                        if ordered_slots else 0.0
                    ),
                    "timestamp_offset_ms": {
                        "nonzero_count": sum(1 for value in offsets if value > 0),
                        "max": max(offsets) if offsets else None,
                        "p50": percentile(ordered_offsets, 0.50),
                        "p95": percentile(ordered_offsets, 0.95),
                    },
                    "source_cadence": {
                        "interval_count": len(slot_intervals),
                        "median_seconds": percentile(slot_intervals, 0.50),
                        "p95_seconds": percentile(slot_intervals, 0.95),
                        "max_seconds": max(slot_intervals) if slot_intervals else None,
                        "non_120_second_intervals": sum(1 for value in slot_intervals if value != 120.0),
                    },
                    "ingest_lag_seconds_at_collection": {
                        "sample_count": len(source_lags),
                        "p50": percentile(source_lags, 0.50),
                        "p95": percentile(source_lags, 0.95),
                        "max": max(source_lags) if source_lags else None,
                    },
                }
        except sqlite3.Error as exc:
            result.update(status="query_error", reason=f"{type(exc).__name__}: {exc}")
        cache[sid] = result
        return {**result, "label": label}

    panels: list[dict[str, Any]] = []
    raw_query_count = 0
    try:
        elements = (dashboard.get("spec") or {}).get("elements") or {}
        for element_key, wrapper in elements.items():
            panel_spec = (wrapper or {}).get("spec") or {}
            query_wrappers = ((panel_spec.get("data") or {}).get("spec") or {}).get("queries") or []
            if not query_wrappers:
                continue
            try:
                panel_id = int(panel_spec.get("id"))
            except (TypeError, ValueError):
                match = re.search(r"panel-(\d+)", str(element_key))
                if not match:
                    continue
                panel_id = int(match.group(1))
            viz_config = panel_spec.get("vizConfig") if isinstance(panel_spec.get("vizConfig"), dict) else {}
            viz_spec = viz_config.get("spec") if isinstance(viz_config.get("spec"), dict) else {}
            field_config = viz_spec.get("fieldConfig") if isinstance(viz_spec.get("fieldConfig"), dict) else {}
            field_defaults = field_config.get("defaults") if isinstance(field_config.get("defaults"), dict) else {}
            panel_unit_value = str(field_defaults.get("unit") or "").strip()
            panel_unit = panel_unit_value or None
            panel_series = []
            for query_wrapper in query_wrappers:
                query_spec = (query_wrapper or {}).get("spec") or {}
                query = query_spec.get("query") or {}
                if str(query.get("group") or "").casefold() != "mysql":
                    continue
                sql = str((query.get("spec") or {}).get("rawSql") or "")
                # Grafana's Timeshift comparison query is not a separately collected source.
                if "$Timeshift" in sql or re.search(r"\bOld data\b", sql, re.IGNORECASE):
                    continue
                item_match = re.search(r"\bitemid\s*=\s*['\"]?(\d+)['\"]?", sql, re.IGNORECASE)
                if not item_match:
                    panel_series.append({
                        "series_id": None, "itemid": None, "label": "Unparsed Grafana query",
                        "enabled": False, "status": "invalid_source_query",
                        "reason": "query does not expose a supported itemid", "points": [],
                    })
                    continue
                itemid = item_match.group(1)
                row = by_itemid.get(itemid)
                alias_match = re.search(r"\bvalue\s+AS\s+['\"]([^'\"]+)['\"]", sql, re.IGNORECASE)
                alias = alias_match.group(1).strip() if alias_match else (
                    str(row.get("axis_name") or panel_spec.get("title") or itemid) if row else str(panel_spec.get("title") or itemid)
                )
                # Shad and Rubika are one service and are intentionally shown together.
                if row is None:
                    continue
                raw_query_count += 1
                sql_lower = sql.casefold()
                display_mode = "max" if "order by value desc" in sql_lower else (
                    "current" if "order by clock desc" in sql_lower else "timeseries"
                )
                panel_series.append({
                    **load_row(itemid, alias, str(panel_spec.get("title") or "")),
                    "display_mode": display_mode,
                })
            if panel_series:
                panels.append({
                    "panel_id": panel_id,
                    "title": str(panel_spec.get("title") or f"Panel {panel_id}"),
                    "viz_type": str(((panel_spec.get("vizConfig") or {}).get("group") or "timeseries")),
                    "series": panel_series,
                })
        panels.sort(key=lambda item: item["panel_id"])
        return {
            "status": "ok",
            "dashboard_title": fallback_title if source in {"shad-rubika", "shad", "rubika"} else str((dashboard.get("spec") or {}).get("title") or fallback_title),
            "dashboard_name": str((dashboard.get("metadata") or {}).get("name") or ""),
            "panel_count": len(panels), "raw_query_count": raw_query_count,
            "unique_series_count": len(cache), "registry_series_count": len(registry_rows),
            "ready_series_count": sum(1 for item in cache.values() if item.get("status") == "ready"),
            "point_limit_per_series": limit,
            "data_source": "mixed_v4_and_bus" if is_shad_rubika else "collector_bus",
            "time_window": ({
                "from_ms": from_ms,
                "to_ms": to_ms,
                "duration_ms": to_ms - from_ms,
                "follow_latest": bool(follow_latest),
                "anchor_timestamp_ms": latest_data_timestamp_ms if follow_latest else None,
                "latest_data_timestamp_ms": latest_data_timestamp_ms,
                "latest_data_by_series": latest_data_by_series,
                "latest_data_errors": latest_data_errors,
                "latest_raw_data_timestamp_ms": latest_raw_data_timestamp_ms,
                "latest_raw_by_series": latest_raw_by_series,
                "latest_raw_quality_by_series": latest_raw_quality_by_series,
                "latest_raw_errors": latest_raw_errors,
                "latest_data_age_seconds": max(0.0, (now_ms - latest_data_timestamp_ms) / 1000.0) if latest_data_timestamp_ms is not None else None,
                "previous_data_timestamp_ms": previous_data_timestamp_ms,
                "previous_data_by_series": previous_data_by_series,
                "previous_data_errors": previous_data_errors,
            } if is_shad_rubika else None),
            "panels": panels,
        }
    finally:
        if conn is not None:
            conn.close()


def _downsample_minmax_history(points: list[dict[str, Any]], maximum_points: int = 1800) -> list[dict[str, Any]]:
    """Keep local minima/maxima in time order for a faithful overview-only envelope."""
    maximum_points = max(4, min(int(maximum_points), 5000))
    if len(points) <= maximum_points:
        return list(points)
    bucket_count = max(1, (maximum_points - 2) // 2)
    selected_indices: set[int] = {0, len(points) - 1}
    count = len(points)
    for bucket in range(bucket_count):
        start = int(bucket * count / bucket_count)
        end = max(start + 1, int((bucket + 1) * count / bucket_count))
        end = min(count, end)
        if end <= start:
            continue
        minimum_index = min(range(start, end), key=lambda index: float(points[index]["value"]))
        maximum_index = max(range(start, end), key=lambda index: float(points[index]["value"]))
        selected_indices.add(minimum_index)
        selected_indices.add(maximum_index)
    return [points[index] for index in sorted(selected_indices)[:maximum_points]]


def api_source_dashboard_overview(source: str, days: int = 90, maximum_points: int = 1800) -> dict[str, Any]:
    """Return a downsampled 90-day visual index; it is never used for model inputs."""
    if source not in {"shad-rubika", "shad", "rubika"}:
        return {"status": "unavailable", "error": "overview_not_supported_for_source", "series": []}
    try:
        days = max(1, min(int(days), 100))
        maximum_points = max(100, min(int(maximum_points), 5000))
    except (TypeError, ValueError, OverflowError):
        return {"status": "error", "error": "days and maximum_points must be integers", "series": []}

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    lower_ms = now_ms - days * 86_400_000
    from collector_v4.baseline_source import load_v4_registry, read_graph_points

    registry = load_v4_registry(ROOT)
    output: list[dict[str, Any]] = []
    for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
        graph = registry.get(series_id)
        if graph is None:
            output.append({
                "series_id": series_id,
                "label": series_id,
                "status": "unregistered",
                "reason": "series is missing from Collector V4 Registry",
                "points": [],
            })
            continue
        try:
            rows, audit = read_graph_points(
                graph,
                project_root=ROOT,
                lower_ms=lower_ms,
                upper_ms=now_ms,
                now_ms=now_ms,
            )
            latest_by_slot: dict[int, dict[str, Any]] = {}
            for row in rows:
                slot_ms = int(row["baseline_slot_timestamp_ms"])
                previous = latest_by_slot.get(slot_ms)
                if previous is None or int(row["timestamp_ms"]) >= int(previous["timestamp_ms"]):
                    latest_by_slot[slot_ms] = row
            ordered_rows = sorted(latest_by_slot.values(), key=lambda row: int(row["timestamp_ms"]))
            exact_overview = [
                {"timestamp_ms": int(row["timestamp_ms"]), "value": float(row["value"])}
                for row in ordered_rows
                if math.isfinite(float(row["value"]))
            ]
            sampled = _downsample_minmax_history(exact_overview, maximum_points)
            output.append({
                "series_id": series_id,
                "label": str(graph.get("display_name") or graph.get("graph_id") or series_id),
                "status": "ready" if exact_overview else "no_data",
                "reason": None if exact_overview else "No eligible Collector V4 samples exist in the overview range.",
                "source": "collector_v4_hot_cold_sqlite",
                "raw_unique_slots": len(exact_overview),
                "latest_timestamp_ms": int(exact_overview[-1]["timestamp_ms"]) if exact_overview else None,
                "overview_points": len(sampled),
                "downsample_method": "time_bucket_min_max_preserving",
                "points": sampled,
                "source_audit": audit,
            })
        except Exception as exc:
            output.append({
                "series_id": series_id,
                "label": str(graph.get("display_name") or series_id),
                "status": "unavailable",
                "reason": f"{type(exc).__name__}: {exc}",
                "source": "collector_v4_hot_cold_sqlite",
                "points": [],
            })

    latest_overview_timestamps = [
        int(item["latest_timestamp_ms"])
        for item in output
        if isinstance(item.get("latest_timestamp_ms"), int) and int(item["latest_timestamp_ms"]) > 0
    ]
    latest_data_timestamp_ms = max(latest_overview_timestamps) if latest_overview_timestamps else None
    return {
        "status": "ok",
        "source": "collector_v4_hot_cold_sqlite",
        "days": days,
        "window_start_ms": lower_ms,
        "window_end_ms": now_ms,
        "latest_data_timestamp_ms": latest_data_timestamp_ms,
        "maximum_points_per_series": maximum_points,
        "series": output,
        "note": "The reduced overview is navigation-only. Exact chart points and Formula V3 model inputs are read separately from Collector V4.",
    }


def api_collector_config_get() -> dict[str, Any]:
    import hashlib
    path = ROOT / "config" / "collector.json"
    raw = path.read_bytes()
    cfg = json.loads(raw.decode("utf-8"))
    items = []
    for row in cfg.get("series") or []:
        if not isinstance(row, dict) or not str(row.get("series_id") or "").strip():
            continue
        schedule = row.get("schedule") if isinstance(row.get("schedule"), dict) else {}
        global_schedule = cfg.get("schedule") if isinstance(cfg.get("schedule"), dict) else {}
        expected_lag = int(schedule.get("expected_lag_seconds", row.get("expected_lag_seconds", global_schedule.get("expected_lag_seconds", 300))) or 0)
        warn_seconds = int(schedule.get("warn_after_seconds", expected_lag + int(schedule.get("stale_slack_seconds", row.get("stale_slack_seconds", global_schedule.get("stale_slack_seconds", 120))))) or 0)
        error_seconds = int(schedule.get("error_after_seconds", expected_lag + int(schedule.get("stale_error_slack_seconds", row.get("stale_error_slack_seconds", global_schedule.get("stale_error_slack_seconds", 300))))) or 0)
        poll_interval = int((cfg.get("poll") or {}).get("interval_seconds", 120) or 120)
        source_interval = int(
            schedule.get(
                "source_interval_seconds",
                row.get("source_interval_seconds", row.get("interval_seconds", poll_interval)),
            ) or poll_interval
        )
        source_interval = max(1, source_interval)
        items.append({
            "series_id": str(row["series_id"]),
            "display_name": str(row.get("display_name") or row.get("panel_title") or row["series_id"]),
            "panel_title": str(row.get("panel_title") or ""),
            "axis_name": str(row.get("axis_name") or ""),
            "dashboard_source": str(row.get("dashboard_source") or "other"),
            "endpoint": str(row.get("endpoint") or ""),
            "enabled": row.get("enabled", True) is True,
            "bus_table": str(row.get("bus_table") or row.get("table") or ""),
            "expected_lag_seconds": expected_lag,
            "source_interval_seconds": source_interval,
            "warn_after_seconds": warn_seconds,
            "warn_after_cycles": int(schedule.get("warn_after_cycles", max(1, (warn_seconds + source_interval - 1) // source_interval))),
            "error_after_seconds": error_seconds,
            "error_after_cycles": int(schedule.get("error_after_cycles", max(1, (error_seconds + source_interval - 1) // source_interval))),
        })
    items.sort(key=lambda row: (row["dashboard_source"], row["panel_title"].casefold(), row["series_id"]))
    return {
        "items": items, "count": len(items),
        "enabled_count": sum(1 for row in items if row["enabled"]),
        "disabled_count": sum(1 for row in items if not row["enabled"]),
        "revision": hashlib.sha256(raw).hexdigest(),
        "restart_required": True,
        "note": "Saving updates the Registry. Restart Live Collector, History Collector, and Core Engine to reload their in-memory configuration.",
    }


@_serialize_config_write
def api_collector_config_post(payload: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    import os
    import tempfile

    path = ROOT / "config" / "collector.json"
    raw = path.read_bytes()
    current_revision = hashlib.sha256(raw).hexdigest()
    expected = str(payload.get("expected_revision") or "").strip()
    if not expected:
        return {"ok": False, "error": "expected_revision_required", "status": 400}
    if expected != current_revision:
        return {"ok": False, "error": "revision_mismatch", "status": 409, "current_revision": current_revision}
    changes = payload.get("changes")
    if not isinstance(changes, list) or not changes:
        return {"ok": False, "error": "changes_must_be_a_non_empty_array", "status": 400}
    cfg = json.loads(raw.decode("utf-8"))
    rows = cfg.get("series")
    if not isinstance(rows, list):
        return {"ok": False, "error": "collector_registry_series_missing", "status": 500}
    by_id = {
        str(row.get("series_id") or "").strip(): row
        for row in rows if isinstance(row, dict) and str(row.get("series_id") or "").strip()
    }
    seen: set[str] = set()
    for change in changes:
        if not isinstance(change, dict):
            return {"ok": False, "error": "each_change_must_be_an_object", "status": 400}
        sid = str(change.get("series_id") or "").strip()
        if not sid or sid in seen or sid not in by_id:
            return {"ok": False, "error": f"invalid_series_change:{sid or 'missing_id'}", "status": 400}
        allowed = {"series_id", "enabled", "warn_after_seconds", "warn_after_cycles", "error_after_seconds", "error_after_cycles"}
        if set(change) - allowed or not any(key in change for key in allowed - {"series_id"}):
            return {"ok": False, "error": f"invalid_series_change_fields:{sid}", "status": 400}
        if "enabled" in change and not isinstance(change["enabled"], bool):
            return {"ok": False, "error": f"invalid_enabled_value:{sid}", "status": 400}
        seen.add(sid)
    for change in changes:
        row = by_id[str(change["series_id"]).strip()]
        if "enabled" in change:
            row["enabled"] = change["enabled"]
        threshold_keys = {"warn_after_seconds", "warn_after_cycles", "error_after_seconds", "error_after_cycles"}
        if threshold_keys.intersection(change):
            schedule = row.get("schedule") if isinstance(row.get("schedule"), dict) else {}
            schedule = dict(schedule)
            global_schedule = cfg.get("schedule") if isinstance(cfg.get("schedule"), dict) else {}
            expected_lag = int(schedule.get("expected_lag_seconds", row.get("expected_lag_seconds", global_schedule.get("expected_lag_seconds", 300))) or 0)
            poll_interval = int((cfg.get("poll") or {}).get("interval_seconds", 120) or 120)
            source_interval = int(
                schedule.get(
                    "source_interval_seconds",
                    row.get("source_interval_seconds", row.get("interval_seconds", poll_interval)),
                ) or poll_interval
            )
            source_interval = max(1, source_interval)
            stale_slack = int(schedule.get("stale_slack_seconds", row.get("stale_slack_seconds", global_schedule.get("stale_slack_seconds", 120))))
            stale_error_slack = int(schedule.get("stale_error_slack_seconds", row.get("stale_error_slack_seconds", global_schedule.get("stale_error_slack_seconds", 300))))
            current_warn = int(schedule.get("warn_after_seconds", expected_lag + stale_slack))
            current_error = int(schedule.get("error_after_seconds", expected_lag + stale_error_slack))
            current_warn_cycles = int(schedule.get("warn_after_cycles", max(1, (current_warn + source_interval - 1) // source_interval)))
            current_error_cycles = int(schedule.get("error_after_cycles", max(1, (current_error + source_interval - 1) // source_interval)))
            values = {
                "warn_after_seconds": change.get("warn_after_seconds", current_warn),
                "warn_after_cycles": change.get("warn_after_cycles", current_warn_cycles),
                "error_after_seconds": change.get("error_after_seconds", current_error),
                "error_after_cycles": change.get("error_after_cycles", current_error_cycles),
            }
            try:
                values = {key: int(value) for key, value in values.items()}
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": f"freshness_thresholds_must_be_integers:{row['series_id']}", "status": 400}
            if any(value < 1 or value > 100000 for value in values.values()):
                return {"ok": False, "error": f"freshness_thresholds_out_of_range:{row['series_id']}", "status": 400}
            warn_effective = max(values["warn_after_seconds"], values["warn_after_cycles"] * source_interval)
            error_effective = max(values["error_after_seconds"], values["error_after_cycles"] * source_interval)
            if warn_effective < expected_lag or error_effective <= warn_effective:
                return {"ok": False, "error": f"error_threshold_must_exceed_warning_and_expected_lag:{row['series_id']}", "status": 400}
            schedule.update(values)
            schedule["stale_slack_seconds"] = warn_effective - expected_lag
            schedule["stale_error_slack_seconds"] = error_effective - expected_lag
            row["schedule"] = schedule
    try:
        from collector.config_loader import validate_collector_registry
        validate_collector_registry(cfg, path_hint=str(path))
    except Exception as exc:
        return {"ok": False, "error": f"registry_validation_failed:{type(exc).__name__}:{exc}", "status": 400}
    serialized = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    fd, temporary = tempfile.mkstemp(prefix="collector-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    new_revision = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "ok": True, "revision": new_revision,
        "changed_count": len(changes),
        "enabled_count": sum(1 for row in by_id.values() if row.get("enabled") is True),
        "disabled_count": sum(1 for row in by_id.values() if row.get("enabled") is False),
        "restart_required": True,
        "restart_targets": ["Live Collector", "History Collector", "Core Engine"],
    }
