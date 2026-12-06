#!/usr/bin/env python
"""Portable Formula V4 collector entry point for bundled/isolated Python runtimes."""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from collector_v4.collector import main


if __name__ == "__main__":
    raise SystemExit(main())
