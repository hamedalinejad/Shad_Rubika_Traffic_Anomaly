"""Resolve portable Python under bin/python if present."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def portable_python() -> Path:
    candidates = [
        ROOT / "bin" / "python" / "python.exe",
        ROOT / "bin" / "python" / "python",
        ROOT / "bin" / "Python" / "python.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    return Path(sys.executable)


def ensure_project_on_path() -> Path:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    return ROOT
