
from __future__ import annotations

import json
import csv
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

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IRAN = timezone(timedelta(hours=3, minutes=30))


class DashboardError(Exception):
    """Expected, user-safe dashboard error."""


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
                           status, title, first_seen_utc, last_seen_utc,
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
                           status, title, first_seen_utc, last_seen_utc,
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
        alerts.append(
            {
                "id": int(row["id"]),
                "fingerprint": str(row["fingerprint"] or ""),
                "series_id": str(row["series_id"] or ""),
                "direction": str(row["direction"] or ""),
                "severity": str(row["severity"] or ""),
                "status": str(row["status"] or ""),
                "title": str(row["title"] or ""),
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


def read_shad_rubika_dashboard(limit: int = 120) -> dict:
    """Return read-only SHAD/RUBIKA live points, matching baselines and explainable decisions."""
    points_path, table = load_points_settings()
    if not points_path.is_file():
        raise DashboardError("Points database not found: " + str(points_path))
    db_uri = points_path.as_uri() + "?mode=ro"
    quoted_table = '"' + table.replace('"', '""') + '"'
    try:
        with sqlite3.connect(db_uri, uri=True, timeout=3.0) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            rows = connection.execute(
                "SELECT id, series_id, timestamp_ms, value, source, collected_at_utc, processed "
                "FROM " + quoted_table + " WHERE series_id = ? "
                "ORDER BY timestamp_ms DESC LIMIT ?",
                (SHAD_RUBIKA_SERIES_ID, limit),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError("Cannot read SHAD/RUBIKA points: " + str(exc)) from exc

    baseline_lookup, baseline_meta = _load_baseline_csv()
    core_config = load_core_config()
    collector_cfg = load_config()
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
        if not series_id:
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
    }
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

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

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

        # Any other /api/* -> JSON 404 (never HTML)
        if path.startswith("/api/"):
            self.send_json(
                404,
                {
                    "error": f"Unknown API endpoint: {path}",
                    "available": ["/api/health", "/api/events", "/api/points", "/api/shad-rubika/dashboard", "/api/collector/status", "/api/core/detections", "/api/core/alerts"],
                },
            )
            return

        super().do_GET()


def main() -> None:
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
