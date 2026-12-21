#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Portable Core entrypoint for NOC servers (no global Python install required).

Usage (from project root):
  bin\\python\\python.exe run_core.py
  bin\\python\\python.exe run_core.py loop
  bin\\python\\python.exe run_core.py once
  bin\\python\\python.exe run_core.py status
  bin\\python\\python.exe run_core.py alerts
  bin\\python\\python.exe run_core.py health
  bin\\python\\python.exe run_core.py profiles
  bin\\python\\python.exe run_core.py feedback --stats
  bin\\python\\python.exe run_core.py snapshot --tag gold
  bin\\python\\python.exe run_core.py regress --tag gold
  bin\\python\\python.exe run_core.py apply-profiles --dry-run
  bin\\python\\python.exe run_core.py tune-feedback --dry-run

Default command when none is given: status
"""

from __future__ import annotations

import atexit
import faulthandler
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _record_lifecycle(message: str) -> None:
    """Persist Core process lifecycle markers under the unified log directory."""
    try:
        log_path = ROOT / "data" / "logs" / "core.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            handle.write(f"{timestamp} | INFO    | core.process | {message} pid={os.getpid()}\n")
            handle.flush()
        try:
            from src.analysis_log import write_event
            event = "core_process_start" if message == "process_start" else "core_process_exit"
            write_event(ROOT, event, "core", {"pid": os.getpid(), "lifecycle": message})
        except Exception:
            pass
    except OSError:
        pass

HELP = """
SHAD / RUBIKA TRAFFIC ANOMALY — Core
────────────────────────────────────────────────────────────
  loop       Continuous Core processing loop
  once       Process one Bus batch
  status     Current Core / Bus / Evaluation status
  health     Compact health snapshot
  failures   Show retrying / recovered / quarantined points

Examples:
  python run_core.py loop
  python run_core.py once
  python run_core.py status
────────────────────────────────────────────────────────────
"""


def _boot() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if callable(reconfigure):
            try:
                reconfigure(errors='backslashreplace')
            except (OSError, ValueError):
                pass
    argv = list(sys.argv[1:])
    if argv and argv[0] in ("-h", "--help", "help"):
        print(HELP.strip())
        return 0
    # Default to status when no subcommand (safer than accidental loop)
    if not argv:
        sys.argv.append("status")

    try:
        from core.runner import main as runner_main
    except ModuleNotFoundError as exc:
        # Fall back only when the runner module itself is absent. An import
        # failure raised inside runner_main() is a real runtime error and
        # must not silently switch the application to the legacy entrypoint.
        if exc.name != "core.runner":
            raise
        from core.main import main as package_main
        return int(package_main() or 0)

    return int(runner_main() or 0)


if __name__ == "__main__":
    _record_lifecycle("process_start")
    atexit.register(_record_lifecycle, "process_exit")
    _fault_handle = None
    try:
        fault_path = ROOT / "data" / "logs" / "core-faulthandler.log"
        fault_path.parent.mkdir(parents=True, exist_ok=True)
        _fault_handle = fault_path.open("a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_fault_handle, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        _fault_handle = None
    try:
        raise SystemExit(_boot())
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        if exit_code not in (0, 2, 73, 130):
            try:
                crash_path = ROOT / "data" / "logs" / "core-crash.log"
                crash_path.parent.mkdir(parents=True, exist_ok=True)
                with crash_path.open("a", encoding="utf-8") as handle:
                    handle.write(f"SystemExit with code {exit_code} at {datetime.now(timezone.utc).isoformat()} UTC\n")
                    handle.flush()
            except OSError:
                pass
        raise
    except Exception as exc:
        try:
            crash_path = ROOT / "data" / "logs" / "core-crash.log"
            crash_path.parent.mkdir(parents=True, exist_ok=True)
            with crash_path.open("a", encoding="utf-8") as handle:
                handle.write("\n" + "=" * 78 + "\n")
                handle.write(datetime.now(timezone.utc).isoformat(timespec="seconds") + " UTC\n")
                traceback.print_exception(type(exc), exc, exc.__traceback__, file=handle)
                handle.flush()
        except OSError:
            pass
        print(f"[FATAL] Core process failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc()
        raise SystemExit(1)
