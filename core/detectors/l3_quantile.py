
"""L3 — outside p10–p90 band."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    p10 = baseline.get("p10")
    p90 = baseline.get("p90")
    if p10 is None or p90 is None:
        return DetectionHit("l3_quantile", "SKIP", 0.0, "missing_quantiles", {})
    p10 = float(p10)
    p90 = float(p90)
    if value < p10:
        status = "LOW"
        score = p10 - value
    elif value > p90:
        status = "HIGH"
        score = value - p90
    else:
        status = "OK"
        score = 0.0
    return DetectionHit(
        "l3_quantile",
        status,
        round(float(score), 4),
        f"value vs p10={p10:.0f} p90={p90:.0f}",
        {"p10": p10, "p90": p90, "value": value},
    )
