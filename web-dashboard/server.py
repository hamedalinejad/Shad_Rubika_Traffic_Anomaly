
from __future__ import annotations

import json
import csv
import hashlib
import hmac
import ipaddress
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

# ------------------------------------------------------------
# Same layout as working commit ac40055:
#   <project_root>/web-dashboard/server.py
#   <project_root>/web-dashboard/dist
#   <project_root>/config/collector.json
# Stdlib only — does not import collector/core modules.
# ------------------------------------------------------------
WEB_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = WEB_DIR.parent
DIST_DIR = WEB_DIR / "dist"
CONFIG_PATH = PROJECT_ROOT / "config" / "collector.json"
CORE_CONFIG_PATH = PROJECT_ROOT / "config" / "core.json"

# Keep the route package importable for both script and importlib-based execution.
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.security import is_loopback_host as _is_loopback_host

HOST = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
DEFAULT_LIMIT = 100
MAX_LIMIT = 500
DEFAULT_POINTS = 120
MAX_POINTS = 500

API_TOKEN = os.environ.get("DASHBOARD_API_TOKEN", "").strip()
ALLOWED_ORIGINS = {
    item.strip().rstrip("/")
    for item in os.environ.get("DASHBOARD_ALLOWED_ORIGINS", "").split(",")
    if item.strip()
}


def _is_excluded_series(series_id):
    """Hide disabled Top-Policy WAF series from dashboard views."""
    return "WAF_POLICY" in str(series_id or "").upper()


class DashboardError(Exception):
    """Expected, user-safe dashboard error."""


