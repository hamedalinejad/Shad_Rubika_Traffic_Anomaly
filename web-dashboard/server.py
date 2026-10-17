
"""
Standalone dashboard server (stdlib only).
Serves web-dashboard/dist and JSON APIs from local SQLite files.

Run from project root:
  python web-dashboard/server.py

Or from inside dist/ (if server.py was copied there):
  python server.py
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IRAN = timezone(timedelta(hours=3, minutes=30))

HOST = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
DEFAULT_LIMIT = 100
MAX_LIMIT = 500
DEFAULT_POINTS = 120
MAX_POINTS = 500


def _here() -> Path:
    return Path(__file__).resolve().parent


def discover_roots() -> tuple[Path, Path]:
    """
    Returns (dist_dir, project_root).
    Supports:
      - <root>/web-dashboard/server.py + <root>/web-dashboard/dist
      - <root>/web-dashboard/dist/server.py  (copied into dist)
    """
    here = _here()
    env_root = os.environ.get("PROJECT_ROOT", "").strip()
    if env_root:
        root = Path(env_root).resolve()
        dist = root / "web-dashboard" / "dist"
        if not dist.is_dir() and (here / "index.html").is_file():
            dist = here
        return dist, root

    # server.py lives in dist/
    if (here / "index.html").is_file() and (here / "assets").exists():
        dist = here
        # project root is usually parent of web-dashboard
        for parent in [here.parent, here.parent.parent, here.parent.parent.parent]:
            if (parent / "config" / "collector.json").is_file():
                return dist, parent
        return dist, here.parent

    # server.py lives in web-dashboard/
    dist = here / "dist"
    root = here.parent
    for parent in [root, here, Path.cwd(), Path.cwd().parent]:
        if (parent / "config" / "collector.json").is_file():
            return dist, parent.resolve()
    return dist, root.resolve()


DIST_DIR, PROJECT_ROOT = discover_roots()
CONFIG_PATH = PROJECT_ROOT / "config" / "collector.json"


class DashboardError(Exception):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_config() -> dict:
    if not CONFIG_PATH.is_file():
        raise DashboardError(
            f"Config not found: {CONFIG_PATH}. Set PROJECT_ROOT to repo root."
        )
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise DashboardError("collector.json must be an object")
    return data


def resolve_path(rel: str) -> Path:
    p = Path(rel)
    return p.resolve() if p.is_absolute() else (PROJECT_ROOT / p).resolve()


def events_settings() -> tuple[Path, str]:
    if os.environ.get("EVENTS_DB"):
        return Path(os.environ["EVENTS_DB"]).resolve(), os.environ.get(
            "EVENTS_TABLE", "collector_events"
        )
    cfg = load_config()
    store = cfg.get("events_store") or {}
    rel = store.get("sqlite_path", "data/events/collector_events.sqlite")
    table = str(store.get("table") or "collector_events")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid events table name")
    return resolve_path(str(rel)), table


def points_settings() -> tuple[Path, str]:
    if os.environ.get("POINTS_DB"):
        return Path(os.environ["POINTS_DB"]).resolve(), os.environ.get(
            "POINTS_TABLE", "points"
        )
    cfg = load_config()
    bus = cfg.get("bus") or {}
    rel = bus.get("sqlite_path", "data/bus/points.sqlite")
    table = str(bus.get("table") or "points")
    if not IDENTIFIER_RE.fullmatch(table):
        raise DashboardError("Invalid points table name")
    return resolve_path(str(rel)), table


def open_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise DashboardError(f"Database not found: {db_path}")
    conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def qident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def read_events(limit: int) -> dict:
    db_path, table = events_settings()
    try:
        with open_ro(db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT id, level, event_type, series_id, message, created_at_utc
                FROM {qident(table)}
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    except sqlite3.Error as exc:
        raise DashboardError(f"Events DB error: {exc}") from exc

    events = []
    for row in rows:
        level = str(row["level"] or "info").lower()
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


def read_points(limit: int) -> dict:
    db_path, table = points_settings()
    try:
        with open_ro(db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT id, series_id, timestamp_ms, value, source,
                       collected_at_utc, processed, created_at_utc
                FROM {qident(table)}
                ORDER BY timestamp_ms DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            stats = conn.execute(
                f"""
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END) AS pending
                FROM {qident(table)}
                """
            ).fetchone()
    except sqlite3.Error as exc:
        raise DashboardError(f"Points DB error: {exc}") from exc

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


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST_DIR), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[Dashboard] {self.address_string()} - {fmt % args}")

    def send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        # Always JSON under /api — never fall through to static/HTML
        if path == "/api/health" or path == "/api/health/":
            try:
                edb, et = events_settings()
                pdb, pt = points_settings()
                payload = {
                    "ok": True,
                    "time_utc": utc_now(),
                    "project_root": str(PROJECT_ROOT),
                    "dist_dir": str(DIST_DIR),
                    "events": {
                        "database": edb.name,
                        "path": str(edb),
                        "table": et,
                        "exists": edb.is_file(),
                    },
                    "points": {
                        "database": pdb.name,
                        "path": str(pdb),
                        "table": pt,
                        "exists": pdb.is_file(),
                    },
                }
                if not edb.is_file() and not pdb.is_file():
                    payload["ok"] = False
                    payload["error"] = "No SQLite databases found"
                    self.send_json(503, payload)
                    return
                self.send_json(200, payload)
            except DashboardError as exc:
                self.send_json(503, {"ok": False, "error": str(exc)})
            return

        if path == "/api/events" or path == "/api/events/":
            try:
                limit = int(parse_qs(parsed.query).get("limit", [str(DEFAULT_LIMIT)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "limit must be int"})
                return
            limit = max(1, min(limit, MAX_LIMIT))
            try:
                self.send_json(200, read_events(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path == "/api/points" or path == "/api/points/":
            try:
                limit = int(parse_qs(parsed.query).get("limit", [str(DEFAULT_POINTS)])[0])
            except (ValueError, TypeError):
                self.send_json(400, {"error": "limit must be int"})
                return
            limit = max(1, min(limit, MAX_POINTS))
            try:
                self.send_json(200, read_points(limit))
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        if path.startswith("/api/"):
            self.send_json(
                404,
                {
                    "error": f"Unknown API: {path}",
                    "available": ["/api/health", "/api/events", "/api/points"],
                },
            )
            return

        # Static / SPA
        local = DIST_DIR / path.lstrip("/")
        if path not in ("/", "") and not local.is_file():
            index = DIST_DIR / "index.html"
            if index.is_file():
                data = index.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
        super().do_GET()


def main() -> None:
    if not DIST_DIR.is_dir() or not (DIST_DIR / "index.html").is_file():
        raise SystemExit(
            f"dist/index.html not found at {DIST_DIR}\n"
            "Build first: cd web-dashboard && npm run build"
        )
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as exc:
        raise SystemExit(f"Cannot bind {HOST}:{PORT}: {exc}") from exc

    print("=" * 64)
    print("SHAD + RUBIKA dashboard (standalone)")
    print(f"PROJECT_ROOT = {PROJECT_ROOT}")
    print(f"CONFIG       = {CONFIG_PATH} exists={CONFIG_PATH.is_file()}")
    print(f"DIST         = {DIST_DIR}")
    print(f"URL          = http://{HOST}:{PORT}/")
    print("API          = /api/health  /api/events  /api/points")
    print("=" * 64)
    print("If browser shows HTML-for-API error, you are NOT hitting this process.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
