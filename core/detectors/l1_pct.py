"""L1 — percentage deviation from a valid positive baseline median."""
from __future__ import annotations

import math
from typing import Any

from core.detectors.base import DetectionHit


def _number(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    median = _number(baseline.get("median"), float("nan"))
    high = _number(cfg.get("high_pct", 15.0), 15.0)
    low = _number(cfg.get("low_pct", -20.0), -20.0)
    if not math.isfinite(value):
        return DetectionHit("l1_pct", "SKIP", 0.0, "invalid_value", {"value": value})
    if not math.isfinite(median) or median <= 0:
        return DetectionHit(
            "l1_pct", "SKIP", 0.0, "invalid_or_zero_median",
            {"median": median if math.isfinite(median) else None},
        )
    if high < 0 or low > 0:
        return DetectionHit(
            "l1_pct", "SKIP", 0.0, "invalid_threshold_direction",
            {"high_pct": high, "low_pct": low},
        )
    dev = (value - median) / abs(median) * 100.0
    if dev >= high:
        status = "HIGH"
    elif dev <= low:
        status = "LOW"
    else:
        status = "OK"
    return DetectionHit(
        "l1_pct", status, round(dev, 4),
        f"dev_pct={dev:.2f} high={high} low={low}",
        {"dev_pct": dev, "median": median, "high_pct": high, "low_pct": low},
    )
