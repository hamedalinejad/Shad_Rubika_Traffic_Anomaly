"""Plugin registry for baseline detectors.

To add a detector later:
  1. Create core/detectors/my_detector.py with detect(value, baseline, cfg) -> DetectionHit
  2. Register it here (or call register_detector at import time)
  3. Enable under defaults.detectors / series.*.detectors in config/core.json
"""

from __future__ import annotations

from typing import Dict

from core.detectors.base import DetectorFn
from core.detectors import l1_pct, l2_robust_z, l3_quantile, l4_iqr

_REGISTRY: Dict[str, DetectorFn] = {}


def register_detector(detector_id: str, fn: DetectorFn) -> None:
    if not detector_id or not callable(fn):
        raise ValueError("detector_id and callable fn are required")
    _REGISTRY[str(detector_id)] = fn


def get_registry() -> Dict[str, DetectorFn]:
    """Return a shallow copy so callers cannot mutate the global map by accident."""
    if not _REGISTRY:
        _bootstrap()
    return dict(_REGISTRY)


def _bootstrap() -> None:
    register_detector("l1_pct", l1_pct.detect)
    register_detector("l2_robust_z", l2_robust_z.detect)
    register_detector("l3_quantile", l3_quantile.detect)
    register_detector("l4_iqr", l4_iqr.detect)


# Eager register on import
_bootstrap()
