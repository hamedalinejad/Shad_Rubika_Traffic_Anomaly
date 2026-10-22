
"""Process one bus point → features → detectors → policy → stores."""

from __future__ import annotations

from typing import Any

from core.baseline_store import BaselineStore
from core.detectors import l1_pct, l2_robust_z, l3_quantile
from core.detectors.base import run_detectors
from core.features import features_from_timestamp_ms
from core.policy import evaluate_policy
from core.stores import AlertStore, DetectionStore

REGISTRY = {
    "l1_pct": l1_pct.detect,
    "l2_robust_z": l2_robust_z.detect,
    "l3_quantile": l3_quantile.detect,
}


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

    # Do not let duplicate/out-of-order bus rows replay stale baseline decisions.
    # In particular, an old NORMAL point must never resolve a newer open alert.
    latest_timestamp = getattr(detections, "latest_timestamp", None)
    if callable(latest_timestamp):
        latest = latest_timestamp(series_id)
        if latest is not None and ts <= int(latest):
            return {
                "label": "STALE_SAMPLE",
                "severity": "none",
                "agree": 0,
                "alert": None,
                "skip_reason": "duplicate_or_out_of_order_timestamp",
                **feat,
            }

    ref = baseline.lookup(series_id, feat["weekday_index"], feat["slot_index"])
    if ref is None:
        detail = {
            "error": "baseline_missing_slot",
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

    hits = run_detectors(value, ref, series_cfg.get("detectors") or {}, REGISTRY)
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
                "features": feat,
                "decision": decision,
                "median": ref.get("median"),
                "mad": ref.get("mad"),
            },
        }
    )

    alert_action = None
    if decision.get("should_alert"):
        direction = "HIGH" if "HIGH" in decision["label"] else "LOW"
        if "MIXED" in decision["label"]:
            direction = "MIXED"
        alert_action = alerts.open_or_touch(
            series_id=series_id,
            direction=direction,
            severity=decision["severity"],
            title=f"{series_id} {decision['label']}",
            detail={
                "timestamp_ms": ts,
                "value": value,
                "agree": decision["agree"],
                "flags": decision["flags"],
                "datetime_iran": feat["datetime_iran"],
            },
        )
    else:
        # clear open alerts for this series when back to normal
        if decision["label"] == "NORMAL":
            n = alerts.resolve_if_open(series_id)
            alert_action = f"resolved:{n}" if n else "none"

    return {
        "label": decision["label"],
        "severity": decision["severity"],
        "agree": decision["agree"],
        "alert": alert_action,
        **feat,
    }
