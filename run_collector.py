# -*- coding: utf-8 -*-
"""Run collector from project root. Usage: python run_collector.py [once|loop|ping|...]"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.__main__ import main

if __name__ == "__main__":
    main()
