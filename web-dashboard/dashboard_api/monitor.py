"""Core monitor-status service, separated from the HTTP/bootstrap module.

The server supplies a small compatibility namespace so existing tests and
integrations can continue to patch the same configuration/path helpers while
the service implementation moves behind a domain boundary.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def read_core_monitor_status(services: dict[str, Any]) -> dict:
    required = (
        "IRAN",
        "PROJECT_ROOT",
        "_resolve",
        "_parse_json_object",
        "load_config",
        "load_core_config",
        "utc_now",
        "IDENTIFIER_RE",
    )
    missing = [name for name in required if name not in services]
    if missing:
        raise RuntimeError("Missing dashboard monitor dependencies: " + ", ".join(missing))
    namespace = globals()
    namespace.update({name: services[name] for name in required})
    return _read_core_monitor_status_impl()


def _read_core_monitor_status_impl() -> dict:
    """Return one status row per monitored collector axis, adjusted for source lag."""
    collector_cfg = load_config()
    core_cfg = load_core_config()
    ops_cfg = core_cfg.get("ops_monitor") or {}
    missing_cfg = ops_cfg.get("missing_data") or {}
    series_overrides = ops_cfg.get("series_overrides") or {}

    def _series_override(series_id: str) -> dict:
        value = series_overrides.get(series_id) if isinstance(series_overrides, dict) else None
        return value if isinstance(value, dict) else {}

    def _rule_for_series(series_id: str, rule_name: str) -> dict:
        value = ops_cfg.get(rule_name) or {}
        merged = dict(value) if isinstance(value, dict) else {}
        override = _series_override(series_id).get(rule_name)
        if isinstance(override, dict):
            merged.update(override)
        return merged

    bus_cfg = core_cfg.get("bus") or {}
    store_cfg = core_cfg.get("stores") or {}
    bus_path = _resolve(str(bus_cfg.get("sqlite_path") or (collector_cfg.get("bus") or {}).get("sqlite_path") or "data/bus/points.sqlite"))
    alert_path = _resolve(str(store_cfg.get("alerts_sqlite") or "data/core/alerts.sqlite"))
    default_interval = max(30, int((core_cfg.get("time") or {}).get("slot_minutes", 2) * 60 or 120))
    default_lag = max(0.0, float(ops_cfg.get("expected_lag_seconds", 300) or 0))
    warn_slots = max(1, int(missing_cfg.get("warn_after_missed_slots", 1) or 1))
    critical_slots = max(warn_slots, int(missing_cfg.get("critical_after_missed_slots", 2) or 2))
    never_warn = max(0.0, float(missing_cfg.get("never_seen_warn_after_seconds", default_lag + default_interval * warn_slots) or 0))
    never_critical = max(never_warn, float(missing_cfg.get("never_seen_critical_after_seconds", default_lag + default_interval * critical_slots) or 0))
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    # Baseline multi-panel coverage (folder map + file presence)
    baseline_cfg = core_cfg.get("baseline") or {}
    baseline_root = _resolve(str(baseline_cfg.get("root") or "data/baseline"))
    panel_map = baseline_cfg.get("panel_map") if isinstance(baseline_cfg.get("panel_map"), dict) else {}
    series_detect_cfg = core_cfg.get("series") if isinstance(core_cfg.get("series"), dict) else {}
    baseline_detect_enabled = bool((core_cfg.get("baseline_detect") or {}).get("enabled", True))

    def _baseline_info_for(series_id: str) -> dict:
        folder = str(panel_map.get(series_id) or "").strip()
        if not folder:
            # fallback: lowercase series id as folder guess
            folder = series_id.lower()
        pq = baseline_root / folder / "baseline_current.parquet"
        csv = baseline_root / folder / "baseline_current.csv"
        legacy_pq = baseline_root / "baseline_current.parquet"
        loaded = pq.is_file() or csv.is_file()
        path_used = ""
        def _rel(p: Path) -> str:
            try:
                return str(p.resolve().relative_to(PROJECT_ROOT.resolve()))
            except Exception:
                return str(p)
        if pq.is_file():
            path_used = _rel(pq)
        elif csv.is_file():
            path_used = _rel(csv)
        elif legacy_pq.is_file() and series_id in {"SHAD_RUBIKA_TRAFFIC", "SHAD_TRAFFIC"}:
            loaded = True
            path_used = _rel(legacy_pq)
            folder = folder or "(legacy root)"
        sc = series_detect_cfg.get(series_id) if isinstance(series_detect_cfg.get(series_id), dict) else None
        detect_enabled = bool(baseline_detect_enabled and sc and sc.get("enabled", True))
        det = (sc or {}).get("detectors") if isinstance(sc, dict) else {}
        l1 = det.get("l1_pct") if isinstance(det, dict) else {}
        thresholds = {
            "high_pct": (l1 or {}).get("high_pct"),
            "low_pct": (l1 or {}).get("low_pct"),
            "z_threshold": ((det or {}).get("l2_robust_z") or {}).get("z_threshold") if isinstance(det, dict) else None,
            "min_methods_agree": ((sc or {}).get("alert_policy") or {}).get("min_methods_agree") if isinstance(sc, dict) else None,
        }
        if detect_enabled and loaded:
            coverage = "active"
        elif detect_enabled and not loaded:
            coverage = "configured_missing_file"
        elif loaded and not detect_enabled:
            coverage = "file_only"
        else:
            coverage = "off"
        return {
            "panel_folder": folder,
            "baseline_file": path_used,
            "baseline_loaded": loaded,
            "baseline_detect_enabled": detect_enabled,
            "baseline_coverage": coverage,
            "baseline_thresholds": thresholds,
        }

    catalog: dict[str, dict] = {}
    for item in collector_cfg.get("series") or []:

        if not isinstance(item, dict) or not item.get("enabled", True):
            continue
        sid = str(item.get("series_id") or "").strip()
        if not sid:
            continue
        schedule = item.get("schedule") if isinstance(item.get("schedule"), dict) else {}
        override = _series_override(sid)
        interval = override.get("interval_seconds", schedule.get("slot_seconds") or default_interval)
        expected_lag = override.get("expected_lag_seconds", schedule.get("expected_lag_seconds", default_lag))
        catalog[sid] = {
            "series_id": sid,
            "bus_table": str(item.get("bus_table") or (collector_cfg.get("bus") or {}).get("table") or "points"),
            "interval_seconds": max(30, int(interval or default_interval)),
            "expected_lag_seconds": max(0.0, float(expected_lag or 0)),
            "rule_thresholds": {
                "point_change": _rule_for_series(sid, "point_change"),
                "missing_data": _rule_for_series(sid, "missing_data"),
                "flatline": _rule_for_series(sid, "flatline"),
            },
            "panel_title": str(item.get("panel_title") or item.get("axis_name") or sid),
            "axis_name": str(item.get("axis_name") or ""),
            "panel_id": item.get("panel_id"),
            "itemid": str(item.get("itemid") or ""),
            "dashboard_url": str(item.get("dashboard_url") or ""),
            "query_file": str(item.get("query_file") or ""),
            "endpoint": str(item.get("endpoint") or ""),
            "enabled": True,
        }
    for sid, entry in (core_cfg.get("series") or {}).items():
        if not isinstance(entry, dict) or entry.get("enabled", True) is False:
            continue
        sid = str(sid)
        if sid not in catalog:
            override = _series_override(sid)
            interval = override.get("interval_seconds", entry.get("interval_seconds") or default_interval)
            expected_lag = override.get("expected_lag_seconds", entry.get("expected_lag_seconds", default_lag))
            catalog[sid] = {
                "series_id": sid,
                "bus_table": str(entry.get("bus_table") or bus_cfg.get("table") or "points"),
                "interval_seconds": max(30, int(interval or default_interval)),
                "expected_lag_seconds": max(0.0, float(expected_lag or 0)),
                "rule_thresholds": {
                    "point_change": _rule_for_series(sid, "point_change"),
                    "missing_data": _rule_for_series(sid, "missing_data"),
                    "flatline": _rule_for_series(sid, "flatline"),
                },
                "panel_title": str(entry.get("panel_title") or entry.get("axis_name") or sid),
                "axis_name": str(entry.get("axis_name") or ""),
                "panel_id": entry.get("panel_id"),
                "itemid": str(entry.get("itemid") or ""),
                "dashboard_url": str(entry.get("dashboard_url") or ""),
                "query_file": str(entry.get("query_file") or ""),
                "endpoint": str(entry.get("endpoint") or ""),
                "enabled": True,
            }

    latest_points: dict[str, dict] = {}
    bus_available = bus_path.is_file()
    bus_error = None
    if bus_available:
        uri = bus_path.as_uri() + "?mode=ro"
        try:
            with sqlite3.connect(uri, uri=True, timeout=3.0) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                for sid, item in catalog.items():
                    table_name = str(item["bus_table"])
                    if not IDENTIFIER_RE.fullmatch(table_name):
                        latest_points[sid] = {"error": "Invalid bus table identifier"}
                        continue
                    table_exists = connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table_name,),
                    ).fetchone()
                    if not table_exists:
                        latest_points[sid] = {"error": f"Bus table '{table_name}' does not exist"}
                        continue
                    row = connection.execute(
                        f'SELECT timestamp_ms, value, collected_at_utc, created_at_utc FROM "{table_name}" '
                        "WHERE series_id = ? ORDER BY timestamp_ms DESC LIMIT 1",
                        (sid,),
                    ).fetchone()
                    latest_points[sid] = dict(row) if row else {}
        except sqlite3.Error as exc:
            bus_error = str(exc)
    else:
        bus_error = f"Points database not found: {bus_path}"

    stored_states: dict[str, dict] = {}
    active_alerts: dict[str, list[dict]] = {}
    alert_db_available = alert_path.is_file()
    alert_error = None
    if alert_db_available:
        uri = alert_path.as_uri() + "?mode=ro"
        try:
            with sqlite3.connect(uri, uri=True, timeout=3.0) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                has_states = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_series_state'"
                ).fetchone()
                if has_states:
                    for row in connection.execute("SELECT series_id, state_json FROM ops_series_state"):
                        stored_states[str(row["series_id"])] = _parse_json_object(row["state_json"])
                has_alerts = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alerts'"
                ).fetchone()
                if has_alerts:
                    for row in connection.execute(
                        "SELECT id, series_id, direction, severity, status, title, detail_json, first_seen_utc, last_seen_utc "
                        "FROM alerts WHERE status='OPEN' ORDER BY last_seen_utc DESC"
                    ):
                        item = dict(row)
                        item["detail"] = _parse_json_object(item.pop("detail_json", None))
                        active_alerts.setdefault(str(item["series_id"]), []).append(item)
        except sqlite3.Error as exc:
            alert_error = str(exc)

    rows = []
    counts = {"healthy": 0, "warning": 0, "critical": 0, "waiting": 0, "unknown": 0}
    now_iso = utc_now()
    for sid, item in catalog.items():
        latest = latest_points.get(sid) or {}
        state = stored_states.get(sid) or {}
        alerts = active_alerts.get(sid) or []
        interval = float(item["interval_seconds"])
        expected_lag = float(item["expected_lag_seconds"])
        rule_thresholds = item.get("rule_thresholds") or {}
        row_missing_cfg = rule_thresholds.get("missing_data") if isinstance(rule_thresholds.get("missing_data"), dict) else missing_cfg
        row_warn_slots = max(1, int(row_missing_cfg.get("warn_after_missed_slots", 1) or 1))
        row_critical_slots = max(row_warn_slots, int(row_missing_cfg.get("critical_after_missed_slots", 2) or 2))
        row_never_warn = max(0.0, float(row_missing_cfg.get("never_seen_warn_after_seconds", expected_lag + interval * row_warn_slots) or 0))
        row_never_critical = max(row_never_warn, float(row_missing_cfg.get("never_seen_critical_after_seconds", expected_lag + interval * row_critical_slots) or 0))
        last_ts = int(latest["timestamp_ms"]) if latest.get("timestamp_ms") is not None else None
        raw_age = max(0.0, (now_ms - last_ts) / 1000.0) if last_ts is not None else None
        effective_age = max(0.0, raw_age - expected_lag) if raw_age is not None else None
        missed_slots = int(effective_age // interval) if effective_age is not None else None
        latest_iran = ""
        if last_ts is not None:
            try:
                latest_iran = datetime.fromtimestamp(last_ts / 1000.0, tz=IRAN).strftime("%Y-%m-%d %H:%M:%S")
            except (OverflowError, OSError, ValueError):
                latest_iran = ""
        state_since = state.get("monitored_since_ms")
        if state_since is not None:
            try:
                since_seconds = max(0.0, (now_ms - int(state_since)) / 1000.0)
            except (TypeError, ValueError, OverflowError):
                since_seconds = 0.0
        else:
            since_seconds = None

        if latest.get("error") or bus_error:
            status = "unknown"
            reason = str(latest.get("error") or bus_error)
        elif last_ts is None:
            if since_seconds is None:
                status = "waiting"
                reason = "Core has not initialized its persisted first-seen timer for this series yet."
            elif since_seconds >= row_never_critical:
                status = "critical"
                reason = "No data has ever been stored for this enabled series; the no-data critical grace has elapsed."
            elif since_seconds >= row_never_warn:
                status = "warning"
                reason = "No data has ever been stored for this enabled series; the first-data grace has elapsed."
            else:
                status = "waiting"
                reason = "Waiting for the first source point within the configured startup grace."
        elif missed_slots is not None and missed_slots >= row_critical_slots:
            status = "critical"
            reason = f"Source point is overdue by {missed_slots} interval(s) after subtracting {expected_lag:.0f}s expected lag."
        elif missed_slots is not None and missed_slots >= row_warn_slots:
            status = "warning"
            reason = f"Source point is overdue by {missed_slots} interval(s) after subtracting {expected_lag:.0f}s expected lag."
        else:
            status = "healthy"
            reason = "Latest source point is within the expected publication lag and missed-slot thresholds."

        if alerts:
            severity_rank = {"critical": 3, "warning": 2, "info": 1}
            top = max(alerts, key=lambda a: severity_rank.get(str(a.get("severity") or "").lower(), 0))
            alert_severity = str(top.get("severity") or "").lower()
            if alert_severity == "critical":
                status = "critical"
                reason = f"Active Core alert: {top.get('title') or top.get('direction')}"
            elif alert_severity == "warning" and status not in {"critical", "unknown"}:
                status = "warning"
                reason = f"Active Core alert: {top.get('title') or top.get('direction')}"

        counts[status] = counts.get(status, 0) + 1
        rows.append({
            **item,
            "status": status,
            "reason": reason,
            "latest_value": latest.get("value"),
            "latest_timestamp_ms": last_ts,
            "latest_time_iran": latest_iran,
            "last_collected_at_utc": str(latest.get("collected_at_utc") or ""),
            "raw_age_seconds": round(raw_age, 1) if raw_age is not None else None,
            "effective_age_seconds": round(effective_age, 1) if effective_age is not None else None,
            "expected_lag_seconds": expected_lag,
            "interval_seconds": interval,
            "missed_slots": missed_slots,
            "rule_thresholds": rule_thresholds,
            "active_alert_count": len(alerts),
            **_baseline_info_for(sid),
            "active_alerts": [{
                "id": int(alert["id"]),
                "direction": str(alert["direction"] or ""),
                "severity": str(alert["severity"] or ""),
                "title": str(alert["title"] or ""),
                "last_seen_utc": str(alert["last_seen_utc"] or ""),
                "detail": alert.get("detail") or {},
            } for alert in alerts],
            "monitored_since_ms": state_since,
            "state_updated_at_utc": "",
            "bus_error": latest.get("error") or bus_error,
        })
    order = {"critical": 0, "warning": 1, "unknown": 2, "waiting": 3, "healthy": 4}
    rows.sort(key=lambda row: (order.get(row["status"], 9), int(row.get("priority") or 100), row["series_id"]))
    baseline_active = sum(1 for r in rows if r.get("baseline_coverage") == "active")
    baseline_missing = sum(1 for r in rows if r.get("baseline_coverage") == "configured_missing_file")
    baseline_off = sum(1 for r in rows if r.get("baseline_coverage") in {"off", "file_only"})
    summary = {
        "total": len(rows),
        "healthy": counts.get("healthy", 0),
        "warning": counts.get("warning", 0),
        "critical": counts.get("critical", 0),
        "waiting": counts.get("waiting", 0),
        "unknown": counts.get("unknown", 0),
        "open_alerts": sum(len(active_alerts.get(sid) or []) for sid in catalog),
        "baseline_active": baseline_active,
        "baseline_configured_missing_file": baseline_missing,
        "baseline_not_active": baseline_off,
        "baseline_detect_global": baseline_detect_enabled,
    }
    return {
        "series": rows,
        "summary": summary,
        "source": {
            "collector_config": "config/collector.json",
            "core_config": "config/core.json",
            "points_database": bus_path.name,
            "alerts_database": alert_path.name,
            "points_database_available": bus_available and bus_error is None,
            "alert_state_database_available": alert_db_available and alert_error is None,
            "points_error": bus_error,
            "alert_state_error": alert_error,
        },
        "thresholds": {
            "expected_lag_default_seconds": default_lag,
            "warn_after_missed_slots": warn_slots,
            "critical_after_missed_slots": critical_slots,
            "never_seen_warn_after_seconds": never_warn,
            "never_seen_critical_after_seconds": never_critical,
            "point_change_high_pct": float(((ops_cfg.get("point_change") or {}).get("high_pct") or 20)),
            "point_change_low_pct": float(((ops_cfg.get("point_change") or {}).get("low_pct") or -20)),
        },
        "baseline": {
            "root": str(baseline_root),
            "detect_enabled": baseline_detect_enabled,
            "panel_map_count": len(panel_map),
            "active_series": baseline_active,
            "missing_file_series": baseline_missing,
        },
        "generated_at_utc": now_iso,
    }
