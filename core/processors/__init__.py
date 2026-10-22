"""Pluggable Core processors (point-time and cycle-time hooks).

Built-in:
  - baseline detection (via pipeline.process_point)
  - operational monitor (via OpsMonitor)

Future processors (forecast, EWMA, neighbor windows, …) register here without
touching the worker loop structure.
"""

from __future__ import annotations

from core.processors.base import PointProcessor, CycleContext

__all__ = ["PointProcessor", "CycleContext"]
