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
    bus = w.bus.stats()
    print("=" * 56)
    print("CORE STATUS")
    print("=" * 56)
    print(f"  Config     : v{cfg.get('version')}")
    print(f"  Bus        : {resolve_path((cfg.get('bus') or {}).get('sqlite_path', ''))}")
    print(f"  Bus total  : {bus['total']}  pending={bus['pending']}  done={bus['processed']}")
    print(f"  Baseline   : {resolve_path((cfg.get('baseline') or {}).get('path', ''))}")
    print(f"  Detections : {resolve_path((cfg.get('stores') or {}).get('detections_sqlite', ''))}")
    print(f"  Alerts     : {resolve_path((cfg.get('stores') or {}).get('alerts_sqlite', ''))}")
    print(f"  Monitored  : {len(w._catalog)} series (ops auto-discover)")
    open_a = w.alerts.open_alerts(10)
    print(f"  Open alerts: {len(open_a)}")
    for a in open_a[:5]:
        print(f"    - [{a.get('severity')}] {a.get('title')}  last={a.get('last_seen_utc')}")
    series = cfg.get("series") or {}
    if series:
        print("  Baseline-configured series:")
        for sid, sc in series.items():
            en = "ON" if sc.get("enabled", True) else "OFF"
            print(f"    [{en}] {sid}")
    print("=" * 56)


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
    print("CORE LOOP")
    print(f"  poll every {w.poll_seconds}s  batch={w.batch_size}")
    print("  Ctrl+C to stop")
    _load_baseline_soft(w)
    try:
        while True:
            stats = w.run_once()
            _print_stats(stats, prefix="  [cycle] ")
            time.sleep(w.poll_seconds)
    except KeyboardInterrupt:
        print("\nCore loop stopped.")


def cmd_alerts() -> None:
    w = CoreWorker()
    rows = w.alerts.open_alerts(50)
    print(f"OPEN ALERTS ({len(rows)})")
    if not rows:
        print("  (none)")
        return
    for a in rows:
        print(
            f"  [{a.get('severity')}] {a.get('series_id')} {a.get('direction')}  "
            f"last={a.get('last_seen_utc')}"
        )


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    {
        "status": cmd_status,
        "once": cmd_once,
        "loop": cmd_loop,
        "alerts": cmd_alerts,
    }.get(cmd, cmd_status)()


if __name__ == "__main__":
    main()
