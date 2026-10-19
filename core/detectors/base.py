
"""Detector contract — pure functions, easy to extend."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Callable


@dataclass
class DetectionHit:
    detector_id: str
    status: str  # OK | HIGH | LOW | SKIP
    score: float
    reason: str
    evidence: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DetectorFn = Callable[[float, dict[str, Any], dict[str, Any]], DetectionHit]


def run_detectors(
    value: float,
    baseline_row: dict[str, Any],
    detector_cfg: dict[str, Any],
    registry: dict[str, DetectorFn],
) -> list[DetectionHit]:
    hits: list[DetectionHit] = []
    for name, fn in registry.items():
        cfg = detector_cfg.get(name) or {}
        if not cfg.get("enabled", True):
            continue
        hits.append(fn(value, baseline_row, cfg))
    return hits
