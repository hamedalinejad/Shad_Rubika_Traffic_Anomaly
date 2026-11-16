
"""Process one bus point → features → canonical rules → EvaluationStore."""

from __future__ import annotations

import math
import time
from typing import Any

from core.baseline_store import BaselineStore, decision_fields
from core.features import (
    OFF_GRID_TIMESTAMP_REASONS,
    features_from_nearest_grid_timestamp_ms,
    features_from_timestamp_ms,
    grid_timestamp_error,
)
from core.rules.canonical import CANONICAL_RULE_IDS, evaluate_all_canonical
from core.rules.config_rules import resolve_rules_for_series
from core.stores import EvaluationStore


class BaselinePersistenceError(RuntimeError):
    """A baseline-path write failed and the source bus point must be retried."""


class BaselineDecisionError(RuntimeError):
    """A required baseline decision gate failed; do not acknowledge the point."""


def process_point(
    point: dict[str, Any],
    baseline: BaselineStore,
    bl_state: dict[str, Any] | None = None,
    core_cfg: dict[str, Any] | None = None,
    evaluations: EvaluationStore | None = None,
    config_revision: str | None = None,
) -> dict[str, Any]:
    series_id = str(point["series_id"])
    raw_ts = point.get("source_timestamp_ms")
    if raw_ts is None:
        raw_ts = point.get("timestamp_ms")
    raw_value = point.get("value_raw")
    if raw_value is None:
        raw_value = point.get("value")
    if isinstance(raw_value, bool):
        value = math.nan
    else:
        try:
            value = float(raw_value)
        except (TypeError, ValueError, OverflowError):
            value = math.nan
    state: dict[str, Any] = bl_state if bl_state is not None else {}

    # Validate the exact source instant before any integer conversion or
    # freshness comparison. Fractional, boolean, and out-of-range timestamps
    # must never be truncated and then evaluated as a different instant.
    grid_reason = grid_timestamp_error(raw_ts)
    if grid_reason and grid_reason not in OFF_GRID_TIMESTAMP_REASONS:
        return {
            "label": "INVALID_SAMPLE",
            "severity": "none",
            "agree": 0,
            "alert": None,
            "skip_reason": "invalid_source_timestamp",
            "grid_reason": grid_reason,
            "bl_state": state,
            "weekday_index": None,
            "slot_index": None,
        }
    ts = int(raw_ts)
    is_off_grid = grid_reason in OFF_GRID_TIMESTAMP_REASONS

    # The Bus is an audit/raw store, not permission to evaluate arbitrarily old
    # observations as real-time traffic. Judge age at Core processing time.
    freshness_cfg = (core_cfg or {}).get("freshness") or {}
    per_series_freshness = freshness_cfg.get("by_series") or {}
    series_freshness = per_series_freshness.get(series_id) or {}
    max_age_raw = series_freshness.get(
        "max_source_age_seconds", freshness_cfg.get("max_source_age_seconds", 600)
    )
    max_future_raw = series_freshness.get(
        "max_future_skew_seconds", freshness_cfg.get("max_future_skew_seconds", 5)
    )
    try:
        max_source_age = max(0.0, float(max_age_raw))
        max_future_skew = max(0.0, float(max_future_raw))
    except (TypeError, ValueError, OverflowError):
        max_source_age, max_future_skew = 600.0, 5.0
    now_ms = time.time_ns() // 1_000_000
    source_age = (now_ms - ts) / 1000.0
    if source_age > max_source_age or source_age < -max_future_skew:
        return {
            "label": "STALE_SAMPLE",
            "severity": "none",
            "agree": 0,
            "alert": None,
            "skip_reason": (
                "source_data_too_old" if source_age > max_source_age
                else "future_source_timestamp"
            ),
            "source_lag_seconds": source_age,
            "freshness_limit_seconds": max_source_age,
            "max_future_skew_seconds": max_future_skew,
            "bl_state": state,
            "weekday_index": None,
            "slot_index": None,
        }

    # LIVE uses the untouched source timestamp; Baseline uses the nearest
    # 2-minute slot. Multiple raw samples may share a slot without being dropped.
    feat = (
        features_from_nearest_grid_timestamp_ms(ts)
        if is_off_grid
        else features_from_timestamp_ms(ts)
    )

    if not math.isfinite(value):
        return {
            "label": "INVALID_SAMPLE",
            "severity": "none",
            "agree": 0,
            "alert": None,
            "skip_reason": "non_finite_sample_value",
            **(feat or {}),
        }

    # The durable per-series state cursor rejects already-committed or older points.
    try:
        last_completed_ts = int(state.get("last_timestamp_ms") or 0)
    except (TypeError, ValueError, OverflowError):
        last_completed_ts = 0
    if last_completed_ts >= ts:
        return {
            "label": "STALE_SAMPLE",
            "severity": "none",
            "agree": 0,
            "alert": None,
            "skip_reason": "already_completed_timestamp",
            **(feat or {}),
        }

    current_query_identity = str(point.get("query_identity") or "").strip()
    current_query_hash = str(point.get("query_hash") or "").strip().lower()
    baseline_lineage_mismatch: dict[str, str] = {}

    # A versioned Baseline is valid only for the exact Registry query lineage
    # from which it was built. Query files can change while Core stays online,
    # so active.json alone is not a sufficient hot-reload signal.
    try:
        baseline_manifest = baseline.manifest_for_series(series_id)
        if isinstance(baseline_manifest, dict):
            expected_identity = str(baseline_manifest.get("query_identity") or "").strip()
            expected_hash = str(baseline_manifest.get("query_hash") or "").strip().lower()
            if expected_identity and (
                not current_query_identity or expected_identity != current_query_identity
            ):
                baseline_lineage_mismatch["query_identity"] = (
                    f"baseline={expected_identity}; "
                    f"current={current_query_identity or 'unavailable'}"
                )
            if expected_hash and (
                not current_query_hash or expected_hash != current_query_hash
            ):
                baseline_lineage_mismatch["query_hash"] = (
                    f"baseline={expected_hash}; "
                    f"current={current_query_hash or 'unavailable'}"
                )

        if baseline_lineage_mismatch:
            ref = {
                "status": "LINEAGE_MISMATCH",
                "baseline_id": baseline_manifest.get("baseline_id"),
            }
        else:
            ref = (
                baseline.lookup(series_id, feat["weekday_index"], feat["slot_index"])
                if feat is not None else None
            )
    except Exception:
        ref = None

    # Run the canonical Rule set; LIVE rules are independent of Baseline readiness.
    canonical_results = []
    source_lineage_changed = False
    configured_rule_versions: dict[str, int] = {}
    for configured_rule in ((core_cfg or {}).get("_canonical_rules") or []):
        if not isinstance(configured_rule, dict):
            continue
        configured_id = str(configured_rule.get("rule_id") or "")
        raw_version = configured_rule.get("rule_version", 1)
        configured_rule_versions[configured_id] = (
            raw_version if type(raw_version) is int and raw_version >= 1 else 1
        )
    try:
        rules_list = (core_cfg or {}).get("_canonical_rules") or []
        rules_for_series = resolve_rules_for_series(rules_list, series_id) if rules_list else {}
        previous_query_identity = str(state.get("query_identity") or "").strip()
        previous_query_hash = str(state.get("query_hash") or "").strip().lower()
        has_previous_sample = state.get("last_timestamp_ms") is not None

        # A percentage comparison is meaningful only when both samples came
        # from the same Registry query definition. Keep the timestamp cursor
        # for ordering/idempotency, but reset the comparison pair when lineage
        # changes or when an old checkpoint has no lineage to prove continuity.
        source_lineage_changed = bool(
            (previous_query_identity and current_query_identity
             and previous_query_identity != current_query_identity)
            or (previous_query_hash and current_query_hash
                and previous_query_hash != current_query_hash)
            or (has_previous_sample and (not previous_query_identity or not current_query_identity))
            or (has_previous_sample and (not previous_query_hash or not current_query_hash))
        )
        prev_val = None if source_lineage_changed else state.get("last_value")
        prev_ts = None if source_lineage_changed else state.get("last_timestamp_ms")
        latest_acc = state.get("latest_accepted_timestamp_ms", state.get("last_timestamp_ms"))
        source_intervals = (core_cfg or {}).get("_source_interval_seconds_by_series") or {}
        interval_raw = source_intervals.get(series_id)
        if interval_raw is None:
            interval_raw = int(((core_cfg or {}).get("time") or {}).get("slot_minutes") or 2) * 60
        if isinstance(interval_raw, bool):
            raise ValueError(f"source interval for {series_id} must be a positive integer")
        try:
            interval_number = float(interval_raw)
            interval_s = int(interval_raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"source interval for {series_id} must be a positive integer") from exc
        if not math.isfinite(interval_number) or interval_number != interval_s or interval_s <= 0:
            raise ValueError(f"source interval for {series_id} must be a positive integer")
        canonical_results = [
            r.to_dict()
            for r in evaluate_all_canonical(
                series_id=series_id,
                value=value,
                rules_by_id=rules_for_series,
                baseline_row=decision_fields(ref) if isinstance(ref, dict) else None,
                previous_value=float(prev_val) if prev_val is not None else None,
                previous_ts_ms=int(prev_ts) if prev_ts is not None else None,
                current_ts_ms=int(ts),
                latest_accepted_ts_ms=int(latest_acc) if latest_acc is not None else None,
                interval_seconds=interval_s,
            )
        ]
        # Advance previous state only for in-order finite samples
        if math.isfinite(value) and (latest_acc is None or int(ts) > int(latest_acc)):
            state["last_value"] = float(value)
            state["last_timestamp_ms"] = int(ts)
            state["latest_accepted_timestamp_ms"] = int(ts)
            if current_query_identity:
                state["query_identity"] = current_query_identity
            if current_query_hash:
                state["query_hash"] = current_query_hash
            elif source_lineage_changed:
                # Never carry a previous query's hash into a new lineage.
                state.pop("query_hash", None)
    except Exception as exc:
        # An engine failure is an ERROR decision, never a false NO_MATCH.
        error_reason = f"evaluation_engine_error:{type(exc).__name__}:{exc}"
        canonical_results = [
            {
                "rule_id": rule_id,
                "status": "ERROR",
                "reason": error_reason,
                "detail": {"error_type": type(exc).__name__},
                "rule_version": configured_rule_versions.get(rule_id, 1),
            }
            for rule_id in CANONICAL_RULE_IDS
        ]


    if evaluations is not None and canonical_results:
        eval_rows = []
        for item in canonical_results:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("rule_id") or "")
            if rid.startswith("_"):
                continue
            family = "live" if rid.startswith("live.") else ("baseline" if rid.startswith("baseline.") else "")
            detail = dict(item.get("detail")) if isinstance(item.get("detail"), dict) else {}
            detail["grid_status"] = "off_grid" if is_off_grid else "on_grid"
            detail["bus_table"] = point.get("_table") or point.get("bus_table")
            detail["query_identity"] = point.get("query_identity") or ""
            detail["query_hash"] = point.get("query_hash") or ""
            detail["source_lineage_changed"] = bool(source_lineage_changed)
            detail["baseline_lineage_mismatch"] = dict(baseline_lineage_mismatch) or None
            detail["baseline_slot_timestamp_ms"] = feat.get("baseline_slot_timestamp_ms")
            detail["baseline_slot_offset_ms"] = feat.get("baseline_slot_offset_ms")
            eval_rows.append({
                "series_id": series_id,
                "source_timestamp_ms": int(ts),
                "collected_at_utc": point.get("collected_at_utc"),
                "rule_id": rid,
                "family": family,
                "rule_version": int(item.get("rule_version") or 1),
                "result": str(item.get("status") or "ERROR"),
                "actual_value": value if math.isfinite(value) else None,
                "previous_value": detail.get("previous") if family == "live" else None,
                "baseline_id": (ref or {}).get("baseline_id") if family == "baseline" and isinstance(ref, dict) else None,
                "threshold": detail,
                "reason_code": item.get("reason"),
                "reason_text": item.get("reason"),
                "config_revision": config_revision,
                "point_id": point.get("id") or point.get("bus_id"),
                "bus_table": point.get("_table") or point.get("bus_table"),
                "query_identity": point.get("query_identity") or "",
                "query_hash": point.get("query_hash") or "",
                "grid_status": detail["grid_status"],
                "detail": detail,
            })
        try:
            evaluations.save_many(eval_rows)
        except Exception as exc:
            # C3.1.3: do not ACK — raise so worker retries / quarantines
            raise BaselinePersistenceError(
                f"evaluation batch commit failed: {type(exc).__name__}: {exc}"
            ) from exc
    # C1.4.3: legacy L2/L3/L4 + policy consensus removed from runtime.
    # Canonical rule results already computed and persisted above.
    match_rules = [
        r for r in (canonical_results or [])
        if isinstance(r, dict) and str(r.get("status")) == "MATCH"
    ]
    error_rules = [
        r for r in (canonical_results or [])
        if isinstance(r, dict) and str(r.get("status")) == "ERROR"
    ]
    evaluated_rules = [
        r for r in (canonical_results or [])
        if isinstance(r, dict) and str(r.get("status")) in {"MATCH", "NO_MATCH"}
    ]
    if error_rules:
        label = "ERROR"
    elif match_rules:
        label = "MATCH"
    elif evaluated_rules:
        label = "NO_MATCH"
    else:
        # Do not report a clean NO_MATCH when every rule was skipped and no
        # effective anomaly decision was made for this source point.
        label = "SKIPPED"
    severity = "none"  # The product has no Alert severity lifecycle.

    return {
        "label": label,
        "severity": severity,
        "agree": len(match_rules),
        "alert": None,
        "canonical_rules": canonical_results,
        "bl_state": state,
        "weekday_index": feat.get("weekday_index") if feat is not None else None,
        "slot_index": feat.get("slot_index") if feat is not None else None,
        "baseline_slot_timestamp_ms": feat.get("baseline_slot_timestamp_ms") if feat is not None else None,
        "baseline_slot_offset_ms": feat.get("baseline_slot_offset_ms") if feat is not None else None,
    }


