
"""Combine detector hits into a single decision (NOC-configurable)."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def evaluate_policy(
    hits: list[DetectionHit],
    alert_policy: dict[str, Any],
) -> dict[str, Any]:
    if not alert_policy.get("enabled", True):
        return {
            "label": "DISABLED",
            "severity": "none",
            "agree": 0,
            "flags": [],
            "should_alert": False,
        }

    flags = [h for h in hits if h.status in ("HIGH", "LOW")]
    agree = len(flags)
    min_agree = int(alert_policy.get("min_methods_agree", 2))

    if agree == 0:
        label = "NORMAL"
        severity = "none"
        should = False
    elif agree >= max(min_agree, 1) and agree >= len([h for h in hits if h.status != "SKIP"]):
        # all non-skip detectors flag
        directions = {h.status for h in flags}
        label = "ANOMALY_" + (flags[0].status if len(directions) == 1 else "MIXED")
        severity = "critical" if agree >= 3 or (
            agree >= min_agree and len(hits) <= agree
        ) else "warning"
        should = True
    elif agree >= min_agree:
        label = "ANOMALY_" + flags[0].status
        severity = "warning"
        should = True
    else:
        label = "NORMAL"
        severity = "none"
        should = False

    return {
        "label": label,
        "severity": severity,
        "agree": agree,
        "flags": [h.detector_id for h in flags],
        "should_alert": should and alert_policy.get("enabled", True),
        "hits": [h.to_dict() for h in hits],
    }
