
from __future__ import annotations

import json
import csv
import hashlib
import hmac
import ipaddress
import os
import re
import sqlite3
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


def _is_loopback_host(host: str) -> bool:
    value = str(host or "").strip().strip("[]").split("%", 1)[0].lower()
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _is_loopback_address(address: str) -> bool:
    try:
        return ipaddress.ip_address(str(address).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _origin_is_allowed(origin: str | None, request_host: str, allowed: set[str], *, allow_missing: bool) -> bool:
    if not origin:
        return bool(allow_missing)
    candidate = str(origin).strip().rstrip("/")
    if candidate in allowed:
        return True
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if parsed.username or parsed.password:
        return False
    return parsed.netloc.casefold() == str(request_host or "").strip().casefold()


IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IRAN = timezone(timedelta(hours=3, minutes=30))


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


def read_recent_events(limit: int) -> dict:
    db_path, table = load_events_settings()
    if not db_path.is_file():
        raise DashboardError(f"Events database not found: {db_path}")

    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            quoted_table = '"' + table.replace('"', '""') + '"'
            rows = connection.execute(
                f"""
                SELECT id, level, event_type, series_id, message, created_at_utc
                FROM {quoted_table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read the events database: {exc}") from exc

    events = []
    for row in rows:
        level = str(row["level"] or "info").strip().lower()
        if level in ("error", "critical"):
            status = "Critical"
        elif level in ("warn", "warning"):
            status = "Warning"
        else:
            status = "Info"
        events.append(
            {
                "id": f"EVT-{row['id']}",
                "title": str(row["event_type"] or "event").replace("_", " ").title(),
                "source": str(row["series_id"] or "COLLECTOR"),
                "time": str(row["created_at_utc"] or ""),
                "status": status,
                "description": str(row["message"] or ""),
                "value": level.upper(),
            }
        )
    return {
        "events": events,
        "count": len(events),
        "limit": limit,
        "database": db_path.name,
        "table": table,
        "generated_at_utc": utc_now(),
    }


def read_recent_points(limit: int) -> dict:
    db_path, table = load_points_settings()
    if not db_path.is_file():
        raise DashboardError(f"Points database not found: {db_path}")

    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            quoted_table = '"' + table.replace('"', '""') + '"'
            rows = connection.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, processed, created_at_utc
                FROM {quoted_table}
                ORDER BY timestamp_ms DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            stats = connection.execute(
                f"""
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END) AS pending
                FROM {quoted_table}
                """
            ).fetchone()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read the points database: {exc}") from exc

    points = []
    for row in reversed(list(rows)):
        ts_ms = int(row["timestamp_ms"])
        iran = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
        points.append(
            {
                "id": int(row["id"]),
                "series_id": str(row["series_id"]),
                "timestamp_ms": ts_ms,
                "value": int(row["value"]),
                "source": str(row["source"] or ""),
                "processed": bool(row["processed"]),
                "collected_at_utc": str(row["collected_at_utc"] or ""),
                "label_iran": iran.strftime("%H:%M"),
                "datetime_iran": iran.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    total = int(stats["total"] or 0) if stats else 0
    pending = int(stats["pending"] or 0) if stats else 0
    return {
        "points": points,
        "count": len(points),
        "limit": limit,
        "total": total,
        "pending": pending,
        "processed": total - pending,
        "latest": points[-1] if points else None,
        "database": db_path.name,
        "table": table,
        "generated_at_utc": utc_now(),
    }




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
    """Read alert open/escalation/recovery transitions from the read-only dashboard."""
    _, db_path = core_store_paths()
    if not db_path.is_file():
        return {"history": [], "count": 0, "exists": False, "generated_at_utc": utc_now()}
    db_uri = db_path.as_uri() + "?mode=ro"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alert_history'"
            ).fetchone()
            if not table:
                return {
                    "history": [], "count": 0, "exists": True,
                    "note": "Alert history will populate after the upgraded Core first records a transition.",
                    "generated_at_utc": utc_now(),
                }
            rows = connection.execute(
                "SELECT id, alert_id, fingerprint, series_id, direction, event_type, severity, "
                "status, title, detail_json, created_at_utc FROM alert_history "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read Core alert history: {exc}") from exc

    history = []
    for row in rows:
        detail = _parse_json_object(row["detail_json"])
        ts_ms = detail.get("timestamp_ms") or detail.get("last_timestamp_ms")
        iran_time = ""
        try:
            if ts_ms is not None:
                iran_time = datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=IRAN).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OverflowError, OSError):
            iran_time = ""
        history.append({
            "id": int(row["id"]),
            "alert_id": row["alert_id"],
            "fingerprint": str(row["fingerprint"] or ""),
            "series_id": str(row["series_id"] or ""),
            "direction": str(row["direction"] or ""),
            "event_type": str(row["event_type"] or ""),
            "severity": str(row["severity"] or ""),
            "status": str(row["status"] or ""),
            "title": str(row["title"] or ""),
            "created_at_utc": str(row["created_at_utc"] or ""),
            "time_iran": iran_time,
            "detail": detail,
        })
    return {"history": history, "count": len(history), "exists": True, "generated_at_utc": utc_now()}


def read_core_monitor_status() -> dict:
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


def _live_detection(value, reference, core_config):
    """Mirror the Core detector thresholds and 2-of-N policy for display only."""
    defaults = core_config.get("defaults") or {}
    series_map = core_config.get("series") or {}
    series_cfg = series_map.get(SHAD_RUBIKA_SERIES_ID) or {}
    detector_cfg = dict(defaults.get("detectors") or {})
    for name, override in (series_cfg.get("detectors") or {}).items():
        merged = dict(detector_cfg.get(name) or {})
        merged.update(override or {})
        detector_cfg[name] = merged

    policy = dict(defaults.get("alert_policy") or {})
    policy.update(series_cfg.get("alert_policy") or {})
    min_agree = max(1, _int_or_default(policy.get("min_methods_agree"), 2))
    enabled_detector_count = sum(
        1 for name in ("l1_pct", "l2_robust_z", "l3_quantile")
        if (detector_cfg.get(name) or {}).get("enabled", True)
    )
    hits = {}
    reasons = []
    median = reference.get("median")
    mad = reference.get("mad")
    p10 = reference.get("p10")
    p90 = reference.get("p90")

    # L1: mirror Core's percentage detector, including median-zero SKIP.
    l1 = detector_cfg.get("l1_pct") or {}
    if not l1.get("enabled", True):
        hits["l1_pct"] = {"status": "SKIP", "metric": None, "reason": "L1 is disabled in config/core.json"}
    elif median is None:
        hits["l1_pct"] = {"status": "SKIP", "metric": None, "reason": "L1 unavailable because baseline median is missing"}
    elif median == 0:
        hits["l1_pct"] = {"status": "SKIP", "metric": None, "reason": "L1 skips percentage deviation when the baseline median is zero"}
    else:
        high_pct = float(l1.get("high_pct", 15.0))
        low_pct = float(l1.get("low_pct", -20.0))
        deviation_pct = (value - median) / median * 100.0
        if deviation_pct >= high_pct:
            status = "HIGH"
            reason = "L1: +" + format(deviation_pct, ".2f") + "% vs median; threshold +" + format(high_pct, ".1f") + "%"
        elif deviation_pct <= low_pct:
            status = "LOW"
            reason = "L1: " + format(deviation_pct, ".2f") + "% vs median; threshold " + format(low_pct, ".1f") + "%"
        else:
            status = "OK"
            reason = "L1: deviation " + format(deviation_pct, "+.2f") + "% is inside thresholds"
        hits["l1_pct"] = {"status": status, "metric": deviation_pct, "reason": reason}
        if status in ("HIGH", "LOW"):
            reasons.append(reason)

    # L2: mirror Core exactly: MAD <= 0 means SKIP unless value equals median.
    l2 = detector_cfg.get("l2_robust_z") or {}
    robust_z = None
    z_display = "—"
    if not l2.get("enabled", True):
        hits["l2_robust_z"] = {"status": "SKIP", "metric": None, "reason": "L2 is disabled in config/core.json"}
    elif median is None or mad is None or mad < 0:
        hits["l2_robust_z"] = {"status": "SKIP", "metric": None, "reason": "L2 unavailable because median or MAD is missing"}
    elif mad == 0:
        if value == median:
            hits["l2_robust_z"] = {"status": "OK", "metric": 0.0, "display_metric": "0.000", "reason": "L2: MAD=0 and the current value equals the median"}
        else:
            hits["l2_robust_z"] = {"status": "SKIP", "metric": None, "display_metric": "—", "reason": "L2: MAD=0; Core skips Robust Z because no robust scale is available"}
    else:
        scale = float(l2.get("mad_scale", 1.4826)) * mad
        z_threshold = float(l2.get("z_threshold", 2.5))
        if scale <= 0:
            hits["l2_robust_z"] = {"status": "SKIP", "metric": None, "reason": "L2 unavailable because the MAD scale is not positive"}
        else:
            robust_z = abs(value - median) / scale
            z_display = format(robust_z, ".3f")
            if robust_z >= z_threshold:
                status = "HIGH" if value >= median else "LOW"
                reason = "L2: robust z=" + z_display + " reaches threshold " + format(z_threshold, ".2f")
            else:
                status = "OK"
                reason = "L2: robust z=" + z_display + " is below threshold " + format(z_threshold, ".2f")
            hits["l2_robust_z"] = {
                "status": status,
                "metric": robust_z,
                "display_metric": z_display,
                "reason": reason,
            }
            if status in ("HIGH", "LOW"):
                reasons.append(reason)

    # L3: flag values outside the baseline's P10-P90 band.
    l3 = detector_cfg.get("l3_quantile") or {}
    if not l3.get("enabled", True) or p10 is None or p90 is None:
        hits["l3_quantile"] = {"status": "SKIP", "metric": None, "reason": "L3 unavailable"}
    elif value > p90:
        reason = "L3: value is above P90 (" + format(p90, ",.0f") + ")"
        hits["l3_quantile"] = {"status": "HIGH", "metric": value - p90, "reason": reason}
        reasons.append(reason)
    elif value < p10:
        reason = "L3: value is below P10 (" + format(p10, ",.0f") + ")"
        hits["l3_quantile"] = {"status": "LOW", "metric": value - p10, "reason": reason}
        reasons.append(reason)
    else:
        hits["l3_quantile"] = {"status": "OK", "metric": 0.0, "reason": "L3: value is inside P10-P90 band"}

    active = [item for item in hits.values() if item["status"] != "SKIP"]
    flagged = [item for item in active if item["status"] in ("HIGH", "LOW")]
    agree = len(flagged)
    directions = {item["status"] for item in flagged}
    enabled = bool(policy.get("enabled", True))
    should_alert = enabled and agree >= min_agree
    if not enabled:
        label, severity = "DISABLED", "none"
    elif should_alert:
        if len(directions) > 1:
            direction = "MIXED"
        else:
            direction = next(iter(directions))
        label = "ANOMALY_" + direction
        severity = "critical" if agree >= 3 or (agree >= min_agree and enabled_detector_count <= agree) else "warning"
    else:
        label, severity = "NORMAL", "none"

    if not reasons:
        if not enabled:
            reasons.append("Alert policy is disabled in config/core.json.")
        elif agree:
            reasons.append(
                "Only " + str(agree) + " detector(s) flagged; policy requires "
                + str(min_agree) + " agreement(s)."
            )
        else:
            reasons.append("No enabled detector crossed its alert threshold.")
    return {
        "alert": should_alert,
        "label": label,
        "severity": severity,
        "direction": ("MIXED" if len(directions) > 1 else next(iter(directions), "")),
        "agree": agree,
        "min_methods_agree": min_agree,
        "detectors": hits,
        "reasons": reasons,
        "deviation_pct": hits.get("l1_pct", {}).get("metric"),
        "robust_z": robust_z if robust_z is not None and robust_z != float("inf") else None,
        "robust_z_display": z_display,
        "baseline_median": median,
        "delta_from_median": value - median if median is not None else None,
    }


def _resolve_shad_points_table(collector_cfg: dict) -> tuple[str, str]:
    """Prefer the bus_table declared on SHAD_RUBIKA_TRAFFIC series."""
    points_path, default_table = load_points_settings()
    table = default_table
    for item in (collector_cfg.get("series") or []):
        if not isinstance(item, dict):
            continue
        if str(item.get("series_id") or "").strip() == SHAD_RUBIKA_SERIES_ID:
            candidate = str(item.get("bus_table") or "").strip()
            if candidate and IDENTIFIER_RE.fullmatch(candidate):
                table = candidate
            break
    return str(points_path), table


def _fetch_shad_point_rows(connection: sqlite3.Connection, table: str, limit: int):
    """Load SHAD traffic points with resilient series matching."""
    quoted_table = '"' + table.replace('"', '""') + '"'
    limit = max(1, min(int(limit), MAX_POINTS))
    # 1) Exact series_id
    rows = connection.execute(
        "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
        "FROM " + quoted_table + " WHERE series_id = ? "
        "ORDER BY timestamp_ms DESC LIMIT ?",
        (SHAD_RUBIKA_SERIES_ID, limit),
    ).fetchall()
    if rows:
        return rows, "exact:" + SHAD_RUBIKA_SERIES_ID
    # 2) Case-insensitive / partial traffic id
    rows = connection.execute(
        "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
        "FROM " + quoted_table + " WHERE upper(series_id) LIKE ? "
        "ORDER BY timestamp_ms DESC LIMIT ?",
        ("%SHAD%TRAFFIC%", limit),
    ).fetchall()
    if rows:
        return rows, "like:SHAD%TRAFFIC"
    # 3) Last resort: newest rows in this table (single-series deployments)
    rows = connection.execute(
        "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
        "FROM " + quoted_table + " ORDER BY timestamp_ms DESC LIMIT ?",
        (limit,),
    ).fetchall()
    if rows:
        return rows, "table_latest"
    return [], "none"


def read_shad_rubika_dashboard(limit: int = 120) -> dict:
    """Return read-only SHAD/RUBIKA live points, matching baselines and explainable decisions."""
    collector_cfg = load_config()
    points_path_str, table = _resolve_shad_points_table(collector_cfg)
    points_path = Path(points_path_str)
    if not points_path.is_file():
        raise DashboardError("Points database not found: " + str(points_path))
    db_uri = points_path.as_uri() + "?mode=ro"
    match_mode = "none"
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            rows, match_mode = _fetch_shad_point_rows(connection, table, limit)
    except sqlite3.Error as exc:
        raise DashboardError("Cannot read SHAD/RUBIKA points: " + str(exc)) from exc

    baseline_lookup, baseline_meta = _load_baseline_csv()
    core_config = load_core_config()
    configured_series = next(
        (item for item in (collector_cfg.get("series") or [])
         if str(item.get("series_id") or "") == SHAD_RUBIKA_SERIES_ID),
        {},
    )
    schedule_cfg = configured_series.get("schedule") or {}
    freshness_threshold_seconds = (
        _int_or_default(schedule_cfg.get("expected_lag_seconds"), 300)
        + _int_or_default(schedule_cfg.get("retry_lag_tolerance_seconds"), 60)
    )
    baseline_root = PROJECT_ROOT / "config" / "baseline.json"
    min_samples = 7
    try:
        if baseline_root.is_file():
            with baseline_root.open("r", encoding="utf-8") as file:
                baseline_settings = json.load(file)
            min_samples = max(1, _int_or_default(baseline_settings.get("min_samples_ready"), 7))
    except (OSError, json.JSONDecodeError, AttributeError):
        min_samples = 7

    prepared = []
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    for row in reversed(list(rows)):
        ts_ms = int(row["timestamp_ms"])
        iran = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
        # Python Monday=0; the project's baseline weekday index is Saturday=0.
        weekday_index = (iran.weekday() + 2) % 7
        slot_index = (iran.hour * 60 + iran.minute) // 2
        value = _number_or_none(row["value"])
        value = value if value is not None else 0.0
        reference = baseline_lookup.get((SHAD_RUBIKA_SERIES_ID, weekday_index, slot_index))
        if reference is None:
            # Some baseline CSV exporters omit series_id for the single-series file.
            reference = baseline_lookup.get(("", weekday_index, slot_index))
        ready = bool(reference) and str(reference.get("status") or "READY").upper() == "READY" and int(reference.get("count") or 0) >= min_samples
        if not ready:
            decision = {
                "alert": False,
                "label": "NO_BASELINE",
                "severity": "none",
                "direction": "",
                "agree": 0,
                "min_methods_agree": 2,
                "detectors": {},
                "reasons": [
                    "No READY baseline row for Saturday-based weekday index "
                    + str(weekday_index) + ", 2-minute slot " + str(slot_index) + "."
                ],
                "deviation_pct": None,
                "robust_z": None,
                "robust_z_display": "—",
                "baseline_median": None,
                "delta_from_median": None,
            }
        else:
            decision = _live_detection(value, reference, core_config)
        age_seconds = max(0.0, (now_ms - ts_ms) / 1000.0)
        prepared.append({
            "id": int(row["id"]),
            "series_id": str(row["series_id"] or SHAD_RUBIKA_SERIES_ID),
            "timestamp_ms": ts_ms,
            "value": int(round(value)),
            "source": str(row["source"] or ""),
            "processed": bool(row["processed"]),
            "collected_at_utc": str(row["collected_at_utc"] or ""),
            "datetime_iran": iran.strftime("%Y-%m-%d %H:%M:%S"),
            "label_iran": iran.strftime("%H:%M"),
            "weekday_index": weekday_index,
            "slot_index": slot_index,
            "age_seconds": round(age_seconds, 1),
            "baseline_ready": ready,
            "baseline": reference,
            "detection": decision,
        })

    for index, point in enumerate(prepared):
        low = max(0, index - 3)
        high = min(len(prepared), index + 4)
        point["neighbor_alarm_count"] = sum(
            1 for neighbor in prepared[low:high]
            if neighbor is not point and neighbor["detection"]["alert"]
        )

    recent_alarms = [point for point in reversed(prepared) if point["detection"]["alert"]]
    current = prepared[-1] if prepared else None
    try:
        core_alert_data = read_core_alerts(100, open_only=True)
        stored_alerts = [
            alert for alert in core_alert_data.get("alerts", [])
            if alert.get("series_id") == SHAD_RUBIKA_SERIES_ID
        ]
        core_alerts_available = bool(core_alert_data.get("exists"))
        core_alert_error = None
    except DashboardError as exc:
        stored_alerts = []
        core_alerts_available = False
        core_alert_error = str(exc)

    try:
        all_events = read_recent_events(100)
        operational_events = [
            event for event in all_events.get("events", [])
            if str(event.get("source") or "").upper() == SHAD_RUBIKA_SERIES_ID
            or (
                "SHAD" in (str(event.get("title") or "") + " " + str(event.get("description") or "")).upper()
                and "RUBIKA" in (str(event.get("title") or "") + " " + str(event.get("description") or "")).upper()
            )
        ][:50]
        collector_events_available = True
        collector_events_error = None
    except DashboardError as exc:
        operational_events = []
        collector_events_available = False
        collector_events_error = str(exc)

    alarm_count = sum(1 for point in prepared if point["detection"]["alert"])
    critical_count = sum(
        1 for point in prepared
        if point["detection"]["alert"] and point["detection"]["severity"] == "critical"
    )
    warning_count = alarm_count - critical_count
    return {
        "generated_at_utc": utc_now(),
        "series_id": SHAD_RUBIKA_SERIES_ID,
        "poll_seconds": 5,
        "freshness_threshold_seconds": freshness_threshold_seconds,
        "points": prepared,
        "source": {
            "database": points_path.name,
            "table": table,
            "series_id": SHAD_RUBIKA_SERIES_ID,
            "match_mode": match_mode,
            "rows_raw": len(rows),
            "rows_prepared": len(prepared),
            "status": "ready" if prepared else "empty",
        },
        "latest": current,
        "recent_alarms": recent_alarms[:50],
        "persisted_core_alerts": stored_alerts,
        "core_alerts_available": core_alerts_available,
        "collector_events": operational_events,
        "collector_events_available": collector_events_available,
        "collector_events_error": collector_events_error,
        "core_alert_error": core_alert_error,
        "baseline": baseline_meta | {"min_samples_ready": min_samples},
        "historical_comparison": _historical_weekday_comparison(prepared),
        "thresholds": {
            "high_pct": float((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("detectors") or {}).get("l1_pct", {}).get("high_pct", 15.0)),
            "low_pct": float((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("detectors") or {}).get("l1_pct", {}).get("low_pct", -20.0)),
            "robust_z": float((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("detectors") or {}).get("l2_robust_z", {}).get("z_threshold", 2.5)),
            "min_methods_agree": _int_or_default(((((core_config.get("series") or {}).get(SHAD_RUBIKA_SERIES_ID) or {}).get("alert_policy") or {}).get("min_methods_agree")), 2),
        },
        "summary": {
            "points": len(prepared),
            "alarms": alarm_count,
            "critical": critical_count,
            "warning": warning_count,
            "latest_alert": bool(current and current["detection"]["alert"]),
            "latest_status": current["detection"]["label"] if current else "NO_DATA",
            "latest_age_seconds": current["age_seconds"] if current else None,
        },
    }


# ---------------------------------------------------------------------------
# Historical weekday comparison + collector operations telemetry.
# These dashboard endpoints are read-only. Collector process liveness is not
# claimed unless a future collector heartbeat is explicitly implemented.
# ---------------------------------------------------------------------------
HISTORICAL_PARQUET_NAME = "shad_rubika_traffic_historical.parquet"
HISTORICAL_CSV_NAME = "shad_rubika_traffic_historical.csv"
_HISTORICAL_CACHE = {
    "path": None, "mtime_ns": None, "size": None, "records": [],
    "rows": 0, "min_timestamp_ms": None, "max_timestamp_ms": None, "error": None,
}


def _historical_data_path() -> Path:
    """Prefer parquet, then CSV, under common project locations."""
    names = (HISTORICAL_PARQUET_NAME, HISTORICAL_CSV_NAME)
    dirs = (
        PROJECT_ROOT / "data" / "historical",
        PROJECT_ROOT / "data" / "raw",
        PROJECT_ROOT / "data",
        PROJECT_ROOT,
    )
    for directory in dirs:
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return PROJECT_ROOT / "data" / "historical" / HISTORICAL_PARQUET_NAME


def _slot_index_iran(local: datetime) -> int:
    """2-minute slot index in Iran local wall clock (00:00=0, 00:01=0, 00:02=1, ...)."""
    return (int(local.hour) * 60 + int(local.minute)) // 2


def _grid_minute_pair(local: datetime) -> tuple[int, int]:
    """Floor to the active 2-minute grid used by SHAD (:01/:03/... or even minutes)."""
    total = int(local.hour) * 60 + int(local.minute)
    # Snap to nearest lower odd-minute grid first (collector phase_minute_mod=1),
    # then even grid as fallback key material.
    odd_floor = total if (total % 2 == 1) else max(0, total - 1)
    even_floor = total if (total % 2 == 0) else max(0, total - 1)
    return odd_floor, even_floor


def _load_historical_records() -> dict:
    """Load historical traffic rows; cache until file size/mtime changes."""
    path = _historical_data_path()
    try:
        relative = str(path.relative_to(PROJECT_ROOT)) if path.is_relative_to(PROJECT_ROOT) else str(path)
    except Exception:
        relative = str(path)

    if not path.is_file():
        return {
            "available": False, "path": relative, "rows": 0,
            "coverage_start": None, "coverage_end": None,
            "error": (
                "Historical file not found. Expected data/historical/"
                + HISTORICAL_PARQUET_NAME + " or " + HISTORICAL_CSV_NAME
            ),
            "records": [],
        }
    try:
        stat = path.stat()
    except OSError as exc:
        return {
            "available": False, "path": relative, "rows": 0,
            "coverage_start": None, "coverage_end": None,
            "error": "Cannot inspect historical file: " + str(exc), "records": [],
        }

    if (
        _HISTORICAL_CACHE.get("path") == str(path.resolve())
        and _HISTORICAL_CACHE.get("mtime_ns") == stat.st_mtime_ns
        and _HISTORICAL_CACHE.get("size") == stat.st_size
        and _HISTORICAL_CACHE.get("records") is not None
        and not _HISTORICAL_CACHE.get("error")
    ):
        cached = dict(_HISTORICAL_CACHE)
        cached["path"] = relative
        return cached

    try:
        import pandas as pd

        suffix = path.suffix.lower()
        if suffix == ".parquet":
            try:
                frame = pd.read_parquet(path)
            except Exception:
                # Explicit pyarrow path for environments where engine discovery fails.
                import pyarrow.parquet as pq
                frame = pq.read_table(path).to_pandas()
        else:
            frame = pd.read_csv(path)

        if frame is None or frame.empty:
            raise ValueError("Historical file contains zero rows.")

        # Normalize columns
        cols = {str(c).strip(): c for c in frame.columns}
        lower = {str(c).strip().lower(): c for c in frame.columns}

        def pick(*names: str):
            for name in names:
                if name in cols:
                    return cols[name]
                if name.lower() in lower:
                    return lower[name.lower()]
            return None

        timestamp_column = pick(
            "timestamp_ms", "timestamp", "clock*1000", "datetime_iran", "datetime", "time"
        )
        value_column = pick(
            "value", "traffic", "traffic_value", "bytes",
            "Shad-Trraffic", "Shad-Traffic", "shad-traffic", "Shad-Trraffic".lower(),
        )
        if timestamp_column is None or value_column is None:
            raise ValueError(
                "Historical file must contain timestamp_ms/timestamp and value/traffic columns. "
                f"Found: {list(frame.columns)[:12]}"
            )

        timestamp_values = frame[timestamp_column]
        if str(timestamp_column).lower() in {"timestamp_ms", "clock*1000"} or (
            pd.api.types.is_numeric_dtype(timestamp_values)
            and not str(timestamp_column).lower().startswith("datetime")
        ):
            timestamp_numbers = pd.to_numeric(timestamp_values, errors="coerce")
            valid_sample = timestamp_numbers.dropna()
            if not valid_sample.empty and abs(float(valid_sample.iloc[0])) < 100_000_000_000:
                ts_ms_values = timestamp_numbers * 1000
            else:
                ts_ms_values = timestamp_numbers
        else:
            parsed = pd.to_datetime(timestamp_values, errors="coerce", utc=True)
            # If values are naive Iran-local strings, interpret as Iran then convert.
            if parsed.isna().all():
                parsed = pd.to_datetime(timestamp_values, errors="coerce")
                if getattr(parsed.dt, "tz", None) is None:
                    # treat as Iran local wall time
                    parsed = parsed.dt.tz_localize(
                        "Asia/Tehran", ambiguous="NaT", nonexistent="NaT"
                    ).dt.tz_convert("UTC")
            ts_ms_values = parsed.astype("int64", copy=False) // 1_000_000
            ts_ms_values = ts_ms_values.where(parsed.notna())

        values = pd.to_numeric(frame[value_column], errors="coerce")
        slot_col = pick("slot_index")
        weekday_col = pick("weekday_index")

        records = []
        seen: dict[int, dict] = {}
        for idx, (ts_raw, value_raw) in enumerate(zip(ts_ms_values, values)):
            try:
                if pd.isna(ts_raw) or pd.isna(value_raw):
                    continue
                ts_ms = int(ts_raw)
                value_number = float(value_raw)
                if not (value_number == value_number and abs(value_number) != float("inf")):
                    continue
                value = int(value_number) if float(value_number).is_integer() else value_number
                local = datetime.fromtimestamp(ts_ms / 1000.0, tz=IRAN)
                slot = _slot_index_iran(local)
                if slot_col is not None:
                    try:
                        raw_slot = frame.iloc[idx][slot_col]
                        if not pd.isna(raw_slot):
                            slot = int(raw_slot)
                    except Exception:
                        pass
                seen[ts_ms] = {
                    "timestamp_ms": ts_ms,
                    "value": value,
                    "date": local.strftime("%Y-%m-%d"),
                    "time": local.strftime("%H:%M"),
                    "weekday_index_python": local.weekday(),
                    "slot_index": slot,
                    "label_iran": local.strftime("%H:%M"),
                    "datetime_iran": local.strftime("%Y-%m-%d %H:%M:%S"),
                }
            except (TypeError, ValueError, OverflowError, OSError):
                continue

        records = [seen[key] for key in sorted(seen)]
        if not records:
            raise ValueError("Historical file had no valid timestamp/value rows.")

        payload = {
            "available": True,
            "path": relative,
            "rows": len(records),
            "coverage_start": records[0]["datetime_iran"],
            "coverage_end": records[-1]["datetime_iran"],
            "error": None,
            "records": records,
            "min_timestamp_ms": records[0]["timestamp_ms"],
            "max_timestamp_ms": records[-1]["timestamp_ms"],
        }
        _HISTORICAL_CACHE.update({
            "path": str(path.resolve()),
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "records": records,
            "rows": len(records),
            "min_timestamp_ms": records[0]["timestamp_ms"],
            "max_timestamp_ms": records[-1]["timestamp_ms"],
            "error": None,
        })
        return payload
    except Exception as exc:
        message = f"Cannot read historical file ({type(exc).__name__}): {exc}"
        _HISTORICAL_CACHE.update({
            "path": str(path.resolve()), "mtime_ns": stat.st_mtime_ns, "size": stat.st_size,
            "records": [], "rows": 0, "min_timestamp_ms": None, "max_timestamp_ms": None,
            "error": message,
        })
        return {
            "available": False, "path": relative, "rows": 0,
            "coverage_start": None, "coverage_end": None,
            "error": message, "records": [],
        }


def _historical_weekday_comparison(live_points: list[dict]) -> dict:
    """Align each live point to the latest older historical point on same weekday/slot."""
    from bisect import bisect_left

    loaded = _load_historical_records()
    public = {
        "available": bool(loaded.get("available")),
        "path": loaded.get("path"),
        "rows": int(loaded.get("rows") or 0),
        "coverage_start": loaded.get("coverage_start"),
        "coverage_end": loaded.get("coverage_end"),
        "error": loaded.get("error"),
        "reference_date": None,
        "reference_weekday": None,
        "matching_points": 0,
        "points": [],
        "reference_dates": [],
        "message": None,
    }
    records = loaded.get("records") or []
    if not records:
        public["message"] = loaded.get("error") or "No historical records available."
        return public

    # Index by (python_weekday, slot). Values sorted by date ascending.
    records_by_key: dict[tuple[int, int], list[dict]] = {}
    for record in records:
        key = (int(record["weekday_index_python"]), int(record["slot_index"]))
        records_by_key.setdefault(key, []).append(record)
    for key in records_by_key:
        records_by_key[key].sort(key=lambda item: item["date"])

    aligned = []
    reference_dates = set()
    latest_reference = None
    latest_live_ts = int(live_points[-1]["timestamp_ms"]) if live_points else None
    weekday_names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

    def _pick_reference(live_dt: datetime, slot: int) -> dict | None:
        live_date = live_dt.strftime("%Y-%m-%d")
        weekday = live_dt.weekday()
        # Try exact slot, then ±1 neighbor slots (handles off-by-one minute grids).
        for delta in (0, -1, 1, -2, 2):
            candidates = records_by_key.get((weekday, slot + delta), [])
            if not candidates:
                continue
            dates = [item["date"] for item in candidates]
            index = bisect_left(dates, live_date) - 1
            if index >= 0:
                return candidates[index]
        return None

    for point in live_points:
        try:
            live_ts = int(point["timestamp_ms"])
            live_dt = datetime.fromtimestamp(live_ts / 1000.0, tz=IRAN)
            slot = int(point.get("slot_index")) if point.get("slot_index") is not None else _slot_index_iran(live_dt)
            reference = _pick_reference(live_dt, slot)
            if reference is None:
                continue
            aligned.append({
                "live_timestamp_ms": live_ts,
                "live_label_iran": live_dt.strftime("%H:%M"),
                "live_datetime_iran": live_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "live_slot_index": slot,
                "value": reference["value"],
                "reference_timestamp_ms": reference["timestamp_ms"],
                "reference_date": reference["date"],
                "reference_time": reference["time"],
                "reference_datetime_iran": reference["datetime_iran"],
            })
            reference_dates.add(reference["date"])
            if latest_live_ts == live_ts:
                latest_reference = reference
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue

    latest_live_dt = (
        datetime.fromtimestamp(latest_live_ts / 1000.0, tz=IRAN)
        if latest_live_ts is not None else datetime.now(IRAN)
    )
    latest_weekday = weekday_names[latest_live_dt.weekday()]
    if aligned:
        message = (
            "Each live point is aligned to the latest historical value on the same weekday "
            "and 2-minute Iran-local slot (neighbor slots allowed), strictly before that live date."
        )
    else:
        message = (
            f"No historical {latest_weekday} samples matched the live time slots before "
            f"{latest_live_dt.date().isoformat()}. Coverage: "
            f"{loaded.get('coverage_start')} → {loaded.get('coverage_end')} "
            f"({public['rows']} rows from {public['path']})."
        )
    return public | {
        "reference_date": latest_reference["date"] if latest_reference else None,
        "reference_weekday": latest_weekday,
        "matching_points": len(aligned),
        "points": aligned,
        "reference_dates": sorted(reference_dates),
        "message": message,
    }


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
    """Read-only operational telemetry assembled from the collector's actual SQLite writes."""
    config = load_config()
    bus_cfg = config.get("bus") or {}
    relative_bus = str(bus_cfg.get("sqlite_path") or "data/bus/points.sqlite")
    default_table = str(bus_cfg.get("table") or "points")
    events_cfg = config.get("events_store") or {}
    relative_events = str(events_cfg.get("sqlite_path") or "data/events/collector_events.sqlite")
    events_table = str(events_cfg.get("table") or "collector_events")
    if not IDENTIFIER_RE.fullmatch(default_table) or not IDENTIFIER_RE.fullmatch(events_table):
        raise DashboardError("Invalid table name in collector configuration.")
    bus_path = _resolve(relative_bus)
    events_path = _resolve(relative_events)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    poll_cfg = config.get("poll") or {}
    interval_seconds = max(1, _int_or_default(poll_cfg.get("interval_seconds"), 120))

    series_cfg = [item for item in (config.get("series") or []) if isinstance(item, dict)]
    table_groups = {}
    normalized_series = []
    for item in series_cfg:
        series_id = str(item.get("series_id") or "").strip()
        if not series_id or _is_excluded_series(series_id):
            continue
        table_name = str(item.get("bus_table") or default_table)
        if not IDENTIFIER_RE.fullmatch(table_name):
            normalized_series.append({
                "series_id": series_id, "enabled": bool(item.get("enabled")),
                "table": table_name, "status": "unknown",
                "error": "Invalid SQLite table name in series configuration.",
                "timestamp_ms": None, "last_point_iran": None, "age_seconds": None,
                "total": 0, "pending": 0, "processed": 0, "expected_lag_seconds": None,
            })
            continue
        schedule = item.get("schedule") or {}
        try:
            expected_lag = max(
                interval_seconds,
                _int_or_default(schedule.get("expected_lag_seconds"), interval_seconds * 2)
                + _int_or_default(schedule.get("retry_lag_tolerance_seconds"), 0),
            )
            warn_age = expected_lag + max(interval_seconds, _int_or_default(schedule.get("stale_slack_seconds"), interval_seconds))
            stale_age = max(warn_age + interval_seconds, expected_lag + _int_or_default(schedule.get("stale_error_slack_seconds"), interval_seconds * 2))
        except Exception:
            expected_lag, warn_age, stale_age = interval_seconds * 2, interval_seconds * 3, interval_seconds * 5
        entry = {
            "series_id": series_id,
            "enabled": bool(item.get("enabled", True)),
            "endpoint": str(item.get("endpoint") or "main"),
            "table": table_name,
            "status": "disabled" if not item.get("enabled", True) else "never_seen",
            "timestamp_ms": None,
            "last_point_iran": None,
            "last_collected_at_utc": None,
            "age_seconds": None,
            "total": 0,
            "pending": 0,
            "processed": 0,
            "expected_lag_seconds": expected_lag,
            "warn_age_seconds": warn_age,
            "stale_age_seconds": stale_age,
            "error": None,
        }
        normalized_series.append(entry)
        table_groups.setdefault(table_name, []).append(entry)

    point_store = {
        "exists": bus_path.is_file(), "readable": False, "path": relative_bus,
        "total": 0, "pending": 0, "processed": 0, "error": None,
    }
    if point_store["exists"]:
        try:
            with sqlite3.connect(bus_path.as_uri() + "?mode=ro", uri=True, timeout=1.5) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                tables = {
                    str(row[0]) for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                for table_name, entries in table_groups.items():
                    if table_name not in tables:
                        for entry in entries:
                            entry["error"] = "Configured points table does not exist."
                        continue
                    quoted = '"' + table_name.replace('"', '""') + '"'
                    try:
                        aggregate_rows = connection.execute(
                            f"SELECT series_id, COUNT(*) AS total, "
                            f"SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END) AS pending, "
                            f"MAX(timestamp_ms) AS timestamp_ms, MAX(collected_at_utc) AS collected_at_utc "
                            f"FROM {quoted} GROUP BY series_id"
                        ).fetchall()
                        by_series = {str(row["series_id"]): row for row in aggregate_rows}
                        for entry in entries:
                            row = by_series.get(entry["series_id"])
                            if row is None:
                                continue
                            entry["total"] = int(row["total"] or 0)
                            entry["pending"] = int(row["pending"] or 0)
                            entry["processed"] = entry["total"] - entry["pending"]
                            entry["timestamp_ms"] = int(row["timestamp_ms"]) if row["timestamp_ms"] is not None else None
                            entry["last_collected_at_utc"] = row["collected_at_utc"]
                            if entry["timestamp_ms"] is not None:
                                local = datetime.fromtimestamp(entry["timestamp_ms"] / 1000, tz=IRAN)
                                entry["last_point_iran"] = local.strftime("%Y-%m-%d %H:%M:%S")
                                entry["age_seconds"] = round(max(0, (now_ms - entry["timestamp_ms"]) / 1000), 1)
                                if not entry["enabled"]:
                                    entry["status"] = "disabled"
                                elif entry["age_seconds"] <= entry["warn_age_seconds"]:
                                    entry["status"] = "fresh"
                                elif entry["age_seconds"] <= entry["stale_age_seconds"]:
                                    entry["status"] = "delayed"
                                else:
                                    entry["status"] = "stale"
                    except sqlite3.Error as exc:
                        for entry in entries:
                            entry["error"] = "Cannot query points table: " + str(exc)
                point_store["readable"] = True
                point_store["total"] = 0
                for table_name in table_groups:
                    if table_name in tables:
                        quoted = '"' + table_name.replace('"', '""') + '"'
                        count_row = connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()
                        point_store["total"] += int(count_row[0] or 0) if count_row else 0
                pending_total = 0
                for table_name in table_groups:
                    if table_name in tables:
                        quoted = '"' + table_name.replace('"', '""') + '"'
                        pending_total += int(connection.execute(
                            f"SELECT COUNT(*) FROM {quoted} WHERE processed=0"
                        ).fetchone()[0] or 0)
                point_store["pending"] = pending_total
                point_store["processed"] = max(0, point_store["total"] - pending_total)
        except (sqlite3.Error, OSError) as exc:
            point_store["error"] = str(exc)

    event_store = {
        "exists": events_path.is_file(), "readable": False, "path": relative_events,
        "recent": [], "error_count_15m": 0, "latest_event_utc": None, "error": None,
    }
    if event_store["exists"]:
        try:
            with sqlite3.connect(events_path.as_uri() + "?mode=ro", uri=True, timeout=1.5) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA query_only = ON")
                rows = connection.execute(
                    f'SELECT id, level, event_type, series_id, message, created_at_utc FROM "{events_table}" ORDER BY id DESC LIMIT 40'
                ).fetchall()
                event_store["readable"] = True
                event_store["recent"] = [
                    {
                        "id": int(row["id"]),
                        "level": str(row["level"] or "info").lower(),
                        "event_type": str(row["event_type"] or "event"),
                        "series_id": str(row["series_id"] or ""),
                        "message": str(row["message"] or ""),
                        "created_at_utc": str(row["created_at_utc"] or ""),
                    }
                    for row in rows
                ]
                if rows:
                    event_store["latest_event_utc"] = str(rows[0]["created_at_utc"] or "")
                cutoff = (datetime.now(timezone.utc) - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
                event_store["error_count_15m"] = int(connection.execute(
                    f"SELECT COUNT(*) FROM \"{events_table}\" WHERE lower(level) IN ('warn','warning','error','critical') AND created_at_utc >= ?",
                    (cutoff,),
                ).fetchone()[0] or 0)
        except (sqlite3.Error, OSError) as exc:
            event_store["error"] = str(exc)

    process_heartbeat = _read_process_heartbeat(config, interval_seconds)

    enabled = [item for item in normalized_series if item["enabled"]]
    fresh_count = sum(1 for item in enabled if item["status"] == "fresh")
    delayed_count = sum(1 for item in enabled if item["status"] == "delayed")
    stale_count = sum(1 for item in enabled if item["status"] == "stale")
    never_count = sum(1 for item in enabled if item["status"] == "never_seen")
    if not point_store["readable"] or not event_store["readable"]:
        overall = "unknown"
    elif stale_count or never_count:
        overall = "degraded"
    elif delayed_count:
        overall = "delayed"
    else:
        overall = "active" if enabled else "idle"

    if process_heartbeat.get("status") in {"degraded", "stopped", "stale"} and overall != "unknown":
        overall = "degraded"

    latest_timestamps = [item["timestamp_ms"] for item in enabled if item.get("timestamp_ms") is not None]
    latest_ms = max(latest_timestamps) if latest_timestamps else None
    latest_point_iran = datetime.fromtimestamp(latest_ms / 1000, tz=IRAN).strftime("%Y-%m-%d %H:%M:%S") if latest_ms else None
    result = {
        "generated_at_utc": utc_now(),
        "poll_seconds": 3,
        "overall_state": overall,
        "state_explanation": (
            "A fresh process heartbeat confirms the collector loop is running; per-series source freshness is assessed independently."
            if process_heartbeat.get("status") == "running" else
            "The collector process reported repeated cycle failures; inspect last_error and the event stream."
            if process_heartbeat.get("status") == "degraded" else
            "The collector loop has stopped and its last state was recorded."
            if process_heartbeat.get("status") == "stopped" else
            "The last process heartbeat is stale. The collector may have stopped or become unresponsive."
            if process_heartbeat.get("status") == "stale" else
            "Process-level status is unavailable because no valid heartbeat has been published. Data-store freshness is still reported separately."
        ),
        "process_heartbeat": process_heartbeat,
        "poll_interval_seconds": interval_seconds,
        "summary": {
            "enabled_series": len(enabled),
            "fresh_series": fresh_count,
            "delayed_series": delayed_count,
            "stale_series": stale_count,
            "never_seen_series": never_count,
            "disabled_series": sum(1 for item in normalized_series if not item["enabled"]),
            "points_total": point_store["total"],
            "points_pending": point_store["pending"],
            "points_processed": point_store["processed"],
            "latest_point_timestamp_ms": latest_ms,
            "latest_point_iran": latest_point_iran,
            "latest_point_age_seconds": round(max(0, (now_ms - latest_ms) / 1000), 1) if latest_ms else None,
            "events_errors_15m": event_store["error_count_15m"],
        },
        "stores": {"points": point_store, "events": event_store},
        "series": sorted(
            normalized_series,
            key=lambda item: (
                {"stale": 0, "never_seen": 1, "delayed": 2, "unknown": 3, "fresh": 4, "disabled": 5}.get(item["status"], 6),
                -(item.get("age_seconds") or 0),
                item["series_id"].casefold(),
            ),
        ),
        "recent_events": event_store["recent"][:20],
        "core_alerts": _collector_core_alerts_slice(),
    }
    return result


def _collector_core_alerts_slice() -> dict:
    """Live Core alerts for the Collector page (critical spikes/drops/outages first)."""
    try:
        data = read_core_alerts(80, open_only=True)
    except Exception as exc:
        return {
            "available": False,
            "error": str(exc),
            "open_count": 0,
            "critical_count": 0,
            "alerts": [],
            "critical_alerts": [],
        }
    alerts = [
        a for a in (data.get("alerts") or [])
        if not _is_excluded_series(a.get("series_id"))
    ]
    critical = [
        a for a in alerts
        if str(a.get("severity") or "").lower() == "critical"
        or str(a.get("direction") or "") in {"SPIKE_UP", "SPIKE_DOWN", "MISSING"}
    ]
    # Sort critical first, then by last_seen desc
    def _key(a):
        sev = 0 if str(a.get("severity") or "").lower() == "critical" else 1
        return (sev, str(a.get("last_seen_utc") or ""))
    alerts_sorted = sorted(alerts, key=_key)
    critical_sorted = sorted(critical, key=lambda a: str(a.get("last_seen_utc") or ""), reverse=True)
    return {
        "available": bool(data.get("exists", True)),
        "error": None,
        "open_count": len(alerts_sorted),
        "critical_count": len(critical_sorted),
        "alerts": alerts_sorted[:30],
        "critical_alerts": critical_sorted[:20],
    }




def post_core_feedback(payload: dict) -> dict:
    """Record operator feedback (TP/FP) via Core FeedbackStore."""
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback import VALID_LABELS, feedback_cfg, open_feedback_store
    except Exception as exc:
        raise DashboardError(f"Core feedback module unavailable: {type(exc).__name__}: {exc}") from exc

    cfg = load_core_config()
    fc = feedback_cfg(cfg)
    if not fc.get("enabled", True):
        raise DashboardError("Feedback is disabled in config/core.json")

    series_id = str(payload.get("series_id") or "").strip()
    label = str(payload.get("label") or "").strip().lower()
    note = payload.get("note")
    if note is not None:
        note = str(note).strip() or None
    if not series_id:
        raise DashboardError("series_id is required")
    if label not in VALID_LABELS:
        raise DashboardError(f"label must be one of: {', '.join(VALID_LABELS)}")
    if label == "false_positive" and fc.get("require_note_for_fp") and not note:
        raise DashboardError("false_positive requires a note")

    alert_id = payload.get("alert_id")
    try:
        alert_id_i = int(alert_id) if alert_id is not None else None
    except (TypeError, ValueError):
        alert_id_i = None

    store = open_feedback_store(cfg)
    direction = str(payload.get("direction") or "") or None
    fid = store.record(
        series_id=series_id,
        label=label,
        direction=direction,
        severity=str(payload.get("severity") or "") or None,
        alert_id=alert_id_i,
        fingerprint=str(payload.get("fingerprint") or "") or None,
        note=note,
        source=str(payload.get("source") or "web"),
        operator=str(payload.get("operator") or "") or None,
        alert_title=str(payload.get("title") or "") or None,
        alert_detail=payload.get("detail"),
        idempotency_key=str(payload.get("idempotency_key") or "").strip() or None,
    )
    resolved = 0
    resolve_flag = bool(payload.get("resolve_alert"))
    if resolve_flag or (label == "false_positive" and bool(payload.get("resolve_on_fp", True))):
        try:
            from core.config import load_core_config, resolve_path
            from core.stores import AlertStore
            cfg2 = load_core_config()
            stores = cfg2.get("stores") if isinstance(cfg2.get("stores"), dict) else {}
            alerts = AlertStore(resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite")))
            resolved = int(alerts.resolve_if_open(
                series_id,
                direction,
                detail={
                    "resolved_via": "feedback",
                    "label": label,
                    "note": note,
                    "rule": str(payload.get("rule") or "").strip() or None,
                },
                rule=str(payload.get("rule") or "").strip() or None,
                alert_id=alert_id_i,
            ) or 0)
        except Exception:
            resolved = 0
    return {
        "ok": True,
        "id": fid,
        "series_id": series_id,
        "label": label,
        "note": note,
        "resolved": resolved,
    }


def list_core_feedback(limit: int = 50, series_id: str | None = None) -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback import open_feedback_store
    except Exception as exc:
        raise DashboardError(f"Core feedback module unavailable: {type(exc).__name__}: {exc}") from exc
    cfg = load_core_config()
    store = open_feedback_store(cfg)
    rows = store.list_recent(limit, series_id=series_id)
    stats = store.stats()
    return {"ok": True, "feedback": rows, "count": len(rows), "stats": stats}




def feedback_stats_api() -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback import open_feedback_store
        from core.feedback_tune import build_tune_plan
    except Exception as exc:
        raise DashboardError(f"Feedback modules unavailable: {type(exc).__name__}: {exc}") from exc
    cfg = load_core_config()
    store = open_feedback_store(cfg)
    stats = store.stats()
    recent = store.list_recent(40)
    try:
        plan = build_tune_plan(cfg)
        tune = {
            "change_count": plan.get("change_count"),
            "skip_count": plan.get("skip_count"),
            "changes": (plan.get("changes") or [])[:30],
        }
    except Exception as exc:
        tune = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "stats": stats,
        "recent": recent,
        "tune": tune,
        "generated_at_utc": utc_now(),
    }



def apply_tune_api(payload: dict) -> dict:
    """Dry-run or write feedback-driven threshold tune plan."""
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.feedback_tune import apply_tune_plan, build_tune_plan, save_tune_report
    except Exception as exc:
        raise DashboardError(f"Tune module unavailable: {type(exc).__name__}: {exc}") from exc
    dry_run = bool(payload.get("dry_run", True))
    cfg = load_core_config()
    plan = build_tune_plan(cfg)
    plan = apply_tune_plan(plan, cfg, dry_run=dry_run)
    path = save_tune_report(plan, cfg)
    return {
        "ok": True,
        "dry_run": dry_run,
        "change_count": plan.get("change_count"),
        "skip_count": plan.get("skip_count"),
        "changes": plan.get("changes") or [],
        "backup_path": plan.get("backup_path"),
        "report_path": str(path),
        "written": bool(plan.get("written")),
        "generated_at_utc": utc_now(),
    }


def webhook_test_api() -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config
        from core.notify import test_webhook
    except Exception as exc:
        raise DashboardError(f"Notify module unavailable: {type(exc).__name__}: {exc}") from exc
    cfg = load_core_config()
    result = test_webhook(cfg)
    return {"ok": bool(result.get("ok")), "result": result, "generated_at_utc": utc_now()}


def notify_log_api(
    limit: int = 30,
    offset: int = 0,
    *,
    event: str | None = None,
    series_id: str | None = None,
    ok: bool | None = None,
) -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config, resolve_path
        import sqlite3
    except Exception as exc:
        raise DashboardError(str(exc)) from exc
    cfg = load_core_config()
    root = cfg.get("notify") if isinstance(cfg.get("notify"), dict) else {}
    path = resolve_path(str(root.get("log_path") or "data/core/notify_log.sqlite"))
    safe_limit = max(1, min(int(limit), MAX_LIMIT))
    safe_offset = max(0, int(offset))
    if not path.is_file():
        return {
            "ok": True, "rows": [], "count": 0, "total": 0,
            "limit": safe_limit, "offset": safe_offset, "has_more": False,
            "exists": False,
        }
    clauses: list[str] = []
    args: list[Any] = []
    if event:
        clauses.append("event = ?")
        args.append(str(event).strip())
    if series_id:
        clauses.append("series_id = ?")
        args.append(str(series_id).strip())
    if ok is not None:
        clauses.append("ok = ?")
        args.append(1 if ok else 0)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    try:
        with sqlite3.connect(str(path), timeout=3.0) as conn:
            conn.row_factory = sqlite3.Row
            total = int(conn.execute(f"SELECT COUNT(*) FROM notify_log{where}", args).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM notify_log{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*args, safe_limit, safe_offset],
            ).fetchall()
        out = [dict(row) for row in rows]
    except Exception as exc:
        raise DashboardError(f"Cannot read notify log: {exc}") from exc
    return {
        "ok": True,
        "rows": out,
        "count": len(out),
        "total": total,
        "limit": safe_limit,
        "offset": safe_offset,
        "has_more": safe_offset + len(out) < total,
        "exists": True,
        "generated_at_utc": utc_now(),
    }



def resolve_core_alert_api(payload: dict) -> dict:
    """Resolve an OPEN core alert by series_id + direction (optional alert_id)."""
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.config import load_core_config, resolve_path
        from core.stores import AlertStore
    except Exception as exc:
        raise DashboardError(f"Core stores unavailable: {type(exc).__name__}: {exc}") from exc

    series_id = str(payload.get("series_id") or "").strip()
    direction = str(payload.get("direction") or "").strip() or None
    rule = str(payload.get("rule") or "").strip() or None
    try:
        alert_id = int(payload.get("alert_id")) if payload.get("alert_id") is not None else None
    except (TypeError, ValueError):
        raise DashboardError("alert_id must be an integer")
    if not series_id and alert_id is None:
        raise DashboardError("series_id or alert_id is required")
    cfg = load_core_config()
    stores = cfg.get("stores") if isinstance(cfg.get("stores"), dict) else {}
    path = resolve_path(str(stores.get("alerts_sqlite") or "data/core/alerts.sqlite"))
    store = AlertStore(path)
    detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else {
        "resolved_via": "web",
        "note": payload.get("note"),
    }
    n = store.resolve_if_open(
        series_id,
        direction,
        detail=detail,
        rule=rule,
        alert_id=alert_id,
    )
    return {
        "ok": True,
        "resolved": int(n or 0),
        "series_id": series_id,
        "direction": direction,
        "generated_at_utc": utc_now(),
    }


def maintenance_api(payload: dict | None = None) -> dict:
    import sys
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.maintenance import run_maintenance
    except Exception as exc:
        raise DashboardError(f"Maintenance unavailable: {type(exc).__name__}: {exc}") from exc
    payload = payload or {}
    dry_run = bool(payload.get("dry_run", True))
    result = run_maintenance(dry_run=dry_run)
    result["ok"] = True
    return result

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
        if not path.startswith("/api/"):
            return True

        auth_required = bool(API_TOKEN) or not _is_loopback_host(HOST)
        if path.startswith("/api/core/") and auth_required:
            header = str(self.headers.get("Authorization") or "")
            supplied = header[7:].strip() if header.lower().startswith("bearer ") else ""
            if not API_TOKEN or not hmac.compare_digest(supplied, API_TOKEN):
                self.send_json(401, {"ok": False, "error": "Dashboard API token required or invalid."})
                return False

        if write:
            content_type = str(self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type != "application/json" and path != "/api/core/notify-log":
                self.send_json(415, {"ok": False, "error": "POST API requests must use application/json."})
                return False
            origin = self.headers.get("Origin")
            client_ip = self.client_address[0] if self.client_address else ""
            allow_missing = _is_loopback_host(HOST) and _is_loopback_address(client_ip)
            if not _origin_is_allowed(
                origin,
                self.headers.get("Host", ""),
                ALLOWED_ORIGINS,
                allow_missing=allow_missing,
            ):
                self.send_json(403, {"ok": False, "error": "Request origin rejected by CSRF protection."})
                return False
        return True

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorize_api_request(path, write=True):
            return
        if path == "/api/core/config":
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 2_000_000)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
                return
            try:
                self.send_json(200, save_core_config_api(payload if isinstance(payload, dict) else {}))
            except ConfigConflictError as exc:
                self.send_json(409, {"ok": False, "error": str(exc)})
            except DashboardError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": f"Save failed: {type(exc).__name__}: {exc}"})
            return
        if path == "/api/core/notify-log":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", ["30"])[0])
            except ValueError:
                self.send_json(400, {"error": "limit must be int"})
                return
            try:
                self.send_json(200, notify_log_api(max(1, min(requested_limit, MAX_LIMIT))))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/core/feedback-stats":
            try:
                self.send_json(200, feedback_stats_api())
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
            return

        if path == "/api/core/tune-feedback":
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 50_000)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
                return
            if not isinstance(payload, dict):
                payload = {}
            try:
                self.send_json(200, apply_tune_api(payload))
            except DashboardError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/core/webhook-test":
            try:
                self.send_json(200, webhook_test_api())
            except DashboardError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/core/feedback":
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 200_000)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"ok": False, "error": f"Invalid JSON body: {exc}"})
                return
            if not isinstance(payload, dict):
                self.send_json(400, {"ok": False, "error": "Body must be a JSON object"})
                return
            try:
                self.send_json(200, post_core_feedback(payload))
            except DashboardError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": f"Feedback failed: {type(exc).__name__}: {exc}"})
            return
        if path == "/api/core/alerts/resolve":
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 50_000)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                return
            if not isinstance(payload, dict):
                payload = {}
            try:
                self.send_json(200, resolve_core_alert_api(payload))
            except DashboardError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        if path == "/api/core/maintenance":
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 20_000)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            try:
                self.send_json(200, maintenance_api(payload))
            except DashboardError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        self.send_json(404, {"error": "Not found", "path": path})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorize_api_request(path):
            return

        if path == "/api/core/notify-log":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", ["30"])[0])
                requested_offset = int(query.get("offset", ["0"])[0])
                raw_ok = str(query.get("ok", [""])[0]).strip().lower()
                ok_filter = True if raw_ok in ("1", "true", "yes") else False if raw_ok in ("0", "false", "no") else None
                self.send_json(
                    200,
                    notify_log_api(
                        max(1, min(requested_limit, MAX_LIMIT)),
                        max(0, requested_offset),
                        event=query.get("event", [None])[0] or None,
                        series_id=query.get("series_id", [None])[0] or None,
                        ok=ok_filter,
                    ),
                )
            except (ValueError, TypeError):
                self.send_json(400, {"error": "limit/offset must be integers"})
                return
            try:
                pass
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/health":
            try:
                events_db, events_table = load_events_settings()
                points_db, points_table = load_points_settings()
                events_health = check_store_health(events_db, events_table)
                points_health = check_store_health(points_db, points_table)
                stores_ok = events_health["readable"] and points_health["readable"]
                payload = {
                    "ok": stores_ok,
                    # Keep the original flat fields for older dashboard builds.
                    "database": events_db.name,
                    "table": events_table,
                    "events": events_health,
                    "points": points_health,
                    "time_utc": utc_now(),
                }
                self.send_json(200 if stores_ok else 503, payload)
            except DashboardError as exc:
                self.send_json(503, {"ok": False, "error": str(exc)})
            return

        if path == "/api/events":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", [str(DEFAULT_LIMIT)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            limit = max(1, min(requested_limit, MAX_LIMIT))
            try:
                self.send_json(200, read_recent_events(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/points":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", [str(DEFAULT_POINTS)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            limit = max(1, min(requested_limit, MAX_POINTS))
            try:
                self.send_json(200, read_recent_points(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return


        if path == "/api/shad-rubika/dashboard":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", ["120"])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            limit = max(1, min(requested_limit, MAX_POINTS))
            try:
                self.send_json(200, read_shad_rubika_dashboard(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/collector/status":
            try:
                self.send_json(200, _collector_status_payload())
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            except Exception as exc:
                self.send_json(503, {"error": "Collector telemetry unavailable: " + str(exc)})
            return

        if path == "/api/core/detections":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", [str(DEFAULT_LIMIT)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            limit = max(1, min(requested_limit, MAX_LIMIT))
            try:
                self.send_json(200, read_core_detections(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/core/monitor-status":
            try:
                self.send_json(200, read_core_monitor_status())
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            except Exception as exc:
                self.send_json(503, {"error": "Core monitoring status unavailable: " + str(exc)})
            return

        if path == "/api/core/alert-history":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", [str(DEFAULT_LIMIT)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            limit = max(1, min(requested_limit, MAX_LIMIT))
            try:
                self.send_json(200, read_core_alert_history(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/core/config":
            try:
                self.send_json(200, read_core_config_api())
            except DashboardError as exc:
                self.send_json(503, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self.send_json(503, {"ok": False, "error": "Core config unavailable: " + str(exc)})
            return

        if path == "/api/core/alerts":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", [str(DEFAULT_LIMIT)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            open_only = str(query.get("open", ["0"])[0]).lower() in ("1", "true", "yes")
            limit = max(1, min(requested_limit, MAX_LIMIT))
            try:
                self.send_json(200, read_core_alerts(limit, open_only=open_only))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return


        if path == "/api/core/feedback":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(query.get("limit", ["50"])[0])
            except ValueError:
                self.send_json(400, {"error": "The limit parameter must be an integer."})
                return
            series_id = query.get("series", [None])[0]
            limit = max(1, min(requested_limit, MAX_LIMIT))
            try:
                self.send_json(200, list_core_feedback(limit, series_id=series_id))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            except Exception as exc:
                self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
            return

        # Any other /api/* -> JSON 404 (never HTML)
        if path.startswith("/api/"):
            self.send_json(
                404,
                {
                    "error": f"Unknown API endpoint: {path}",
                    "available": ["/api/health", "/api/events", "/api/points", "/api/shad-rubika/dashboard", "/api/collector/status", "/api/core/detections", "/api/core/alerts", "/api/core/monitor-status", "/api/core/alert-history", "/api/core/config", "/api/core/feedback", "/api/core/feedback-stats", "/api/core/tune-feedback", "/api/core/webhook-test", "/api/core/notify-log", "/api/core/alerts/resolve", "/api/core/maintenance"],
                },
            )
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
