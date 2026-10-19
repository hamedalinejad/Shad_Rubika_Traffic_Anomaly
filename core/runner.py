
"""CLI for Core worker."""

from __future__ import annotations

import sys

from core.config import load_core_config, resolve_path
from core.worker import CoreWorker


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
    open_a = w.alerts.open_alerts(10)
    print(f"  Open alerts: {len(open_a)}")
    for a in open_a[:5]:
        print(f"    - [{a.get('severity')}] {a.get('title')}  last={a.get('last_seen_utc')}")
    series = cfg.get("series") or {}
    print("  Series:")
    for sid, sc in series.items():
        en = "ON" if sc.get("enabled", True) else "OFF"
        print(f"    [{en}] {sid}")
    print("=" * 56)


def cmd_once() -> None:
    w = CoreWorker()
    print("CORE RUN ONCE")
    try:
        w.baseline.load()
    except FileNotFoundError as e:
        print(f"ERROR: {e}")
        print("Build baseline first (main.py option 6).")
        raise SystemExit(1)
    stats = w.run_once()
    print(
        f"  fetched={stats['fetched']}  processed={stats['processed']}  "
        f"anomalies={stats['anomalies']}  skipped={stats['skipped_series']}  "
        f"errors={stats['errors']}"
    )
    print(
        f"  bus pending={stats['bus']['pending']}  open_alerts={stats['open_alerts']}"
    )


def cmd_loop() -> None:
    w = CoreWorker()
    print("CORE LOOP")
    print(f"  poll every {w.poll_seconds}s  batch={w.batch_size}")
    print("  Ctrl+C to stop")
    try:
        w.baseline.load()
    except FileNotFoundError as e:
        print(f"ERROR: {e}")
        raise SystemExit(1)
    try:
        while True:
            stats = w.run_once()
            print(
                f"  [cycle] fetched={stats['fetched']} processed={stats['processed']} "
                f"anom={stats['anomalies']} pending={stats['bus']['pending']} "
                f"alerts={stats['open_alerts']}"
            )
            import time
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
