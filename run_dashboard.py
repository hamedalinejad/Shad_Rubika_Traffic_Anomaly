# -*- coding: utf-8 -*-
"""Start the TrafficWatch web dashboard (stdlib server + built React dist).

Usage (project root):
  bin\\python\\python.exe run_dashboard.py
  bin\\python\\python.exe run_dashboard.py --port 8766
  bin\\python\\python.exe run_dashboard.py 8766
  bin\\python\\python.exe run_dashboard.py --host 0.0.0.0 --port 8766 --auto-port

Environment (optional):
  DASHBOARD_HOST   default 127.0.0.1
  DASHBOARD_PORT   default 8765
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WEB = ROOT / "web-dashboard"
DIST = WEB / "dist"


def _can_bind(host: str, port: int) -> bool:
    """Return True if we can bind the port (more reliable than connect_ex on Windows)."""
    bind_host = host if host not in ("",) else "0.0.0.0"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            # Required on Windows so a TIME_WAIT from a previous run does not block forever.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, int(port)))
            return True
    except OSError:
        return False


def _find_free_port(host: str, start: int, tries: int = 30) -> int | None:
    for port in range(int(start), int(start) + int(tries)):
        if _can_bind(host, port):
            return port
    return None


def _collector_v4_startup_readiness() -> tuple[bool, list[str]]:
    """Check the paired preferred context and policy-derived minimum used by Baseline Studio."""
    baseline_path = ROOT / "config" / "baseline.json"
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
        if not isinstance(baseline, dict):
            raise ValueError("Baseline policy must be a JSON object.")
        formula = ((baseline.get("algorithm") or {}).get("formula_v3") or {})
        from collector_v4.baseline_source import (
            load_v4_registry,
            read_paired_model_window_health,
            formula_v4_minimum_history_days,
            formula_v4_minimum_source_coverage_ratio,
            _initial_backfill_not_ready_message,
        )

        minimum_days = formula_v4_minimum_history_days(formula)
        target_days = max(minimum_days, int(formula.get("history_context_days") or 100))
        minimum_coverage = formula_v4_minimum_source_coverage_ratio(formula)
        if target_days < minimum_days:
            return False, ["Formula V4 history target is below the derived minimum."]

        registry = load_v4_registry(ROOT)
        required = ("SHAD_RUBIKA_TRAFFIC", "SHAD_RUBIKA_SESSIONS")
        graphs = {series_id: registry[series_id] for series_id in required if series_id in registry}
        missing = [series_id for series_id in required if series_id not in graphs]
        if missing:
            return False, ["Collector V4 Registry is missing required graph(s): " + ", ".join(missing)]

        readiness, _lower_ms, _upper_ms, effective_days = read_paired_model_window_health(
            graphs,
            project_root=ROOT,
            target_days=target_days,
            minimum_days=minimum_days,
            minimum_coverage_ratio=minimum_coverage,
        )
        reasons = [
            _initial_backfill_not_ready_message(series_id, health)
            for series_id, health in readiness.items()
            if health.get("ready") is not True
        ]
        if not reasons:
            print(
                f"BACKGROUND READINESS: paired Formula V4 source window ready "
                f"({effective_days} days; target {target_days}; minimum {minimum_days}; "
                f"coverage >= {minimum_coverage:.2%}).",
                flush=True,
            )
        return not reasons, reasons
    except Exception as exc:
        return False, [f"Collector V4 startup readiness could not be verified: {type(exc).__name__}: {exc}"]


def _start_background_formula_v4_preparation() -> None:
    """Prepare visual checkpoints after the server is online, never gate HTTP startup."""
    def worker() -> None:
        last_reason_signature: tuple[str, ...] | None = None
        while True:
            try:
                ready, reasons = _collector_v4_startup_readiness()
            except Exception as exc:
                ready = False
                reasons = [f"startup readiness check failed: {type(exc).__name__}: {exc}"]
            if not ready:
                signature = tuple(str(item) for item in reasons)
                if signature != last_reason_signature:
                    print(
                        "BACKGROUND WAIT: dashboard is online; Formula V4 historical "
                        "preparation is waiting for Collector readiness.",
                        flush=True,
                    )
                    for reason in reasons:
                        print("  - " + str(reason), flush=True)
                    last_reason_signature = signature
                time.sleep(10)
                continue

            print(
                "BACKGROUND START: Collector history is ready; preparing both Formula V4 "
                "visual checkpoints without blocking the dashboard.",
                flush=True,
            )
            max_attempts = 3
            result: dict = {"status": "FAILED", "series": {}}
            for attempt in range(1, max_attempts + 1):
                try:
                    from src.baseline_worker import _prepare_formula_v4_live_checkpoints
                    result = _prepare_formula_v4_live_checkpoints()
                except Exception as exc:
                    result = {
                        "status": "FAILED",
                        "error": f"{type(exc).__name__}: {exc}",
                        "series": {},
                    }
                if not isinstance(result, dict):
                    result = {
                        "status": "FAILED",
                        "error": "visual Baseline preparation returned an invalid result payload",
                        "series": {},
                    }
                if not isinstance(result.get("series"), dict):
                    result["series"] = {}
                    if str(result.get("status") or "").upper() == "PREPARED_FOR_VISUALS":
                        result["status"] = "FAILED"
                        result["error"] = "visual Baseline preparation returned an invalid series payload"
                else:
                    invalid_series_payload = any(
                        not isinstance(item, dict) for item in result["series"].values()
                    )
                    result["series"] = {
                        str(series_id): item if isinstance(item, dict) else {
                            "status": "UNKNOWN", "reason": "invalid per-series result payload"
                        }
                        for series_id, item in result["series"].items()
                    }
                    if invalid_series_payload:
                        result["status"] = "FAILED"
                        result["error"] = "visual Baseline preparation returned an invalid per-series payload"
                if str(result.get("status") or "").upper() == "PREPARED_FOR_VISUALS":
                    break
                print(
                    f"BACKGROUND RETRY: visual Baseline prewarm attempt {attempt}/{max_attempts} "
                    f"did not complete.",
                    flush=True,
                )
                if result.get("error"):
                    print("  - " + str(result["error"]), flush=True)
                if attempt < max_attempts:
                    time.sleep(10 * attempt)

            if str(result.get("status") or "").upper() == "PREPARED_FOR_VISUALS":
                print(
                    "BACKGROUND READY: both Traffic and Sessions visual Baselines "
                    "and Checkpoints are prepared.",
                    flush=True,
                )
                for series_id, item in (result.get("series") or {}).items():
                    print(
                        f"  - {series_id}: {item.get('visual_points', 0)}/"
                        f"{item.get('requested_points', 0)} visual points; "
                        f"Checkpoint={bool(item.get('checkpoint_persisted'))}; "
                        f"Cache={bool(item.get('cache_persisted'))}",
                        flush=True,
                    )
            else:
                print(
                    "BACKGROUND WARNING: dashboard remains online, but visual "
                    "Baseline prewarm did not complete after bounded retries.",
                    flush=True,
                )
                if result.get("error"):
                    print("  - " + str(result["error"]), flush=True)
                for series_id, item in (result.get("series") or {}).items():
                    if item.get("status") != "VISUAL_READY":
                        print(
                            f"  - {series_id}: {item.get('status') or 'UNKNOWN'} · "
                            f"{item.get('reason') or 'visual Baseline is incomplete'}",
                            flush=True,
                        )
            return

    thread = threading.Thread(
        target=worker,
        name="formula-v4-visual-preparation",
        daemon=True,
    )
    thread.start()


def main() -> None:
    env_host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    try:
        env_port = int(os.environ.get("DASHBOARD_PORT", "8765"))
    except ValueError:
        env_port = 8765

    parser = argparse.ArgumentParser(
        description="Start SHAD/RUBIKA web dashboard",
        epilog="Example: bin\\python\\python.exe run_dashboard.py --port 8766 --auto-port",
    )
    parser.add_argument(
        "--host",
        default=env_host,
        help="Bind address (127.0.0.1 = local only; 0.0.0.0 = all interfaces)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="TCP port (default from DASHBOARD_PORT or 8765)",
    )
    parser.add_argument(
        "port_positional",
        nargs="?",
        type=int,
        default=None,
        help="Optional port as positional arg, e.g. run_dashboard.py 8766",
    )
    parser.add_argument(
        "--auto-port",
        action="store_true",
        help="If requested port is busy, automatically try the next free ports",
    )
    args = parser.parse_args()

    requested_port = args.port if args.port is not None else args.port_positional
    if requested_port is None:
        requested_port = env_port
    host = str(args.host)
    port = int(requested_port)
    if not 1 <= port <= 65535:
        print(f"ERROR: Invalid TCP port {port}; expected a value between 1 and 65535.")
        raise SystemExit(2)

    print(f"Requested bind: host={host}  port={port}")
    if os.environ.get("DASHBOARD_PORT"):
        print(f"  (DASHBOARD_PORT env is set to {os.environ.get('DASHBOARD_PORT')})")

    if not DIST.is_dir() or not (DIST / "index.html").is_file():
        print("ERROR: React build not found.")
        print(f"  Expected: {DIST / 'index.html'}")
        print("  Build once on a machine with Node, then copy dist/ to the server:")
        print("    cd web-dashboard")
        print("    npm run build")
        raise SystemExit(2)

    # The dashboard is an operator's visibility surface and must remain
    # reachable while historical recovery is running. Baseline/Calibration
    # readiness stays fail-closed inside the model pipeline; only the HTTP
    # listener is decoupled from that long-running work.
    if not _can_bind(host, port):
        if args.auto_port:
            free = _find_free_port(host, port + 1)
            if free is None:
                print(f"ERROR: Port {port} busy and no free port found in the next 30 ports.")
                raise SystemExit(3)
            print(f"WARN: Port {port} is busy — switching to free port {free}")
            port = free
        else:
            print(f"ERROR: Cannot bind {host}:{port} (already in use or not permitted).")
            print("  Another process is using this port, OR Windows denied the bind.")
            print("  Try exactly:")
            print(f"    bin\\python\\python.exe run_dashboard.py --host {host} --port {port + 1}")
            print("  Or auto-pick a free port:")
            print(f"    bin\\python\\python.exe run_dashboard.py --host {host} --port {port} --auto-port")
            print("  To see who holds 8765 on Windows:")
            print("    netstat -ano | findstr :8765")
            raise SystemExit(3)

    os.environ["DASHBOARD_HOST"] = host
    os.environ["DASHBOARD_PORT"] = str(port)

    server_py = WEB / "server.py"
    if not server_py.is_file():
        alt = DIST / "server.py"
        if alt.is_file():
            server_py = alt
        else:
            print(f"ERROR: server.py not found at {WEB / 'server.py'}")
            raise SystemExit(2)

    print("=" * 64)
    print("TrafficWatch dashboard launcher")
    print(f"  Project : {ROOT}")
    print(f"  Dist    : {DIST}")
    print(f"  Server  : {server_py}")
    print(f"  URL     : http://{host}:{port}/")
    if host == "127.0.0.1":
        print("  Note    : localhost only. For remote access use --host 0.0.0.0")
    print("=" * 64)
    print(
        "Dashboard HTTP startup is independent of Collector V4 history readiness. "
        "Baseline validation and visual Checkpoint preparation run in the background; "
        "an incomplete Baseline is never presented as READY.",
        flush=True,
    )
    telemetry = None
    try:
        from core.model_analysis_telemetry import get_model_analysis_telemetry
        telemetry = get_model_analysis_telemetry(ROOT)
        telemetry.record_session_event(
            "dashboard_start",
            host=host,
            port=port,
            dist_exists=DIST.is_dir(),
            formula_v4_startup_readiness="background_check",
        )
        try:
            baseline_cfg = json.loads((ROOT / "config" / "baseline.json").read_text(encoding="utf-8-sig"))
            formula_cfg = ((baseline_cfg.get("algorithm") or {}).get("formula_v3") or {})
            from collector_v4.baseline_source import formula_v4_model_config_sha256
            if isinstance(formula_cfg, dict):
                config_sha = formula_v4_model_config_sha256(formula_cfg)
                for series_id in ("SHAD_RUBIKA_SESSIONS", "SHAD_RUBIKA_TRAFFIC"):
                    telemetry.record_config(series_id, formula_cfg, config_sha)
        except Exception as config_exc:
            telemetry.record_event(
                "startup_formula_config_capture_error",
                error_type=type(config_exc).__name__,
                error=str(config_exc)[:1000],
            )
    except Exception:
        telemetry = None

    _start_background_formula_v4_preparation()

    import runpy

    # Keep launcher args out of server.py argv.
    sys.argv = [str(server_py)]
    os.chdir(ROOT)
    try:
        runpy.run_path(str(server_py), run_name="__main__")
    finally:
        if telemetry is not None:
            try:
                telemetry.record_session_event("dashboard_stop", host=host, port=port)
                telemetry.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
