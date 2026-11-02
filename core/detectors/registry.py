"""Plugin registry for baseline detectors (product scope: optional L1 only)."""

from __future__ import annotations

from typing import Dict

from core.detectors.base import DetectorFn

_REGISTRY: Dict[str, DetectorFn] = {}


def register_detector(detector_id: str, fn: DetectorFn) -> None:
    if not detector_id or not callable(fn):
        raise ValueError("detector_id and callable fn are required")
    _REGISTRY[str(detector_id)] = fn


def get_registry() -> Dict[str, DetectorFn]:
    if not _REGISTRY:
        _bootstrap()
    return dict(_REGISTRY)


def _bootstrap() -> None:
    # Canonical evaluation uses core.rules.canonical — detector plugins optional.
    try:
        from core.detectors import l1_pct
        register_detector("l1_pct", l1_pct.detect)
    except Exception:
        pass


_bootstrap()
