
"""Process one bus point → features → detectors → policy → stores."""

from __future__ import annotations

import math
from typing import Any

from core.baseline_store import MIN_BASELINE_READY_SAMPLES, BaselineStore, decision_fields
from core.features import GridTimestampError, features_from_timestamp_ms
from core.rules.canonical import evaluate_all_canonical
from core.rules.config_rules import resolve_rules_for_series
from core.stores import AlertStore, DetectionStore, EvaluationStore


class BaselinePersistenceError(RuntimeError):
    """A baseline-path write failed and the source bus point must be retried."""


class BaselineDecisionError(RuntimeError):
    """A required baseline decision gate failed; do not acknowledge the point."""


def _save_detection(detections: DetectionStore, record: dict[str, Any]) -> None:
    detail = record.get("detail")
    if not isinstance(detail, dict):
        detail = {}
    detail["pipeline_completion_version"] = 4
    detail["pipeline_completed"] = True
    record["detail"] = detail
    try:
        saved = detections.save(record)
        if saved is False:
            upgrade = getattr(detections, "upgrade_incomplete_timestamp", None)
            if callable(upgrade) and upgrade(record):
                return
            completed = getattr(detections, "is_completed_timestamp", None)
            if callable(completed) and completed(
                str(record["series_id"]), int(record["timestamp_ms"])
            ):
                return
            raise RuntimeError(
                "a Detection row already exists for this timestamp but could not be safely upgraded"
            )
    except Exception as exc:
        raise BaselinePersistenceError(f"baseline detection persistence failed: {exc}") from exc


