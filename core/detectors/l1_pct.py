
"""L1 — percent deviation from baseline median."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    median = float(baseline.get("median") or 0)
    high = float(cfg.get("high_pct", 15.0))
    low = float(cfg.get("low_pct", -20.0))
    if median == 0:
        return DetectionHit("l1_pct", "SKIP", 0.0, "median_zero", {"median": median})
    dev = (value - median) / median * 100.0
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
