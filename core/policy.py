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
            "hits": [h.to_dict() for h in hits],
        }

    flags = [h for h in hits if h.status in ("HIGH", "LOW")]
    evaluated = [h for h in hits if h.status != "SKIP"]
    agree = len(flags)
    min_agree = max(1, int(alert_policy.get("min_methods_agree", 2)))

    # A missing/invalid detector result is not a NORMAL vote. In particular,
    # insufficiently observed data must not auto-resolve an existing alert.
    if not hits:
        label = "NO_DETECTORS"
        severity = "none"
        should = False
    elif not evaluated or len(evaluated) < min_agree:
        label = "INSUFFICIENT"
        severity = "none"
        should = False
    elif agree == 0:
        label = "NORMAL"
        severity = "none"
        should = False
    elif agree < min_agree:
        # Keep a below-consensus anomaly vote visible, but don't page and don't
        # call it NORMAL. The pipeline must not resolve an alert from mixed votes.
        directions = {h.status for h in flags}
        label = "INCONCLUSIVE_" + (flags[0].status if len(directions) == 1 else "MIXED")
        severity = "none"
        should = False
    else:
        directions = {h.status for h in flags}
        label = "ANOMALY_" + (flags[0].status if len(directions) == 1 else "MIXED")
        # Critical requires full agreement from all valid/evaluated detectors.
        # Agreement among a subset remains a warning, regardless of skipped methods.
        severity = "critical" if agree == len(evaluated) else "warning"
        should = True

    return {
        "label": label,
        "severity": severity,
        "agree": agree,
        "flags": [h.detector_id for h in flags],
        "should_alert": should and alert_policy.get("enabled", True),
        "hits": [h.to_dict() for h in hits],
    }
