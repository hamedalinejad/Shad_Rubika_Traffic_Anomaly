
from __future__ import annotations

import json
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
                    "available": ["/api/health", "/api/events", "/api/points", "/api/core/detections", "/api/core/alerts"],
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
