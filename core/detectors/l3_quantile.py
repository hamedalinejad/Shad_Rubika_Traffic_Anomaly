"""L3 — outside a configurable quantile band, guarded against invalid baselines."""

from __future__ import annotations

import math
from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    low_key = str(cfg.get("low_field") or "p10")
    high_key = str(cfg.get("high_field") or "p90")
    try:
        observed = float(value)
        low_raw = baseline.get(low_key)
        high_raw = baseline.get(high_key)
        if low_raw is None or high_raw is None:
            return DetectionHit(
                "l3_quantile", "SKIP", 0.0, f"missing_quantiles:{low_key}/{high_key}",
                {"low_field": low_key, "high_field": high_key},
            )
        low = float(low_raw)
        high = float(high_raw)
    except (TypeError, ValueError, OverflowError):
        return DetectionHit("l3_quantile", "SKIP", 0.0, "invalid_numeric_input", {})

    if not all(math.isfinite(x) for x in (observed, low, high)):
        return DetectionHit("l3_quantile", "SKIP", 0.0, "non_finite_numeric_input", {})
    if low > high:
        return DetectionHit(
            "l3_quantile", "SKIP", 0.0, "invalid_quantile_range",
            {"low_field": low_key, "high_field": high_key, "low": low, "high": high},
        )

    if observed < low:
        status = "LOW"
        score = low - observed
    elif observed > high:
        status = "HIGH"
        score = observed - high
    else:
        status = "OK"
        score = 0.0
    return DetectionHit(
        "l3_quantile",
        status,
        round(score, 4),
        f"value vs {low_key}={low:.0f} {high_key}={high:.0f}",
        {
            "low_field": low_key,
            "high_field": high_key,
            "low": low,
            "high": high,
            "p10": baseline.get("p10"),
            "p25": baseline.get("p25"),
            "p75": baseline.get("p75"),
            "p90": baseline.get("p90"),
            "value": observed,
        },
    )
