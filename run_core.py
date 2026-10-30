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

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


HELP = """
SHAD + RUBIKA  |  Core worker
────────────────────────────────────────────────────────────
  loop              Continuous detection loop (production)
  once              Single poll cycle
  status            Snapshot of open alerts + bus
  alerts            Open alerts panel
  history           Alert transition history
  failures          Retry / recovered / quarantined bus-point history
  health            Stores / flags / feedback precision
  profiles          Build series behaviour profiles
  apply-profiles    Apply suggested thresholds (--dry-run|--write)
  feedback          Label alerts TP/FP/expected  | --list | --stats
  tune-feedback     Suggest threshold changes from FP rate
  replay            Dry-run last N bus points
  snapshot          Save regression gold snapshot
  regress           Diff current detectors vs gold snapshot

Portable start:
  bin\\python\\python.exe run_core.py loop
  run_core.cmd loop
────────────────────────────────────────────────────────────
"""


def _boot() -> int:
    argv = list(sys.argv[1:])
    if argv and argv[0] in ("-h", "--help", "help"):
        print(HELP.strip())
        return 0
    # Default to status when no subcommand (safer than accidental loop)
    if not argv:
        sys.argv.append("status")

    try:
        from core.runner import main as runner_main
        runner_main()
        return 0
    except ImportError:
        from core.main import main as package_main
        return int(package_main() or 0)


if __name__ == "__main__":
    try:
        raise SystemExit(_boot())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"[FATAL] Core bootstrap failed: {exc}", file=sys.stderr)
        traceback.print_exc()
        raise SystemExit(1)
