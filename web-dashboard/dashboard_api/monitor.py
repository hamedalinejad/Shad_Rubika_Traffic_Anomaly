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
import sys


_BASELINE_INSPECTION_CACHE: dict[str, Any] = {"key": None, "diagnostics": {}}
_BASELINE_EXPECTED_SLOTS = 7 * 720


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

    # Baseline inventory: parse through the same BaselineStore used by Core.
    # The in-memory index, not mere file existence, defines usable coverage.
    baseline_cfg = core_cfg.get("baseline") or {}
    baseline_root = _resolve(str(baseline_cfg.get("root") or "data/baseline"))
    panel_map = baseline_cfg.get("panel_map") if isinstance(baseline_cfg.get("panel_map"), dict) else {}
    series_detect_cfg = core_cfg.get("series") if isinstance(core_cfg.get("series"), dict) else {}
    baseline_detect_enabled = bool((core_cfg.get("baseline_detect") or {}).get("enabled", True))

    def _baseline_signature() -> list[list[Any]]:
        candidates: set[Path] = {
            baseline_root / "baseline_current.parquet",
            baseline_root / "baseline_current.csv",
        }
        for key in ("path", "csv_fallback"):
            configured = baseline_cfg.get(key)
            if configured:
                candidates.add(_resolve(str(configured)))
        if baseline_root.is_dir():
            try:
                for pattern in ("baseline_current.parquet", "baseline_current.csv"):
                    candidates.update(baseline_root.rglob(pattern))
            except OSError:
                pass
        signature: list[tuple[str, int, int]] = []
        for path in candidates:
            try:
                stat = path.stat()
                signature.append((str(path), int(stat.st_size), int(stat.st_mtime_ns)))
            except OSError:
                signature.append((str(path), -1, -1))
        return [[path, size, mtime_ns] for path, size, mtime_ns in sorted(signature)]

    current_baseline_signature = _baseline_signature()
    report_candidates = [
        PROJECT_ROOT / "data" / "reports" / str(folder) / "baseline_report.json"
        for folder in panel_map.values()
        if isinstance(folder, str) and folder
    ]
    report_signature: list[tuple[str, int, int]] = []
    for path in report_candidates:
        try:
            stat = path.stat()
            report_signature.append((str(path), int(stat.st_size), int(stat.st_mtime_ns)))
        except OSError:
            report_signature.append((str(path), -1, -1))
    cache_key = json.dumps([current_baseline_signature, sorted(report_signature), sorted(panel_map.items())], ensure_ascii=False)

    global _BASELINE_INSPECTION_CACHE
    if _BASELINE_INSPECTION_CACHE.get("key") != cache_key:
        project_root_text = str(PROJECT_ROOT.resolve())
        if project_root_text not in sys.path:
            sys.path.insert(0, project_root_text)
        from core.baseline_store import BaselineStore
        store = BaselineStore(
            baseline_cfg.get("path"),
            baseline_cfg.get("csv_fallback"),
            root=str(baseline_root),
            auto_discover=bool(baseline_cfg.get("auto_discover", True)),
            panel_map=panel_map,
        )
        store.load()
        _BASELINE_INSPECTION_CACHE = {"key": cache_key, "diagnostics": store.diagnostics()}
    baseline_diagnostics = _BASELINE_INSPECTION_CACHE.get("diagnostics") or {}
    baseline_series_diagnostics = baseline_diagnostics.get("series") or {}

    runtime_path = _resolve(str(baseline_cfg.get("runtime_status_path") or "data/reports/core/baseline_runtime_status.json"))
    runtime_manifest: dict[str, Any] = {}
    if runtime_path.is_file():
        try:
            candidate = json.loads(runtime_path.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                runtime_manifest = candidate
        except (OSError, json.JSONDecodeError):
            runtime_manifest = {}

    runtime_age_seconds = None
    try:
        raw_updated = str(runtime_manifest.get("updated_at_utc") or "")
        if raw_updated:
            runtime_updated = datetime.fromisoformat(raw_updated.replace("Z", "+00:00"))
            if runtime_updated.tzinfo is None:
                runtime_updated = runtime_updated.replace(tzinfo=timezone.utc)
            runtime_age_seconds = max(0.0, (datetime.now(timezone.utc) - runtime_updated).total_seconds())
    except (TypeError, ValueError, OverflowError):
        runtime_age_seconds = None
    runtime_freshness_seconds = max(180.0, float((core_cfg.get("worker") or {}).get("poll_seconds", 30) or 30) * 4)
    runtime_is_fresh = runtime_age_seconds is not None and runtime_age_seconds <= runtime_freshness_seconds
    runtime_signature_matches = runtime_manifest.get("loaded_file_signature") == current_baseline_signature
    runtime_series = runtime_manifest.get("series") if isinstance(runtime_manifest.get("series"), dict) else {}

    def _relative_path(path: Path) -> str:
        try:
            return str(path.resolve().relative_to(PROJECT_ROOT.resolve()))
        except Exception:
            return str(path)

    def _read_baseline_report(folder: str) -> tuple[str, dict[str, Any]]:
        report_path = PROJECT_ROOT / "data" / "reports" / folder / "baseline_report.json"
        if not report_path.is_file():
            return "", {}
        try:
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            return _relative_path(report_path), payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            return _relative_path(report_path), {}

    def _baseline_info_for(series_id: str) -> dict:
        folder = str(panel_map.get(series_id) or "").strip() or series_id.lower()
        pq = baseline_root / folder / "baseline_current.parquet"
        csv = baseline_root / folder / "baseline_current.csv"
        legacy_pq = baseline_root / "baseline_current.parquet"
        legacy_csv = baseline_root / "baseline_current.csv"
        source_diagnostics = []
        for source in baseline_diagnostics.get("sources") or []:
            source_path = str(source.get("path") or "")
            source_sid = str(source.get("series_id_override") or "")
            if source_sid == series_id or (not source_sid and folder and Path(source_path).parent.name.casefold() == folder.casefold()):
                source_diagnostics.append(source)
        file_path = pq if pq.is_file() else csv if csv.is_file() else None
        if file_path is None and series_id in {"SHAD_RUBIKA_TRAFFIC", "SHAD_TRAFFIC"}:
            file_path = legacy_pq if legacy_pq.is_file() else legacy_csv if legacy_csv.is_file() else None
        # Core auto-discovery can load an unmapped folder if its normalized
        # name resolves to this series_id. Reflect that actual source instead
        # of incorrectly reporting the mapped directory as missing.
        if file_path is None:
            for source in source_diagnostics:
                candidate_path = Path(str(source.get("path") or ""))
                if candidate_path.is_file():
                    file_path = candidate_path
                    break
        file_stat = None
        if file_path is not None:
            try:
                file_stat = file_path.stat()
            except OSError:
                file_path = None
        file_exists = file_path is not None and file_stat is not None
        path_used = _relative_path(file_path) if file_exists and file_path is not None else ""
        indexed = baseline_series_diagnostics.get(series_id) or {}
        slots_total = int(indexed.get("slots_total") or 0)
        ready_slots = int(indexed.get("ready_slots") or 0)
        insufficient_slots = int(indexed.get("insufficient_slots") or 0)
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

        report_path, report_meta = _read_baseline_report(folder)
        file_size = int(file_stat.st_size) if file_stat is not None else None
        active_file_directory = file_path.parent if file_exists and file_path is not None else baseline_root / folder
        file_inventory: dict[str, dict[str, Any]] = {}
        for extension in ("parquet", "csv"):
            candidate_file = active_file_directory / f"baseline_current.{extension}"
            try:
                candidate_stat = candidate_file.stat()
                file_inventory[extension] = {
                    "exists": True,
                    "path": _relative_path(candidate_file),
                    "size_bytes": int(candidate_stat.st_size),
                    "modified_at_utc": datetime.fromtimestamp(
                        candidate_stat.st_mtime, tz=timezone.utc
                    ).isoformat(timespec="seconds"),
                }
            except OSError:
                file_inventory[extension] = {
                    "exists": False, "path": None, "size_bytes": None, "modified_at_utc": None,
                }
        report_abs_path = PROJECT_ROOT / "data" / "reports" / folder / "baseline_report.json"
        try:
            report_stat = report_abs_path.stat()
            report_file_size = int(report_stat.st_size)
            report_file_mtime = datetime.fromtimestamp(
                report_stat.st_mtime, tz=timezone.utc
            ).isoformat(timespec="seconds")
        except OSError:
            report_file_size = None
            report_file_mtime = None
        file_mtime = datetime.fromtimestamp(file_stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds") if file_stat is not None else None
        runtime_entry = runtime_series.get(series_id) if isinstance(runtime_series.get(series_id), dict) else {}
        if not runtime_manifest:
            runtime_state = "not_reported"
        elif not runtime_is_fresh:
            runtime_state = "stale"
        elif not runtime_signature_matches:
            runtime_state = "out_of_sync"
        elif not file_exists and slots_total <= 0 and int(runtime_entry.get("slots_total") or 0) <= 0:
            runtime_state = "no_file"
        elif int(runtime_entry.get("slots_total") or 0) <= 0:
            runtime_state = "not_loaded"
        elif int(runtime_entry.get("slots_total") or 0) != slots_total:
            runtime_state = "out_of_sync"
        else:
            runtime_state = "synced"

        source_invalid_rows = sum(
            int(source.get("invalid_keys") or 0) + int(source.get("invalid_values") or 0)
            for source in source_diagnostics
        )
        if file_exists and slots_total <= 0:
            coverage = "configured_invalid_file"
        elif file_exists and ready_slots <= 0:
            coverage = "configured_no_ready_slots"
        elif file_exists and source_invalid_rows > 0:
            coverage = "configured_partial_file"
        elif file_exists and detect_enabled:
            coverage = "active"
        elif file_exists:
            coverage = "file_only"
        elif detect_enabled:
            coverage = "configured_missing_file"
        else:
            coverage = "off"
        details = {
            "file_exists": file_exists,
            "file_format": file_path.suffix.lower().lstrip(".") if file_exists and file_path is not None else None,
            "file_size_bytes": file_size,
            "file_modified_at_utc": file_mtime,
            "file_inventory": file_inventory,
            "report_file_size_bytes": report_file_size,
            "report_file_modified_at_utc": report_file_mtime,
            "actual_file_folder": file_path.parent.name if file_exists and file_path is not None else None,
            "source_invalid_rows": source_invalid_rows,
            "report_path": report_path,
            "report_meta": report_meta,
            "expected_slots": int(indexed.get("expected_slots") or _BASELINE_EXPECTED_SLOTS),
            "slots_total": slots_total,
            "ready_slots": ready_slots,
            "insufficient_slots": insufficient_slots,
            "missing_slots": int(indexed.get("missing_slots") if indexed else _BASELINE_EXPECTED_SLOTS),
            "slot_coverage_pct": float(indexed.get("slot_coverage_pct") or 0),
            "ready_coverage_pct": round(ready_slots / _BASELINE_EXPECTED_SLOTS * 100, 2),
            "total_samples": int(indexed.get("total_samples") or 0),
            "sample_count_min": indexed.get("sample_count_min"),
            "sample_count_median": indexed.get("sample_count_median"),
            "sample_count_max": indexed.get("sample_count_max"),
            "status_counts": indexed.get("status_counts") or {},
            "weekday_counts": indexed.get("weekday_counts") or {},
            "field_aggregates": indexed.get("field_aggregates") or {},
            "loader": {"load_errors": int(baseline_diagnostics.get("load_errors") or 0), "sources": source_diagnostics},
            "core_runtime": {
                "state": runtime_state,
                "phase": runtime_manifest.get("phase"),
                "pid": runtime_manifest.get("pid"),
                "updated_at_utc": runtime_manifest.get("updated_at_utc"),
                "age_seconds": round(runtime_age_seconds, 1) if runtime_age_seconds is not None else None,
                "slots_total": runtime_entry.get("slots_total"),
                "ready_slots": runtime_entry.get("ready_slots"),
                "total_samples": runtime_entry.get("total_samples"),
                "signature_matches": bool(runtime_signature_matches),
            },
        }
        return {
            "panel_folder": folder,
            "baseline_file": path_used,
            "baseline_loaded": slots_total > 0,
            "baseline_detect_enabled": detect_enabled,
            "baseline_coverage": coverage,
            "baseline_thresholds": thresholds,
            "baseline_details": details,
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
    baseline_invalid = sum(1 for r in rows if r.get("baseline_coverage") == "configured_invalid_file")
    baseline_no_ready = sum(1 for r in rows if r.get("baseline_coverage") == "configured_no_ready_slots")
    baseline_partial = sum(1 for r in rows if r.get("baseline_coverage") == "configured_partial_file")
    baseline_off = sum(1 for r in rows if r.get("baseline_coverage") in {"off", "file_only"})
    baseline_core_synced = sum(1 for r in rows if (r.get("baseline_details") or {}).get("core_runtime", {}).get("state") == "synced")
    baseline_core_out_of_sync = sum(1 for r in rows if (r.get("baseline_details") or {}).get("core_runtime", {}).get("state") in {"out_of_sync", "stale", "not_loaded"})
    baseline_total_slots = sum(int((r.get("baseline_details") or {}).get("slots_total") or 0) for r in rows)
    baseline_ready_slots = sum(int((r.get("baseline_details") or {}).get("ready_slots") or 0) for r in rows)
    baseline_insufficient_slots = sum(int((r.get("baseline_details") or {}).get("insufficient_slots") or 0) for r in rows)
    baseline_total_samples = sum(int((r.get("baseline_details") or {}).get("total_samples") or 0) for r in rows)
    baseline_expected_slots = len(panel_map) * _BASELINE_EXPECTED_SLOTS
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
        "baseline_configured_invalid_file": baseline_invalid,
        "baseline_configured_no_ready_slots": baseline_no_ready,
        "baseline_configured_partial_file": baseline_partial,
        "baseline_not_active": baseline_off,
        "baseline_core_synced": baseline_core_synced,
        "baseline_core_out_of_sync": baseline_core_out_of_sync,
        "baseline_expected_slots": baseline_expected_slots,
        "baseline_total_slots": baseline_total_slots,
        "baseline_ready_slots": baseline_ready_slots,
        "baseline_insufficient_slots": baseline_insufficient_slots,
        "baseline_missing_slots": max(0, baseline_expected_slots - baseline_total_slots),
        "baseline_total_samples": baseline_total_samples,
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
            "invalid_file_series": baseline_invalid,
            "no_ready_slots_series": baseline_no_ready,
            "partial_file_series": baseline_partial,
            "core_synced_series": baseline_core_synced,
            "core_runtime_status_path": _relative_path(runtime_path),
            "core_runtime_updated_at_utc": runtime_manifest.get("updated_at_utc"),
            "core_runtime_state": (
                "not_reported" if not runtime_manifest
                else "stale" if not runtime_is_fresh
                else "synced" if runtime_signature_matches
                else "out_of_sync"
            ),
        },
        "generated_at_utc": now_iso,
    }
