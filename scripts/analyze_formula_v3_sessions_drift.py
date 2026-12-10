#!/usr/bin/env python3
"""Compatibility entry point for the Formula V4 Sessions profile replay.

The implementation lives in replay_formula_v4.py so Traffic and Sessions use
one identical candidate-selection and holdout policy.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from replay_formula_v4 import main


if __name__ == "__main__":
    if "--series-id" not in sys.argv:
        sys.argv.extend(["--series-id", "SHAD_RUBIKA_SESSIONS"])
    main()
