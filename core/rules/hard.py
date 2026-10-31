"""HARD rules — absolute conditions independent of percent thresholds.

HARD_ZERO: live value near zero while historical median is large.
HARD_CLIP: live value far beyond historical max / p99 envelope.
"""

from __future__ import annotations

import math
from typing import Any

from core import constants as C
from core.baseline_store import BaselineStore
from core.taxonomy import enrich_detail


class HardRulesEngine:
    def __init__(self, cfg: dict[str, Any], baseline: BaselineStore | None = None):
        hard = cfg.get("hard_rules") if isinstance(cfg.get("hard_rules"), dict) else {}
        self.cfg = hard
        self.baseline = baseline
        self.enabled = bool(hard.get("enabled", True))

    def _series_cfg(self, series_id: str) -> dict[str, Any]:
        overrides = self.cfg.get("series_overrides") if isinstance(self.cfg.get("series_overrides"), dict) else {}
        ov = overrides.get(series_id) if isinstance(overrides.get(series_id), dict) else {}
        zero = {**(self.cfg.get("zero") or {}), **(ov.get("zero") or {})}
        clip = {**(self.cfg.get("clip") or {}), **(ov.get("clip") or {})}
        return {"zero": zero, "clip": clip}

    def evaluate_point(
        self,
        *,
        series_id: str,
        value: float,
        weekday_index: int,
        slot_index: int,
        timestamp_ms: int,
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Return open/resolve action dicts compatible with apply_ops_actions."""
        if not self.enabled:
            return []
        try:
            observed = float(value)
        except (TypeError, ValueError, OverflowError):
            return []
        if not math.isfinite(observed):
            return []
        value = observed
        actions: list[dict[str, Any]] = []
        sc = self._series_cfg(series_id)
        ref = None
        if self.baseline is not None:
            try:
                ref = self.baseline.lookup(series_id, weekday_index, slot_index)
            except Exception:
                ref = None

        # An explicitly non-READY slot is not trusted by absolute detectors.
        # Missing status remains compatible with older baseline files.
        if ref is not None and str(ref.get("status") or "READY").upper() != "READY":
            return []

        # ----- ZERO -----
        zcfg = sc["zero"]
        if zcfg.get("enabled", True) and ref is not None:
            try:
                median = float(ref.get("median") or 0)
            except (TypeError, ValueError):
                median = 0.0
            abs_eps = float(zcfg.get("abs_epsilon") if zcfg.get("abs_epsilon") is not None else 1.0)
            rel = float(zcfg.get("relative_to_median") if zcfg.get("relative_to_median") is not None else 0.01)
            min_median = float(zcfg.get("min_median") if zcfg.get("min_median") is not None else 100.0)
            near_zero_threshold = max(abs_eps, rel * abs(median) if median else abs_eps)
            near_zero = abs(value) <= near_zero_threshold
            if median >= min_median and near_zero:
                sev = str(zcfg.get("severity") or C.SEV_CRITICAL)
                title = (
                    f"{series_id}: HARD ZERO — value={value:,.0f} ≈ 0 while "
                    f"slot median={median:,.0f} (min_median={min_median:,.0f})"
                )
                actions.append({
                    "action": "open_or_touch",
                    "series_id": series_id,
                    "direction": C.DIR_HARD_ZERO,
                    "severity": sev,
                    "title": title,
                    "detail": enrich_detail(
                        rule=C.RULE_HARD_ZERO,
                        series_id=series_id,
                        direction=C.DIR_HARD_ZERO,
                        explanation=title,
                        extra={
                            "value": value,
                            "median": median,
                            "timestamp_ms": timestamp_ms,
                            "weekday_index": weekday_index,
                            "slot_index": slot_index,
                            "abs_epsilon": abs_eps,
                            "relative_to_median": rel,
                            "near_zero_threshold": near_zero_threshold,
                            "min_median": min_median,
                            "baseline_status": str(ref.get("status") or "READY"),
                            "baseline_count": ref.get("count"),
                            "context": context or {},
                        },
                    ),
                })
            else:
                actions.append({
                    "action": "resolve",
                    "series_id": series_id,
                    "direction": C.DIR_HARD_ZERO,
                    "detail": {"rule": C.RULE_HARD_ZERO, "reason": "hard_zero_condition_cleared"},
                })

        # ----- CLIP -----
        ccfg = sc["clip"]
        if ccfg.get("enabled", True) and ref is not None:
            try:
                hist_max = ref.get("max")
                hist_p90 = ref.get("p90")
                hist_median = float(ref.get("median") or 0)
            except (TypeError, ValueError):
                hist_max, hist_p90, hist_median = None, None, 0.0
            mult = float(ccfg.get("max_multiplier") if ccfg.get("max_multiplier") is not None else 3.0)
            ceiling = None
            source = None
            for label, candidate in (("max", hist_max), ("p90", hist_p90), ("median", hist_median)):
                try:
                    c = float(candidate) if candidate is not None else None
                except (TypeError, ValueError):
                    c = None
                if c is not None and c > 0:
                    ceiling = c * mult if label != "median" else c * (mult + 1.0)
                    source = label
                    break
            if ceiling is not None and value > ceiling:
                sev = str(ccfg.get("severity") or C.SEV_CRITICAL)
                excess_pct = (value / ceiling - 1.0) * 100.0 if ceiling > 0 else None
                title = (
                    f"{series_id}: HARD CLIP — value={value:,.0f} exceeds "
                    f"the {source} reference ceiling {ceiling:,.0f} by "
                    f"{excess_pct:.1f}%"
                )
                actions.append({
                    "action": "open_or_touch",
                    "series_id": series_id,
                    "direction": C.DIR_HARD_CLIP,
                    "severity": sev,
                    "title": title,
                    "detail": enrich_detail(
                        rule=C.RULE_HARD_CLIP,
                        series_id=series_id,
                        direction=C.DIR_HARD_CLIP,
                        explanation=title,
                        extra={
                            "value": value,
                            "ceiling": ceiling,
                            "source_field": source,
                            "max_multiplier": mult,
                            "excess_pct": excess_pct,
                            "baseline_status": str(ref.get("status") or "READY"),
                            "baseline_count": ref.get("count"),
                            "timestamp_ms": timestamp_ms,
                            "weekday_index": weekday_index,
                            "slot_index": slot_index,
                            "context": context or {},
                        },
                    ),
                })
            else:
                actions.append({
                    "action": "resolve",
                    "series_id": series_id,
                    "direction": C.DIR_HARD_CLIP,
                    "detail": {"rule": C.RULE_HARD_CLIP, "reason": "hard_clip_condition_cleared"},
                })

        return actions
