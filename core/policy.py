"""Combine detector evidence without treating skipped/insufficient data as NORMAL.

Hysteresis is applied in pipeline using alert_policy. Only a sufficiently
supported NORMAL decision advances the baseline recovery streak.
"""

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
    payload = [_hit_payload(hit) for hit in hits]
    if not policy.get("enabled", True):
        return {
            "label": "DISABLED",
            "severity": "none",
            "agree": 0,
            "should_alert": False,
            "flags": [],
            "ok_detectors": [],
            "skipped_detectors": [h.detector_id for h in hits if h.status == "SKIP"],
            "hits": payload,
        }

    active = [h for h in hits if h.status in ("HIGH", "LOW")]
    ok_hits = [h for h in hits if h.status == "OK"]
    skipped = [h for h in hits if h.status == "SKIP"]
    evaluated = [h for h in hits if h.status != "SKIP"]
    agree = len(active)
    min_agree = max(1, int(policy.get("min_methods_agree", 2)))

    highs = [h for h in active if h.status == "HIGH"]
    lows = [h for h in active if h.status == "LOW"]

    if not hits:
        label = "NO_DETECTORS"
        should = False
    elif len(evaluated) < min_agree:
        # Missing/invalid detector output is not a NORMAL vote.
        label = "INSUFFICIENT"
        should = False
    elif agree == 0:
        label = "NORMAL"
        should = False
    elif agree < min_agree:
        # A lone anomaly vote is useful evidence, but it is not consensus and
        # must neither page nor be interpreted as recovery.
        direction = "HIGH" if highs and not lows else "LOW" if lows and not highs else "MIXED"
        label = f"INCONCLUSIVE_{direction}"
        should = False
    elif highs and lows:
        label = "ANOMALY_MIXED"
        should = True
    elif highs:
        label = "ANOMALY_HIGH"
        should = True
    else:
        label = "ANOMALY_LOW"
        should = True

    sev_cfg = policy.get("severities") or {}
    severity = "none"
    if should:
        total_methods = len(evaluated)
        if (
            sev_cfg.get("critical_when") == "all_agree"
            and total_methods > 0
            and agree >= total_methods
        ):
            severity = "critical"
        else:
            severity = "warning"

    return {
        "label": label,
        "severity": severity,
        "agree": agree,
        "should_alert": should,
        "flags": [h.detector_id for h in active],
        "ok_detectors": [h.detector_id for h in ok_hits],
        "skipped_detectors": [h.detector_id for h in skipped],
        "hits": payload,
        "policy": {
            "min_methods_agree": min_agree,
            "warn_after_hits": int(policy.get("warn_after_hits", 1)),
            "critical_after_hits": int(policy.get("critical_after_hits", 2)),
            "resolve_after_ok_hits": int(policy.get("resolve_after_ok_hits", 2)),
        },
    }