class ConfigConflictError(DashboardError):
    """Optimistic concurrency conflict while saving core.json."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def load_config() -> dict:
    if not CONFIG_PATH.is_file():
        raise DashboardError(f"Collector config not found: {CONFIG_PATH}")
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as file:
            config = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise DashboardError(f"Cannot read collector config: {exc}") from exc
    if not isinstance(config, dict):
        raise DashboardError("collector.json must be a JSON object")
    return config


def _resolve(rel: str) -> Path:
    path = Path(rel)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def load_events_settings() -> tuple[Path, str]:
    config = load_config()
    store = config.get("events_store") or {}
    relative_path = store.get(
        "sqlite_path",
        "data/events/collector_events.sqlite",
    )
    table = str(store.get("table") or "collector_events")
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise DashboardError("Invalid events_store.sqlite_path in config.")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid SQLite table name in collector config.")
    return _resolve(relative_path), table


def load_points_settings() -> tuple[Path, str]:
    """Optional bus DB — chart data. Failures must not break /api/events."""
    config = load_config()
    bus = config.get("bus") or {}
    relative_path = bus.get("sqlite_path", "data/bus/points.sqlite")
    table = str(bus.get("table") or "points")
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise DashboardError("Invalid bus.sqlite_path in config.")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid points table name in collector config.")
    return _resolve(relative_path), table


def check_store_health(db_path: Path, table: str) -> dict:
    """Check one configured SQLite store without modifying it."""
    result = {
        "exists": db_path.is_file(),
        "readable": False,
        "database": db_path.name,
        "table": table,
        "error": None,
    }
    if not result["exists"]:
        result["error"] = "Database file not found."
        return result

    db_uri = db_path.as_uri() + "?mode=ro"
    quoted_table = '"' + table.replace('"', '""') + '"'
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=1.5) as connection:
            connection.execute("PRAGMA query_only = ON")
            connection.execute(f"SELECT 1 FROM {quoted_table} LIMIT 1").fetchone()
        result["readable"] = True
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    return result


def read_recent_events(limit: int = DEFAULT_LIMIT) -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "read_recent_events", limit)

def read_recent_points(limit: int = DEFAULT_POINTS) -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "read_recent_points", limit)

def load_core_config() -> dict:
    if not CORE_CONFIG_PATH.is_file():
        return {}
    try:
        with CORE_CONFIG_PATH.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def read_core_config_api() -> dict:
    """Return core.json for the configuration UI (read-only projection + full document)."""
    cfg = load_core_config()
    if not cfg:
        return {
            "ok": False,
            "error": "config/core.json not found or invalid",
            "path": str(CORE_CONFIG_PATH),
            "generated_at_utc": utc_now(),
        }
    try:
        config_revision = hashlib.sha256(CORE_CONFIG_PATH.read_bytes()).hexdigest()
    except OSError as exc:
        raise DashboardError(f"Cannot fingerprint core config: {exc}") from exc
    ops = cfg.get("ops_monitor") if isinstance(cfg.get("ops_monitor"), dict) else {}
    defaults = cfg.get("defaults") if isinstance(cfg.get("defaults"), dict) else {}
    series = cfg.get("series") if isinstance(cfg.get("series"), dict) else {}
    baseline = cfg.get("baseline") if isinstance(cfg.get("baseline"), dict) else {}
    series_overrides = ops.get("series_overrides") if isinstance(ops.get("series_overrides"), dict) else {}
    def _sec(name: str) -> dict:
        v = cfg.get(name)
        return v if isinstance(v, dict) else {}

    return {
        "ok": True,
        "path": "config/core.json",
        "version": cfg.get("version"),
        "description": cfg.get("description"),
        "baseline_detect": cfg.get("baseline_detect") or {},
        "defaults": defaults,
        "ops_monitor": {
            "enabled": ops.get("enabled", True),
            "auto_discover_collector_series": ops.get("auto_discover_collector_series", True),
            "expected_lag_seconds": ops.get("expected_lag_seconds"),
            "point_change": ops.get("point_change") or {},
            "missing_data": ops.get("missing_data") or {},
            "flatline": ops.get("flatline") or {},
            "note": ops.get("note"),
        },
        "series": series,
        "series_overrides": series_overrides,
        "baseline": {
            "root": baseline.get("root"),
            "auto_discover": baseline.get("auto_discover"),
            "panel_map": baseline.get("panel_map") or {},
            "path": baseline.get("path"),
        },
        "worker": cfg.get("worker") or {},
        "time": cfg.get("time") or {},
        "hard_rules": _sec("hard_rules"),
        "drift": _sec("drift"),
        "multi_window": _sec("multi_window"),
        "feedback": _sec("feedback"),
        "feedback_tune": _sec("feedback_tune"),
        "shadow_mode": _sec("shadow_mode"),
        "shadow_store": _sec("shadow_store"),
        "series_profiles": _sec("series_profiles"),
        "regression": _sec("regression"),
        "notify": _sec("notify"),
        "maintenance": _sec("maintenance"),
        "document": cfg,
        "config_revision": config_revision,
        "generated_at_utc": utc_now(),
        "note_reload": "Core hot-reloads config/core.json automatically on the next poll cycle.",
    }


def save_core_config_api(payload: dict) -> dict:
    """
    Persist selected threshold sections into config/core.json.
    Accepts either:
      - full document under payload['document']
      - partial update: ops_monitor / defaults / series / baseline_detect / series_overrides
    Creates a timestamped backup beside the file before write.
    """
    if not isinstance(payload, dict):
        raise DashboardError("Body must be a JSON object")

    current = load_core_config()
    expected_revision = str(payload.get("expected_revision") or "").strip()
    if expected_revision:
        try:
            actual_revision = hashlib.sha256(CORE_CONFIG_PATH.read_bytes()).hexdigest()
        except OSError as exc:
            raise DashboardError(f"Cannot fingerprint core config before save: {exc}") from exc
        if not hmac.compare_digest(expected_revision, actual_revision):
            raise ConfigConflictError(
                "core.json changed after this page was loaded. Reload the configuration before saving "
                "to avoid overwriting another operator's changes."
            )
    if not current:
        # allow creating minimal file
        current = {"version": "2.0", "ops_monitor": {}, "defaults": {}, "series": {}}

    if isinstance(payload.get("document"), dict):
        new_cfg = payload["document"]
    else:
        new_cfg = dict(current)
        if "ops_monitor" in payload and isinstance(payload["ops_monitor"], dict):
            ops = dict(new_cfg.get("ops_monitor") or {})
            incoming = payload["ops_monitor"]
            for key in (
                "enabled",
                "auto_discover_collector_series",
                "expected_lag_seconds",
                "point_change",
                "missing_data",
                "flatline",
                "note",
            ):
                if key in incoming:
                    ops[key] = incoming[key]
            if "series_overrides" in payload and isinstance(payload["series_overrides"], dict):
                ops["series_overrides"] = payload["series_overrides"]
            elif "series_overrides" in incoming and isinstance(incoming.get("series_overrides"), dict):
                ops["series_overrides"] = incoming["series_overrides"]
            new_cfg["ops_monitor"] = ops
        if "series_overrides" in payload and isinstance(payload["series_overrides"], dict):
            ops = dict(new_cfg.get("ops_monitor") or {})
            ops["series_overrides"] = payload["series_overrides"]
            new_cfg["ops_monitor"] = ops
        if "defaults" in payload and isinstance(payload["defaults"], dict):
            new_cfg["defaults"] = payload["defaults"]
        if "series" in payload and isinstance(payload["series"], dict):
            new_cfg["series"] = payload["series"]
        if "baseline_detect" in payload and isinstance(payload["baseline_detect"], dict):
            new_cfg["baseline_detect"] = payload["baseline_detect"]
        for key in (
            "hard_rules", "drift", "multi_window", "feedback", "feedback_tune",
            "shadow_mode", "shadow_store", "series_profiles", "regression", "notify", "maintenance",
        ):
            if key in payload and isinstance(payload.get(key), dict):
                # deep-ish merge: replace section (UI sends full section)
                new_cfg[key] = payload[key]

        if "baseline" in payload and isinstance(payload["baseline"], dict):
            bl = dict(new_cfg.get("baseline") or {})
            for key in ("root", "path", "csv_fallback", "auto_discover", "panel_map", "note"):
                if key in payload["baseline"]:
                    bl[key] = payload["baseline"][key]
            new_cfg["baseline"] = bl

    # light validation
    if not isinstance(new_cfg, dict):
        raise DashboardError("Invalid config document")
    ops = new_cfg.get("ops_monitor")
    if ops is not None and not isinstance(ops, dict):
        raise DashboardError("ops_monitor must be an object")
    series = new_cfg.get("series")
    if series is not None and not isinstance(series, dict):
        raise DashboardError("series must be an object map")

    CORE_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if CORE_CONFIG_PATH.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = CORE_CONFIG_PATH.with_name(f"core.json.bak.{stamp}")
        backup.write_text(CORE_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    tmp = CORE_CONFIG_PATH.with_suffix(".json.tmp")
    text = json.dumps(new_cfg, indent=2, ensure_ascii=False) + chr(10)
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(CORE_CONFIG_PATH)

    revision = hashlib.sha256(CORE_CONFIG_PATH.read_bytes()).hexdigest()
    return {
        "ok": True,
        "path": "config/core.json",
        "backup": str(backup.relative_to(PROJECT_ROOT)) if backup else None,
        "config_revision": revision,
        "generated_at_utc": utc_now(),
        "note_reload": "Core hot-reloads config/core.json on the next poll cycle — no restart required.",
    }



def core_store_paths() -> tuple[Path, Path]:
    """Detections + alerts sqlite paths from core.json with safe defaults."""
    cfg = load_core_config()
    stores = cfg.get("stores") or {}
    det = stores.get("detections_sqlite", "data/core/detections.sqlite")
    al = stores.get("alerts_sqlite", "data/core/alerts.sqlite")
    return _resolve(str(det)), _resolve(str(al))


def read_core_detections(limit: int) -> dict:
    db_path, _ = core_store_paths()
    if not db_path.is_file():
        return {
            "detections": [],
            "count": 0,
            "limit": limit,
            "database": db_path.name,
            "exists": False,
            "generated_at_utc": utc_now(),
        }
    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            rows = connection.execute(
                """
                SELECT id, bus_id, series_id, timestamp_ms, value,
                       weekday_index, slot_index, label, severity,
                       agree, baseline_status, detail_json, created_at_utc
                FROM detections
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read core detections: {exc}") from exc

    detections = []
    for row in rows:
        ts_ms = int(row["timestamp_ms"] or 0)
        try:
            iran = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
            time_iran = iran.strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            time_iran = ""
        detections.append(
            {
                "id": int(row["id"]),
                "bus_id": row["bus_id"],
                "series_id": str(row["series_id"] or ""),
                "timestamp_ms": ts_ms,
                "time_iran": time_iran,
                "value": int(row["value"] or 0),
                "label": str(row["label"] or ""),
                "severity": str(row["severity"] or "none"),
                "agree": int(row["agree"] or 0),
                "baseline_status": str(row["baseline_status"] or ""),
                "created_at_utc": str(row["created_at_utc"] or ""),
            }
        )
    return {
        "detections": detections,
        "count": len(detections),
        "limit": limit,
        "database": db_path.name,
        "exists": True,
        "generated_at_utc": utc_now(),
    }


