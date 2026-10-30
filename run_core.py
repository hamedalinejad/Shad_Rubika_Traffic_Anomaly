#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Portable entry: bin\\python\\python.exe run_core.py once|loop|status|alerts"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _boot() -> int:
    try:
        # Preferred path (current repo layout)
        from core.runner import main as runner_main
        runner_main()
        return 0
    except ImportError:
        # Compatibility with launchers that expect core.main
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
