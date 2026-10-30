"""L4 — IQR fence vs baseline (optional, off by default)."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    median = baseline.get("median")
    iqr = baseline.get("iqr")
    p25 = baseline.get("p25")
    p75 = baseline.get("p75")
    k = float(cfg.get("k", 1.5))

    if iqr is None and p25 is not None and p75 is not None:
        try:
            iqr = float(p75) - float(p25)
        except (TypeError, ValueError):
            iqr = None
    if median is None or iqr is None:
        return DetectionHit("l4_iqr", "SKIP", 0.0, "missing_iqr_or_median", {})
    med_f = float(median)
    iqr_f = float(iqr)
    if iqr_f <= 0:
        return DetectionHit("l4_iqr", "SKIP", 0.0, "iqr_non_positive", {"iqr": iqr_f})

    lower = med_f - k * iqr_f
    upper = med_f + k * iqr_f
    # Prefer Tukey hinges when present
    if p25 is not None and p75 is not None:
        try:
            lower = float(p25) - k * iqr_f
            upper = float(p75) + k * iqr_f
        except (TypeError, ValueError):
            pass

    if value < lower:
        status = "LOW"
        score = lower - value
    elif value > upper:
        status = "HIGH"
        score = value - upper
    else:
        status = "OK"
        score = 0.0
    return DetectionHit(
        "l4_iqr",
        status,
        round(float(score), 4),
        f"fence=[{lower:.0f},{upper:.0f}] k={k}",
        {
            "median": med_f,
            "iqr": iqr_f,
            "k": k,
            "lower": lower,
            "upper": upper,
            "p25": p25,
            "p75": p75,
            "value": value,
        },
    )