def read_core_alerts(limit: int, open_only: bool = False) -> dict:
    _, db_path = core_store_paths()
    if not db_path.is_file():
        return {
            "alerts": [],
            "count": 0,
            "limit": limit,
            "database": db_path.name,
            "exists": False,
            "generated_at_utc": utc_now(),
        }
    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            if open_only:
                rows = connection.execute(
                    """
                    SELECT id, fingerprint, series_id, direction, severity,
                           status, title, detail_json, first_seen_utc, last_seen_utc,
                           resolved_at_utc
                    FROM alerts
                    WHERE status = 'OPEN'
                    ORDER BY last_seen_utc DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, fingerprint, series_id, direction, severity,
                           status, title, detail_json, first_seen_utc, last_seen_utc,
                           resolved_at_utc
                    FROM alerts
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read core alerts: {exc}") from exc

    alerts = []
    for row in rows:
        series_id = str(row["series_id"] or "")
        if _is_excluded_series(series_id):
            continue
        alerts.append(
            {
                "id": int(row["id"]),
                "fingerprint": str(row["fingerprint"] or ""),
                "series_id": series_id,
                "direction": str(row["direction"] or ""),
                "severity": str(row["severity"] or ""),
                "status": str(row["status"] or ""),
                "title": str(row["title"] or ""),
                "detail": _parse_json_object(row["detail_json"]),
                "first_seen_utc": str(row["first_seen_utc"] or ""),
                "last_seen_utc": str(row["last_seen_utc"] or ""),
                "resolved_at_utc": str(row["resolved_at_utc"] or ""),
            }
        )
    return {
        "alerts": alerts,
        "count": len(alerts),
        "limit": limit,
        "database": db_path.name,
        "exists": True,
        "generated_at_utc": utc_now(),
    }


SHAD_RUBIKA_SERIES_ID = "SHAD_RUBIKA_TRAFFIC"


def _number_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _int_or_default(value, default=0):
    number = _number_or_none(value)
    return int(number) if number is not None else default


def _load_baseline_csv():
    """Load the production CSV fallback; never modify the baseline artifact."""
    core = load_core_config()
    baseline_cfg = core.get("baseline") or {}
    relative_path = str(
        baseline_cfg.get("csv_fallback") or "data/baseline/baseline_current.csv"
    )
    path = _resolve(relative_path)
    if not path.is_file():
        return {}, {
            "available": False,
            "path": relative_path,
            "rows": 0,
            "error": "Baseline CSV not found. Build the baseline and deploy data/baseline/baseline_current.csv.",
        }

    lookup = {}
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            required = {"weekday_index", "slot_index", "median", "count"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                return {}, {
                    "available": False,
                    "path": relative_path,
                    "rows": 0,
                    "error": "Baseline CSV is missing required columns: weekday_index, slot_index, median, count.",
                }
            for row in reader:
                try:
                    series_id = str(row.get("series_id") or SHAD_RUBIKA_SERIES_ID)
                    key = (
                        series_id,
                        int(row["weekday_index"]),
                        int(row["slot_index"]),
                    )
                except (TypeError, ValueError, KeyError):
                    continue
                stats = {
                    "count": _int_or_default(row.get("count")),
                    "median": _number_or_none(row.get("median")),
                    "mad": _number_or_none(row.get("mad")),
                    "mean": _number_or_none(row.get("mean")),
                    "std": _number_or_none(row.get("std")),
                    "p10": _number_or_none(row.get("p10")),
                    "p25": _number_or_none(row.get("p25")),
                    "p75": _number_or_none(row.get("p75")),
                    "p90": _number_or_none(row.get("p90")),
                    "iqr": _number_or_none(row.get("iqr")),
                    "min": _number_or_none(row.get("min")),
                    "max": _number_or_none(row.get("max")),
                    "status": str(row.get("status") or ""),
                }
                lookup[key] = stats
    except (OSError, csv.Error) as exc:
        return {}, {
            "available": False,
            "path": relative_path,
            "rows": 0,
            "error": "Cannot read baseline CSV: " + str(exc),
        }

    return lookup, {
        "available": bool(lookup),
        "path": relative_path,
        "rows": len(lookup),
        "error": None if lookup else "Baseline CSV has no usable rows.",
    }



def _parse_json_object(value: object) -> dict:
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def read_core_alert_history(limit: int) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "read_core_alert_history", limit)

def read_core_monitor_status() -> dict:
    """Compatibility entry point; implementation lives in dashboard_api.monitor."""
    from dashboard_api.monitor import read_core_monitor_status as read_monitor_status
    return read_monitor_status(globals())

def read_shad_rubika_dashboard(limit: int = 120) -> dict:
    """Compatibility entry point; implementation lives in dashboard_api.shad_rubika."""
    from dashboard_api.shad_rubika import read_shad_rubika_dashboard as read_dashboard
    return read_dashboard(globals(), limit=limit)

def _historical_data_path() -> Path:
    from dashboard_api.historical import invoke
    return invoke(globals(), "_historical_data_path")


def _slot_index_iran(local: datetime) -> int:
    from dashboard_api.historical import invoke
    return invoke(globals(), "_slot_index_iran", local)


def _grid_minute_pair(local: datetime) -> tuple[int, int]:
    from dashboard_api.historical import invoke
    return invoke(globals(), "_grid_minute_pair", local)


def _load_historical_records() -> dict:
    from dashboard_api.historical import invoke
    return invoke(globals(), "_load_historical_records")


def _historical_weekday_comparison(live_points: list[dict]) -> dict:
    """Compatibility entry point; implementation lives in dashboard_api.historical."""
    from dashboard_api.historical import invoke
    return invoke(globals(), "_historical_weekday_comparison", live_points)

def _read_process_heartbeat(config: dict, interval_seconds: int) -> dict:
    """Read process heartbeat without claiming liveness from traffic freshness alone."""
    runtime = config.get("runtime") or {}
    raw_path = runtime.get("heartbeat_path") or "data/runtime/collector_heartbeat.json"
    if not isinstance(raw_path, str) or not raw_path.strip():
        raw_path = "data/runtime/collector_heartbeat.json"
    path = _resolve(raw_path)
    display_path = raw_path
    interval = max(1, _int_or_default(runtime.get("heartbeat_interval_seconds"), 10))
    try:
        configured_stale = float(runtime.get("heartbeat_stale_after_seconds") or 35)
        if not (configured_stale > 0):
            configured_stale = 35
    except (TypeError, ValueError):
        configured_stale = 35
    stale_after = max(configured_stale, interval * 2.5)

    if not path.is_file():
        return {
            "available": False, "status": "missing", "path": display_path,
            "age_seconds": None, "pid": None, "hostname": None,
            "phase": None, "cycle_count": 0, "consecutive_failures": 0,
            "last_heartbeat_utc": None, "started_at_utc": None,
            "last_cycle_started_utc": None, "last_cycle_finished_utc": None,
            "last_cycle_result": None, "last_error": None,
            "heartbeat_interval_seconds": interval, "stale_after_seconds": stale_after,
            "error": "No heartbeat file exists yet. Start the collector loop to enable process-level live status.",
        }
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict):
            raise ValueError("heartbeat JSON must be an object")
        stamp = str(payload.get("last_heartbeat_utc") or "").strip()
        if not stamp:
            raise ValueError("last_heartbeat_utc is missing")
        normalized = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age_seconds = round(max(
            0.0,
            (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds(),
        ), 1)
        recorded_status = str(payload.get("status") or "unknown").strip().lower()
        if recorded_status not in {"starting", "running", "degraded", "stopped"}:
            recorded_status = "unknown"
        status = recorded_status
        if status in {"starting", "running", "degraded"} and age_seconds > stale_after:
            status = "stale"
        return {
            "available": True,
            "status": status,
            "recorded_status": recorded_status,
            "path": display_path,
            "age_seconds": age_seconds,
            "pid": _int_or_default(payload.get("pid"), 0) or None,
            "hostname": str(payload.get("hostname") or "") or None,
            "phase": str(payload.get("phase") or "unknown"),
            "cycle_count": max(0, _int_or_default(payload.get("cycle_count"), 0)),
            "enabled_series_count": max(0, _int_or_default(payload.get("enabled_series_count"), 0)),
            "schedule_interval_seconds": max(1, _int_or_default(payload.get("schedule_interval_seconds"), interval_seconds)),
            "consecutive_failures": max(0, _int_or_default(payload.get("consecutive_failures"), 0)),
            "last_heartbeat_utc": stamp,
            "started_at_utc": payload.get("started_at_utc"),
            "stopped_at_utc": payload.get("stopped_at_utc"),
            "last_cycle_started_utc": payload.get("last_cycle_started_utc"),
            "last_cycle_finished_utc": payload.get("last_cycle_finished_utc"),
            "last_cycle_result": payload.get("last_cycle_result"),
            "last_cycle_counts": payload.get("last_cycle_counts") if isinstance(payload.get("last_cycle_counts"), dict) else None,
            "last_error": str(payload.get("last_error") or "") or None,
            "heartbeat_interval_seconds": interval,
            "stale_after_seconds": stale_after,
            "error": None,
        }
    except (OSError, json.JSONDecodeError, TypeError, ValueError, OverflowError) as exc:
        return {
            "available": False, "status": "invalid", "path": display_path,
            "age_seconds": None, "pid": None, "hostname": None,
            "phase": None, "cycle_count": 0, "consecutive_failures": 0,
            "last_heartbeat_utc": None, "started_at_utc": None,
            "last_cycle_started_utc": None, "last_cycle_finished_utc": None,
            "last_cycle_result": None, "last_error": None,
            "heartbeat_interval_seconds": interval, "stale_after_seconds": stale_after,
            "error": f"Cannot read collector heartbeat: {exc}",
        }


def _collector_status_payload() -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "_collector_status_payload")

def _collector_core_alerts_slice() -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "_collector_core_alerts_slice")

def post_core_feedback(payload: dict) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "post_core_feedback", payload)

def list_core_feedback(limit: int = 50, series_id: str | None = None) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "list_core_feedback", limit, series_id)

def feedback_stats_api() -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "feedback_stats_api")

def apply_tune_api(payload: dict) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "apply_tune_api", payload)

def webhook_test_api() -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "webhook_test_api")

def notify_log_api(
    limit: int = 30,
    offset: int = 0,
    *,
    event: str | None = None,
    series_id: str | None = None,
    ok: bool | None = None,
) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(
        globals(), "notify_log_api", limit, offset,
        event=event, series_id=series_id, ok=ok,
    )

def resolve_core_alert_api(payload: dict) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "resolve_core_alert_api", payload)

def maintenance_api(payload: dict | None = None) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "maintenance_api", payload)

class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST_DIR), **kwargs)

    def log_message(self, format_string: str, *args) -> None:
        print(f"[Dashboard] {self.address_string()} - {format_string % args}")

    def send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _authorize_api_request(self, path: str, *, write: bool = False) -> bool:
        from dashboard_api.security import authorize_api_request
        return authorize_api_request(
            self, path, write=write, host=HOST, api_token=API_TOKEN,
            allowed_origins=ALLOWED_ORIGINS,
        )

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorize_api_request(path, write=True):
            return
        from dashboard_api.core import handle_core_post
        if handle_core_post(self, path, parsed, globals()):
            return
        self.send_json(404, {"error": "Not found", "path": path})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorize_api_request(path):
            return
        from dashboard_api.core import handle_core_get
        from dashboard_api.collector import handle_collector_get
        services = globals()
        if handle_core_get(self, path, parsed, services):
            return
        if handle_collector_get(self, path, parsed, services):
            return
        if path.startswith("/api/"):
            self.send_json(404, {
                "error": f"Unknown API endpoint: {path}",
                "available": [
                    "/api/health", "/api/events", "/api/points", "/api/shad-rubika/dashboard",
                    "/api/collector/status", "/api/core/detections", "/api/core/alerts",
                    "/api/core/monitor-status", "/api/core/alert-history", "/api/core/config",
                    "/api/core/feedback", "/api/core/feedback-stats", "/api/core/tune-feedback",
                    "/api/core/webhook-test", "/api/core/notify-log", "/api/core/alerts/resolve",
                    "/api/core/maintenance",
                ],
            })
            return
        super().do_GET()


def main() -> None:
    if not _is_loopback_host(HOST) and not API_TOKEN:
        raise SystemExit(
            "Refusing non-loopback bind without DASHBOARD_API_TOKEN. "
            "Set a strong token before exposing the dashboard beyond localhost."
        )
    if not DIST_DIR.is_dir():
        raise SystemExit(f"React dist directory not found: {DIST_DIR}")
    if not (DIST_DIR / "index.html").is_file():
        raise SystemExit(f"index.html not found in: {DIST_DIR}")

    try:
        server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    except OSError as exc:
        raise SystemExit(f"Cannot start dashboard on {HOST}:{PORT}: {exc}") from exc

    print("=" * 64)
    print("TrafficWatch local dashboard")
    print(f"Project : {PROJECT_ROOT}")
    print(f"Web UI  : {DIST_DIR}")
    print(f"Address : http://{HOST}:{PORT}/")
    print(f"API     : http://{HOST}:{PORT}/api/events")
    print(f"API     : http://{HOST}:{PORT}/api/points")
    print(f"API     : http://{HOST}:{PORT}/api/health")
    print(f"API     : http://{HOST}:{PORT}/api/shad-rubika/dashboard")
    print(f"API     : http://{HOST}:{PORT}/api/collector/status")
    print(f"API     : http://{HOST}:{PORT}/api/core/detections")
    print(f"API     : http://{HOST}:{PORT}/api/core/alerts")
    print("=" * 64)
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
