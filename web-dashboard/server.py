
from __future__ import annotations

import json
import csv
import hashlib
import gzip
import hmac
import ipaddress
import os
import re
import sqlite3
import subprocess
import threading
import sys
from datetime import datetime, timezone, timedelta
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

# ------------------------------------------------------------
# Same layout as working commit ac40055:
#   <project_root>/web-dashboard/server.py
#   <project_root>/web-dashboard/dist
#   <project_root>/config/collector.json
# Stdlib only — does not import collector/core modules.
# ------------------------------------------------------------
WEB_DIR = Path(__file__).resolve().parent


def _find_project_root() -> Path:
    """Resolve the real repository root even when the server is launched from dist/."""
    candidates = [*Path(__file__).resolve().parents, Path.cwd(), *Path.cwd().parents]
    seen: set[str] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        if (
            (resolved / "config" / "collector.json").is_file()
            and (resolved / "config" / "core.json").is_file()
            and (resolved / "web-dashboard").is_dir()
            and (resolved / "Other-Data").is_dir()
        ):
            return resolved
    # Preserve the normal <project>/web-dashboard/server.py layout as fallback.
    return WEB_DIR.parent if WEB_DIR.name.casefold() != "dist" else WEB_DIR.parent.parent


PROJECT_ROOT = _find_project_root()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
DIST_DIR = WEB_DIR if WEB_DIR.name.casefold() == "dist" else WEB_DIR / "dist"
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

def _read_process_heartbeat(config: dict, interval_seconds: int) -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "_read_process_heartbeat", config, interval_seconds)

def _collector_status_payload() -> dict:
    from dashboard_api.collector_services import invoke
    return invoke(globals(), "_collector_status_payload")

