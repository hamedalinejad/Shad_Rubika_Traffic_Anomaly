"""L3 — outside configurable quantile band (default p10–p90)."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    low_key = str(cfg.get("low_field") or "p10")
    high_key = str(cfg.get("high_field") or "p90")
    lo = baseline.get(low_key)
    hi = baseline.get(high_key)
    if lo is None or hi is None:
        return DetectionHit(
            "l3_quantile",
            "SKIP",
            0.0,
            f"missing_quantiles:{low_key}/{high_key}",
            {"low_field": low_key, "high_field": high_key},
        )
    lo_f = float(lo)
    hi_f = float(hi)
    if hi_f < lo_f:
        lo_f, hi_f = hi_f, lo_f
    if value < lo_f:
        status = "LOW"
        score = lo_f - value
    elif value > hi_f:
        status = "HIGH"
        score = value - hi_f
    else:
        status = "OK"
        score = 0.0
    return DetectionHit(
        "l3_quantile",
        status,
        round(float(score), 4),
        f"value vs {low_key}={lo_f:.0f} {high_key}={hi_f:.0f}",
        {
            "low_field": low_key,
            "high_field": high_key,
            "low": lo_f,
            "high": hi_f,
            "p10": baseline.get("p10"),
            "p25": baseline.get("p25"),
            "p75": baseline.get("p75"),
            "p90": baseline.get("p90"),
            "value": value,
        },
    )
