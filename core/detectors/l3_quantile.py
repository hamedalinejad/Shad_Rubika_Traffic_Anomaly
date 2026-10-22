"""L3 — outside p10–p90 band, with baseline integrity checks."""

from __future__ import annotations

import math
from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    try:
        observed = float(value)
        p10_raw = baseline.get("p10")
        p90_raw = baseline.get("p90")
        if p10_raw is None or p90_raw is None:
            return DetectionHit("l3_quantile", "SKIP", 0.0, "missing_quantiles", {})
        p10 = float(p10_raw)
        p90 = float(p90_raw)
    except (TypeError, ValueError, OverflowError):
        return DetectionHit("l3_quantile", "SKIP", 0.0, "invalid_numeric_input", {})

    if not all(math.isfinite(x) for x in (observed, p10, p90)):
        return DetectionHit("l3_quantile", "SKIP", 0.0, "non_finite_numeric_input", {})
    if p10 > p90:
        return DetectionHit(
            "l3_quantile", "SKIP", 0.0, "invalid_quantile_range",
            {"p10": p10, "p90": p90},
        )

    if observed < p10:
        status = "LOW"
        score = p10 - observed
    elif observed > p90:
        status = "HIGH"
        score = observed - p90
    else:
        status = "OK"
        score = 0.0
    return DetectionHit(
        "l3_quantile",
        status,
        round(float(score), 4),
        f"value vs p10={p10:.0f} p90={p90:.0f}",
        {"p10": p10, "p90": p90, "value": observed},
    )
