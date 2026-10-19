
"""L2 — robust z-score via MAD."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def detect(value: float, baseline: dict[str, Any], cfg: dict[str, Any]) -> DetectionHit:
    median = float(baseline.get("median") or 0)
    mad = float(baseline.get("mad") or 0)
    zmax = float(cfg.get("z_threshold", 2.5))
    scale = float(cfg.get("mad_scale", 1.4826))
    if mad <= 0:
        # fallback: if value equals median -> OK else SKIP (no scale)
        if value == median:
            return DetectionHit("l2_robust_z", "OK", 0.0, "mad_zero_equal", {"mad": mad})
        return DetectionHit("l2_robust_z", "SKIP", 0.0, "mad_zero", {"mad": mad, "median": median})
    z = abs(value - median) / (scale * mad)
    if z >= zmax:
        status = "HIGH" if value >= median else "LOW"
    else:
        status = "OK"
    return DetectionHit(
        "l2_robust_z",
        status,
        round(z, 4),
        f"z={z:.3f} threshold={zmax}",
        {"z": z, "mad": mad, "median": median, "z_threshold": zmax},
    )
