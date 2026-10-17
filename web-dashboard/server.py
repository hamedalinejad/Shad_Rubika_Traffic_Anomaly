
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs


WEB_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = WEB_DIR.parent
DIST_DIR = WEB_DIR / "dist"
CONFIG_PATH = PROJECT_ROOT / "config" / "collector.json"

HOST = "127.0.0.1"
PORT = 8765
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


def resolve_db_path(relative_path: str) -> Path:
    path = Path(relative_path)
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
        raise DashboardError("Invalid events table name in collector config.")
    return resolve_db_path(relative_path), table


def load_points_settings() -> tuple[Path, str]:
    config = load_config()
    bus = config.get("bus") or {}
    relative_path = bus.get("sqlite_path", "data/bus/points.sqlite")
    table = str(bus.get("table") or "points")
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise DashboardError("Invalid bus.sqlite_path in config.")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid points table name in collector config.")
    return resolve_db_path(relative_path), table


def open_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise DashboardError(f"Database not found: {db_path}")
    db_uri = db_path.as_uri() + "?mode=ro"
    connection = sqlite3.connect(db_uri, uri=True, timeout=3.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def read_recent_events(limit: int) -> dict:
    db_path, table = load_events_settings()
    try:
        with open_ro(db_path) as connection:
            rows = connection.execute(
                f"""
                SELECT id, level, event_type, series_id, message, created_at_utc
                FROM {quote_ident(table)}
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read events database: {exc}") from exc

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
    try:
        with open_ro(db_path) as connection:
            rows = connection.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, processed, created_at_utc
                FROM {quote_ident(table)}
                ORDER BY timestamp_ms DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            stats_row = connection.execute(
                f"""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END) AS pending
                FROM {quote_ident(table)}
                """
            ).fetchone()
    except sqlite3.Error as exc:
        raise DashboardError(f"Cannot read points database: {exc}") from exc

    # return chronological for charts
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

    total = int(stats_row["total"] or 0) if stats_row else 0
    pending = int(stats_row["pending"] or 0) if stats_row else 0
    latest = points[-1] if points else None

    return {
        "points": points,
        "count": len(points),
        "limit": limit,
        "total": total,
        "pending": pending,
        "processed": total - pending,
        "latest": latest,
        "database": db_path.name,
        "table": table,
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
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)

        if parsed.path == "/api/health":
            try:
                events_db, events_table = load_events_settings()
                points_db, points_table = load_points_settings()
                payload = {
                    "ok": True,
                    "time_utc": utc_now(),
                    "events": {
                        "database": events_db.name,
                        "table": events_table,
                        "exists": events_db.is_file(),
                    },
                    "points": {
                        "database": points_db.name,
                        "table": points_table,
                        "exists": points_db.is_file(),
                    },
                }
                if not events_db.is_file() and not points_db.is_file():
                    payload["ok"] = False
                    payload["error"] = "Neither events nor points database found."
                    self.send_json(503, payload)
                    return
                self.send_json(200, payload)
            except DashboardError as exc:
                self.send_json(503, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/api/events":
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

        if parsed.path == "/api/points":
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
    print("SHAD + RUBIKA  |  Operations Dashboard")
    print(f"Project : {PROJECT_ROOT}")
    print(f"Web UI  : {DIST_DIR}")
    print(f"Address : http://{HOST}:{PORT}/")
    print(f"API     : /api/health  /api/events  /api/points")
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
