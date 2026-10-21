"""L3 — flag values outside a validated historical quantile band."""
from __future__ import annotations

import math
from typing import Any

from core.detectors.base import DetectionHit


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    p10 = _number(baseline.get("p10"))
    p90 = _number(baseline.get("p90"))
    if not math.isfinite(value):
        return DetectionHit("l3_quantile", "SKIP", 0.0, "invalid_value", {})
    if p10 is None or p90 is None:
        return DetectionHit("l3_quantile", "SKIP", 0.0, "missing_or_invalid_quantiles", {})
    if p10 > p90:
        return DetectionHit("l3_quantile", "SKIP", 0.0, "invalid_quantile_order", {"p10": p10, "p90": p90})

    if value < p10:
        status, score = "LOW", p10 - value
    elif value > p90:
        status, score = "HIGH", value - p90
    else:
        status, score = "OK", 0.0
    return DetectionHit(
        "l3_quantile", status, round(float(score), 4),
        f"value vs p10={p10:.0f} p90={p90:.0f}",
        {"p10": p10, "p90": p90, "value": value},
    )
