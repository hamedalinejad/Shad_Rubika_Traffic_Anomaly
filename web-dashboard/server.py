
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
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore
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
IRAN = ZoneInfo("Asia/Tehran")
CONFIG_PATH = PROJECT_ROOT / "config" / "collector.json"
CORE_CONFIG_PATH = PROJECT_ROOT / "config" / "core.json"

# Keep the route package importable for both script and importlib-based execution.
if str(WEB_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_DIR))

from dashboard_api.security import is_loopback_host as _is_loopback_host
from dashboard_api.security import validate_remote_security as _validate_remote_security
from dashboard_api.validation import IDENTIFIER_RE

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
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "load_events_settings")

def load_points_settings() -> tuple[Path, str]:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "load_points_settings")

def check_store_health(db_path: Path, table: str) -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "check_store_health", db_path, table)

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
    from dashboard_api.core_services import invoke
    return invoke(globals(), "read_core_config_api")

def save_core_config_api(payload: dict) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "save_core_config_api", payload)

def core_store_paths() -> tuple[Path, Path]:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "core_store_paths")

def read_core_detections(limit: int) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "read_core_detections", limit)

def read_core_alerts(limit: int, open_only: bool = False) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "read_core_alerts", limit, open_only)

def _number_or_none(value):
    from dashboard_api.core_services import invoke
    return invoke(globals(), "_number_or_none", value)

def _int_or_default(value, default=0):
    from dashboard_api.core_services import invoke
    return invoke(globals(), "_int_or_default", value, default)

def _load_baseline_csv():
    from dashboard_api.core_services import invoke
    return invoke(globals(), "_load_baseline_csv")

def _parse_json_object(value: object) -> dict:
    from dashboard_api.core_services import invoke
    return invoke(globals(), "_parse_json_object", value)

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
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "_read_process_heartbeat", config, interval_seconds)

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
    try:
        _validate_remote_security(HOST, API_TOKEN, ALLOWED_ORIGINS)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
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
