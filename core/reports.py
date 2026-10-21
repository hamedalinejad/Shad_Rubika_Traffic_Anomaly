"""Durable Core reporting — CSV ledger + snapshot files. SQLite remains source of truth."""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import resolve_path

LEDGER_COLUMNS = [
    "recorded_at_utc",
    "event",
    "alert_id",
    "fingerprint",
    "series_id",
    "direction",
    "severity",
    "status",
    "title",
    "rule",
    "percent_change",
    "value",
    "previous_value",
    "timestamp_ms",
    "detail_json",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _reports_dir(cfg: dict[str, Any]) -> Path:
    stores = cfg.get("stores") or {}
    out = resolve_path(stores.get("reports_dir") or "data/reports/core")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _write_text_atomic(path: Path, value: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(value, encoding="utf-8")
    temporary.replace(path)


def _write_periodic_snapshots(
    out_dir: Path,
    stamp: str,
    alerts_payload: dict[str, Any],
    summary_payload: dict[str, Any],
    stores_cfg: dict[str, Any],
) -> None:
    """Bound historical JSON snapshots rather than creating one per poll cycle."""
    interval_seconds = max(0, int(stores_cfg.get("snapshot_interval_seconds", 300)))
    retention = max(0, int(stores_cfg.get("snapshot_retention", 100)))
    if interval_seconds == 0 or retention == 0:
        return

    watermark = out_dir / ".snapshot_watermark"
    now = time.time()
    try:
        last_snapshot = float(watermark.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        last_snapshot = 0.0
    if now - last_snapshot < interval_seconds:
        return

    _write_json_atomic(out_dir / f"alerts_{stamp}.json", alerts_payload)
    _write_json_atomic(out_dir / f"summary_{stamp}.json", summary_payload)
    _write_text_atomic(watermark, f"{now:.3f}")

    for prefix in ("alerts", "summary"):
        snapshots = sorted(out_dir.glob(f"{prefix}_????????T??????Z.json"))
        for old_path in snapshots[:-retention]:
            try:
                old_path.unlink()
            except OSError:
                # Latest JSON files remain authoritative if a historical file is
                # locked by backup/scanning software.
                pass


def _append_csv_ledger(out_dir: Path, rows: list[dict[str, Any]]) -> Path:
    path = out_dir / "alerts_ledger.csv"
    exists = path.is_file()
    with path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS, extrasaction="ignore")
        if not exists:
            writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in LEDGER_COLUMNS})
    return path


def _history_rows(alerts_db: Path, limit: int = 200) -> list[dict[str, Any]]:
    if not alerts_db.is_file():
        return []
    try:
        with sqlite3.connect(str(alerts_db), timeout=30) as conn:
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT id, alert_id, fingerprint, series_id, direction, event_type,
                           severity, status, title, detail_json, created_at_utc
                    FROM alert_history
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            except sqlite3.Error:
                return []
    except sqlite3.Error:
        return []
    out = []
    for row in rows:
        detail = {}
        try:
            detail = json.loads(row["detail_json"] or "{}")
        except Exception:
            detail = {}
        if "WAF_POLICY" in str(row["series_id"] or "").upper():
            continue
        out.append({
            "recorded_at_utc": row["created_at_utc"] or _utc_now_iso(),
            "event": row["event_type"],
            "alert_id": row["alert_id"],
            "fingerprint": row["fingerprint"],
            "series_id": row["series_id"],
            "direction": row["direction"],
            "severity": row["severity"],
            "status": row["status"],
            "title": row["title"],
            "rule": detail.get("rule", ""),
            "percent_change": detail.get("percent_change", detail.get("pct", "")),
            "value": detail.get("value", ""),
            "previous_value": detail.get("previous_value", ""),
            "timestamp_ms": detail.get("timestamp_ms", ""),
            "detail_json": row["detail_json"] or "",
        })
    return out


