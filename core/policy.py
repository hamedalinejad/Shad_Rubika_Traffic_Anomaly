"""Combine detector hits into a baseline decision label + severity seed.

Hysteresis (warn_after_hits / critical_after_hits / resolve_after_ok_hits)
is applied in pipeline using alert_policy — this module only evaluates
method agreement on the current point.
"""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def evaluate_policy(hits: list[DetectionHit], policy: dict[str, Any]) -> dict[str, Any]:
    if not policy.get("enabled", True):
        return {
            "label": "DISABLED",
            "severity": "none",
            "agree": 0,
            "should_alert": False,
            "flags": [],
            "hits": [
            {
                "detector_id": h.detector_id,
                "status": h.status,
                "score": h.score,
                "reason": h.reason,
                "detail": h.evidence,
            }
            for h in hits
        ],
        }

    active = [h for h in hits if h.status in ("HIGH", "LOW")]
    ok_hits = [h for h in hits if h.status == "OK"]
    skipped = [h for h in hits if h.status == "SKIP"]
    agree = len(active)
    min_agree = int(policy.get("min_methods_agree", 2))

    highs = [h for h in active if h.status == "HIGH"]
    lows = [h for h in active if h.status == "LOW"]

    if agree == 0:
        label = "NORMAL"
        should = False
    elif highs and lows:
        label = "ANOMALY_MIXED"
        should = agree >= min_agree
    elif highs:
        label = "ANOMALY_HIGH"
        should = agree >= min_agree
    else:
        label = "ANOMALY_LOW"
        should = agree >= min_agree

    sev_cfg = policy.get("severities") or {}
    severity = "none"
    if should:
        total_methods = len([h for h in hits if h.status != "SKIP"])
        if sev_cfg.get("critical_when") == "all_agree" and total_methods > 0 and agree >= total_methods:
            severity = "critical"
        elif agree >= min_agree:
            severity = "warning"
        else:
            severity = "info"

    return {
        "label": label,
        "severity": severity,
        "agree": agree,
        "should_alert": should,
        "flags": [h.detector_id for h in active],
        "ok_detectors": [h.detector_id for h in ok_hits],
        "skipped_detectors": [h.detector_id for h in skipped],
        "hits": [
            {
                "detector_id": h.detector_id,
                "status": h.status,
                "score": h.score,
                "reason": h.reason,
                "detail": h.evidence,
            }
            for h in hits
        ],
        "policy": {
            "min_methods_agree": min_agree,
            "warn_after_hits": int(policy.get("warn_after_hits", 1)),
            "critical_after_hits": int(policy.get("critical_after_hits", 2)),
            "resolve_after_ok_hits": int(policy.get("resolve_after_ok_hits", 2)),
        },
    }
