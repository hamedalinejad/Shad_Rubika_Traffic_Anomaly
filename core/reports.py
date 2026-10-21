"""Durable Core reports — OPEN alerts and cycle summary stored separately."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import resolve_path


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_core_cycle_report(
    cfg: dict[str, Any],
    alerts: Any,
    stats: dict[str, Any],
) -> Path | None:
    """
    Persist two artifacts (never mix NORMAL detections into alert files):
      data/reports/core/alerts_<stamp>.json
      data/reports/core/summary_<stamp>.json
    Plus alerts_latest.json / summary_latest.json pointers.
    """
    stores = cfg.get("stores") or {}
    out_dir = resolve_path(stores.get("reports_dir") or "data/reports/core")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = _stamp()

    try:
        open_alerts = list(alerts.open_alerts(500) or [])
    except Exception:
        open_alerts = []

    open_alerts = [
        a for a in open_alerts
        if "WAF_POLICY" not in str(a.get("series_id") or "").upper()
    ]

    alerts_payload = {
        "kind": "core_alerts_only",
        "generated_at_utc": _utc_now_iso(),
        "open_count": len(open_alerts),
        "alerts": open_alerts,
        "note": "OPEN anomaly alerts only. NORMAL detections are not included.",
    }
    alerts_path = out_dir / f"alerts_{stamp}.json"
    alerts_path.write_text(json.dumps(alerts_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "alerts_latest.json").write_text(
        json.dumps(alerts_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    summary_payload = {
        "kind": "core_cycle_summary",
        "generated_at_utc": _utc_now_iso(),
        "stats": {
            "fetched": stats.get("fetched"),
            "processed": stats.get("processed"),
            "ops_actions": stats.get("ops_actions"),
            "baseline_anomalies": stats.get("baseline_anomalies"),
            "errors": stats.get("errors"),
            "silence_checks": stats.get("silence_checks"),
            "open_alerts": len(open_alerts),
            "monitored_series": stats.get("monitored_series"),
            "bus": stats.get("bus"),
        },
        "alerts_report": str(alerts_path),
        "note": "Counters only. Alert details are in the companion alerts_*.json file.",
    }
    summary_path = out_dir / f"summary_{stamp}.json"
    summary_path.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "summary_latest.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return alerts_path
