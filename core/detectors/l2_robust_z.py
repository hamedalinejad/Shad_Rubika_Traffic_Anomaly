"""L2 — robust deviation using median absolute deviation (MAD)."""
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
    mad = _number(baseline.get("mad"), float("nan"))
    zmax = _number(cfg.get("z_threshold", 2.5), 2.5)
    scale = _number(cfg.get("mad_scale", 1.4826), 1.4826)

    if not math.isfinite(value):
        return DetectionHit("l2_robust_z", "SKIP", 0.0, "invalid_value", {"value": value})
    if not math.isfinite(median):
        return DetectionHit("l2_robust_z", "SKIP", 0.0, "invalid_median", {})
    if not math.isfinite(mad) or mad < 0 or scale <= 0 or zmax <= 0:
        return DetectionHit(
            "l2_robust_z", "SKIP", 0.0, "invalid_mad_or_threshold",
            {"mad": mad if math.isfinite(mad) else None, "mad_scale": scale, "z_threshold": zmax},
        )
    if mad == 0:
        if value == median:
            return DetectionHit("l2_robust_z", "OK", 0.0, "mad_zero_equal", {"mad": mad, "median": median})
        return DetectionHit("l2_robust_z", "SKIP", 0.0, "mad_zero", {"mad": mad, "median": median})

    z = abs(value - median) / (scale * mad)
    status = ("HIGH" if value >= median else "LOW") if z >= zmax else "OK"
    return DetectionHit(
        "l2_robust_z", status, round(z, 4),
        f"z={z:.3f} threshold={zmax}",
        {"z": z, "mad": mad, "median": median, "z_threshold": zmax},
    )
