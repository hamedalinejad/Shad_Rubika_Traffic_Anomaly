"""Combine detector hits into one explicit, auditable decision."""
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
            "hits": [hit.to_dict() for hit in hits],
        }

    flags = [hit for hit in hits if hit.status in ("HIGH", "LOW")]
    active = [hit for hit in hits if hit.status != "SKIP"]
    agree = len(flags)
    min_agree = max(1, int(alert_policy.get("min_methods_agree", 2)))
    directions = {hit.status for hit in flags}
    all_flagged = bool(active) and agree == len(active)
    enough_votes = agree >= min_agree

    if not enough_votes:
        label, severity, should_alert = "NORMAL", "none", False
    else:
        # Never hide conflicting evidence behind whichever detector happens to
        # be first in registry order.
        direction_label = next(iter(directions)) if len(directions) == 1 else "MIXED"
        label = f"ANOMALY_{direction_label}"
        severities = alert_policy.get("severities")
        severities = severities if isinstance(severities, dict) else {}
        critical_when = str(severities.get("critical_when", "all_agree")).strip().lower()
        warning_when = str(severities.get("warning_when", "min_agree")).strip().lower()

        critical = (
            critical_when == "all_agree" and all_flagged and len(directions) == 1
        ) or critical_when in {"min_agree", "any_alert"}
        # Direction disagreement remains actionable, but is capped at warning
        # because the detector evidence is not directionally consistent.
        if len(directions) > 1:
            critical = False
        if critical:
            severity = "critical"
        elif warning_when in {"min_agree", "any_alert"} or enough_votes:
            severity = "warning"
        else:
            severity = "none"
        should_alert = severity != "none"

    return {
        "label": label,
        "severity": severity,
        "agree": agree,
        "flags": [hit.detector_id for hit in flags],
        "should_alert": should_alert and alert_policy.get("enabled", True),
        "hits": [hit.to_dict() for hit in hits],
        "evidence": {
            "active_methods": len(active),
            "flagged_methods": agree,
            "minimum_methods_agree": min_agree,
            "all_active_methods_flagged": all_flagged,
            "directions": sorted(directions),
        },
    }
