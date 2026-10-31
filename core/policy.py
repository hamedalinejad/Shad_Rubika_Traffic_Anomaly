"""Combine detector evidence using directional consensus and conservative severity eligibility."""

from __future__ import annotations

from typing import Any

from core.detectors.base import DetectionHit


def _hit_payload(hit: DetectionHit) -> dict[str, Any]:
    return {
        "detector_id": hit.detector_id,
        "status": hit.status,
        "score": hit.score,
        "reason": hit.reason,
        "detail": hit.evidence,
    }


def evaluate_policy(hits: list[DetectionHit], policy: dict[str, Any]) -> dict[str, Any]:
    """Require same-direction consensus; skipped methods never vote NORMAL.

    WARNING consensus and CRITICAL eligibility are separate decisions.
    Under all_agree, every enabled detector must return a usable vote in the
    same direction. A SKIP cannot be silently removed from the denominator.
    Consecutive-hit hysteresis and MultiWindowGate remain additional gates.
    """
    payload = [_hit_payload(hit) for hit in hits]
    if not policy.get("enabled", True):
        return {
            "label": "DISABLED",
            "decision_reason": "alert_policy_disabled",
            "severity": "none",
            "critical_eligible": False,
            "critical_blockers": ["alert_policy_disabled"],
            "agree": 0,
            "configured_methods": len(hits),
            "evaluated_methods": 0,
            "should_alert": False,
            "flags": [],
            "ok_detectors": [],
            "opposing_detectors": [],
            "skipped_detectors": [h.detector_id for h in hits if h.status == "SKIP"],
            "hits": payload,
        }

    active = [h for h in hits if h.status in ("HIGH", "LOW")]
    ok_hits = [h for h in hits if h.status == "OK"]
    skipped = [h for h in hits if h.status == "SKIP"]
    evaluated = [h for h in hits if h.status in ("HIGH", "LOW", "OK")]
    highs = [h for h in active if h.status == "HIGH"]
    lows = [h for h in active if h.status == "LOW"]

    min_agree = max(1, int(policy.get("min_methods_agree", 2)))
    severity_cfg = policy.get("severities") or {}
    warning_when = str(severity_cfg.get("warning_when") or "min_agree").lower()
    critical_when = str(severity_cfg.get("critical_when") or "all_agree").lower()
    warning_required = 1 if warning_when == "any_agree" else min_agree

    direction: str | None = None
    directional_hits: list[DetectionHit] = []
    decision_reason = "no_detector_signal"
    if not hits:
        label = "NO_DETECTORS"
        should_alert = False
        decision_reason = "no_enabled_detectors"
    elif len(evaluated) < min_agree:
        label = "INSUFFICIENT"
        should_alert = False
        decision_reason = "usable_detector_votes_below_minimum"
    elif not active:
        label = "NORMAL"
        should_alert = False
        decision_reason = "all_evaluable_detectors_within_limits"
    else:
        high_count, low_count = len(highs), len(lows)
        if high_count == low_count and high_count > 0:
            label = "INCONCLUSIVE_MIXED"
            should_alert = False
            decision_reason = "equal_opposing_detector_votes"
        else:
            direction = "HIGH" if high_count > low_count else "LOW"
            directional_hits = highs if direction == "HIGH" else lows
            if len(directional_hits) < warning_required:
                label = f"INCONCLUSIVE_{direction}"
                should_alert = False
                decision_reason = "same_direction_warning_consensus_not_met"
            else:
                label = f"ANOMALY_{direction}"
                should_alert = True
                decision_reason = "same_direction_warning_consensus_met"

    agree = len(directional_hits)
    critical_eligible = False
    critical_blockers: list[str] = []
    if should_alert:
        if critical_when == "min_agree":
            # Minimum consensus may tolerate neutral/normal votes, but it
            # must never override an actively opposing detector. Conflicting
            # anomaly directions can be a WARNING at most, never CRITICAL.
            opposing_hits = [
                hit for hit in active
                if direction is not None and hit.status != direction
            ]
            critical_eligible = agree >= min_agree and not opposing_hits
            if not critical_eligible and agree < min_agree:
                critical_blockers.append(
                    f"same_direction_votes_below_minimum:{agree}/{min_agree}"
                )
            if opposing_hits:
                critical_blockers.extend(
                    f"opposing_vote:{hit.detector_id}:{hit.status}"
                    for hit in opposing_hits
                )
        else:
            # all_agree means every enabled detector (each item in hits)
            # must be HIGH/LOW in the selected direction. OK, SKIP, opposing,
            # or invalid/unknown detector states prevent a unanimous decision.
            critical_eligible = bool(hits) and agree == len(hits) and not skipped
            if skipped:
                critical_blockers.extend(f"skipped:{hit.detector_id}" for hit in skipped)
            if ok_hits:
                critical_blockers.extend(f"normal_vote:{hit.detector_id}" for hit in ok_hits)
            if direction is not None:
                critical_blockers.extend(
                    f"opposing_vote:{hit.detector_id}:{hit.status}"
                    for hit in active if hit.status != direction
                )
            unknown = [
                hit for hit in hits
                if hit.status not in ("HIGH", "LOW", "OK", "SKIP")
            ]
            critical_blockers.extend(f"unrecognized_vote:{hit.detector_id}" for hit in unknown)
            if agree < len(hits) and not critical_blockers:
                critical_blockers.append(
                    f"not_all_enabled_detectors_agree:{agree}/{len(hits)}"
                )

    return {
        "label": label,
        "decision_reason": decision_reason,
        "severity": "warning" if should_alert else "none",
        "critical_eligible": critical_eligible,
        "critical_blockers": critical_blockers,
        "agree": agree,
        "configured_methods": len(hits),
        "active_methods": len(active),
        "evaluated_methods": len(evaluated),
        "direction": direction,
        "should_alert": should_alert,
        "flags": [h.detector_id for h in directional_hits],
        "ok_detectors": [h.detector_id for h in ok_hits],
        "opposing_detectors": [
            h.detector_id for h in active
            if direction is not None and h.status != direction
        ],
        "skipped_detectors": [h.detector_id for h in skipped],
        "hits": payload,
        "policy": {
            "min_methods_agree": min_agree,
            "warning_when": warning_when,
            "critical_when": critical_when,
            "warn_after_hits": int(policy.get("warn_after_hits", 1)),
            "critical_after_hits": int(policy.get("critical_after_hits", 2)),
            "resolve_after_ok_hits": int(policy.get("resolve_after_ok_hits", 2)),
        },
    }