def process_point(
    point: dict[str, Any],
    series_cfg: dict[str, Any],
    baseline: BaselineStore,
    detections: DetectionStore,
    alerts: AlertStore,
    bl_state: dict[str, Any] | None = None,
    multi_window: Any | None = None,
    core_cfg: dict[str, Any] | None = None,
    evaluations: EvaluationStore | None = None,
    config_revision: str | None = None,
) -> dict[str, Any]:
    series_id = str(point["series_id"])
    ts = int(point.get("source_timestamp_ms", point["timestamp_ms"]))
    try:
        value = float(point["value"])
    except (TypeError, ValueError, OverflowError):
        value = math.nan
    state: dict[str, Any] = bl_state if bl_state is not None else {}
    try:
        feat = features_from_timestamp_ms(ts)
    except GridTimestampError as exc:
        if not math.isfinite(value):
            return {
                "label": "INVALID_SAMPLE",
                "severity": "none",
                "agree": 0,
                "alert": None,
                "skip_reason": "non_finite_sample_value",
                "grid_reason": str(exc),
                "weekday_index": None,
                "slot_index": None,
            }
        state_after = dict(state)
        state_after["anom_streak"] = 0
        state_after["direction"] = None
        state_after["ok_streak"] = 0
        state_after["last_timestamp_ms"] = ts
        detail = {
            "skip_reason": "off_grid_timestamp",
            "grid_reason": str(exc),
            "grid_status": "invalid",
            "baseline_state_after": state_after,
        }
        export_window = getattr(multi_window, "export_series_state", None)
        detail["multi_window_state_after"] = (
            export_window(series_id) if callable(export_window) else None
        )
        _save_detection(detections, {
            "bus_id": point.get("id"),
            "series_id": series_id,
            "timestamp_ms": ts,
            "value": value,
            "weekday_index": None,
            "slot_index": None,
            "label": "SKIPPED",
            "severity": "none",
            "agree": 0,
            "baseline_status": "INVALID_GRID",
            "detail": detail,
        })
        state.clear()
        state.update(state_after)
        return {
            "label": "SKIPPED",
            "severity": "none",
            "agree": 0,
            "alert": None,
            "skip_reason": "off_grid_timestamp",
            "grid_reason": str(exc),
            "bl_state": state,
            "weekday_index": None,
            "slot_index": None,
        }

    if not math.isfinite(value):
        return {
            "label": "INVALID_SAMPLE",
            "severity": "none",
            "agree": 0,
            "alert": None,
            "skip_reason": "non_finite_sample_value",
            **feat,
        }

    # The durable state cursor is the primary replay guard. Detection rows
    # also carry a completion marker because a process can crash after the
    # DetectionStore commit but before its state checkpoint is saved.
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
            **feat,
        }

    latest_timestamp = getattr(detections, "latest_timestamp", None)
    if callable(latest_timestamp):
        latest = latest_timestamp(series_id)
        if latest is not None and ts < int(latest):
            return {
                "label": "STALE_SAMPLE",
                "severity": "none",
                "agree": 0,
                "alert": None,
                "skip_reason": "out_of_order_timestamp",
                **feat,
            }
        if latest is not None and ts == int(latest):
            completed_getter = getattr(detections, "completed_record", None)
            completed_record = (
                completed_getter(series_id, ts) if callable(completed_getter) else None
            )
            is_completed = getattr(detections, "is_completed_timestamp", None)
            completed = completed_record is not None or (
                callable(is_completed) and is_completed(series_id, ts)
            )
            if completed:
                # Recover the exact Baseline state associated with the committed
                # point when the process crashed after Detection persistence but
                # before the Worker checkpoint reached SQLite.
                stored_detail = completed_record.get("detail") if isinstance(completed_record, dict) else {}
                state_snapshot = (
                    stored_detail.get("baseline_state_after")
                    if isinstance(stored_detail, dict) else None
                )
                if isinstance(state_snapshot, dict):
                    state.clear()
                    state.update(state_snapshot)
                window_snapshot = (
                    stored_detail.get("multi_window_state_after")
                    if isinstance(stored_detail, dict) else None
                )
                restore_window = getattr(multi_window, "restore_series_state", None)
                if isinstance(window_snapshot, dict) and callable(restore_window):
                    restore_window(series_id, window_snapshot)
                return {
                    "label": "STALE_SAMPLE",
                    "severity": "none",
                    "agree": 0,
                    "alert": None,
                    "skip_reason": "completed_detection_record",
                    "bl_state": state,
                    **feat,
                }

    ref = baseline.lookup(series_id, feat["weekday_index"], feat["slot_index"])
    if ref is None:
        detail = {
            "error": "baseline_missing_slot",
            "rule": "baseline_detect",
            "series_id": series_id,
            "features": feat,
        }
        state_after = dict(state)
        # A missing/insufficient Baseline observation breaks consecutive
        # anomaly evidence. Keep an existing alert open for investigation, but
        # never carry its escalation streak across a period without a trusted
        # historical reference.
        state_after["anom_streak"] = 0
        state_after["direction"] = None
        state_after["ok_streak"] = 0
        state_after["last_timestamp_ms"] = ts
        detail["baseline_state_after"] = state_after
        export_window = getattr(multi_window, "export_series_state", None)
        detail["multi_window_state_after"] = (
            export_window(series_id) if callable(export_window) else None
        )
        _save_detection(detections,
            {
                "bus_id": point.get("id"),
                "series_id": series_id,
                "timestamp_ms": ts,
                "value": value,
                "weekday_index": feat["weekday_index"],
                "slot_index": feat["slot_index"],
                "label": "NO_BASELINE",
                "severity": "none",
                "agree": 0,
                "baseline_status": "MISSING",
                "detail": detail,
            }
        )
        state.clear()
        state.update(state_after)
        return {"label": "NO_BASELINE", "severity": "none", "alert": None, "bl_state": state, **feat}

    # BaselineStore always normalizes status. Treat missing status from a
    # legacy/custom source as insufficient rather than implicitly READY.
    status_bl = str(ref.get("status") or "INSUFFICIENT").strip().upper()
    if status_bl != "READY":
        detail = {
            "baseline": {
                "status": status_bl,
                "count": ref.get("count"),
                "min_samples_ready": MIN_BASELINE_READY_SAMPLES,
                "status_inferred": bool(ref.get("status_inferred", False)),
                "status_downgrade_reason": ref.get("status_downgrade_reason"),
            },
        }
        state_after = dict(state)
        # A missing/insufficient Baseline observation breaks consecutive
        # anomaly evidence. Keep an existing alert open for investigation, but
        # never carry its escalation streak across a period without a trusted
        # historical reference.
        state_after["anom_streak"] = 0
        state_after["direction"] = None
        state_after["ok_streak"] = 0
        state_after["last_timestamp_ms"] = ts
        detail["baseline_state_after"] = state_after
        export_window = getattr(multi_window, "export_series_state", None)
        detail["multi_window_state_after"] = (
            export_window(series_id) if callable(export_window) else None
        )
        _save_detection(
            detections,
            {
                "bus_id": point.get("id"),
                "series_id": series_id,
                "timestamp_ms": ts,
                "value": value,
                "weekday_index": feat["weekday_index"],
                "slot_index": feat["slot_index"],
                "label": "BASELINE_INSUFFICIENT",
                "severity": "none",
                "agree": 0,
                "baseline_status": status_bl,
                "detail": detail,
            },
        )
        state.clear()
        state.update(state_after)
        return {"label": "BASELINE_INSUFFICIENT", "severity": "none", "alert": None, "bl_state": state, **feat}

    # PHASE C canonical rules (parallel to legacy detectors until C1.4.3)
    canonical_results = []
    try:
        rules_list = (core_cfg or {}).get("_canonical_rules") or []
        rules_for_series = resolve_rules_for_series(rules_list, series_id) if rules_list else {}
        prev_val = state.get("last_value")
        prev_ts = state.get("last_timestamp_ms")
        latest_acc = state.get("latest_accepted_timestamp_ms", prev_ts)
        interval_s = int(((core_cfg or {}).get("time") or {}).get("slot_minutes") or 2) * 60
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
    except Exception as exc:
        canonical_results = [{
            "rule_id": "_engine",
            "status": "ERROR",
            "reason": f"{type(exc).__name__}: {exc}",
            "detail": {},
            "rule_version": 0,
        }]


    if evaluations is not None and canonical_results:
        eval_rows = []
        for item in canonical_results:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("rule_id") or "")
            if rid.startswith("_"):
                continue
            family = "live" if rid.startswith("live.") else ("baseline" if rid.startswith("baseline.") else "")
            detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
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
                "detail": detail,
            })
        try:
            evaluations.save_many(eval_rows)
            decision_note = None
        except Exception as exc:
            # C3.1.3: do not ACK — raise so worker retries / quarantines
            raise BaselinePersistenceError(
                f"evaluation batch commit failed: {type(exc).__name__}: {exc}"
            ) from exc
    else:
        decision_note = None

    # C1.4.3: legacy L2/L3/L4 + policy consensus removed from runtime.
    # Canonical rule results already computed and persisted above.
    match_rules = [
        r for r in (canonical_results or [])
        if isinstance(r, dict) and str(r.get("status")) == "MATCH"
    ]
    if match_rules:
        label = "MATCH"
        severity = "none"  # C3.2: no alert lifecycle severity ladder
    else:
        label = "NO_MATCH"
        severity = "none"

    # Persist a lightweight detection row for audit (not alert open/close).
    detection_record = {
        "bus_id": point.get("id"),
        "series_id": series_id,
        "timestamp_ms": ts,
        "value": value if math.isfinite(value) else 0.0,
        "weekday_index": feat.get("weekday_index"),
        "slot_index": feat.get("slot_index"),
        "label": label,
        "severity": severity,
        "agree": len(match_rules),
        "baseline_status": (ref or {}).get("status") if isinstance(ref, dict) else None,
        "detail": {
            "rule": "canonical",
            "canonical_rules": canonical_results,
            "median": (ref or {}).get("median") if isinstance(ref, dict) else None,
            "baseline_count": (ref or {}).get("count") if isinstance(ref, dict) else None,
            "features": feat,
        },
    }
    try:
        _save_detection(detections, detection_record)
    except Exception as exc:
        raise BaselinePersistenceError(f"detection persist failed: {exc}") from exc

    # C3.2: do not open/close AlertStore rows from this path.
    return {
        "label": label,
        "severity": severity,
        "agree": len(match_rules),
        "alert": None,
        "canonical_rules": canonical_results,
        "bl_state": state,
        "weekday_index": feat.get("weekday_index"),
        "slot_index": feat.get("slot_index"),
    }


