
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs


# ------------------------------------------------------------
# Paths: this file lives in <project_root>/web-dashboard/
# ------------------------------------------------------------
WEB_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = WEB_DIR.parent
DIST_DIR = WEB_DIR / "dist"
CONFIG_PATH = PROJECT_ROOT / "config" / "collector.json"

HOST = "127.0.0.1"
PORT = 8765
DEFAULT_LIMIT = 100
MAX_LIMIT = 500

# Only ordinary SQLite identifiers are accepted from config.
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DashboardError(Exception):
    """Expected, user-safe dashboard error."""


def load_database_settings() -> tuple[Path, str]:
    if not CONFIG_PATH.is_file():
        raise DashboardError(f"Collector config not found: {CONFIG_PATH}")

    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as file:
            config = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise DashboardError(f"Cannot read collector config: {exc}") from exc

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

    db_path = Path(relative_path)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    return db_path.resolve(), table


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def read_recent_events(limit: int) -> dict:
    db_path, table = load_database_settings()

    if not db_path.is_file():
        raise DashboardError(f"Events database not found: {db_path}")

    # URI mode=ro prevents SQLite from creating a missing database or
    # allowing write operations through this connection.
    db_uri = db_path.as_uri() + "?mode=ro"

    try:
        with sqlite3.connect(
            db_uri,
            uri=True,
            timeout=3.0,
        ) as connection:
            connection.row_factory = sqlite3.Row

            # Additional guard against accidental writes.
            connection.execute("PRAGMA query_only = ON")

            quoted_table = '"' + table.replace('"', '""') + '"'

            # The actual schema is defined in collector/events.py.
            rows = connection.execute(
                f"""
                SELECT
                    id,
                    level,
                    event_type,
                    series_id,
                    message,
                    created_at_utc
                FROM {quoted_table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    except sqlite3.Error as exc:
        raise DashboardError(
            f"Cannot read the events database: {exc}"
        ) from exc

    events = []

    for row in rows:
        level = str(row["level"] or "info").strip().lower()

        if level in ("error", "critical"):
            status = "Critical"
        elif level in ("warn", "warning"):
            status = "Warning"
        else:
            status = "Info"

        event_type = str(row["event_type"] or "event")
        created_at = str(row["created_at_utc"] or "")

        events.append(
            {
                "id": f"EVT-{row['id']}",
                "title": event_type.replace("_", " ").title(),
                "source": str(row["series_id"] or "COLLECTOR"),
                "time": created_at,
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


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST_DIR), **kwargs)

    def log_message(self, format_string: str, *args) -> None:
        # Keep terminal output concise; do not log query contents.
        print(f"[Dashboard] {self.address_string()} - {format_string % args}")

    def send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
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

        if parsed.path == "/api/health":
            try:
                db_path, table = load_database_settings()
                if not db_path.is_file():
                    raise DashboardError(
                        f"Events database not found: {db_path}"
                    )

                self.send_json(
                    200,
                    {
                        "ok": True,
                        "database": db_path.name,
                        "table": table,
                        "time_utc": utc_now(),
                    },
                )
            except DashboardError as exc:
                self.send_json(503, {"ok": False, "error": str(exc)})
            return

        if parsed.path == "/api/events":
            query = parse_qs(parsed.query)
            try:
                requested_limit = int(
                    query.get("limit", [str(DEFAULT_LIMIT)])[0]
                )
            except (ValueError, TypeError):
                self.send_json(
                    400,
                    {"error": "The limit parameter must be an integer."},
                )
                return

            limit = max(1, min(requested_limit, MAX_LIMIT))

            try:
                result = read_recent_events(limit)
                self.send_json(200, result)
            except DashboardError as exc:
                self.send_json(503, {"error": str(exc)})
            return

        # All non-API requests are served from the built React dist folder.
        super().do_GET()


def main() -> None:
    if not DIST_DIR.is_dir():
        raise SystemExit(f"React dist directory not found: {DIST_DIR}")

    if not (DIST_DIR / "index.html").is_file():
        raise SystemExit(f"index.html not found in: {DIST_DIR}")

    try:
        server = ThreadingHTTPServer((HOST, PORT), DashboardHandler)
    except OSError as exc:
        raise SystemExit(
            f"Cannot start dashboard on {HOST}:{PORT}: {exc}"
        ) from exc

    print("=" * 64)
    print("TrafficWatch local dashboard")
    print(f"Project : {PROJECT_ROOT}")
    print(f"Web UI  : {DIST_DIR}")
    print(f"Address : http://{HOST}:{PORT}/")
    print(f"API     : http://{HOST}:{PORT}/api/events")
    print("Mode    : local-only, SQLite read-only")
    print("Press Ctrl+C to stop.")
    print("=" * 64)

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping dashboard...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
