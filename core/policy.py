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

    The severity field is the initial alert level (WARNING). Critical eligibility
    is separate and must still pass consecutive-hit hysteresis and MultiWindowGate.
    """
    payload = [_hit_payload(hit) for hit in hits]
    if not policy.get("enabled", True):
        return {
            "label": "DISABLED",
            "severity": "none",
            "critical_eligible": False,
            "agree": 0,
            "evaluated_methods": 0,
            "should_alert": False,
            "flags": [],
            "ok_detectors": [],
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
    if not hits:
        label = "NO_DETECTORS"
        should_alert = False
    elif len(evaluated) < min_agree:
        label = "INSUFFICIENT"
        should_alert = False
    elif not active:
        label = "NORMAL"
        should_alert = False
    else:
        high_count, low_count = len(highs), len(lows)
        if high_count == low_count and high_count > 0:
            # Opposing votes must never be added together to manufacture consensus.
            label = "INCONCLUSIVE_MIXED"
            should_alert = False
        else:
            direction = "HIGH" if high_count > low_count else "LOW"
            directional_hits = highs if direction == "HIGH" else lows
            directional_agree = len(directional_hits)
            if directional_agree < warning_required:
                label = f"INCONCLUSIVE_{direction}"
                should_alert = False
            else:
                label = f"ANOMALY_{direction}"
                should_alert = True

    agree = len(directional_hits)
    critical_eligible = False
    if should_alert:
        if critical_when == "min_agree":
            critical_eligible = agree >= min_agree
        else:
            # All evaluated detectors must agree on the same direction.
            # SKIP results are not votes and cannot manufacture unanimity.
            critical_eligible = bool(evaluated) and agree == len(evaluated)

    return {
        "label": label,
        "severity": "warning" if should_alert else "none",
        "critical_eligible": critical_eligible,
        "agree": agree,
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