def _shutdown_project_services() -> dict:
    """Stop only processes whose command line is rooted in this project."""
    if os.name != "nt":
        raise DashboardError("Shutdown is supported only on Windows hosts.")
    root_literal = str(PROJECT_ROOT).replace("'", "''")
    script = r"""
$root = '__PROJECT_ROOT__'.ToLowerInvariant()
$self = __DASHBOARD_PID__
$targets = Get-CimInstance Win32_Process | Where-Object {
  $_.ProcessId -ne $self -and $_.CommandLine -and
  $_.CommandLine.ToLowerInvariant().Contains($root) -and
  $_.CommandLine -match '(?i)run_core\.py|run_collector\.py|run_collector_v4\.py|run_dashboard\.py|run_collector_loop\.bat|run_collector_v4_loop\.bat|run_core\.bat|history_collector|baseline_worker\.py'
}
$ids = @($targets | ForEach-Object { [int]$_.ProcessId })
foreach ($id in $ids) { & taskkill.exe /PID $id /T 2>$null | Out-Null }
Start-Sleep -Seconds 2
foreach ($id in $ids) {
  if (Get-Process -Id $id -ErrorAction SilentlyContinue) {
    & taskkill.exe /PID $id /T /F 2>$null | Out-Null
  }
}
@{ stopped_process_ids = $ids } | ConvertTo-Json -Compress
"""
    script = script.replace("__PROJECT_ROOT__", root_literal).replace("__DASHBOARD_PID__", str(os.getpid()))
    encoded = __import__("base64").b64encode(script.encode("utf-16le")).decode("ascii")
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, text=True, timeout=25, check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "PowerShell process query failed").strip()
        raise DashboardError(detail[:500])
    try:
        result = json.loads(completed.stdout.strip() or "{}")
    except json.JSONDecodeError as exc:
        raise DashboardError("Could not verify the shutdown process list.") from exc

    def stop_dashboard() -> None:
        import time
        time.sleep(1.0)
        active_server = globals().get("_HTTP_SERVER")
        if active_server is not None:
            active_server.shutdown()

    threading.Thread(target=stop_dashboard, name="trafficwatch-shutdown", daemon=True).start()
    return {"ok": True, "stopping": True, "stopped_process_ids": result.get("stopped_process_ids", [])}


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST_DIR), **kwargs)

    def translate_path(self, path: str) -> str:
        # Packaged source dashboards are API-only assets, never public static files.
        requested = unquote(urlparse(path).path).strip("/")
        if requested == "_server-assets" or requested.startswith("_server-assets/"):
            return str(DIST_DIR / "__blocked_server_asset__")
        return super().translate_path(path)

    def log_message(self, format_string: str, *args) -> None:
        print(f"[Dashboard] {self.address_string()} - {format_string % args}")

    def end_headers(self) -> None:
        # Apply browser security headers to API responses and static assets alike.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if urlparse(self.path).path.startswith("/v4/") else "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        path = urlparse(self.path).path
        if path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        elif path.startswith("/assets/"):
            # Vite asset filenames are content-hashed and safe to cache long-term.
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        elif path == "/" or path.endswith(".html"):
            self.send_header("Cache-Control", "no-cache")
        else:
            self.send_header("Cache-Control", "public, max-age=300")
        super().end_headers()

    def send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        accepts_gzip = "gzip" in str(self.headers.get("Accept-Encoding") or "").casefold()
        compressed_response = False
        if accepts_gzip and len(body) >= 2048:
            compressed = gzip.compress(body, compresslevel=4)
            if len(compressed) < len(body):
                body = compressed
                compressed_response = True
        self.send_response(status_code)
        if compressed_response:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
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
        if path == "/api/system/shutdown":
            try:
                result = _shutdown_project_services()
                self.send_json(202, result)
            except (DashboardError, subprocess.SubprocessError, OSError) as exc:
                self.send_json(503, {"ok": False, "error": str(exc)})
            return
        from dashboard_api.core import handle_core_post
        if handle_core_post(self, path, parsed, globals()):
            return
        from dashboard_api.collector import handle_collector_post
        if handle_collector_post(self, path, parsed, globals()):
            return
        from dashboard_api.history import handle_history_post
        if handle_history_post(self, path, parsed, globals()):
            return
        from dashboard_api.history_management import handle_history_management_post
        if handle_history_management_post(self, path, parsed):
            return
        from dashboard_api.baseline_builder import handle_baseline_builder_post
        if handle_baseline_builder_post(self, path, parsed, globals()):
            return
        self.send_json(404, {"error": "Not found", "path": path})

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not self._authorize_api_request(path):
            return
        if path in {"/api/v4/status", "/api/v4/monitor"}:
            try:
                from dashboard_api.v4 import response
                self.send_json(200, response(path, parsed.query, self.server.v4_pipelines))
            except (ValueError, KeyError, OverflowError):
                self.send_json(400, {"error": "Invalid parameters"})
            except Exception:
                self.send_json(503, {"error": "V4 unavailable"})
            return
        from dashboard_api.core import handle_core_get
        from dashboard_api.collector import handle_collector_get
        from dashboard_api.history import handle_history_get
        from dashboard_api.history_management import handle_history_management_get
        from dashboard_api.baseline_builder import handle_baseline_builder_get
        services = globals()
        if handle_core_get(self, path, parsed, services):
            return
        if handle_collector_get(self, path, parsed, services):
            return
        if handle_history_get(self, path, parsed, services):
            return
        if handle_history_management_get(self, path, parsed):
            return
        if handle_baseline_builder_get(self, path, parsed, services):
            return
        if path.startswith("/api/"):
            self.send_json(404, {
                "error": f"Unknown API endpoint: {path}",
                "available": [
                    "/api/health", "/api/series", "/api/points", "/api/collector/config", "/api/source-dashboard", "/api/source-dashboard-overview", "/api/dcn/dashboard", "/api/mci-wan/dashboard", "/api/core/monitor-status", "/api/core/evaluations", "/api/core/baselines", "/api/core/rules-config", "/api/history/info", "/api/history/status", "/api/history/collections", "/api/history/start", "/api/history/stop", "/api/baselines/builder/info", "/api/baselines/builder/status", "/api/baselines/builder/runs", "/api/baselines/builder/start", "/api/baselines/builder/stop", "/api/baselines/builder/shadow-curves",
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
    print(f"API     : http://{HOST}:{PORT}/api/collector/status")
    print(f"API     : http://{HOST}:{PORT}/api/series")
    print(f"API     : http://{HOST}:{PORT}/api/core/evaluations")
    print(f"API     : http://{HOST}:{PORT}/api/core/baselines")
    print(f"API     : http://{HOST}:{PORT}/api/core/rules-config")
    print("=" * 64)
    print("Press Ctrl+C to stop.")
    from dashboard_api.v4 import Pipeline, load_registry, rebuild
    server.v4_pipelines = [Pipeline(g) for g in load_registry()["graphs"]]
    v4_stop = threading.Event()
    v4_worker = threading.Thread(target=rebuild, args=(server.v4_pipelines, v4_stop), daemon=True)
    v4_worker.start()
    analysis_monitor = None
    try:
        # The monitor writes one compact, process-safe JSONL file. Its historical
        # seed runs in a daemon thread and never delays dashboard availability.
        try:
            from src.analysis_log import start_analysis_monitor
            analysis_monitor = start_analysis_monitor(PROJECT_ROOT, interval_seconds=300, history_days=84)
            print(f"Analysis log: {PROJECT_ROOT / 'data' / 'logs' / 'model_analysis.jsonl'}")
        except Exception as exc:
            print(f"WARNING: analysis logging could not start: {type(exc).__name__}: {exc}")
        globals()["_HTTP_SERVER"] = server
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
    finally:
        v4_stop.set()
        v4_worker.join(timeout=5)
        if analysis_monitor is not None:
            try:
                analysis_monitor.stop()
            except Exception:
                pass
        server.server_close()


if __name__ == "__main__":
    main()
