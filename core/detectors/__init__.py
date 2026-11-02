"""RETIRED — not part of the product evaluation path.

The canonical runtime evaluates only three rules:
  - live.value_threshold
  - live.change_pct_from_previous
  - baseline.median_deviation

See core/rules/canonical.py and core/pipeline.py.
This package is retained only for historical reference and must not be
wired back into Collector, Core worker, or Dashboard.
"""

from core.detectors.registry import get_registry, register_detector

__all__ = ["get_registry", "register_detector"]