def write_core_cycle_report(
    cfg: dict[str, Any],
    alerts: Any,
    stats: dict[str, Any],
) -> Path | None:
    """
    Always persist trackable artifacts:
      1) alerts_ledger.csv     — append-only audit trail (primary human/ops log)
      2) alerts_open.csv       — current OPEN set (rewritten each cycle)
      3) alerts_critical.csv   — OPEN critical only (spikes / drops / outages)
      4) summary_latest.json   — cycle counters (secondary)
      5) alerts_latest.json    — optional snapshot of OPEN alerts

    Source of truth for state remains data/core/alerts.sqlite (+ alert_history).
    """
    out_dir = _reports_dir(cfg)
    stores = cfg.get("stores") or {}
    alerts_db = resolve_path(stores.get("alerts_sqlite") or "data/core/alerts.sqlite")

    try:
        open_alerts = list(alerts.open_alerts(500) or [])
    except Exception:
        open_alerts = []
    open_alerts = [
        a for a in open_alerts
        if "WAF_POLICY" not in str(a.get("series_id") or "").upper()
    ]
    critical = [
        a for a in open_alerts
        if str(a.get("severity") or "").lower() == "critical"
        or str(a.get("direction") or "") in {"SPIKE_UP", "SPIKE_DOWN", "MISSING"}
    ]

    # 1) Append recent history into CSV ledger (dedupe by alert_history id via last watermark)
    watermark_path = out_dir / ".ledger_watermark"
    last_id = 0
    if watermark_path.is_file():
        try:
            last_id = int(watermark_path.read_text(encoding="utf-8").strip() or "0")
        except Exception:
            last_id = 0
    # history is newest-first; take only newer ids
    new_rows = []
    max_id = last_ = last_id
    # _history_rows doesn't include history id as first-class - reload with id
    if alerts_db.is_file():
        try:
            with sqlite3.connect(str(alerts_db), timeout=30) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT id, alert_id, fingerprint, series_id, direction, event_type,
                           severity, status, title, detail_json, created_at_utc
                    FROM alert_history
                    WHERE id > ?
                    ORDER BY id ASC
                    """,
                    (last_id,),
                ).fetchall()
            for row in rows:
                # Advance the watermark even for deliberately filtered events;
                # otherwise a stream containing only filtered rows is re-read forever.
                max_id = max(max_id, int(row["id"]))
                if "WAF_POLICY" in str(row["series_id"] or "").upper():
                    continue
                detail = {}
                try:
                    detail = json.loads(row["detail_json"] or "{}")
                except Exception:
                    pass
                new_rows.append({
                    "recorded_at_utc": row["created_at_utc"] or _utc_now_iso(),
                    "event": row["event_type"],
                    "alert_id": row["alert_id"],
                    "fingerprint": row["fingerprint"],
                    "series_id": row["series_id"],
                    "direction": row["direction"],
                    "severity": row["severity"],
                    "status": row["status"],
                    "title": row["title"],
                    "rule": detail.get("rule", ""),
                    "percent_change": detail.get("percent_change", detail.get("pct", "")),
                    "value": detail.get("value", ""),
                    "previous_value": detail.get("previous_value", ""),
                    "timestamp_ms": detail.get("timestamp_ms", ""),
                    "detail_json": row["detail_json"] or "",
                })
        except sqlite3.Error:
            new_rows = []

    ledger_path = _append_csv_ledger(out_dir, new_rows) if new_rows else (out_dir / "alerts_ledger.csv")
    if max_id > last_id:
        watermark_path.write_text(str(max_id), encoding="utf-8")

    # 2) Current OPEN set (CSV)
    open_csv = out_dir / "alerts_open.csv"
    with open_csv.open("w", encoding="utf-8", newline="") as fh:
        fields = [
            "id", "fingerprint", "series_id", "direction", "severity", "status",
            "title", "first_seen_utc", "last_seen_utc",
        ]
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for a in open_alerts:
            writer.writerow({k: a.get(k, "") for k in fields})

    # 3) Critical only (spikes / drops / outages)
    crit_csv = out_dir / "alerts_critical.csv"
    with crit_csv.open("w", encoding="utf-8", newline="") as fh:
        fields = [
            "id", "fingerprint", "series_id", "direction", "severity", "status",
            "title", "first_seen_utc", "last_seen_utc",
        ]
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for a in critical:
            writer.writerow({k: a.get(k, "") for k in fields})

    # 4) Secondary JSON snapshots (not the only store)
    stamp = _stamp()
    alerts_payload = {
        "kind": "core_alerts_only",
        "generated_at_utc": _utc_now_iso(),
        "open_count": len(open_alerts),
        "critical_count": len(critical),
        "alerts": open_alerts,
        "critical_alerts": critical,
        "ledger_csv": str(ledger_path),
        "open_csv": str(open_csv),
        "critical_csv": str(crit_csv),
        "note": "SQLite alerts + alert_history is source of truth. CSV ledger is the durable append-only audit trail.",
    }
    _write_json_atomic(out_dir / "alerts_latest.json", alerts_payload)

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
            "critical_alerts": len(critical),
            "monitored_series": stats.get("monitored_series"),
            "bus": stats.get("bus"),
        },
        "artifacts": {
            "alerts_ledger_csv": str(ledger_path),
            "alerts_open_csv": str(open_csv),
            "alerts_critical_csv": str(crit_csv),
            "alerts_sqlite": str(alerts_db),
        },
    }
    _write_json_atomic(out_dir / "summary_latest.json", summary_payload)
    _write_periodic_snapshots(out_dir, stamp, alerts_payload, summary_payload, stores)
    return crit_csv if critical else open_csv
