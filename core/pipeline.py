
"""Process one bus point → features → detectors → policy → stores."""

from __future__ import annotations

import math
from typing import Any

from core.baseline_store import MIN_BASELINE_READY_SAMPLES, BaselineStore, decision_fields
from core.detectors.base import run_detectors
from core.detectors.registry import get_registry
from core.features import GridTimestampError, features_from_timestamp_ms
from core.policy import evaluate_policy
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

    hits = run_detectors(value, ref, series_cfg.get("detectors") or {}, get_registry())
    decision = evaluate_policy(hits, series_cfg.get("alert_policy") or {})

    detection_record = {
        "bus_id": point.get("id"),
        "series_id": series_id,
        "timestamp_ms": ts,
        "value": value,
        "weekday_index": feat["weekday_index"],
        "slot_index": feat["slot_index"],
        "label": decision["label"],
        "severity": decision["severity"],
        "agree": decision["agree"],
        "baseline_status": status_bl,
        "detail": {
            "rule": "baseline_detect",
            "series_id": series_id,
            "features": feat,
            "decision": decision,
            "median": ref.get("median"),
            "mad": ref.get("mad"),
            "mean": ref.get("mean"),
            "std": ref.get("std"),
            "p10": ref.get("p10"),
            "p25": ref.get("p25"),
            "p75": ref.get("p75"),
            "p90": ref.get("p90"),
            "iqr": ref.get("iqr"),
            "min": ref.get("min"),
            "max": ref.get("max"),
            "baseline_count": ref.get("count"),
            "min_samples_ready": MIN_BASELINE_READY_SAMPLES,
            "status_inferred": bool(ref.get("status_inferred", False)),
            "status_downgrade_reason": ref.get("status_downgrade_reason"),
            "baseline": {
                "count": ref.get("count"),
                "min_samples_ready": MIN_BASELINE_READY_SAMPLES,
                "status_inferred": bool(ref.get("status_inferred", False)),
                "status_downgrade_reason": ref.get("status_downgrade_reason"),
                "median": ref.get("median"),
                "mad": ref.get("mad"),
                "mean": ref.get("mean"),
                "std": ref.get("std"),
                "p10": ref.get("p10"),
                "p25": ref.get("p25"),
                "p75": ref.get("p75"),
                "p90": ref.get("p90"),
                "iqr": ref.get("iqr"),
                "min": ref.get("min"),
                "max": ref.get("max"),
                "status": status_bl or "READY",
            },
        },
    }

    alert_action = None
    final_severity = "none"
    alert_detail: dict[str, Any] | None = None
    alert_title: str | None = None
    pending_notification: str | None = None
    # Baseline alerts are independently keyed by series_id:direction:rule
    # so a baseline recovery cannot resolve unrelated rules using the same direction.
    baseline_directions = ("HIGH", "LOW", "MIXED")
    policy = series_cfg.get("alert_policy") or {}
    warn_after = max(1, int(policy.get("warn_after_hits", 1)))
    crit_after = max(warn_after, int(policy.get("critical_after_hits", 2)))
    resolve_after = max(1, int(policy.get("resolve_after_ok_hits", 2)))

    if decision.get("should_alert"):
        direction = str(decision.get("direction") or ("HIGH" if "HIGH" in decision["label"] else "LOW"))
        critical_eligible = bool(decision.get("critical_eligible", False))
        # A same-direction warning consensus is a supported source observation,
        # even while alert warm-up is pending. Seed the three Baseline direction
        # windows only now; the selected direction is promoted to a breach only
        # when it is also eligible for Critical detector consensus.
        if multi_window is not None:
            multi_window.begin_baseline_observation(series_id, ts)
            multi_window.record(
                series_id,
                direction,
                breached=critical_eligible,
                timestamp_ms=ts,
            )
        if "MIXED" in decision["label"]:
            direction = "MIXED"
        median = ref.get("median")
        mad = ref.get("mad")
        p10 = ref.get("p10")
        p90 = ref.get("p90")
        try:
            median_f = float(median) if median is not None else None
        except (TypeError, ValueError):
            median_f = None
        dev_pct = None
        if median_f not in (None, 0.0):
            dev_pct = (value - median_f) / abs(median_f) * 100.0
        det_cfg = series_cfg.get("detectors") or {}
        l1 = det_cfg.get("l1_pct") or {}
        l2 = det_cfg.get("l2_robust_z") or {}
        high_pct = l1.get("high_pct") if l1.get("enabled", True) else None
        low_pct = l1.get("low_pct") if l1.get("enabled", True) else None
        z_thr = l2.get("z_threshold") if l2.get("enabled", True) else None

        state["ok_streak"] = 0
        prev_dir = state.get("direction")
        reversal_resolved = 0
        reversal_directions: list[str] = []
        # Do not rely only on the in-memory streak direction: a process can
        # restart after an alert write but before its engine checkpoint. Resolve
        # every opposite-direction Baseline alert from durable AlertStore state.
        for old_direction in baseline_directions:
            if old_direction == direction:
                continue
            reversal_detail = {
                "rule": "baseline_detect",
                "reason": "direction_reversed",
                "previous_direction": old_direction,
                "new_direction": direction,
                "timestamp_ms": ts,
                "value": value,
            }
            try:
                resolved_count = int(
                    alerts.resolve_if_open(
                        series_id,
                        old_direction,
                        detail=reversal_detail,
                        rule="baseline_detect",
                    ) or 0
                )
            except Exception as exc:
                raise BaselinePersistenceError(
                    f"rule-scoped baseline reversal resolution failed for {series_id}/{old_direction}: {exc}"
                ) from exc
            if resolved_count:
                reversal_directions.append(old_direction)
                reversal_resolved += resolved_count

        state_reversed = bool(prev_dir and str(prev_dir) != direction)
        durable_reversed = bool(reversal_directions)
        if state_reversed or durable_reversed:
            # Reset after a change proven by either the persisted series state
            # or an opposite-direction open Baseline alert in AlertStore.
            state["anom_streak"] = 1
        else:
            state["anom_streak"] = int(state.get("anom_streak") or 0) + 1
        state["direction"] = direction
        streak = int(state["anom_streak"])

        if streak < warn_after:
            alert_action = f"pending_hits:{streak}/{warn_after}"
        else:
            # A detector-policy consensus is only a CRITICAL candidate. The
            # configured consecutive-hit threshold is an independent gate.
            severity = (
                "critical"
                if critical_eligible and streak >= crit_after
                else "warning"
            )
            dev_bit = f"{dev_pct:+.1f}% vs slot median" if dev_pct is not None else "median deviation unavailable"
            med_bit = f"slot median={median_f:,.0f}" if median_f is not None else "slot median unavailable"
            band_bit = ""
            if p10 is not None and p90 is not None:
                try:
                    band_bit = f", historical P10–P90={float(p10):,.0f}–{float(p90):,.0f}"
                except (TypeError, ValueError):
                    band_bit = ""
            flags_s = ", ".join(decision.get("flags") or [])
            method_count = int(decision.get("evaluated_methods") or 0)
            opposing = decision.get("opposing_detectors") or []
            detector_votes = decision.get("hits") or []
            vote_summary = "; ".join(
                f"{item.get('detector_id', 'unknown')}={item.get('status', 'UNKNOWN')} "
                f"({item.get('reason', 'no reason supplied')})"
                for item in detector_votes if isinstance(item, dict)
            ) or "no detector vote details available"
            skipped = decision.get("skipped_detectors") or []
            ok_detectors = decision.get("ok_detectors") or []
            critical_blockers = decision.get("critical_blockers") or []
            policy_meta = decision.get("policy") or {}
            critical_when = str(policy_meta.get("critical_when") or "all_agree")
            title = (
                f"{series_id}: BASELINE {direction} — value={value:,.0f} "
                f"({dev_bit}; {med_bit}{band_bit}); "
                f"same-direction consensus={decision['agree']}/{decision.get('configured_methods', method_count)} "
                f"[{flags_s}]; consecutive hits={streak}/{crit_after}; severity={severity}"
            )
            explanation = (
                f"{title}. The sample is compared with the READY historical baseline for "
                f"weekday index {feat['weekday_index']} and two-minute slot {feat['slot_index']} "
                f"({feat['datetime_iran']}, Iran time). "
                f"Baseline readiness: {status_bl or 'READY'} with {ref.get('count', 'unknown')} samples "
                f"(minimum {MIN_BASELINE_READY_SAMPLES} required); readiness was "
                f"{'inferred from sample count' if ref.get('status_inferred') else 'explicitly reported by the baseline file'}. "
                f"Same-direction votes supporting {direction}: {decision['agree']}; "
                f"evaluable methods: {method_count}; enabled methods: {decision.get('configured_methods', method_count)}. "
                f"Detector results: {vote_summary}. "
                f"Normal votes: {', '.join(ok_detectors) if ok_detectors else 'none'}; "
                f"opposing votes: {', '.join(opposing) if opposing else 'none'}; "
                f"skipped methods: {', '.join(skipped) if skipped else 'none'}. "
                f"WARNING requires {warn_after} consecutive supported anomaly observations. "
                f"CRITICAL requires {crit_after} consecutive observations and the "
                f"'{critical_when}' consensus rule. "
                f"{'Critical consensus is eligible.' if critical_eligible else 'Critical consensus is NOT eligible: ' + ('; '.join(critical_blockers) if critical_blockers else 'the configured all-method condition is not met') + '.'}"
            )
            if state_reversed or durable_reversed:
                previous_direction_label = (
                    str(prev_dir) if state_reversed
                    else ", ".join(reversal_directions)
                )
                explanation += (
                    f" Direction reversal confirmed: previous direction(s) "
                    f"{previous_direction_label} were resolved before opening/continuing "
                    f"{direction} detection (resolved {reversal_resolved} existing alert(s)); "
                    f"consecutive-hit count restarted at 1/{warn_after} warning and "
                    f"{crit_after} Critical."
                )
            over_pp = None
            if dev_pct is not None and direction == "HIGH" and high_pct is not None:
                try:
                    over_pp = float(dev_pct) - float(high_pct)
                except (TypeError, ValueError):
                    over_pp = None
            if dev_pct is not None and direction == "LOW" and low_pct is not None:
                try:
                    over_pp = float(low_pct) - float(dev_pct)
                except (TypeError, ValueError):
                    over_pp = None
            if multi_window is not None:
                try:
                    severity, mw_meta = multi_window.adjust_severity(
                        series_id,
                        direction,
                        severity,
                        force_record_breach=critical_eligible,
                        timestamp_ms=ts,
                    )
                    if mw_meta.get("demoted_from"):
                        title = f"{title} [multi-window confirmation pending]"
                    if mw_meta.get("multi_window_enabled"):
                        short_observations = int(mw_meta.get("short_observations") or 0)
                        long_observations = int(mw_meta.get("long_observations") or 0)
                        window_evidence = (
                            f"short window {mw_meta.get('short_hits', 0)}/{mw_meta.get('short_slots', 0)} "
                            f"breaches across {short_observations}/{mw_meta.get('short_slots', 0)} observations "
                            f"(requires {mw_meta.get('min_short', 0)} breaches and a full window); "
                            f"long window {mw_meta.get('long_hits', 0)}/{mw_meta.get('long_slots', 0)} "
                            f"breaches across {long_observations}/{mw_meta.get('long_slots', 0)} observations "
                            f"(requires {mw_meta.get('min_long', 0)} breaches and a full window)"
                        )
                        if not critical_eligible:
                            explanation += (
                                f" Multi-window is diagnostic only for this sample ({window_evidence}); "
                                f"it cannot override blocked detector consensus: "
                                f"{'; '.join(critical_blockers) if critical_blockers else 'same-direction Critical consensus is not eligible'}."
                            )
                        elif not mw_meta.get("confirmed"):
                            explanation += (
                                f" Multi-window confirmation has NOT passed ({window_evidence}). "
                                f"Critical escalation is withheld until both complete windows meet their breach counts."
                            )
                        elif streak < crit_after:
                            explanation += (
                                f" Multi-window confirmation has passed ({window_evidence}), "
                                f"but Critical is still waiting for {crit_after} consecutive detector-consensus hits "
                                f"(currently {streak}/{crit_after})."
                            )
                        elif severity == "critical":
                            explanation += (
                                f" All Critical gates have passed: detector consensus, {streak}/{crit_after} "
                                f"consecutive hits, and multi-window confirmation ({window_evidence})."
                            )
                        else:
                            explanation += (
                                f" Detector consensus, hit count and Multi-window counters are satisfied "
                                f"({window_evidence}), but the configured Multi-window severity policy "
                                f"has set the final severity to {severity.upper()}."
                            )
                except Exception as exc:
                    raise BaselineDecisionError(
                        f"baseline multi-window gate failed for {series_id}: {exc}"
                    ) from exc
            else:
                mw_meta = {}

            critical_escalation_blockers = list(critical_blockers) if not critical_eligible else []
            if critical_eligible and streak < crit_after:
                critical_escalation_blockers.append(
                    f"consecutive_detector_consensus_hits:{streak}/{crit_after}"
                )
            if (
                mw_meta.get("multi_window_enabled")
                and not mw_meta.get("confirmed")
                and "multi_window_confirmation_not_met" not in critical_escalation_blockers
            ):
                critical_escalation_blockers.append("multi_window_confirmation_not_met")

            if not critical_eligible:
                critical_escalation_state = "blocked_by_detector_consensus"
            else:
                waiting_hits = streak < crit_after
                waiting_window = bool(
                    mw_meta.get("multi_window_enabled") and not mw_meta.get("confirmed")
                )
                if waiting_hits and waiting_window:
                    critical_escalation_state = "waiting_for_consecutive_hits_and_multi_window"
                elif waiting_hits:
                    critical_escalation_state = "waiting_for_consecutive_hits"
                elif waiting_window:
                    critical_escalation_state = "waiting_for_multi_window"
                elif severity == "critical":
                    critical_escalation_state = "critical"
                else:
                    critical_escalation_state = f"final_severity_{severity}"

            final_severity = severity
            alert_title = title
            alert_detail = {
                "rule": "baseline_detect",
                "source": "baseline",
                "series_id": series_id,
                "direction": direction,
                "previous_direction": (
                    str(prev_dir) if state_reversed
                    else ", ".join(reversal_directions) if durable_reversed
                    else None
                ),
                "reversal_directions": reversal_directions,
                "reversal_resolved_alerts": reversal_resolved,
                "timestamp_ms": ts,
                "value": value,
                "agree": decision["agree"],
                "configured_methods": decision.get("configured_methods", method_count),
                "evaluated_methods": method_count,
                "active_methods": decision.get("active_methods"),
                "flags": decision["flags"],
                "ok_detectors": ok_detectors,
                "opposing_detectors": opposing,
                "skipped_detectors": skipped,
                "label": decision["label"],
                "decision_reason": decision.get("decision_reason"),
                "severity": severity,
                "explanation": explanation,
                "critical_eligible": critical_eligible,
                "critical_blockers": critical_blockers,
                "critical_when": critical_when,
                "critical_escalation_state": critical_escalation_state,
                "critical_escalation_blockers": critical_escalation_blockers,
                "warn_after_hits": warn_after,
                "critical_after_hits": crit_after,
                "resolve_after_ok_hits": resolve_after,
                "current_consecutive_hits": streak,
                "percent_vs_median": round(dev_pct, 3) if dev_pct is not None else None,
                "over_threshold_pp": round(over_pp, 3) if over_pp is not None else None,
                "threshold_high_pct": high_pct,
                "threshold_low_pct": low_pct,
                "threshold_z": z_thr,
                "datetime_iran": feat["datetime_iran"],
                "weekday_index": feat["weekday_index"],
                "slot_index": feat["slot_index"],
                "median": median,
                "mad": mad,
                "mean": ref.get("mean"),
                "std": ref.get("std"),
                "p10": p10,
                "p25": ref.get("p25"),
                "p75": ref.get("p75"),
                "p90": p90,
                "iqr": ref.get("iqr"),
                "min": ref.get("min"),
                "max": ref.get("max"),
                "baseline_status": status_bl or "READY",
                "baseline_count": ref.get("count"),
                "min_samples_ready": MIN_BASELINE_READY_SAMPLES,
                "status_inferred": bool(ref.get("status_inferred", False)),
                "status_downgrade_reason": ref.get("status_downgrade_reason"),
                "anom_streak": streak,
                "multi_window": mw_meta,
                "hits": detector_votes,
                "decision": decision,
            }
            try:
                alert_action = alerts.open_or_touch(
                    series_id=series_id,
                    direction=direction,
                    severity=severity,
                    title=title,
                    detail=alert_detail,
                )
            except Exception as exc:
                raise BaselinePersistenceError(f"baseline alert persistence failed: {exc}") from exc

            # Notify only after the final alert and matching detection record
            # have both been committed successfully.
            if alert_action in ("opened", "updated"):
                pending_notification = alert_action
    elif decision["label"] == "NORMAL":
        # NORMAL is a supported, sufficiently voted observation. It occupies
        # each Baseline direction window as a non-breach; INSUFFICIENT,
        # INCONCLUSIVE and DISABLED observations deliberately do not.
        if multi_window is not None:
            multi_window.begin_baseline_observation(series_id, ts)
        # Only positive, sufficiently supported in-band evidence advances
        # recovery. SKIP/INSUFFICIENT/INCONCLUSIVE must never resolve alerts.
        state["anom_streak"] = 0
        state["direction"] = None
        state["ok_streak"] = int(state.get("ok_streak") or 0) + 1
        if int(state["ok_streak"]) >= resolve_after:
            resolved = 0
            try:
                for direction in baseline_directions:
                    resolved += int(
                        alerts.resolve_if_open(
                            series_id,
                            direction,
                            detail={"rule": "baseline_detect", "reason": "within_threshold"},
                            rule="baseline_detect",
                        ) or 0
                    )
            except Exception as exc:
                raise BaselinePersistenceError(f"baseline alert resolution failed: {exc}") from exc
            alert_action = f"resolved:{resolved}" if resolved else "none"
            if resolved:
                state["ok_streak"] = 0
        else:
            alert_action = f"ok_pending_resolve:{state.get('ok_streak', 0)}/{resolve_after}"
    elif decision["label"] in ("INSUFFICIENT", "NO_DETECTORS") or decision["label"].startswith("INCONCLUSIVE_"):
        # This observation is not a recovery vote and must not resolve an
        # existing alert. It does, however, break a consecutive-anomaly run;
        # otherwise anomalies separated by an inconclusive point could be
        # escalated as if they were consecutive.
        state["anom_streak"] = 0
        state["direction"] = None
        state["ok_streak"] = 0
        alert_action = f"no_resolve:{decision['label']}"
    elif decision["label"] == "DISABLED":
        # Turning a per-series policy off must break any pending escalation
        # streak. Keep existing alerts open; disabled is not recovery evidence.
        state["anom_streak"] = 0
        state["direction"] = None
        state["ok_streak"] = 0
        alert_action = "no_resolve:DISABLED"
    else:
        alert_action = "none"

    # Persist one final detection record only after the alert transition has
    # succeeded. This keeps alert failures retryable: an uncommitted alert must
    # not be hidden by a detection timestamp written earlier in the transaction.
    detection_record["severity"] = final_severity
    detection_detail = detection_record.get("detail")
    if not isinstance(detection_detail, dict):
        detection_detail = {}
    detection_detail["final_severity"] = final_severity
    detection_detail["alert_action"] = alert_action
    if alert_title is not None:
        detection_detail["alert_title"] = alert_title
    if alert_detail is not None:
        detection_detail["alert_detail"] = alert_detail
    state_after = dict(state)
    state_after["last_timestamp_ms"] = ts
    detection_detail["baseline_state_after"] = state_after
    export_window = getattr(multi_window, "export_series_state", None)
    detection_detail["multi_window_state_after"] = (
        export_window(series_id) if callable(export_window) else None
    )
    detection_record["detail"] = detection_detail
    _save_detection(detections, detection_record)
    state.clear()
    state.update(state_after)

    # Webhook delivery is best-effort, but only starts after both durable writes.
    if core_cfg is not None and pending_notification and alert_detail is not None:
        try:
            from core.notify import notify_alert_event
            notify_alert_event(
                core_cfg,
                event=pending_notification,
                series_id=series_id,
                direction=str(alert_detail.get("direction") or ""),
                severity=final_severity,
                title=alert_title or str(alert_detail.get("explanation") or ""),
                detail=alert_detail,
            )
        except Exception:
            pass

    # The completion cursor was committed as part of baseline_state_after
    # and is now reflected in the in-memory state.
    return {
        "label": decision["label"],
        "severity": final_severity,
        "agree": decision["agree"],
        "alert": alert_action,
        "bl_state": state,
        **feat,
    }
