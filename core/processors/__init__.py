"""Optional processor hooks (extension point).

Product path uses core.pipeline.process_point + canonical rules only.
"""

from __future__ import annotations

from core.processors.base import PointProcessor, CycleContext

__all__ = ["PointProcessor", "CycleContext"]
