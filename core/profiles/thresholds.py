"""Map a computed series profile → suggested detector / ops thresholds.

All knobs come from config profiles.suggestion_policy so NOC can tune
without code changes.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from core import constants as C


_DEFAULT_POLICY: dict[str, Any] = {
    "stable": {
        "ops_high_pct": 20.0,
        "ops_low_pct": -20.0,
        "ops_critical_pct": 40.0,
        "ops_warn_after_hits": 1,
        "ops_critical_after_hits": 2,
        "l1_high_pct": 15.0,
        "l1_low_pct": -20.0,
        "z_threshold": 2.5,
        "l1_enabled": True,
        "l2_enabled": True,
        "l3_enabled": True,
        "l4_enabled": False,
        "min_methods_agree": 2,
        "baseline_warn_after_hits": 1,
        "baseline_critical_after_hits": 2,
    },
    "volatile": {
        "ops_high_pct": 80.0,
        "ops_low_pct": -60.0,
        "ops_critical_pct": 150.0,
        "ops_warn_after_hits": 2,
        "ops_critical_after_hits": 3,
        "l1_high_pct": 40.0,
        "l1_low_pct": -40.0,
        "z_threshold": 3.5,
        "l1_enabled": False,
        "l2_enabled": True,
        "l3_enabled": True,
        "l4_enabled": False,
        "min_methods_agree": 2,
        "baseline_warn_after_hits": 2,
        "baseline_critical_after_hits": 3,
    },
    "counter": {
        "ops_high_pct": 50.0,
        "ops_low_pct": -40.0,
        "ops_critical_pct": 100.0,
        "ops_warn_after_hits": 2,
        "ops_critical_after_hits": 3,
        "l1_high_pct": 25.0,
        "l1_low_pct": -25.0,
        "z_threshold": 3.0,
        "l1_enabled": True,
        "l2_enabled": True,
        "l3_enabled": True,
        "l4_enabled": False,
        "min_methods_agree": 2,
        "baseline_warn_after_hits": 2,
        "baseline_critical_after_hits": 3,
    },
    "unknown": {
        "ops_high_pct": 30.0,
        "ops_low_pct": -30.0,
        "ops_critical_pct": 60.0,
        "ops_warn_after_hits": 2,
        "ops_critical_after_hits": 3,
        "l1_high_pct": 20.0,
        "l1_low_pct": -25.0,
        "z_threshold": 3.0,
        "l1_enabled": True,
        "l2_enabled": True,
        "l3_enabled": True,
        "l4_enabled": False,
        "min_methods_agree": 2,
        "baseline_warn_after_hits": 2,
        "baseline_critical_after_hits": 3,
    },
}


def _policy(cfg: dict[str, Any] | None) -> dict[str, Any]:
    root = (cfg or {}).get("series_profiles") if isinstance(cfg, dict) else {}
    root = root if isinstance(root, dict) else {}
    suggestion = root.get("suggestion_policy") if isinstance(root.get("suggestion_policy"), dict) else {}
    out = deepcopy(_DEFAULT_POLICY)
    for name, block in suggestion.items():
        if isinstance(block, dict) and name in out:
            out[name] = {**out[name], **block}
        elif isinstance(block, dict):
            out[name] = dict(block)
    return out


def suggest_thresholds_for_profile(
    profile_name: str,
    *,
    core_cfg: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a structured suggestion block for one series.

    If stats include pct_change quantiles, ops thresholds can be raised to
    at least the historical p95 (adaptive floor) so volatile series are not
    forced into a too-tight band.
    """
    pol = _policy(core_cfg)
    name = (profile_name or C.PROFILE_UNKNOWN).lower()
    if name not in pol:
        name = C.PROFILE_UNKNOWN
    base = dict(pol[name])
    stats = stats or {}

    # Adaptive floor from observed jump distribution
    p95 = stats.get("pct_change_p95")
    p99 = stats.get("pct_change_p99")
    try:
        if p95 is not None:
            p95f = abs(float(p95))
            base["ops_high_pct"] = max(float(base["ops_high_pct"]), round(p95f * 1.05, 2))
            base["ops_low_pct"] = min(float(base["ops_low_pct"]), -round(p95f * 1.05, 2))
        if p99 is not None:
            p99f = abs(float(p99))
            base["ops_critical_pct"] = max(float(base["ops_critical_pct"]), round(p99f * 1.1, 2))
    except (TypeError, ValueError):
        pass

    return {
        "profile": name,
        "ops": {
            "high_pct": base["ops_high_pct"],
            "low_pct": base["ops_low_pct"],
            "critical_pct": base["ops_critical_pct"],
            "warn_after_hits": int(base["ops_warn_after_hits"]),
            "critical_after_hits": int(base["ops_critical_after_hits"]),
        },
        "baseline": {
            "l1_pct": {
                "enabled": bool(base["l1_enabled"]),
                "high_pct": base["l1_high_pct"],
                "low_pct": base["l1_low_pct"],
            },
            "l2_robust_z": {
                "enabled": bool(base["l2_enabled"]),
                "z_threshold": base["z_threshold"],
            },
            "l3_quantile": {"enabled": bool(base["l3_enabled"])},
            "l4_iqr": {"enabled": bool(base["l4_enabled"])},
            "alert_policy": {
                "min_methods_agree": int(base["min_methods_agree"]),
                "warn_after_hits": int(base["baseline_warn_after_hits"]),
                "critical_after_hits": int(base["baseline_critical_after_hits"]),
            },
        },
        "source_stats": {
            "pct_change_p95": stats.get("pct_change_p95"),
            "pct_change_p99": stats.get("pct_change_p99"),
            "cv_mad": stats.get("cv_mad"),
        },
    }
