"""L2 — robust z-score via MAD, guarded against invalid scales and values."""

from __future__ import annotations

import math
from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    try:
        observed = float(value)
        median = float(baseline["median"])
        mad = float(baseline["mad"])
        zmax = float(cfg.get("z_threshold", 2.5))
        scale = float(cfg.get("mad_scale", 1.4826))
    except (KeyError, TypeError, ValueError, OverflowError):
        return DetectionHit("l2_robust_z", "SKIP", 0.0, "invalid_numeric_input", {})

    if not all(math.isfinite(x) for x in (observed, median, mad, zmax, scale)):
        return DetectionHit(
            "l2_robust_z", "SKIP", 0.0, "non_finite_numeric_input",
            {"value": observed if math.isfinite(observed) else None,
             "median": median if math.isfinite(median) else None,
             "mad": mad if math.isfinite(mad) else None},
        )
    if mad < 0 or scale <= 0 or zmax <= 0:
        return DetectionHit(
            "l2_robust_z", "SKIP", 0.0, "invalid_robust_scale_or_threshold",
            {"mad": mad, "mad_scale": scale, "z_threshold": zmax},
        )
    if mad == 0:
        # Zero dispersion cannot define a z-score. Equal values are supported
        # as normal; a deviation is insufficient evidence, not a fabricated z.
        if observed == median:
            return DetectionHit("l2_robust_z", "OK", 0.0, "mad_zero_equal", {"mad": mad})
        return DetectionHit(
            "l2_robust_z", "SKIP", 0.0, "mad_zero",
            {"mad": mad, "median": median, "value": observed},
        )

    z = abs(observed - median) / (scale * mad)
    if not math.isfinite(z):
        return DetectionHit("l2_robust_z", "SKIP", 0.0, "non_finite_z_score", {})
    if z >= zmax:
        status = "HIGH" if observed >= median else "LOW"
    else:
        status = "OK"
    return DetectionHit(
        "l2_robust_z",
        status,
        round(z, 4),
        f"z={z:.3f} threshold={zmax}",
        {"z": z, "mad": mad, "median": median, "z_threshold": zmax},
    )
