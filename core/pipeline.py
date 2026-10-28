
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
        # Pull thresholds from series config detectors for the title
        det_cfg = series_cfg.get("detectors") or {}
        l1 = det_cfg.get("l1_pct") or {}
        l2 = det_cfg.get("l2_robust_z") or {}
        high_pct = l1.get("high_pct")
        low_pct = l1.get("low_pct")
        z_thr = l2.get("z_threshold")
        if direction == "HIGH":
            thr_bit = f"L1 high≥+{high_pct}%" if high_pct is not None else "L1 high"
        elif direction == "LOW":
            thr_bit = f"L1 low≤{low_pct}%" if low_pct is not None else "L1 low"
        else:
            thr_bit = "mixed detectors"
        dev_bit = f"{dev_pct:+.1f}% vs median" if dev_pct is not None else "dev n/a"
        med_bit = f"median={median_f:,.0f}" if median_f is not None else "median=n/a"
        band_bit = ""
        if p10 is not None and p90 is not None:
            try:
                band_bit = f", p10–p90={float(p10):,.0f}–{float(p90):,.0f}"
            except (TypeError, ValueError):
                band_bit = ""
        z_bit = f", z≥{z_thr}" if z_thr is not None else ""
        title = (
            f"{series_id}: baseline {decision['label']} — value={value:,.0f} "
            f"({dev_bit}; {med_bit}{band_bit}); "
            f"methods={decision['agree']} [{', '.join(decision.get('flags') or [])}] "
            f"thr={thr_bit}{z_bit}; severity={decision['severity']}"
        )
        alert_action = alerts.open_or_touch(
            series_id=series_id,
            direction=direction,
            severity=decision["severity"],
            title=title,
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
                "explanation": title,
                "percent_vs_median": round(dev_pct, 3) if dev_pct is not None else None,
                "threshold_high_pct": high_pct,
                "threshold_low_pct": low_pct,
                "threshold_z": z_thr,
                "datetime_iran": feat["datetime_iran"],
                "weekday_index": feat["weekday_index"],
                "slot_index": feat["slot_index"],
                "median": median,
                "mad": mad,
                "p10": p10,
                "p90": p90,
                "baseline_status": status_bl or "READY",
                "baseline_count": ref.get("count"),
                "hits": decision.get("hits"),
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
