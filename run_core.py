
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Portable entry: bin\\python\\python.exe run_core.py once|loop|status|alerts"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.runner import main

if __name__ == "__main__":
    main()
