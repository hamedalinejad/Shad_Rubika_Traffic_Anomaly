"""Durable Core reporting — CSV ledger + snapshot files. SQLite remains source of truth."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import tempfile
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
    # One durable snapshot per hour, not per worker polling cycle.
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H")


def _prune_snapshots(out_dir: Path, retention_days: int = 7) -> int:
    """Remove timestamped snapshots outside retention; never delete latest pointers."""
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, int(retention_days)))
    removed = 0
    for pattern, prefix in (("alerts_*.json", "alerts_"), ("summary_*.json", "summary_")):
        for path in out_dir.glob(pattern):
            if path.stem.endswith("_latest"):
                continue
            stamp = path.stem[len(prefix):]
            snapshot_dt = None
            for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H"):
                try:
                    snapshot_dt = datetime.strptime(stamp, fmt).replace(tzinfo=timezone.utc)
                    break
                except ValueError:
                    continue
            if snapshot_dt is not None and snapshot_dt < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    # Snapshot pruning is housekeeping; a locked file must not
                    # interrupt alert processing or the cycle report.
                    pass
    return removed


def _atomic_write_text(path: Path, content: str) -> None:
    """Replace a file atomically so readers never observe a half-written snapshot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _write_csv_snapshot(
    path: Path,
    fieldnames: list[str],
    rows: list[dict[str, Any]],
) -> None:
    """Write a complete CSV snapshot and publish it atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row.get(key, "") for key in fieldnames})
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _write_open_alert_csv_snapshots(
    alerts: Any,
    open_path: Path,
    critical_path: Path,
    fieldnames: list[str],
    *,
    batch_size: int = 1000,
) -> tuple[int, int]:
    """Stream the full OPEN set into atomically replaced CSV snapshots."""
    open_path.parent.mkdir(parents=True, exist_ok=True)
    critical_path.parent.mkdir(parents=True, exist_ok=True)
    open_tmp: Path | None = None
    critical_tmp: Path | None = None
    open_count = critical_count = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="",
            prefix=f".{open_path.name}.", suffix=".tmp",
            dir=open_path.parent, delete=False,
        ) as open_handle, tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="",
            prefix=f".{critical_path.name}.", suffix=".tmp",
            dir=critical_path.parent, delete=False,
        ) as critical_handle:
            open_tmp = Path(open_handle.name)
            critical_tmp = Path(critical_handle.name)
            open_writer = csv.DictWriter(open_handle, fieldnames=fieldnames, extrasaction="ignore")
            critical_writer = csv.DictWriter(critical_handle, fieldnames=fieldnames, extrasaction="ignore")
            open_writer.writeheader()
            critical_writer.writeheader()

            iterator = alerts.iter_open_alerts(batch_size) if hasattr(alerts, "iter_open_alerts") else alerts.open_alerts(10000)
            for alert in iterator:
                if "WAF_POLICY" in str(alert.get("series_id") or "").upper():
                    continue
                row = {key: alert.get(key, "") for key in fieldnames}
                open_writer.writerow(row)
                open_count += 1
                direction = str(alert.get("direction") or "").upper()
                severity = str(alert.get("severity") or "").lower()
                if severity == "critical" or direction in {"SPIKE_UP", "SPIKE_DOWN", "MISSING"}:
                    critical_writer.writerow(row)
                    critical_count += 1

            for handle in (open_handle, critical_handle):
                handle.flush()
                os.fsync(handle.fileno())

        # Only publish after both complete snapshots are fully written.
        os.replace(open_tmp, open_path)
        open_tmp = None
        os.replace(critical_tmp, critical_path)
        critical_tmp = None
        return open_count, critical_count
    finally:
        for temp_path in (open_tmp, critical_tmp):
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass


def _reports_dir(cfg: dict[str, Any]) -> Path:
    stores = cfg.get("stores") or {}
    out = resolve_path(stores.get("reports_dir") or "data/reports/core")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _append_csv_ledger(out_dir: Path, rows: list[dict[str, Any]]) -> Path:
    path = out_dir / "alerts_ledger.csv"
    exists = path.is_file() and path.stat().st_size > 0
    with path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS, extrasaction="ignore")
        if not exists:
            writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in LEDGER_COLUMNS})
        fh.flush()
        os.fsync(fh.fileno())
    return path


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

    # 1) Append history into the CSV ledger in bounded pages. The watermark
    # advances only through rows actually observed in this page.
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
                stores_cfg = cfg.get("stores") or {}
                ledger_batch_size = max(1, min(int(stores_cfg.get("ledger_batch_size", 5000)), 50000))
                rows = conn.execute(
                    """
                    SELECT id, alert_id, fingerprint, series_id, direction, event_type,
                           severity, status, title, detail_json, created_at_utc
                    FROM alert_history
                    WHERE id > ?
                    ORDER BY id ASC
                    LIMIT ?
                    """,
                    (last_id, ledger_batch_size),
                ).fetchall()
            for row in rows:
                # Advance over intentionally excluded series too, otherwise a
                # WAF-only tail can cause repeated rescans on every Core cycle.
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
                max_id = max(max_id, int(row["id"]))
        except sqlite3.Error:
            new_rows = []

    ledger_path = _append_csv_ledger(out_dir, new_rows) if new_rows else (out_dir / "alerts_ledger.csv")
    if max_id > last_id:
        _atomic_write_text(watermark_path, str(max_id))

    # 2) Current OPEN set (CSV), atomically published for concurrent readers.
    fields = [
        "id", "fingerprint", "series_id", "direction", "severity", "status",
        "title", "first_seen_utc", "last_seen_utc",
    ]
    open_csv = out_dir / "alerts_open.csv"
    crit_csv = out_dir / "alerts_critical.csv"
    # Export every OPEN alert using a streaming cursor; only JSON detail arrays
    # are intentionally capped at 500 records for dashboard responsiveness.
    try:
        exported_open_count, exported_critical_count = _write_open_alert_csv_snapshots(
            alerts, open_csv, crit_csv, fields, batch_size=1000
        )
    except Exception as exc:
        # Preserve previously complete CSVs if this cycle's export fails.
        exported_open_count = -1
        exported_critical_count = -1
        print(f"WARN: Core alert CSV snapshot refresh failed: {type(exc).__name__}: {exc}")

    # 4) Secondary JSON snapshots (not the only store)
    stamp = _stamp()
    alerts_snapshot_path = out_dir / f"alerts_{stamp}.json"
    summary_snapshot_path = out_dir / f"summary_{stamp}.json"
    is_new_hour = not alerts_snapshot_path.exists() or not summary_snapshot_path.exists()
    try:
        severity_counts = alerts.alert_counts()
    except Exception:
        severity_counts = {
            "open": len(open_alerts),
            "critical": sum(1 for row in open_alerts if str(row.get("severity") or "").lower() == "critical"),
            "warning": sum(1 for row in open_alerts if str(row.get("severity") or "").lower() == "warning"),
            "critical_signals": sum(
                1 for row in open_alerts
                if str(row.get("severity") or "").lower() == "critical"
                or str(row.get("direction") or "").upper() in ("SPIKE_UP", "SPIKE_DOWN", "MISSING")
            ),
        }
    critical_signals_total = stats.get("critical_signals", severity_counts.get("critical_signals", len(critical)))
    alerts_payload = {
        "kind": "core_alerts_only",
        "generated_at_utc": _utc_now_iso(),
        "open_count": int(severity_counts["open"]),
        "critical_count": int(severity_counts["critical"]),
        "warning_count": int(severity_counts["warning"]),
        "critical_signal_count": int(critical_signals_total),
        "truncated": int(severity_counts["open"]) > len(open_alerts),
        "severity_counts": severity_counts,
        "alerts": open_alerts,
        "critical_alerts": critical,
        "critical_signals": critical,
        "ledger_csv": str(ledger_path),
        "open_csv": str(open_csv),
        "critical_csv": str(crit_csv),
        "csv_export": {"open_alerts": exported_open_count, "critical_alerts": exported_critical_count},
        "note": "SQLite alerts + alert_history is source of truth. CSV ledger is the durable append-only audit trail. CSV snapshots stream the full OPEN set; JSON arrays are limited to 500 most recent open rows.",
    }
    _atomic_write_text(
        out_dir / "alerts_latest.json",
        json.dumps(alerts_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
    )
    _atomic_write_text(
        alerts_snapshot_path,
        json.dumps(alerts_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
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
            "retrying_points": stats.get("retrying_points"),
            "quarantined_points": stats.get("quarantined_points"),
            "invalid_samples": stats.get("invalid_samples"),
            "silence_checks": stats.get("silence_checks"),
            "processing_seconds": stats.get("processing_seconds"),
            "cycle_seconds": stats.get("cycle_seconds"),
            "throughput_points_per_second": stats.get("throughput_points_per_second"),
            "batch_capacity_utilization": stats.get("batch_capacity_utilization"),
            "batch_full": stats.get("batch_full"),
            "open_alerts": int(severity_counts["open"]),
            "critical_alerts": int(severity_counts["critical"]),
            "warning_alerts": int(severity_counts["warning"]),
            "critical_signals": int(critical_signals_total),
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
    _atomic_write_text(
        out_dir / "summary_latest.json",
        json.dumps(summary_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
    )
    _atomic_write_text(
        summary_snapshot_path,
        json.dumps(summary_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
    )

    if is_new_hour:
        retention_days = max(1, int((cfg.get("stores") or {}).get("snapshot_retention_days", 7)))
        _prune_snapshots(out_dir, retention_days=retention_days)
    return crit_csv if critical else open_csv
