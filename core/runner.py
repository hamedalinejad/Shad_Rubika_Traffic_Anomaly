"""CLI for Core worker."""

from __future__ import annotations

import json
import sys

from core.config import load_core_config, resolve_path
from core.worker import CoreWorker


def _print_stats(stats: dict, *, prefix: str = "") -> None:
    bus = stats.get("bus") or {}
    print(
        f"{prefix}fetched={stats.get('fetched', 0)} "
        f"processed={stats.get('processed', 0)} "
        f"ops_actions={stats.get('ops_actions', 0)} "
        f"baseline_anom={stats.get('baseline_anomalies', 0)} "
        f"baseline_errors={stats.get('baseline_errors', 0)} "
        f"pending={bus.get('pending', 0)} "
        f"open={stats.get('open_alerts', 0)} "
        f"critical={stats.get('open_critical', 0)} "
        f"warning={stats.get('open_warning', 0)} "
        f"series={stats.get('monitored_series', 0)} "
        f"errors={stats.get('errors', 0)} "
        f"silence_errors={stats.get('silence_errors', 0)}"
    )


def cmd_status() -> None:
    cfg = load_core_config()
    w = CoreWorker(cfg)
    tables = w._tables()
    aggregate = {"total": 0, "pending": 0, "processed": 0}
    for table in tables:
        stats = w.bus.stats(table)
        for key in aggregate:
            aggregate[key] += int(stats.get(key, 0))
    open_rows = w.alerts.open_alerts(5000)
    critical = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "critical")
    warning = sum(1 for row in open_rows if str(row.get("severity") or "").lower() == "warning")
    ops_cfg = cfg.get("ops_monitor") or {}
    change = ops_cfg.get("point_change") or {}
    missing = ops_cfg.get("missing_data") or {}

    print("=" * 76)
    print("CORE · ALL-SERIES OPERATIONS MONITOR")
    print("=" * 76)
    print(f"  Config              : v{cfg.get('version')}")
    print(f"  Collector tables    : {len(tables)}")
    print(f"  Bus total/pending   : {aggregate['total']:,} / {aggregate['pending']:,}")
    print(f"  Bus processed       : {aggregate['processed']:,}")
    print(f"  Monitored series    : {len(w._catalog)}")
    print(f"  Operations monitor  : {'ON' if ops_cfg.get('enabled', True) else 'OFF'}")
    print("  Point-change rule   : " + f"+{change.get('high_pct', 20)}% / {change.get('low_pct', -20)}% · warn={change.get('warn_after_hits', 1)} hit · critical={change.get('critical_after_hits', 2)} consecutive hits")
    print("  Missing-data rule   : " + f"warn={missing.get('warn_after_missed_slots', 1)} slot · critical={missing.get('critical_after_missed_slots', 2)} slots · default source lag={ops_cfg.get('expected_lag_seconds', 300)}s")
    print(f"  Baseline detector   : {'ON' if (cfg.get('baseline_detect') or {}).get('enabled', True) else 'OFF'} (supplemental)")
    print(f"  Alerts open         : {len(open_rows)} · critical={critical} · warning={warning}")
    print(f"  Alert store         : {resolve_path((cfg.get('stores') or {}).get('alerts_sqlite', 'data/core/alerts.sqlite'))}")
    print(f"  Detection store     : {resolve_path((cfg.get('stores') or {}).get('detections_sqlite', 'data/core/detections.sqlite'))}")
    if open_rows:
        print("-" * 76)
        print("  MOST RECENT OPEN ALERTS")
        for row in open_rows[:8]:
            try:
                detail = json.loads(row.get("detail_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                detail = {}
            detail = detail if isinstance(detail, dict) else {}
            print(f"  [{str(row.get('severity') or 'unknown').upper():8}] {row.get('title') or row.get('series_id')}")
            evidence = []
            if detail.get("percent_change") is not None:
                evidence.append(f"change={detail['percent_change']:+.1f}%")
            if detail.get("missed_slots") is not None:
                evidence.append(f"missed_slots={detail['missed_slots']}")
            if detail.get("expected_lag_seconds") is not None:
                evidence.append(f"expected_lag={detail['expected_lag_seconds']}s")
            if detail.get("previous_value") is not None or detail.get("value") is not None:
                evidence.append(f"value={detail.get('previous_value', '—')}→{detail.get('value', '—')}")
            if evidence:
                print("             " + " · ".join(evidence))
    print("=" * 76)

def _load_baseline_soft(w: CoreWorker) -> None:
    """Any baseline-file issue must not disable primary operational monitoring."""
    if not (w.cfg.get("baseline_detect") or {}).get("enabled", True):
        print("  Baseline detectors disabled; operational monitor remains enabled.")
        return
    try:
        w.baseline.load()
        print("  Optional baseline loaded.")
    except Exception as exc:
        print(f"  WARN: optional baseline unavailable ({type(exc).__name__}: {exc})")
        print("  Primary all-series operational monitor will continue.")


def cmd_once() -> None:
    w = CoreWorker()
    print("CORE RUN ONCE")
    _load_baseline_soft(w)
    stats = w.run_once()
    _print_stats(stats, prefix="  ")


def cmd_loop() -> None:
    w = CoreWorker()
    print("=" * 76)
    print("CORE LOOP · ALL-SERIES MONITOR")
    print(f"  poll={w.poll_seconds:g}s · batch={w.batch_size} · monitored={len(w._catalog)}")
    print("  Ctrl+C to stop safely.")
    _load_baseline_soft(w)
    w.run_loop()

def _alert_detail(row: dict) -> dict:
    try:
        value = row.get("detail_json") or "{}"
        if isinstance(value, dict):
            return value
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def cmd_alerts() -> None:
    w = CoreWorker()
    rows = w.alerts.open_alerts(100)
    print("=" * 92)
    print(f"OPEN CORE ALERTS · {len(rows)}")
    print("=" * 92)
    if not rows:
        print("  No open alerts.")
        return
    for row in rows:
        detail = _alert_detail(row)
        severity = str(row.get("severity") or "unknown").upper()
        title = str(row.get("title") or row.get("series_id") or "Alert")
        panel = detail.get("panel_title") or row.get("series_id")
        axis = detail.get("axis_name")
        print(f"[{severity:8}] {panel}" + (f" / {axis}" if axis else ""))
        print(f"          {title}")
        evidence = []
        if detail.get("percent_change") is not None:
            evidence.append(f"change={float(detail['percent_change']):+.1f}%")
        if detail.get("previous_value") is not None or detail.get("value") is not None:
            evidence.append(f"value {detail.get('previous_value', '—')} → {detail.get('value', '—')}")
        if detail.get("missed_slots") is not None:
            evidence.append(f"missed slots={detail.get('missed_slots')}")
        if detail.get("expected_lag_seconds") is not None:
            evidence.append(f"expected lag={detail.get('expected_lag_seconds')}s")
        if detail.get("streak") is not None:
            evidence.append(f"streak={detail.get('streak')}")
        if evidence:
            print("          " + " · ".join(evidence))
        if detail.get("timestamp_ms") is not None:
            print(f"          source timestamp_ms={detail['timestamp_ms']}")
        if detail.get("dashboard_url"):
            print(f"          Grafana: {detail['dashboard_url']}")
        print(f"          first={row.get('first_seen_utc')} · last={row.get('last_seen_utc')}")
        print("-" * 92)


def cmd_history() -> None:
    w = CoreWorker()
    rows = w.alerts.alert_history(50)
    print("=" * 92)
    print(f"CORE ALERT TRANSITIONS · {len(rows)}")
    print("=" * 92)
    if not rows:
        print("  No alert transitions stored yet.")
        return
    for row in rows:
        print(
            f"[{row.get('event_type', 'EVENT'):11}] "
            f"[{str(row.get('severity') or 'none').upper():8}] "
            f"{row.get('title') or row.get('series_id')} | {row.get('created_at_utc')}"
        )
        detail = _alert_detail(row)
        if detail.get("percent_change") is not None:
            print(f"             change={float(detail['percent_change']):+.1f}%")
        elif detail.get("missed_slots") is not None:
            print(f"             missed_slots={detail.get('missed_slots')} effective_age={detail.get('effective_age_seconds')}s")


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].lower() if argv else "status"
    actions = {
        "status": cmd_status,
        "once": cmd_once,
        "loop": cmd_loop,
        "alerts": cmd_alerts,
        "history": cmd_history,
    }
    action = actions.get(cmd)
    if action is None:
        print("Usage: python run_core.py [status|once|loop|alerts|history]")
        raise SystemExit(2)
    action()

if __name__ == "__main__":
    main()
