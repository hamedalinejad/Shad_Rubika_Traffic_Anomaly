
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
                    "available": ["/api/health", "/api/events", "/api/points", "/api/shad-rubika/dashboard", "/api/core/detections", "/api/core/alerts"],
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
