"""Canonical three-rule evaluation.

Rule IDs:
  live.value_threshold
  live.change_pct_from_previous
  baseline.median_deviation

Statuses: MATCH | NO_MATCH | SKIPPED | ERROR.
This module is the sole Rule evaluation contract in the product path.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

RULE_VALUE_THRESHOLD = "live.value_threshold"
RULE_CHANGE_PCT = "live.change_pct_from_previous"
RULE_BASELINE_MEDIAN = "baseline.median_deviation"

CANONICAL_RULE_IDS = (RULE_VALUE_THRESHOLD, RULE_CHANGE_PCT, RULE_BASELINE_MEDIAN)

from core.constants import (
    EVAL_ERROR as STATUS_ERROR,
    EVAL_MATCH as STATUS_MATCH,
    EVAL_NO_MATCH as STATUS_NO_MATCH,
    EVAL_SKIPPED as STATUS_SKIPPED,
    EVAL_STATUSES,
)

ZERO_EPSILON = 1e-12
INTERVAL_SECONDS_DEFAULT = 120


def normalize_status(status: str) -> str:
    """C2.1: only MATCH/NO_MATCH/SKIPPED/ERROR allowed."""
    s = str(status or "").strip().upper()
    if s not in EVAL_STATUSES:
        raise ValueError(f"invalid evaluation status {status!r}; allowed={sorted(EVAL_STATUSES)}")
    return s


@dataclass
class RuleResult:
    rule_id: str
    status: str
    reason: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    rule_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        status = normalize_status(self.status)
        if status == STATUS_SKIPPED and not str(self.reason or "").strip():
            raise ValueError(f"SKIPPED requires reason for rule_id={self.rule_id}")
        return {
            "rule_id": self.rule_id,
            "status": status,
            "reason": self.reason,
            "detail": dict(self.detail),
            "rule_version": int(self.rule_version),
        }


def _finite(value: Any) -> float | None:
    # bool is an int subclass in Python, but it is never a valid traffic value.
    if isinstance(value, bool) or type(value).__name__ == "bool_":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def evaluate_value_threshold(
    value: float,
    params: dict[str, Any],
    *,
    rule_version: int = 1,
) -> RuleResult:
    """LIVE rule: compare value against explicit thresholds (no guessed globals)."""
    rid = RULE_VALUE_THRESHOLD
    if not params.get("enabled", False):
        return RuleResult(rid, STATUS_SKIPPED, "rule_disabled", rule_version=rule_version)

    comparator = str(params.get("comparator") or "").strip().lower()
    if comparator not in {"gt", "gte", "lt", "lte", "between"}:
        return RuleResult(rid, STATUS_SKIPPED, "no_explicit_threshold", {"comparator": comparator}, rule_version)

    observed = _finite(value)
    if observed is None:
        return RuleResult(rid, STATUS_SKIPPED, "invalid_value", rule_version=rule_version)

    if comparator == "between":
        low = _finite(params.get("low"))
        high = _finite(params.get("high"))
        if low is None or high is None:
            return RuleResult(rid, STATUS_SKIPPED, "no_explicit_threshold", rule_version=rule_version)
        # inclusive bounds
        matched = low <= observed <= high
        # Spec: comparators gt,gte,lt,lte,between — MATCH when condition holds.
        return RuleResult(
            rid,
            STATUS_MATCH if matched else STATUS_NO_MATCH,
            "in_band" if matched else "out_of_band",
            {"value": observed, "low": low, "high": high, "comparator": "between"},
            rule_version=rule_version,
        )

    threshold = _finite(params.get("threshold"))
    if threshold is None:
        return RuleResult(rid, STATUS_SKIPPED, "no_explicit_threshold", rule_version=rule_version)

    ops = {
        "gt": observed > threshold,
        "gte": observed >= threshold,
        "lt": observed < threshold,
        "lte": observed <= threshold,
    }
    matched = bool(ops[comparator])
    return RuleResult(
        rid,
        STATUS_MATCH if matched else STATUS_NO_MATCH,
        "threshold_matched" if matched else "threshold_not_matched",
        {"value": observed, "threshold": threshold, "comparator": comparator},
        rule_version=rule_version,
    )


def evaluate_change_pct(
    current: float,
    previous: float | None,
    params: dict[str, Any],
    *,
    current_ts_ms: int | None = None,
    previous_ts_ms: int | None = None,
    latest_accepted_ts_ms: int | None = None,
    interval_seconds: int = INTERVAL_SECONDS_DEFAULT,
    rule_version: int = 1,
) -> RuleResult:
    """LIVE rule: percent change vs last accepted previous point of same series."""
    rid = RULE_CHANGE_PCT
    if not params.get("enabled", True):
        return RuleResult(rid, STATUS_SKIPPED, "rule_disabled", rule_version=rule_version)

    if latest_accepted_ts_ms is not None and current_ts_ms is not None:
        if int(current_ts_ms) <= int(latest_accepted_ts_ms):
            return RuleResult(
                rid,
                STATUS_SKIPPED,
                "out_of_order",
                {
                    "source_timestamp_ms": int(current_ts_ms),
                    "latest_accepted_timestamp_ms": int(latest_accepted_ts_ms),
                },
                rule_version=rule_version,
            )

    cur = _finite(current)
    if cur is None:
        return RuleResult(rid, STATUS_SKIPPED, "invalid_value", rule_version=rule_version)

    if previous is None or _finite(previous) is None:
        return RuleResult(rid, STATUS_SKIPPED, "previous_missing", rule_version=rule_version)

    prev = float(previous)
    # gap check
    max_gap_slots = params.get("max_comparison_gap_slots")
    if max_gap_slots is not None and previous_ts_ms is not None and current_ts_ms is not None:
        max_gap = _finite(max_gap_slots)
        interval_number = _finite(interval_seconds)
        if (
            max_gap is None
            or max_gap <= 0
            or interval_number is None
            or not interval_number.is_integer()
            or interval_number <= 0
        ):
            return RuleResult(
                rid, STATUS_SKIPPED, "invalid_comparison_gap",
                {"max_comparison_gap_slots": max_gap_slots, "interval_seconds": interval_seconds},
                rule_version=rule_version,
            )
        interval_value = int(interval_number)
        max_gap_ms = max_gap * interval_value * 1000.0
        actual_gap_ms = int(current_ts_ms) - int(previous_ts_ms)
        if actual_gap_ms > max_gap_ms:
            return RuleResult(
                rid,
                STATUS_SKIPPED,
                "previous_too_old",
                {
                    "gap_ms": actual_gap_ms,
                    "max_gap_ms": max_gap_ms,
                    "max_comparison_gap_slots": max_gap,
                },
                rule_version=rule_version,
            )

    eps_raw = params.get("zero_epsilon")
    if eps_raw is None:
        eps_raw = ZERO_EPSILON
    eps = _finite(eps_raw)
    if eps is None or eps <= 0:
        return RuleResult(
            rid, STATUS_SKIPPED, "invalid_zero_epsilon",
            {"zero_epsilon": eps_raw}, rule_version=rule_version,
        )
    alert_zero_raw = params.get("alert_zero_transition", False)
    if not isinstance(alert_zero_raw, bool):
        return RuleResult(
            rid, STATUS_SKIPPED, "invalid_alert_zero_transition",
            {"alert_zero_transition": alert_zero_raw}, rule_version=rule_version,
        )
    alert_zero = alert_zero_raw
    high = _finite(params.get("high_pct"))
    low = _finite(params.get("low_pct"))
    if high is None and low is None:
        return RuleResult(rid, STATUS_SKIPPED, "no_thresholds", rule_version=rule_version)

    prev_abs = abs(prev)
    cur_abs = abs(cur)
    if prev_abs <= eps:
        if cur_abs <= eps:
            return RuleResult(rid, STATUS_NO_MATCH, "both_near_zero", {"epsilon": eps}, rule_version=rule_version)
        if alert_zero:
            return RuleResult(
                rid,
                STATUS_MATCH,
                "zero_transition",
                {"previous": prev, "current": cur, "epsilon": eps},
                rule_version=rule_version,
            )
        return RuleResult(rid, STATUS_NO_MATCH, "previous_near_zero", {"epsilon": eps}, rule_version=rule_version)

    # Scale before subtracting: (cur - prev) can overflow even when
    # the true percentage is small (e.g. +1e308 versus -1e308).
    try:
        change_ratio = (cur / prev_abs) - (prev / prev_abs)
        change_pct = change_ratio * 100.0
    except (OverflowError, ZeroDivisionError):
        change_pct = math.inf
    if not math.isfinite(change_pct):
        return RuleResult(
            rid,
            STATUS_SKIPPED,
            "percentage_overflow",
            {"previous": prev, "current": cur},
            rule_version=rule_version,
        )
    matched = False
    if high is not None and change_pct >= high:
        matched = True
    if low is not None and change_pct <= low:
        matched = True
    return RuleResult(
        rid,
        STATUS_MATCH if matched else STATUS_NO_MATCH,
        "change_pct_matched" if matched else "change_pct_within_band",
        {
            "change_pct": change_pct,
            "previous": prev,
            "current": cur,
            "high_pct": high,
            "low_pct": low,
        },
        rule_version=rule_version,
    )


def evaluate_baseline_median(
    value: float,
    baseline_row: dict[str, Any] | None,
    params: dict[str, Any],
    *,
    rule_version: int = 1,
) -> RuleResult:
    """BASELINE rule: deviation from active READY slot median.

    Two adaptive modes are supported so a Friday 09:30 slot is judged against
    its own learned spread, not a blunt global percent:
      - "percent": fixed high_pct / low_pct around the median (legacy default).
      - "sigma":   (observed - median) / robust_sigma vs sigma_high / sigma_low.
      - "either":  MATCH when either mode triggers.

    ``sigma`` is the per (series, weekday, slot) robust scale learned at
    Baseline build time, so weekday/seasonality is respected at detection time.
    """
    rid = RULE_BASELINE_MEDIAN
    if not params.get("enabled", True):
        return RuleResult(rid, STATUS_SKIPPED, "rule_disabled", rule_version=rule_version)

    if not baseline_row:
        return RuleResult(rid, STATUS_SKIPPED, "baseline_unavailable", rule_version=rule_version)

    status = str(baseline_row.get("status") or "").strip().upper()
    if status == "LINEAGE_MISMATCH":
        return RuleResult(
            rid,
            STATUS_SKIPPED,
            "baseline_query_lineage_mismatch",
            {"baseline_id": baseline_row.get("baseline_id")},
            rule_version=rule_version,
        )
    if status != "READY":
        return RuleResult(
            rid,
            STATUS_SKIPPED,
            "baseline_status_missing" if not status else "slot_not_ready",
            {"status": status or None},
            rule_version=rule_version,
        )

    median = _finite(baseline_row.get("median"))
    if median is None:
        return RuleResult(rid, STATUS_SKIPPED, "median_non_numeric", rule_version=rule_version)
    if median == 0.0:
        return RuleResult(rid, STATUS_SKIPPED, "median_zero", {"median": median}, rule_version=rule_version)

    observed = _finite(value)
    if observed is None:
        return RuleResult(rid, STATUS_SKIPPED, "invalid_value", rule_version=rule_version)

    mode = str(params.get("mode") or "percent").strip().lower()
    if mode not in {"percent", "sigma", "either"}:
        return RuleResult(rid, STATUS_SKIPPED, "invalid_mode", {"mode": mode}, rule_version=rule_version)

    high_pct = _finite(params.get("high_pct"))
    low_pct = _finite(params.get("low_pct"))
    # Prefer the learned per-slot robust scale; fall back to MAD if present.
    sigma = _finite(
        baseline_row.get("sigma")
    ) or _finite(baseline_row.get("robust_sigma")) or _finite(baseline_row.get("mad"))
    sigma_high = _finite(params.get("sigma_high"))
    sigma_low = _finite(params.get("sigma_low"))

    pct_match = False
    pct_dev = None
    if mode in {"percent", "either"}:
        if high_pct is None and low_pct is None:
            return RuleResult(rid, STATUS_SKIPPED, "no_thresholds", rule_version=rule_version)
        # Normalize operands first to avoid overflowing observed - median
        # when both values are large but their relative deviation is ordinary.
        try:
            deviation_pct = (observed / abs(median) - median / abs(median)) * 100.0
        except (OverflowError, ZeroDivisionError):
            deviation_pct = math.inf
        if not math.isfinite(deviation_pct):
            return RuleResult(
                rid,
                STATUS_SKIPPED,
                "percentage_overflow",
                {"median": median, "value": observed},
                rule_version=rule_version,
            )
        pct_dev = deviation_pct
        if high_pct is not None and deviation_pct >= high_pct:
            pct_match = True
        if low_pct is not None and deviation_pct <= low_pct:
            pct_match = True

    sigma_match = False
    sigma_dev = None
    if mode in {"sigma", "either"}:
        if sigma is None or sigma <= 0:
            return RuleResult(rid, STATUS_SKIPPED, "sigma_unavailable", {"median": median}, rule_version=rule_version)
        if sigma_high is None and sigma_low is None:
            return RuleResult(rid, STATUS_SKIPPED, "no_sigma_thresholds", rule_version=rule_version)
        sigma_dev = (observed - median) / sigma
        if sigma_high is not None and sigma_dev >= sigma_high:
            sigma_match = True
        if sigma_low is not None and sigma_dev <= sigma_low:
            sigma_match = True

    matched = pct_match or sigma_match
    return RuleResult(
        rid,
        STATUS_MATCH if matched else STATUS_NO_MATCH,
        "baseline_deviation_matched" if matched else "baseline_within_band",
        {
            "baseline_id": baseline_row.get("baseline_id"),
            "mode": mode,
            "median": median,
            "value": observed,
            "deviation_pct": pct_dev,
            "deviation_sigma": sigma_dev,
            "sigma": sigma,
            "sigma_high": sigma_high,
            "sigma_low": sigma_low,
            "high_pct": high_pct,
            "low_pct": low_pct,
        },
        rule_version=rule_version,
    )


def evaluate_all_canonical(
    *,
    series_id: str,
    value: float,
    rules_by_id: dict[str, dict[str, Any]],
    baseline_row: dict[str, Any] | None = None,
    previous_value: float | None = None,
    previous_ts_ms: int | None = None,
    current_ts_ms: int | None = None,
    latest_accepted_ts_ms: int | None = None,
    interval_seconds: int = INTERVAL_SECONDS_DEFAULT,
) -> list[RuleResult]:
    """Run the three canonical rules with per-series resolved parameters (C2.3).

    Only enabled rules in series scope execute. Every SKIPPED has reason_code.
    """
    results: list[RuleResult] = []

    def _params(rule_id: str) -> tuple[dict[str, Any], int]:
        raw = rules_by_id.get(rule_id) or {}
        params = dict(raw.get("parameters") or raw)
        version = int(raw.get("rule_version") or 1)
        return params, version

    vt_params, vt_ver = _params(RULE_VALUE_THRESHOLD)
    if not vt_params.get("enabled", False):
        results.append(RuleResult(RULE_VALUE_THRESHOLD, STATUS_SKIPPED, "rule_disabled", rule_version=vt_ver))
    else:
        results.append(evaluate_value_threshold(value, vt_params, rule_version=vt_ver))

    cp_params, cp_ver = _params(RULE_CHANGE_PCT)
    if not cp_params.get("enabled", True):
        results.append(RuleResult(RULE_CHANGE_PCT, STATUS_SKIPPED, "rule_disabled", rule_version=cp_ver))
    else:
        results.append(
            evaluate_change_pct(
                value,
                previous_value,
                cp_params,
                current_ts_ms=current_ts_ms,
                previous_ts_ms=previous_ts_ms,
                latest_accepted_ts_ms=latest_accepted_ts_ms,
                interval_seconds=interval_seconds,
                rule_version=cp_ver,
            )
        )

    bm_params, bm_ver = _params(RULE_BASELINE_MEDIAN)
    if not bm_params.get("enabled", True):
        results.append(RuleResult(RULE_BASELINE_MEDIAN, STATUS_SKIPPED, "rule_disabled", rule_version=bm_ver))
    elif not baseline_row:
        results.append(RuleResult(RULE_BASELINE_MEDIAN, STATUS_SKIPPED, "baseline_unavailable", rule_version=bm_ver))
    else:
        results.append(evaluate_baseline_median(value, baseline_row, bm_params, rule_version=bm_ver))

    return results
