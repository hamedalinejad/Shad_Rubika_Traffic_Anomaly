"""Formal alert taxonomy — single source of truth for rules and fingerprints.

Design:
  fingerprint = "{series_id}:{direction}"
  Each rule family owns a disjoint set of directions so resolve never
  cross-closes unrelated alerts (ops vs baseline vs hard vs drift).
"""

from __future__ import annotations

from typing import Any

from core import constants as C

# direction → owning rule (for documentation + validation)
DIRECTION_RULE: dict[str, str] = {
    C.DIR_SPIKE_UP: C.RULE_OPS_POINT_CHANGE,
    C.DIR_SPIKE_DOWN: C.RULE_OPS_POINT_CHANGE,
    C.DIR_MISSING: C.RULE_OPS_MISSING,
    C.DIR_FLATLINE: C.RULE_OPS_FLATLINE,
    C.DIR_HIGH: C.RULE_BASELINE_DETECT,
    C.DIR_LOW: C.RULE_BASELINE_DETECT,
    C.DIR_MIXED: C.RULE_BASELINE_DETECT,
    C.DIR_HARD_ZERO: C.RULE_HARD_ZERO,
    C.DIR_HARD_CLIP: C.RULE_HARD_CLIP,
    C.DIR_DRIFT_UP: C.RULE_DRIFT_EWMA,
    C.DIR_DRIFT_DOWN: C.RULE_DRIFT_EWMA,
}

BASELINE_DIRECTIONS = (C.DIR_HIGH, C.DIR_LOW, C.DIR_MIXED)
OPS_DIRECTIONS = (C.DIR_SPIKE_UP, C.DIR_SPIKE_DOWN, C.DIR_MISSING, C.DIR_FLATLINE)
HARD_DIRECTIONS = (C.DIR_HARD_ZERO, C.DIR_HARD_CLIP)
DRIFT_DIRECTIONS = (C.DIR_DRIFT_UP, C.DIR_DRIFT_DOWN)


def fingerprint(series_id: str, direction: str) -> str:
    return f"{series_id}:{direction}"


def severity_at_least(current: str, minimum: str) -> str:
    """Return the higher of two severity labels."""
    cr = C.SEVERITY_RANK.get((current or "").lower(), 0)
    mr = C.SEVERITY_RANK.get((minimum or "").lower(), 0)
    if mr >= cr:
        return minimum if mr > 0 else (current or C.SEV_NONE)
    return current or C.SEV_NONE


def enrich_detail(
    *,
    rule: str,
    series_id: str,
    direction: str,
    explanation: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Standard detail payload every alert should carry."""
    body: dict[str, Any] = {
        "rule": rule,
        "series_id": series_id,
        "direction": direction,
        "explanation": explanation,
        "taxonomy_version": 1,
    }
    if extra:
        body.update(extra)
    return body


def rule_for_direction(direction: str) -> str | None:
    return DIRECTION_RULE.get(str(direction or ""))
