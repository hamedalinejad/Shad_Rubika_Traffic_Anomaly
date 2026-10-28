
"""Process one bus point → features → detectors → policy → stores."""

from __future__ import annotations

from typing import Any

from core.baseline_store import BaselineStore
from core.detectors.base import run_detectors
from core.detectors.registry import get_registry
from core.features import features_from_timestamp_ms
from core.policy import evaluate_policy
from core.stores import AlertStore, DetectionStore


def process_point(
    point: dict[str, Any],
    series_cfg: dict[str, Any],
    baseline: BaselineStore,
    detections: DetectionStore,
    alerts: AlertStore,
) -> dict[str, Any]:
    series_id = str(point["series_id"])
    ts = int(point["timestamp_ms"])
    value = float(point["value"])
    feat = features_from_timestamp_ms(ts)

    ref = baseline.lookup(series_id, feat["weekday_index"], feat["slot_index"])
    if ref is None:
        detail = {
            "error": "baseline_missing_slot",
            "rule": "baseline_detect",
            "series_id": series_id,
            "features": feat,
        }
        detections.save(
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
        return {"label": "NO_BASELINE", "alert": None, **feat}

    status_bl = str(ref.get("status") or "")
    if status_bl and status_bl != "READY":
        detections.save(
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
                "detail": {"baseline": {"status": status_bl, "count": ref.get("count")}},
            }
        )
        return {"label": "BASELINE_INSUFFICIENT", "alert": None, **feat}

    hits = run_detectors(value, ref, series_cfg.get("detectors") or {}, get_registry())
    decision = evaluate_policy(hits, series_cfg.get("alert_policy") or {})

    detections.save(
        {
            "bus_id": point.get("id"),
            "series_id": series_id,
            "timestamp_ms": ts,
            "value": value,
            "weekday_index": feat["weekday_index"],
            "slot_index": feat["slot_index"],
            "label": decision["label"],
            "severity": decision["severity"],
            "agree": decision["agree"],
            "baseline_status": status_bl or "READY",
            "detail": {
                "rule": "baseline_detect",
                "series_id": series_id,
                "features": feat,
                "decision": decision,
                "median": ref.get("median"),
                "mad": ref.get("mad"),
                "p10": ref.get("p10"),
                "p90": ref.get("p90"),
                "baseline_count": ref.get("count"),
            },
        }
    )

    alert_action = None
    # Baseline alert directions are isolated from ops directions
    # (SPIKE_UP / SPIKE_DOWN / MISSING) via fingerprint series_id:direction.
    baseline_directions = ("HIGH", "LOW", "MIXED")
    if decision.get("should_alert"):
        direction = "HIGH" if "HIGH" in decision["label"] else "LOW"
        if "MIXED" in decision["label"]:
            direction = "MIXED"
        alert_action = alerts.open_or_touch(
            series_id=series_id,
            direction=direction,
            severity=decision["severity"],
            title=f"{series_id} baseline {decision['label']}",
            detail={
                "rule": "baseline_detect",
                "source": "baseline",
                "series_id": series_id,
                "timestamp_ms": ts,
                "value": value,
                "agree": decision["agree"],
                "flags": decision["flags"],
                "label": decision["label"],
                "severity": decision["severity"],
                "datetime_iran": feat["datetime_iran"],
                "weekday_index": feat["weekday_index"],
                "slot_index": feat["slot_index"],
                "median": ref.get("median"),
                "mad": ref.get("mad"),
                "p10": ref.get("p10"),
                "p90": ref.get("p90"),
                "baseline_status": status_bl or "READY",
                "baseline_count": ref.get("count"),
            },
        )
    else:
        # Only clear *baseline* HIGH/LOW/MIXED — never wipe ops SPIKE/MISSING alerts.
        if decision["label"] == "NORMAL":
            resolved = 0
            for direction in baseline_directions:
                resolved += int(alerts.resolve_if_open(series_id, direction) or 0)
            alert_action = f"resolved:{resolved}" if resolved else "none"

    return {
        "label": decision["label"],
        "severity": decision["severity"],
        "agree": decision["agree"],
        "alert": alert_action,
        **feat,
    }
