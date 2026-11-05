"""L1 — percent deviation from baseline median, guarded against invalid data."""

from __future__ import annotations

import math
from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    try:
        observed = float(value)
        median = float(baseline["median"])
        high = float(cfg.get("high_pct", 15.0))
        low = float(cfg.get("low_pct", -20.0))
    except (KeyError, TypeError, ValueError, OverflowError):
        return DetectionHit("l1_pct", "SKIP", 0.0, "invalid_numeric_input", {})

    if not all(math.isfinite(x) for x in (observed, median, high, low)):
        return DetectionHit(
            "l1_pct", "SKIP", 0.0, "non_finite_numeric_input",
            {
                "value": observed if math.isfinite(observed) else None,
                "median": median if math.isfinite(median) else None,
            },
        )
    if median == 0.0:
        return DetectionHit("l1_pct", "SKIP", 0.0, "median_zero", {"median": median})
    if high < 0 or low > 0:
        return DetectionHit(
            "l1_pct", "SKIP", 0.0, "invalid_threshold_config",
            {"high_pct": high, "low_pct": low},
        )

    # abs(median) preserves the direction of deviation for negative-valued metrics.
    dev = (observed / abs(median) - median / abs(median)) * 100.0
    if not math.isfinite(dev):
        return DetectionHit(
            "l1_pct", "SKIP", 0.0, "percentage_overflow",
            {"value": observed, "median": median},
        )
    if dev >= high:
        status = "HIGH"
    elif dev <= low:
        status = "LOW"
    else:
        status = "OK"
    return DetectionHit(
        "l1_pct",
        status,
        round(dev, 4),
        f"dev_pct={dev:.2f} high={high} low={low}",
        {"dev_pct": dev, "median": median, "high_pct": high, "low_pct": low},
    )
