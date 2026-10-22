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

    # If every method was skipped (invalid/incomplete baseline), never represent
    # that as NORMAL. Downstream code should not resolve an existing alert without
    # enough valid detector evidence.
    if not hits:
        label = "NO_DETECTORS"
        severity = "none"
        should = False
    elif not evaluated:
        label = "INSUFFICIENT"
        severity = "none"
        should = False
    elif agree == 0:
        label = "NORMAL"
        severity = "none"
        should = False
    elif agree >= min_agree and agree >= len(evaluated):
        directions = {h.status for h in flags}
        label = "ANOMALY_" + (flags[0].status if len(directions) == 1 else "MIXED")
        severity = "critical" if agree >= 3 or (agree >= min_agree and len(hits) <= agree) else "warning"
        should = True
    elif agree >= min_agree:
        directions = {h.status for h in flags}
        label = "ANOMALY_" + (flags[0].status if len(directions) == 1 else "MIXED")
        severity = "warning"
        should = True
    else:
        # A single method's vote is not sufficient to page when consensus is
        # configured, but evidence remains visible in the detection record.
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
